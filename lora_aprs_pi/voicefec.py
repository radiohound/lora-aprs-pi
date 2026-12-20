"""The pager's "2400 EC" voice packet: Golay repair, the frames spread over two packets, and
guesses for the frames that are lost. A port of lora-aprs-pager's voicefec.h and voicefill.h
(its docs/voice.md has the design). tests/test_voice.py checks it against output of that code.

53 bytes: a 24-bit header as two Golay (24,12) words, 16 bits of slow data, the 12 most
important bits of six Codec2 2400 frames as one Golay word each, then their other 36 bits.
Bit i is sent at position i*151 mod 424.
"""

PACKET_BYTES, PACKET_BITS, FRAMES, MAX_PACKETS = 53, 424, 6, 255
PROT = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 14)
FREE = tuple(k for k in range(48) if k not in PROT)
FIELDS = (1, 1, 8, 4, 4, 4, 4, 4, 4, 4, 3, 3, 2, 2)     # voicing x2, pitch and loudness, 10 LSPs, spare
GEC = (0.8, 0.9)
# the neural codec's 2400 EC (mode 6): the same packet, other bits worth protecting (the top of the
# pitch and of the first table number), found by flipping each of the 48 and measuring the harm
NEURAL_PROT = (0, 1, 10, 11, 12, 13, 14, 15, 16, 17, 18, 21)
EC_MODE, NEURAL_EC_MODE = 4, 6
_LAYOUT = {EC_MODE: (PROT, 0x24), NEURAL_EC_MODE: (NEURAL_PROT, 0x26)}      # protected bits, header byte


def _rem(v):
    for i in range(22, 10, -1):
        if v >> i & 1:
            v ^= 0xC75 << (i - 11)
    return v & 0x7FF


def _table():
    tab = {0: 0}
    for a in range(23):
        tab[_rem(1 << a)] = 1 << a
        for b in range(a + 1, 23):
            tab[_rem(1 << a | 1 << b)] = 1 << a | 1 << b
            for c in range(b + 1, 23):
                tab[_rem(1 << a | 1 << b | 1 << c)] = 1 << a | 1 << b | 1 << c
    return tab


_TAB = _table()


def golay_decode(word):
    """(12 data bits, bits that had to change; 4 means damaged beyond repair)."""
    r = word >> 1 & 0x7FFFFF
    e = _TAB[_rem(r)]
    c = r ^ e
    return c >> 11, bin(e).count("1") + ((bin(c).count("1") & 1) != (word & 1))


def unpack_any(raw):
    """A 2400 EC packet of either codec (its "mode" says which), or None."""
    return unpack(raw) or unpack(raw, NEURAL_EC_MODE)


