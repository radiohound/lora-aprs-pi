"""Bluetooth LE TNC, the parts that need no Bluetooth: TNC2 text <-> AX.25 UI frame, KISS framing, and the rules for what a phone may have
transmitted. A port of the pager's ax25kiss.h / blelink.h (github.com/radiohound/lora-aprs-pager), so both ends behave the same.
The standard: github.com/hessu/aprs-specs, BLE-KISS-API.md.

Packets are bytes. TNC2 text is "SRC>DST,DIGI1*,DIGI2:info"; the information field may hold any byte.
"""

import collections
import time

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
MAX_DIGIS = 8
MAX_INFO = 255

# What a phone may have transmitted (setting ble.tx)
TX_OFF, TX_MESSAGES, TX_ANY = "off", "messages", "any"
TX_MODES = (TX_OFF, TX_MESSAGES, TX_ANY)


# ---- TNC2 <-> AX.25 --------------------------------------------------------------------------------------------------------------------------------

def encode_addr(name, last=False):
    """b"K6ATV-10" or b"WIDE2-1*" -> (7 address bytes, used flag), or None if it is not a valid address."""
    star = name.endswith(b"*")
    if star:
        name = name[:-1]
    base, dash, ssid_txt = name.partition(b"-")
    if not 1 <= len(base) <= 6:
        return None
    ssid = 0
    if dash:
        if not 1 <= len(ssid_txt) <= 2 or not ssid_txt.isdigit():
            return None
        ssid = int(ssid_txt)
        if ssid > 15:
            return None
    out = bytearray()
    for c in base.upper().ljust(6):
        if not (0x41 <= c <= 0x5A or 0x30 <= c <= 0x39 or c == 0x20):
            return None
        out.append(c << 1)
    out.append(0x60 | (ssid << 1) | (0x80 if star else 0) | (0x01 if last else 0))
    return bytes(out), star


def decode_addr(a):
    """7 address bytes -> b"K6ATV-10"."""
    name = bytes(b >> 1 for b in a[:6]).rstrip(b" ")
    ssid = (a[6] >> 1) & 0x0F
    return name + (b"-%d" % ssid if ssid else b"")


def tnc2_to_ax25(text):
    """b"SRC>DST,DIGI1*,DIGI2:info" -> the UI frame, or None if it cannot be expressed (too many digipeaters, a bad call sign...)."""
    head, colon, info = text.partition(b":")
    if not colon or len(info) > MAX_INFO:
        return None
    src, gt, route = head.partition(b">")
    if not gt or not src:
        return None
    names = route.split(b",")
    if len(names) > 1 + MAX_DIGIS or any(not n for n in names):
        return None
    dst = encode_addr(names[0])
    s = encode_addr(src)
    if not dst or not s or dst[1] or s[1]:
        return None
    out = bytearray(dst[0])
    out[6] |= 0x80                                    # destination: C bit set
    out += s[0]
    for i, n in enumerate(names[1:], 1):
        d = encode_addr(n, last=(i == len(names) - 1))
        if not d:
            return None
        out += d[0]
    if len(names) == 1:
        out[-1] |= 0x01                               # the source is the last address
    return bytes(out) + b"\x03\xf0" + info


def ax25_to_tnc2(frame):
    """A UI frame with PID F0 -> b"SRC>DST,DIGI*:info", or None if it is anything else."""
    if len(frame) < 16:
        return None
    addrs = 0
    while addrs < 2 + MAX_DIGIS and (addrs + 1) * 7 <= len(frame):
        addrs += 1
        if frame[addrs * 7 - 1] & 0x01:
            break
    if addrs < 2 or not frame[addrs * 7 - 1] & 0x01:
        return None
    at = addrs * 7
    if at + 2 > len(frame) or frame[at] != 0x03 or frame[at + 1] != 0xF0:
        return None
    out = decode_addr(frame[7:14]) + b">" + decode_addr(frame[0:7])
    for a in range(2, addrs):
        out += b"," + decode_addr(frame[a * 7:a * 7 + 7]) + (b"*" if frame[a * 7 + 6] & 0x80 else b"")
    return out + b":" + frame[at + 2:]


