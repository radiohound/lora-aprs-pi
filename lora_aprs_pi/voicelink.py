"""The pager's voice packets other than speech (voicelink.h): HELLO, BYE, the receiver's
report, and the slow data (who is talking, to whom, where, and how they heard us)."""

K_CFG, K_VOICE, K_END, K_RESULT, K_BYE, K_HELLO = 1, 2, 3, 4, 5, 6
K_POS = 7               # parrot mode: where the parrot is, sent ahead of an echo (the pager ignores it)
SLOW_CYCLE = 10
_ALPHABET = " ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/."


def pack_call(call):
    """Up to 9 characters as 6 bytes, base 40."""
    value = 0
    for c in reversed(call.upper()[:9]):
        value = value * 40 + max(_ALPHABET.find(c), 0)
    return value.to_bytes(6, "little")


def unpack_call(data):
    value, out = int.from_bytes(data, "little"), ""
    while value and len(out) < 9:
        out += _ALPHABET[value % 40]
        value //= 40
    return out.rstrip()


def _signed(value):
    return max(-128, min(127, int(round(value)))) & 255


def _unsigned_to_signed(b):
    return b - 256 if b > 127 else b


def pack_position(pos):
    if pos is None:
        return b"\xff" * 6
    lat = round((max(-90, min(90, pos[0])) + 90) / 180 * 16777214)
    lon = round((max(-180, min(180, pos[1])) + 180) / 360 * 16777214)
    return lat.to_bytes(3, "little") + lon.to_bytes(3, "little")


def unpack_position(data):
    if data == b"\xff" * 6:
        return None
    return (int.from_bytes(data[:3], "little") / 16777214 * 180 - 90,
            int.from_bytes(data[3:], "little") / 16777214 * 360 - 180)


def slow_block(me, to="", pos=None, heard=None):
    """20 bytes; heard is (rssi, snr) of the other side's last transmission."""
    report = bytes(2)
    if heard:
        report = bytes([_signed(max(-127, min(-1, heard[0]))), _signed(2 * heard[1])])
    return pack_call(me) + pack_call(to) + pack_position(pos) + report


class SlowData:
    """Collects the two bytes each packet carries."""

    def __init__(self):
        self.block, self.have, self.cycle = bytearray(20), set(), {}
        self.talker = self.position = self.heard_us = None

    def put(self, seq, two):
        k = seq % SLOW_CYCLE
        self.block[2 * k:2 * k + 2] = two
        self.have.add(k)
        self.cycle[k] = seq // SLOW_CYCLE
        if k < 3 and {0, 1, 2} <= self.have:
            self.talker = unpack_call(self.block[0:6])
        if 6 <= k < 9 and {6, 7, 8} <= self.have and self.cycle[6] == self.cycle[7] == self.cycle[8]:
            self.position = unpack_position(bytes(self.block[12:18]))
        if k == 9 and self.block[18]:
            self.heard_us = (_unsigned_to_signed(self.block[18]), _unsigned_to_signed(self.block[19]) / 2)


def hello(me):
    return bytes([K_HELLO << 4, 0, 0]) + me.encode("ascii", "replace")[:9]


def bye(me):
    return bytes([K_BYE << 4, 0, 0]) + me.encode("ascii", "replace")[:9]


def pack_result(mode, got_seqs, total, rssi_avg, rssi_min, snr_avg, me):
    total = min(total, 255)
    lost = bytearray((total + 7) // 8)
    for i in range(total):
        if i not in got_seqs:
            lost[i // 8] |= 1 << (i % 8)
    return (bytes([K_RESULT << 4 | mode, 0, 0, min(len(got_seqs), 255), total, _signed(rssi_avg), _signed(rssi_min),
                   _signed(2 * snr_avg), len(lost)]) + bytes(lost) + me.encode("ascii", "replace")[:9])


def unpack_result(raw):
    if len(raw) < 9 or raw[0] >> 4 != K_RESULT or 9 + raw[8] > len(raw) or raw[8] > 33:
        return None
    return {"got": raw[3], "total": raw[4], "rssi_avg": _unsigned_to_signed(raw[5]), "rssi_min": _unsigned_to_signed(raw[6]),
            "snr": _unsigned_to_signed(raw[7]) / 2, "call": raw[9 + raw[8]:].decode("ascii", "replace")}


def margin(report, sf):
    """dB above the weakest signal that could still be decoded."""
    if report["snr"] < 10:                              # the SNR reading stops at about +12 dB: then the worst RSSI
        return report["snr"] - (-2.5 * (sf - 4))
    return report["rssi_min"] - (-118 - 2.5 * (sf - 7))