def unpack(raw, mode=EC_MODE):
    """The packet's parts as a dict, or None when it is no 2400 EC voice packet."""
    prot, kind = _LAYOUT[mode]
    free = tuple(k for k in range(48) if k not in prot)
    if len(raw) not in (PACKET_BYTES, PACKET_BYTES + 1):
        return None
    q = [raw[p // 8] >> (p % 8) & 1 for p in (i * 151 % PACKET_BITS for i in range(PACKET_BITS))]

    def bits(at, n):
        return sum(q[at + i] << i for i in range(n))

    h0, d0 = golay_decode(bits(0, 24))
    h1, d1 = golay_decode(bits(24, 24))
    header = h0 | h1 << 12
    seq = header >> 8
    if d0 > 3 or d1 > 3 or header & 0xFF != kind or seq >= MAX_PACKETS:       # kind VOICE, mode 2400 EC
        return None
    frames, ok, total = [], [], d0 + d1
    for z in range(FRAMES):
        data, dist = golay_decode(bits(64 + 24 * z, 24))
        total += dist
        ok.append(dist <= 3)
        f = [0] * 48
        for j, k in enumerate(prot):
            f[k] = data >> j & 1
        for j, k in enumerate(free):
            f[k] = q[208 + 36 * z + j]
        frames.append(bytes(sum(f[8 * b + i] << (7 - i) for i in range(8)) for b in range(6)))
    return {"mode": mode, "seq": seq, "slow": bytes([bits(48, 8), bits(56, 8)]), "frames": frames, "ok": ok, "header_fixed": d0 + d1, "avg_dist": total / 8.0}


def fields(frame):
    value, at, out = int.from_bytes(frame, "big"), 0, []
    for width in FIELDS:
        v = value >> (48 - at - width) & ((1 << width) - 1)
        for shift in (8, 4, 2, 1):                        # Codec2 packs its fields Gray coded
            v ^= v >> shift
        out.append(v)
        at += width
    return out


def frame_of(values):
    out = 0
    for width, v in zip(FIELDS, values):
        out = out << width | (v ^ v >> 1)
    return out.to_bytes(6, "big")


class Tracker:
    """Pitch and loudness are coded as a change from the frame before; this follows what the
    decoder believes, so a guessed frame can ask for no change. table: Codec2's ge_cb, 512
    numbers, or None (the guess then repeats the last change)."""

    def __init__(self, table):
        self.table, self.xq = table, [0.0, 0.0]

    def step(self, frame):
        if self.table:
            n = fields(frame)[2]
            self.xq = [GEC[i] * self.xq[i] + self.table[2 * n + i] for i in (0, 1)]

    def guess(self, prev, nxt):
        x = fields(prev)
        if nxt:
            y = fields(nxt)
            x[0], x[1] = x[1], y[0]
            for i in range(3, 13):
                x[i] = (x[i] + y[i] + 1) // 2
        if self.table:
            t, (a, b) = self.table, self.xq

            def change(n):
                d0 = (GEC[0] - 1) * a + t[2 * n]
                d1 = (GEC[1] - 1) * b + t[2 * n + 1]
                return d0 * d0 * 100 + d1 * d1
            x[2] = min(range(256), key=change)
        return frame_of(x)


class Receiver:
    """One transmission: frames by number, and what to give the decoder for each."""

    def __init__(self, table=None):
        self.track = Tracker(table)
        self.frames = {}            # number -> (frame, heard with a good CRC)
        self.last = None
        self.max_seq = -1
        self.total = None           # packets in the transmission, once the end is known

    def store(self, u, crc_good=True):
        """Take a packet's frames. False when a damaged packet is not to be believed."""
        seq = u["seq"]
        if not crc_good:
            if (u["avg_dist"] > 2.0 or seq > (6 if self.max_seq < 0 else self.max_seq + 4)
                    or (seq > self.max_seq + 1 and u["header_fixed"] > 2)):
                return False
        for k in range(FRAMES):
            block = seq if k % 2 == 0 else seq - 1         # odd frames are the block before
            f = block * FRAMES + k
            if block >= 0 and u["ok"][k] and (crc_good or f not in self.frames):
                self.frames[f] = u["frames"][k]
        self.max_seq = max(self.max_seq, seq)
        return True

    def known(self, f):
        """Has the packet that carries frame f been passed, heard or lost?"""
        packet = f // FRAMES + (f % 2)
        ended = self.total is not None
        return f >= 0 and (packet <= self.max_seq or ended) and (not ended or f < FRAMES * (self.total - 1))

    def play(self, f):
        """(frame to decode or None for silence, (gain from, gain to) or None) for frame f."""
        frame = self.frames.get(f)
        fade = None
        if frame is None:
            s = f
            while s > 0 and s - 1 not in self.frames and s > f - 3:
                s -= 1
            e = f + 1
            while e < f + 3 and self.known(e) and e not in self.frames:
                e += 1
            length, pos = e - s, f - s
            if length >= 3 or self.last is None:
                return None, None
            nxt = self.frames.get(e) if self.known(e) else None
            frame = self.track.guess(self.last, nxt if length == 1 or pos == 1 else None)
            if length == 2:
                fade = (0.9, 0.7) if pos == 0 else (0.7, 0.8)
        self.track.step(frame)
        self.last = frame
        return frame, fade


# ---- sending ----

def golay_encode(data):
    d = data & 0xFFF
    c = d << 11 | _rem(d << 11)
    return c << 1 | (bin(c).count("1") & 1)


def pack(header_byte, seq, slow, frames):
    """The 53 bytes: frames is six 6-byte Codec2 2400 frames in packet order, slow two bytes."""
    prot = _LAYOUT[header_byte & 15][0]
    free = tuple(k for k in range(48) if k not in prot)
    bits = []

    def put(value, n):
        bits.extend(value >> i & 1 for i in range(n))

    header = header_byte | seq << 8
    put(golay_encode(header & 0xFFF), 24)
    put(golay_encode(header >> 12 & 0xFFF), 24)
    put(slow[0], 8)
    put(slow[1], 8)
    each = [[f[k // 8] >> (7 - k % 8) & 1 for k in range(48)] for f in frames]
    for f in each:
        put(golay_encode(sum(f[k] << j for j, k in enumerate(prot))), 24)
    for f in each:
        bits.extend(f[k] for k in free)
    out = bytearray(PACKET_BYTES)
    for i, bit in enumerate(bits):
        p = i * 151 % PACKET_BITS
        out[p // 8] |= bit << (p % 8)
    return bytes(out)
