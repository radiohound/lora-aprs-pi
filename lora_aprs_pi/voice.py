"""Plays LoRa Voice heard on the voice channel (receive only, nothing is ever sent).

The packets are the pager's (lora-aprs-pager, voicelink.h): byte 0 holds the kind (high four
bits) and the Codec2 mode (low four), bytes 1 and 2 the sequence number. A voice packet then
carries 160 ms of speech as Codec2 frames. 2400 EC (mode 4) has its own packet: voicefec.py.

Needs libcodec2 and sox:  sudo apt install codec2 sox
"""

import array
import ctypes
import ctypes.util
import logging
import os
import queue
import re
import subprocess
import threading
import time

from . import neural, voicefec, voicelink

log = logging.getLogger("voice")

K_CFG, K_VOICE, K_END = 1, 2, 3
# pager mode -> (bytes per frame, frames per packet, libcodec2 mode number)
MODES = {0: (8, 8, 0), 1: (6, 8, 1), 2: (6, 4, 5), 3: (8, 4, 2), 5: (6, 8, None)}
NEURAL = 5                    # our own mode: neural.py
PACKET_S = 0.160
END_SILENCE_S = 1.5
MAX_GAP = 12                  # lost packets filled with silence; a longer hole is skipped
# Silence in front of an error-corrected transmission. A block can be played only when the next packet is in (0.12 s); the rest
# is slack, so that a late packet does not leave the sound card with nothing and break up the speech.
EC_SLACK_S = 0.3


_CALL = re.compile(rb"[A-Za-z0-9 ./-]{1,9}")


def is_voice(raw):
    """True when the bytes are a LoRa Voice packet, by their format alone (not the channel or the settings): 2400 EC speech,
    or one of the pager's packet kinds with the length and fixed bytes of that kind. Anything else is not voice."""
    if len(raw) < 3 or raw.startswith(b"<\xff"):
        return False
    if voicefec.unpack_any(raw):
        return True
    kind, mode, n = raw[0] >> 4, raw[0] & 15, len(raw)
    if kind == K_VOICE:                             # speech, with or without the two slow-data bytes and the end mark
        if mode not in MODES:
            return False
        size, count, _ = MODES[mode]
        return n - 3 - size * count in (0, 2, 3) and raw[2] == 0
    if raw[1] or raw[2]:                            # every other kind has no sequence number
        return False

    def call_from(at):
        return n > at and _CALL.fullmatch(raw, at) is not None

    if kind == K_CFG:
        return call_from(6)
    if kind == K_END:
        return call_from(5)
    if kind == voicelink.K_RESULT:
        return n > 9 and raw[8] <= 33 and call_from(9 + raw[8])
    if kind in (voicelink.K_BYE, voicelink.K_HELLO):
        return mode == 0 and call_from(3)
    if kind == voicelink.K_POS:
        return mode == 0 and call_from(9)
    return False


