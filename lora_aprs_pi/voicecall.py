"""One station's side of a one-to-one LoRa Voice call: the pager's voicecall.h.

Events go in (the user's buttons, a voice message that arrived, its ack, the clock, voice
traffic) and actions come out in self.out for the station to carry out. No radio here.

A presses Call  ->  "VOICE? 433.200 SF7 2401"   (an APRS message on the normal channel, direct)
B rings, answers ->  "VOICE OK 433.200 SF7 2401"  (or "VOICE NO", "VOICE NO busy|off|params")
Both use the voice channel until either ends it (a BYE there), or 60 s of quiet.
The rate is 1600, 2400, 2401 (2400 EC), 2402 (neural, Pi to Pi), 2403 (neural EC) or 3200; the one who is called uses the caller's.
"""

import time

from .sx126x import airtime_s

DELIVERY_S, ANSWER_S, RING_S, ACCEPT_S, CONNECT_S, INACTIVE_S, FIRST_HEARD_S = 30, 28, 20, 14, 12, 60, 30
MAX_AUTO_PER_HOUR = 6
MAX_PARROT_PER_HOUR = 120      # parrot mode: a test drive calls often

IDLE, CALLING, RINGING, ACCEPTING, CONNECTING, IN_CALL = "idle", "calling", "ringing", "accepting", "connecting", "incall"

RATE_MODE = {1600: "1600", 2400: "2400", 2401: "2400ec", 2402: "neural", 2403: "neural-ec", 3200: "3200"}
MODE_RATE = {m: r for r, m in RATE_MODE.items()}
# the longest packet of each mode, and the speech it carries
_PACKET = {"3200": (70, .160), "2400": (54, .160), "1600": (38, .160), "2400ec": (54, .120), "neural": (54, .160), "neural-ec": (54, .120)}


def keeps_up(sf, mode):
    """Can packets leave as fast as the speech arrives (125 kHz)?"""
    if mode not in _PACKET or not 5 <= sf <= 8:
        return False
    length, period = _PACKET[mode]
    return airtime_s(length, sf, 125, 5, 8) < period - (0.010 if period > .15 else 0)


class Params:
    def __init__(self, mhz=433.200, sf=7, rate=2401):
        self.mhz, self.sf, self.rate = float(mhz), int(sf), int(rate)

    @property
    def mode(self):
        return RATE_MODE.get(self.rate)

    def valid(self):
        return 420.0 <= self.mhz <= 450.0 and self.mode is not None and keeps_up(self.sf, self.mode)

    def text(self):
        return f"{self.mhz:.3f} SF{self.sf} {self.rate}"

    def __eq__(self, other):
        return abs(self.mhz - other.mhz) < 0.0005 and (self.sf, self.rate) == (other.sf, other.rate)


def parse(text):
    """(kind, Params or None, why) for a voice message, or None for ordinary text."""
    t = text.upper().split()
    if not t or t[0] not in ("VOICE?", "VOICE"):
        return None

    def params(i):
        try:
            if not t[i + 1].startswith("SF"):
                return None
            p = Params(float(t[i]), int(t[i + 1][2:]), int(t[i + 2]))
        except (IndexError, ValueError):
            return None
        return p if p.valid() else None

    if t[0] == "VOICE?":
        return "request", params(1), ""
    word = t[1] if len(t) > 1 else ""
    if word == "OK":
        return "accept", params(2), ""
    if word == "NO":
        return "decline", None, t[2].lower() if len(t) > 2 else ""
    if word == "CANCEL":
        return "cancel", None, ""
    return None


def base_call(call):
    return call.split("-")[0].upper()


