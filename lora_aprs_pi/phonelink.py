"""What the LAPRS phone app asks of the station over the Bluetooth TNC, beside packets: KISS command 6 ("set hardware", which other
KISS programs ignore), as the radios of github.com/radiohound/lora-aprs-pager do it. The first byte says what:

  phone -> station:  'Q'                        what are you? (protocol version and abilities)
                     'V' on(1)/off(0) power sf   voice on or off; repeated every few seconds while on
                     'T' packet                  to be sent on the voice channel
                     'G'                         send me the settings
                     'P' name=value lines        change settings (not done from the phone on a Pi: the web page does that)
                     'B'                         send a position beacon now
  station -> phone:  'Q' name=value lines       the answer to 'Q'
                     'S' on(1)/off(0) why, call  answers every 'V'
                     'R' rssi snr*4 packet       heard on the voice channel ('D': the same, but it failed the radio's checksum)
                     'C' name=value lines        the settings
                     'E' text                    why a 'P' was refused
                     'M' text                    what became of a 'B'
"""

import collections

from . import ax25kiss

COMMAND = 0x06
PROTO = 1                          # the version query's: the same number as the radios' (src/bleversion.h)
CAPS = "get,beacon,voice"          # settings are read only here; no shared inbox, no iGate from the phone
OK, NO_CALL, TX_OFF, NO_RADIO = 0, 1, 2, 3
KEEPALIVE_S = 20.0                 # no 'V' for this long: back to APRS
MAX_OVER_S = 35.0                  # one transmission; the app stops itself at 30 s
OVER_GAP_S = 2.0                   # this long without a packet: the next needs a new opening packet
MAX_PACKET = 100
EC_BYTES = 53                      # an error-corrected speech packet (54: the last one). Its bytes are scrambled
WAITING = 40


class Gate:
    """May this packet go on the air? A transmission must open with a CFG packet carrying this station's call sign (any SSID); voice
    and end packets follow. Error-corrected voice packets (modes 4 and 6) cannot be read, so they are taken by their length."""

    def __init__(self):
        self.open, self.ec, self.began, self.last = False, False, 0.0, 0.0

    def allow(self, p, call, now):
        n = len(p)
        if n < 3 or n > MAX_PACKET or p[:3] == b"<\xff\x01":
            return False
        kind = p[0] >> 4
        if self.open and now - self.last > OVER_GAP_S:
            self.open = False
        if kind in (5, 6) and 6 <= n <= 12:     # a call's notices, outside a transmission: goodbye, and "on the voice channel"
            theirs = bytes(p[3:]).decode("ascii", "replace").split("-")[0].upper()
            return call != "N0CALL" and theirs == call.split("-")[0].upper()
        if kind == 1 and 7 <= n <= 15:
            theirs = bytes(p[6:]).decode("ascii", "replace").split("-")[0].upper()
            if call == "N0CALL" or theirs != call.split("-")[0].upper():
                return False
            self.open, self.ec = True, p[0] & 15 in (4, 6)
            self.began = self.last = now
            return True
        if not self.open or now - self.began > MAX_OVER_S:
            return False
        speech = n in (EC_BYTES, EC_BYTES + 1) if self.ec else kind == 2
        closing = not speech and kind == 3 and n <= 15
        if not speech and not closing:
            return False
        self.last = now
        if closing:
            self.open = False
        return True


class PhoneVoice:
    """Voice from the phone: on while the phone keeps saying so, with the packets waiting for the radio."""

    def __init__(self):
        self.on, self.sf, self.at = False, 7, 0.0
        self.gate, self.queue = Gate(), collections.deque()

    def start(self, sf, now):
        if not self.on or sf != self.sf:
            self.on, self.sf, self.gate = True, sf, Gate()
            self.queue.clear()
        self.at = now

    def stop(self):
        self.on = False
        self.queue.clear()

    def expired(self, now):
        return self.on and now - self.at > KEEPALIVE_S

    def send(self, packet, call, now):
        if self.on and len(self.queue) < WAITING and self.gate.allow(packet, call, now):
            self.queue.append(bytes(packet))
            return True
        return False


def answer(letter, body=b""):
    """A KISS frame with command 6 for the phone."""
    k = bytearray(ax25kiss.kiss_encode(letter.encode("ascii") + body))
    k[1] = COMMAND
    return bytes(k)


def heard(packet, rssi, snr, damaged=False):
    signed = lambda v: int(max(-127, min(127, v))) & 0xFF
    return answer("D" if damaged else "R", bytes([signed(rssi), signed(snr * 4)]) + packet)


def version_text(version):
    return ("proto=%d\nradio=pi\nfw=%s\ncaps=%s\n" % (PROTO, version, CAPS)).encode("ascii")


def settings_text(cfg):
    st, bc, rd, vc = cfg["station"], cfg["beacon"], cfg["radio"], cfg["voice"]
    values = [("call", st["callsign"]), ("freq", "%.4f" % rd["freq_mhz"]), ("sf", rd["sf"]), ("bw", "%g" % rd["bw_khz"]),
              ("txdbm", rd["power_dbm"]), ("vfreq", "%.4f" % vc["freq_mhz"]), ("vdbm", vc["power_dbm"]), ("comment", bc["comment"]),
              ("path", bc["path"]), ("table", str(bc["symbol"])[:1]), ("sym", str(bc["symbol"])[1:2])]
    return "".join("%s=%s\n" % (k, str(v).replace("\n", " ")) for k, v in values).encode("utf-8")
