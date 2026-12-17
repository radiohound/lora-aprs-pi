"""LoRa APRS frames on the air: 3C FF 01 + the TNC2 text, what every LoRa APRS station sends.

Any other 3C FF xx frame is dropped and never shown as text.
"""

PLAIN = b"<\xff\x01"


def decode(raw):
    """What a received frame holds: {'format', 'text' (bytes or None), 'error'}."""
    if raw.startswith(PLAIN):
        # Trailing CR/LF only; NULs are kept. The driver reads exactly the length the chip
        # reports, so a NUL here was sent by the other station, not padding of ours.
        text = raw[3:].rstrip(b"\r\n")
        if b">" not in text or b":" not in text:
            return {"format": "standard", "text": None, "error": "not an APRS packet"}
        return {"format": "standard", "text": text, "error": None}
    if raw.startswith(b"<\xff"):
        return {"format": "unknown", "text": None,
                "error": f"unknown frame type 0x{raw[2]:02X}" if len(raw) > 2 else "short frame"}
    return {"format": "other", "text": None, "error": "not a LoRa APRS frame"}


def encode(tnc2):
    """The frame to send for a TNC2 packet. ValueError when it doesn't fit in one."""
    frame = PLAIN + tnc2
    if len(frame) > 255:
        raise ValueError("packet too long for one LoRa frame")
    return frame