class Call:
    def __init__(self, me="", clock=time.monotonic):
        self.me, self.clock = me, clock
        self.enabled = False
        self.auto_accept = False        # only for our own call sign (any SSID)
        self.parrot = None              # parrot mode: the call signs (no SSID) answered; nobody else is
        self.state, self.peer, self.params = IDLE, "", Params()
        self.reason = ""                # why the last call ended
        self.since = self.last_active = 0.0
        self.peer_heard = self.delivered = self.blind = False
        self.out = []                   # actions: (name, peer, text, tag)
        self._auto_at = []

    def take(self):
        out, self.out = self.out, []
        return out

    def seconds_left(self):
        total = (ANSWER_S if self.delivered else DELIVERY_S) if self.state == CALLING else RING_S if self.state == RINGING else 0
        return max(0, int(total - (self.clock() - self.since) + 0.999)) if total else 0

    # ---- the user ----
    def user_call(self, to, params):
        to = to.upper()
        if not self.enabled or self.state != IDLE or not to or to == self.me or not params.valid():
            return False
        self.peer, self.params, self.state, self.since = to, params, CALLING, self.clock()
        self.delivered, self.reason = False, ""
        self._send(to, "VOICE? " + params.text(), "request")
        return True

    def user_accept(self):
        if self.state == RINGING:
            self._accept()

    def user_decline(self):
        if self.state == RINGING:
            self._act("stop_ring")
            self._send(self.peer, "VOICE NO", "decline")
            self._finish("Declined")

    def user_end(self):
        if self.state == CALLING:
            self._send(self.peer, "VOICE CANCEL", "cancel")
            self._finish("Cancelled")
        elif self.state == RINGING:
            self.user_decline()
        elif self.state in (ACCEPTING, CONNECTING):
            self._finish("Cancelled")
        elif self.state == IN_CALL:
            self._leave("Call ended", True)

    # ---- the other station ----
    def message(self, frm, text):
        """A message addressed to us. True when it was a voice message."""
        got = parse(text)
        if not got:
            return False
        kind, p, why = got
        frm = frm.upper()
        if kind == "request":
            if not self.enabled:
                self._send(frm, "VOICE NO off", "decline")
            elif p is None:
                self._send(frm, "VOICE NO params", "decline")
            elif self.state == IDLE:
                self.peer, self.params = frm, p
                self._incoming()
            elif self.state == RINGING and frm == self.peer:
                pass                                        # the same request again
            elif self.state == CALLING and frm == self.peer:
                if self.me > frm:                           # both called at once: the higher call sign gives way
                    self.params = p
                    self._incoming()
            else:
                self._send(frm, "VOICE NO busy", "decline")
        elif frm != self.peer:
            pass
        elif kind == "accept" and self.state == CALLING:
            if p is not None and not p == self.params:
                self._send(self.peer, "VOICE CANCEL", "cancel")
                self._finish("Call failed")
            else:
                self.state, self.since = CONNECTING, self.clock()
        elif kind == "decline" and self.state == CALLING:
            self._finish({"busy": "Busy", "off": "Voice is off there", "params": "It can't use these voice settings"}.get(why, "Declined"))
        elif kind == "cancel" and self.state == RINGING:
            self._act("stop_ring")
            self._finish("Missed call")
        return True

    def acked(self, tag):
        if self.state == ACCEPTING and tag == "accept":
            self._enter()
        elif self.state == CALLING and tag == "request" and not self.delivered:
            self.delivered, self.since = True, self.clock()         # it is ringing there now

    def send_failed(self, tag):
        if (self.state == ACCEPTING and tag == "accept") or (self.state == CALLING and tag == "request"):
            self._finish("No answer" if tag == "request" else "Call failed")

    def ack_sent(self):
        """Our ack of their VOICE OK has gone out."""
        if self.state == CONNECTING:
            self._enter()

    def talked(self):
        if self.state == IN_CALL:
            self.last_active = self.clock()
            if not self.peer_heard:
                self.since = self.last_active

    def voice_heard(self):
        if self.state == IN_CALL:
            self.last_active = self.clock()
            self.peer_heard = True

    def bye(self, frm):
        if self.state == IN_CALL and frm.upper() == self.peer:
            self._leave("Call ended", False)

    def tick(self):
        now = self.clock()
        used = now - self.since
        if self.state == CALLING and used >= (ANSWER_S if self.delivered else DELIVERY_S):
            self._send(self.peer, "VOICE CANCEL", "cancel")
            self._finish("No answer")
        elif self.state == RINGING and used >= RING_S:
            self._act("stop_ring")
            self._finish("Missed call")
        elif self.state == ACCEPTING and used >= ACCEPT_S:          # our OK may have been heard and only its ack lost
            self._enter()
            self.blind = True
        elif self.state == CONNECTING and used >= CONNECT_S:
            self._enter()
        elif self.state == IN_CALL:
            if not self.peer_heard and used >= (CONNECT_S if self.blind else FIRST_HEARD_S):
                self._leave("Call failed", True)
            elif now - self.last_active >= INACTIVE_S:
                self._leave("Call ended: quiet for 60 s", True)

    # ---- inside ----
    def _act(self, name, peer="", text="", tag=""):
        self.out.append((name, peer or self.peer, text, tag))

    def _send(self, to, text, tag):
        self._act("message", to, text, tag)

    def _finish(self, reason):
        self.state, self.reason = IDLE, reason

    def _incoming(self):
        self.since, self.reason = self.clock(), ""
        if self.parrot is not None:                 # nobody is there to ring
            if self._parrot_ok():
                self._accept()
            else:
                self._send(self.peer, "VOICE NO", "decline")
                self._finish("Declined")
        elif self._auto_ok():
            self._accept()
        else:
            self.state = RINGING
            self._act("ring")

    def _auto_ok(self):
        if not self.auto_accept or base_call(self.peer) != base_call(self.me):
            return False
        return self._under(MAX_AUTO_PER_HOUR)

    def _parrot_ok(self):
        return base_call(self.peer) in self.parrot and self._under(MAX_PARROT_PER_HOUR)

    def _under(self, limit):
        now = self.clock()
        self._auto_at = [t for t in self._auto_at if now - t < 3600]
        if len(self._auto_at) >= limit:
            return False
        self._auto_at.append(now)
        return True

    def _accept(self):
        if self.state == RINGING:
            self._act("stop_ring")
        self.state, self.since = ACCEPTING, self.clock()
        self._send(self.peer, "VOICE OK " + self.params.text(), "accept")

    def _enter(self):
        self.state = IN_CALL
        self.since = self.last_active = self.clock()
        self.peer_heard = self.blind = False
        self._act("voice_on")

    def _leave(self, reason, send_bye):
        if send_bye:
            self._act("bye")
        self._act("voice_off")
        self._finish(reason)
