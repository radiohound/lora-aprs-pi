"""Digipeater: decides whether to repeat a packet, and builds the repeated frame.

Modes (LoRa APRS conventions, as in Ricardo's firmware):
  off       never repeat
  fill-in   repeat WIDE1-1, plus any packet addressed to this station's callsign
  wide      also repeat WIDE2-1 and WIDE2-2 (wide-area digipeater)

The first hop not yet used decides.
  WIDE1-1 -> MYCALL*        WIDE2-1 -> MYCALL*        WIDE2-2 -> MYCALL*,WIDE2-1
  MYCALL  -> MYCALL*
A packet whose path breaks the WIDEn-N rule (1 <= N <= n <= 7) is never repeated.
NOGATE and RFONLY are no reason not to repeat: they mean "keep it on RF".
"""

import re

MODES = ("off", "fill-in", "wide")
MAX_HOPS = 8
_WIDE = re.compile(r"^WIDE(\d)-(\d+)$")


def _wide_ok(hops):
    for h in hops:
        m = _WIDE.match(h.rstrip("*"))
        if m and not 1 <= int(m.group(2)) <= int(m.group(1)) <= 7:
            return False
    return True


def new_path(path, mycall, mode):
    """The path to repeat with, or (None, reason) when the packet isn't ours to repeat."""
    if mode not in ("fill-in", "wide"):
        return None, "digipeater off"
    hops = [h for h in path.split(",") if h]
    if not _wide_ok(hops):
        return None, "path breaks the WIDEn-N rule"
    used = max((i for i, h in enumerate(hops) if h.endswith("*")), default=-1)
    if any(h.rstrip("*").upper() == mycall for h in hops[:used + 1]):
        return None, "already repeated by this station"
    k = used + 1
    if k >= len(hops):
        return None, "no hops left"
    hop = hops[k].upper()
    if hop == mycall:
        repl = [f"{mycall}*"]
    elif hop == "WIDE1-1":
        repl = [f"{mycall}*"]
    elif mode == "wide" and hop == "WIDE2-1":
        repl = [f"{mycall}*"]
    elif mode == "wide" and hop == "WIDE2-2":
        repl = [f"{mycall}*", "WIDE2-1"]
    else:
        return None, f"not a hop this digipeater serves ({hops[k]})"
    out = hops[:k] + repl + hops[k + 1:]
    if len(out) > MAX_HOPS:
        return None, "path too long"
    return ",".join(out), None


def decide(tnc2, mycall, mode):
    """For a received TNC2 packet in bytes: (packet bytes to send, None) or (None, reason).

    Only the header is rewritten; the information field is copied byte for byte, so a
    byte that isn't UTF-8 goes out as it came in."""
    head, sep, info = tnc2.partition(b":")
    if not sep or b">" not in head:
        return None, "not an APRS packet"
    head = head.decode("latin-1")                  # lossless, and the header is ASCII anyway
    src, _, rest = head.partition(">")
    dest, _, path = rest.partition(",")
    if src.upper() == mycall:
        return None, "our own packet"
    if info[:1] == b":" and info[1:10].decode("latin-1").strip().upper() == mycall.upper() and info[10:11] == b":":
        return None, "addressed to this station"       # we have it: a message (or its ack) for us needs no repeating
    path2, reason = new_path(path, mycall, mode)
    if path2 is None:
        return None, reason
    return f"{src}>{dest},{path2}".encode("latin-1") + b":" + info, None
