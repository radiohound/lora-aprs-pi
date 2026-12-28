"""LoRa APRS frames on the air.

Standard:  3C FF 01 + the TNC2 text, what every LoRa APRS station sends.
LACF 3:    3C FF 03 + the frame of the 3.0.0-dev.2 draft, handled by lacf3.py (experimental).

Any other 3C FF xx frame is dropped and never shown as text.
"""

from . import lacf3

PLAIN = b"<\xff\x01"
LACF3 = lacf3.PREFIX


def decode(raw):
    """What a received frame holds: {'format', 'text' (bytes or None), 'error'}."""
    if raw.startswith(PLAIN):
        # Trailing CR/LF only; NULs are kept. The driver reads exactly the length the chip
        # reports, so a NUL here was sent by the other station, not padding of ours.
        text = raw[3:].rstrip(b"\r\n")
        if b">" not in text or b":" not in text:
            return {"format": "standard", "text": None, "error": "not an APRS packet"}
        return {"format": "standard", "text": text, "error": None}
    if raw.startswith(LACF3):
        return _decode3(raw)
    if raw.startswith(b"<\xff"):
        return {"format": "unknown", "text": None,
                "error": f"unknown frame type 0x{raw[2]:02X}" if len(raw) > 2 else "short frame"}
    return {"format": "other", "text": None, "error": "not a LoRa APRS frame"}


def encode(tnc2):
    """The standard frame for a TNC2 packet. ValueError when it doesn't fit in one."""
    frame = PLAIN + tnc2
    if len(frame) > 255:
        raise ValueError("packet too long for one LoRa frame")
    return frame


def encode_as(tnc2, fmt, cap_bytes=None):
    """The frame to send in the chosen format, and the format used: (frame, 'standard' or 'lacf3').

    cap_bytes: the four capability bytes a LACF 3 frame should carry, or None. A packet the LACF codec cannot
    encode goes as a standard frame. ValueError when it doesn't fit in one.
    """
    if fmt == "lacf3" and lacf3.available():
        frame = lacf3.encode(tnc2, cap_bytes)
        if frame:
            return frame, "lacf3"
    return encode(tnc2), "standard"


def _decode3(raw):
    """A type 03 frame. One whose model or destination code this station does not hold still reports its front when
    the structure and CRC are good: 'front' then holds b"SRC>DST,PATH:" for a digipeater to relay it without the
    model. Such a frame is never shown, gated or used."""
    def dropped(why):
        return {"format": "lacf3", "text": None, "error": why, "lacf": None}
    if not lacf3.available():
        return dropped("LACF codec not built")
    try:
        text, details = lacf3.decode(raw)
    except lacf3.LacfError as exc:
        # Only a missing model or an unassigned destination code may be relayed unread; anything else is damaged.
        if getattr(exc, "code", None) not in (lacf3.ERR_VERSION, lacf3.ERR_CODE_RESERVED, lacf3.ERR_FRONT):
            return dropped(f"dropped ({exc})")
        try:
            front, details = lacf3.front(raw)
        except lacf3.LacfError:
            return dropped(f"dropped ({exc})")
        return {"format": "lacf3", "text": None, "error": f"not decoded here ({exc}); can be relayed without the model",
                "lacf": details, "front": front, "content": details.pop("content")}
    return {"format": "lacf3", "text": text, "error": None, "lacf": details}