def find_device(configured, way, proc="/proc/asound"):
    """The sound device for "p" (playing) or "c" (recording), or None when there is none.

    voice.device in the settings file wins while that card is plugged in. Otherwise, or with
    "auto", it is the first USB sound card that can do the job: headsets, and separate USB
    microphones and speakers, need no setting."""
    try:
        with open(os.path.join(proc, "cards")) as f:
            cards = re.findall(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(\S+)", f.read(), re.M)
    except OSError:
        cards = []
    if configured and configured != "auto":
        named = re.search(r"CARD=([^,]+)", configured)
        if not named or any(name == named.group(1) for _, name, _ in cards):
            return configured
    for number, name, driver in cards:
        try:
            pcms = os.listdir(os.path.join(proc, "card" + number))
        except OSError:
            continue
        if driver == "USB-Audio" and any(x.startswith("pcm") and x.endswith(way) for x in pcms):
            return "plughw:CARD=" + name
    return None


class Codec2:
    def __init__(self, mode):
        lib = ctypes.CDLL(ctypes.util.find_library("codec2") or "libcodec2.so")
        lib.codec2_create.restype = ctypes.c_void_p
        lib.codec2_create.argtypes = [ctypes.c_int]
        lib.codec2_destroy.argtypes = [ctypes.c_void_p]
        lib.codec2_samples_per_frame.argtypes = [ctypes.c_void_p]
        lib.codec2_decode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
        lib.codec2_encode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        lib.codec2_bits_per_frame.argtypes = [ctypes.c_void_p]
        self.lib, self.state = lib, lib.codec2_create(mode)
        self.samples = lib.codec2_samples_per_frame(self.state)

    def decode(self, frame):
        out = (ctypes.c_int16 * self.samples)()
        self.lib.codec2_decode(self.state, out, frame)
        return bytes(out)

    def encode(self, pcm):
        bits = ctypes.create_string_buffer((self.lib.codec2_bits_per_frame(self.state) + 7) // 8)
        self.lib.codec2_encode(self.state, bits, ctypes.create_string_buffer(pcm, len(pcm)))
        return bits.raw

    def close(self):
        self.lib.codec2_destroy(self.state)


class _Codebook(ctypes.Structure):
    _fields_ = [("k", ctypes.c_int), ("log2m", ctypes.c_int), ("m", ctypes.c_int), ("cb", ctypes.POINTER(ctypes.c_float))]


def ge_table():
    """Codec2's pitch and loudness table, used to guess lost 2400 EC frames; None when the library keeps it to itself."""
    try:
        book = _Codebook.in_dll(ctypes.CDLL(ctypes.util.find_library("codec2") or "libcodec2.so"), "ge_cb")
        if (book.k, book.m) != (2, 256):
            raise ValueError("unexpected shape")
        return [book.cb[i] for i in range(512)]
    except (OSError, ValueError) as exc:
        log.warning("Codec2's pitch table is not readable (%s): lost frames are guessed less well", exc)
        return None


def open_codec(mode, codec=Codec2):
    """The decoder or encoder for a pager mode: (object, sound rate)."""
    if mode == NEURAL:
        return neural.Neural(), neural.RATE
    return codec(MODES[mode][2]), 8000


def faded(pcm, fade):
    s = array.array("h", pcm)
    g0, g1 = fade
    for i in range(len(s)):
        s[i] = int(s[i] * (g0 + (g1 - g0) * i / len(s)))
    return s.tobytes()


class Speaker:
    """sox takes 8 kHz speech on its input and plays it at 48 kHz (a proper resampler, so "s" sounds survive)."""

    volume = 1.0                    # the headset volume setting

    def __init__(self, device, rate=8000):
        self.proc = subprocess.Popen(["sox", "-q", "--buffer", "1024", "-t", "raw", "-r", str(rate), "-e", "signed", "-b", "16",
                                      "-c", "1", "-", "-t", "alsa", "-r", "48000", find_device(device, "p") or "default", "vol", str(self.volume)], stdin=subprocess.PIPE)

    def write(self, pcm):
        self.proc.stdin.write(pcm)
        self.proc.stdin.flush()

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class AutoCodec:
    """voice.mode "auto": neural only when everyone heard lately can play it. A station says so in the packet that opens its
    transmission (bit NEURAL of the settings byte, which radios ignore), and one that sends neural obviously can. A pager or
    T-Deck talking by itself does neither, so it brings the choice back to Codec2. A radio that only listens cannot be known."""

    NEURAL = 0x20
    FORGET_S = 300.0

    def __init__(self):
        self.heard = {}                                     # call -> (can play neural, when)

    def note(self, call, neural, now):
        self.heard[call.upper()] = (bool(neural), now)

    def neural(self, now):
        lately = [can for can, at in self.heard.values() if now - at < self.FORGET_S]
        return bool(lately) and all(lately)


class Player:
    """The radio loop hands packets in; a thread of its own decodes and plays, so the radio never waits."""

    def __init__(self, device, codec=Codec2, speaker=Speaker, table=ge_table):
        self.device, self.codec, self.speaker, self.table = device, codec, speaker, table
        self.who = None                 # the call sign from the transmission being heard
        self.auto = AutoCodec()
        self.heard_at = 0.0
        self.muted = False              # parrot mode: note who is talking, play nothing
        self.ec = None                  # the 2400 EC transmission: [receiver, codec, speaker, next block]
        self.queue = queue.Queue(maxsize=400)
        self.thread = threading.Thread(target=self._run, name="voice", daemon=True)
        self.thread.start()

    def packet(self, raw, crc_good=True):
        """True when raw is a voice packet (it is then taken care of here)."""
        if len(raw) < 3 or raw.startswith(b"<\xff"):
            return False
        ec = voicefec.unpack_any(raw)                      # its bytes are scrambled, so this is tried first
        if ec is None and (not crc_good or not K_CFG <= raw[0] >> 4 <= 7):
            return False
        if ec or raw[0] >> 4 in (K_CFG, K_VOICE):       # hello, goodbye and reports are not somebody talking
            self.heard_at = time.monotonic()
        now = time.monotonic()
        if ec is None and crc_good and raw[0] >> 4 == K_CFG and len(raw) >= 7:       # here, not in the thread: also when muted
            call = raw[6:].decode("ascii", "replace")
            self.auto.note(call, raw[4] & AutoCodec.NEURAL or raw[0] & 15 in (NEURAL, voicefec.NEURAL_EC_MODE), now)
        elif ec is not None and ec["mode"] == voicefec.NEURAL_EC_MODE and self.who:
            self.auto.note(self.who, True, now)
        if self.muted:
            return True
        try:
            self.queue.put_nowait((bytes(raw), ec, crc_good))
        except queue.Full:
            pass
        return True

    def hearing(self):
        """Someone is transmitting right now."""
        return time.monotonic() - self.heard_at < END_SILENCE_S and self.heard_at > 0

    def stop(self):
        self.queue.put(None)
        self.thread.join(timeout=15)

    def _run(self):
        over = None                     # the transmission being played: [mode, codec, speaker, next seq, heard, lost]
        while True:
            try:
                item = self.queue.get(timeout=END_SILENCE_S if over or self.ec else None)
            except queue.Empty:
                item = False
            if not item:
                over = self._finish(over)
                self._finish_ec()
                if item is None:
                    return
                continue
            raw, ec, crc_good = item
            try:
                if ec:
                    over = self._finish(over)
                    self._handle_ec(raw, ec, crc_good)
                else:
                    if raw[0] >> 4 in (K_CFG, K_END):
                        self._finish_ec(raw[3] if raw[0] >> 4 == K_END and len(raw) >= 5 else None)
                    over = self._handle(over, raw)
            except Exception:
                log.exception("voice playback failed")
                over = self._finish(over)
                self.ec = None

    def _handle_ec(self, raw, u, crc_good):
        seq = u["seq"]
        if self.ec and (self.ec[0].max_seq > seq + MAX_GAP                  # another transmission began
                        or isinstance(self.ec[0], neural.Receiver) != (u["mode"] == voicefec.NEURAL_EC_MODE)):
            self._finish_ec()
        if not self.ec:
            if u["mode"] == voicefec.NEURAL_EC_MODE:
                codec, rate = neural.Neural(), neural.RATE
                rx = neural.Receiver(codec)
            else:
                codec, rate, rx = None, 8000, voicefec.Receiver(self.table())
            if not rx.store(u, crc_good):
                return
            speaker = self.speaker(self.device) if rate == 8000 else self.speaker(self.device, rate)
            self.ec = [rx, codec or self.codec(MODES[1][2]), speaker, max(0, seq - 1)]
            speaker.write(bytes(2 * int(EC_SLACK_S * rate)))
        elif not self.ec[0].store(u, crc_good):
            return
        rx = self.ec[0]
        if crc_good and len(raw) == voicefec.PACKET_BYTES + 1 and raw[-1] == 0x04:       # the last packet says so
            rx.total = seq + 1
        # a block is complete once the packet after it has been passed
        self._play_blocks(rx.total - 1 if rx.total is not None else rx.max_seq)

    def _play_blocks(self, until):
        rx, codec, speaker, block = self.ec
        while block < until:
            out = []
            for f in range(block * voicefec.FRAMES, (block + 1) * voicefec.FRAMES):
                frame, fade = rx.play(f)
                pcm = codec.decode(frame) if frame else bytes(2 * getattr(codec, "samples", 160))
                out.append(faded(pcm, fade) if fade else pcm)
            speaker.write(b"".join(out))
            block += 1
        self.ec[3] = block

    def _finish_ec(self, total=None):
        if not self.ec:
            return
        rx = self.ec[0]
        try:
            if total and rx.total is None and total > rx.max_seq:
                rx.total = total
            if rx.total is not None:
                self._play_blocks(rx.total - 1)
            else:                       # the end was lost: play the block still waiting for its odd frames
                last = rx.max_seq
                rx.max_seq += 1
                self._play_blocks(last + 1)
        finally:
            _, codec, speaker, blocks = self.ec
            self.ec = None
            speaker.close()
            codec.close()
            log.info("2400 EC transmission over: %d blocks played", blocks)

    def _handle(self, over, raw):
        kind, mode, seq = raw[0] >> 4, raw[0] & 15, raw[1] | raw[2] << 8
        if kind == K_CFG and len(raw) >= 6:
            over = self._finish(over)
            self.who = raw[6:].decode("ascii", "replace") or None
            log.info("%s is transmitting", self.who or "someone")
        elif kind == K_END:
            over = self._finish(over)
            self.heard_at = 0.0
        elif kind == K_VOICE:
            if mode not in MODES:
                log.info("voice packet in mode %d (2400 EC is not supported yet)", mode)
                return over
            size, count, _ = MODES[mode]
            if len(raw) < 3 + size * count:
                return over
            if over and (mode != over[0] or seq + MAX_GAP < over[3]):      # another transmission began
                over = self._finish(over)
            if not over:
                coder, rate = open_codec(mode, self.codec)
                over = [mode, coder, self.speaker(self.device) if rate == 8000 else self.speaker(self.device, rate), seq, 0, 0, rate]
            if seq < over[3]:
                return over                                              # heard already
            gap = min(seq - over[3], MAX_GAP)
            if gap:
                over[5] += gap
                over[2].write(bytes(int(gap * PACKET_S * over[6]) * 2))
            over[2].write(b"".join(over[1].decode(raw[3 + i * size:3 + (i + 1) * size]) for i in range(count)))
            over[3], over[4] = seq + 1, over[4] + 1
        return over

    def _finish(self, over):
        if over:
            over[2].close()
            over[1].close()
            log.info("transmission over: %d packets played, %d lost", over[4], over[5])
        return None