# ---- KISS ------------------------------------------------------------------------------------------------------------------------------------------

def kiss_encode(data):
    """One data frame for port 0: FEND, command 00, the data with FEND/FESC escaped, FEND."""
    out = bytearray((FEND, 0x00))
    for b in data:
        if b == FEND:
            out += bytes((FESC, TFEND))
        elif b == FESC:
            out += bytes((FESC, TFESC))
        else:
            out.append(b)
    out.append(FEND)
    return bytes(out)


class KissDecoder:
    """Takes bytes as they arrive (a frame may span several BLE writes, or one write may hold several frames); feed() returns the
    complete frames as (command byte, data). The low nibble of the command byte is the command (0 = data), the high nibble the port."""
    CAP = 700

    def __init__(self):
        self.reset()

    def reset(self):
        self.in_frame = False
        self.buf = bytearray()
        self.cmd = 0
        self.first = False
        self.over = False
        self.esc = False

    def feed(self, data):
        frames = []
        for c in data:
            if c == FEND:
                if self.in_frame and self.buf and not self.over:
                    frames.append((self.cmd, bytes(self.buf)))
                self.in_frame, self.first = True, True
                self.buf = bytearray()
                self.over = self.esc = False
                continue
            if not self.in_frame:
                continue
            v = c
            if self.esc:
                self.esc = False
                v = FEND if c == TFEND else FESC if c == TFESC else c
            elif c == FESC:
                self.esc = True
                continue
            if self.first:
                self.cmd, self.first = v, False
                continue
            if len(self.buf) < self.CAP:
                self.buf.append(v)
            else:
                self.over = True
        return frames


# ---- what a phone may have transmitted --------------------------------------------------------------------------------------------------------------

REFUSALS = {
    "off": "the phone may not transmit",
    "not_packet": "not a packet we can send",
    "no_call": "no call sign saved",
    "not_my_call": "source is not my call sign",
    "not_message": "only messages are allowed",
    "third_party": "third-party packets stay off the air",
    "internet_path": "internet path stays off the air",
    "too_long": "too long",
}


def _base(call):
    return call.split(b"-", 1)[0].upper()


def phone_may_transmit(mode, my_call, text):
    """None when the packet may go on the air, else a key of REFUSALS. The packet must carry our call sign (any SSID) as its source, no
    third-party payload, no internet path (TCPIP, TCPXX, qA..., IGATE), and, in "messages" mode, be an APRS message."""
    if mode == TX_OFF or mode not in TX_MODES:
        return "off"
    my_call = my_call.encode() if isinstance(my_call, str) else my_call
    if not my_call or my_call == b"N0CALL":
        return "no_call"
    head, colon, info = text.partition(b":")
    src, gt, route = head.partition(b">")
    if not colon or not gt or not src:
        return "not_packet"
    if _base(src) != _base(my_call):
        return "not_my_call"
    if len(text) + 3 > 255:
        return "too_long"
    if info[:1] == b"}":
        return "third_party"
    for hop in route.split(b",")[1:]:
        h = hop.upper()
        if h.startswith((b"TCPIP", b"TCPXX", b"QA", b"IGATE")):
            return "internet_path"
    if mode == TX_MESSAGES and info[:1] != b":":
        return "not_message"
    return None


class SendLimiter:
    """At most MAX_PER_MIN packets a minute from the phone go on the air."""
    MAX_PER_MIN = 8

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.sent = collections.deque()

    def allow(self):
        now = self.clock()
        while self.sent and now - self.sent[0] >= 60:
            self.sent.popleft()
        return len(self.sent) < self.MAX_PER_MIN

    def note(self):
        self.sent.append(self.clock())
