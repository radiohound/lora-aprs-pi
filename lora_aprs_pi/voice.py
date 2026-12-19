"""Plays LoRa Voice heard on the voice channel (receive only, nothing is ever sent).

The packets are the pager's (lora-aprs-pager, voicelink.h): byte 0 holds the kind (high four
bits) and the Codec2 mode (low four), bytes 1 and 2 the sequence number. A voice packet then
carries 160 ms of speech as Codec2 frames. 2400 EC (mode 4) is not decoded yet.

Needs libcodec2 and sox:  sudo apt install codec2 sox
"""

import ctypes
import ctypes.util
import logging
import queue
import subprocess
import threading

log = logging.getLogger("voice")

K_CFG, K_VOICE, K_END = 1, 2, 3
# pager mode -> (bytes per frame, frames per packet, libcodec2 mode number)
MODES = {0: (8, 8, 0), 1: (6, 8, 1), 2: (6, 4, 5), 3: (8, 4, 2)}
PACKET_S = 0.160
END_SILENCE_S = 1.5
MAX_GAP = 12                  # lost packets filled with silence; a longer hole is skipped


class Codec2:
    def __init__(self, mode):
        lib = ctypes.CDLL(ctypes.util.find_library("codec2") or "libcodec2.so")
        lib.codec2_create.restype = ctypes.c_void_p
        lib.codec2_create.argtypes = [ctypes.c_int]
        lib.codec2_destroy.argtypes = [ctypes.c_void_p]
        lib.codec2_samples_per_frame.argtypes = [ctypes.c_void_p]
        lib.codec2_decode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
        self.lib, self.state = lib, lib.codec2_create(mode)
        self.samples = lib.codec2_samples_per_frame(self.state)

    def decode(self, frame):
        out = (ctypes.c_int16 * self.samples)()
        self.lib.codec2_decode(self.state, out, frame)
        return bytes(out)

    def close(self):
        self.lib.codec2_destroy(self.state)


class Speaker:
    """sox takes 8 kHz speech on its input and plays it at 48 kHz (a proper resampler, so "s" sounds survive)."""

    def __init__(self, device):
        self.proc = subprocess.Popen(["sox", "-q", "--buffer", "1024", "-t", "raw", "-r", "8000", "-e", "signed", "-b", "16",
                                      "-c", "1", "-", "-t", "alsa", "-r", "48000", device], stdin=subprocess.PIPE)

    def write(self, pcm):
        self.proc.stdin.write(pcm)
        self.proc.stdin.flush()

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class Player:
    """The radio loop hands packets in; a thread of its own decodes and plays, so the radio never waits."""

    def __init__(self, device, codec=Codec2, speaker=Speaker):
        self.device, self.codec, self.speaker = device, codec, speaker
        self.queue = queue.Queue(maxsize=400)
        self.thread = threading.Thread(target=self._run, name="voice", daemon=True)
        self.thread.start()

    def packet(self, raw):
        """True when raw is a voice packet (it is then taken care of here)."""
        if len(raw) < 3 or raw.startswith(b"<\xff") or not K_CFG <= raw[0] >> 4 <= 6:
            return False
        try:
            self.queue.put_nowait(bytes(raw))
        except queue.Full:
            pass
        return True

    def stop(self):
        self.queue.put(None)
        self.thread.join(timeout=15)

    def _run(self):
        over = None                     # the transmission being played: [mode, codec, speaker, next seq, heard, lost]
        while True:
            try:
                raw = self.queue.get(timeout=END_SILENCE_S if over else None)
            except queue.Empty:
                over = self._finish(over)
                continue
            if raw is None:
                self._finish(over)
                return
            try:
                over = self._handle(over, raw)
            except Exception:
                log.exception("voice playback failed")
                over = self._finish(over)

    def _handle(self, over, raw):
        kind, mode, seq = raw[0] >> 4, raw[0] & 15, raw[1] | raw[2] << 8
        if kind == K_CFG and len(raw) >= 6:
            over = self._finish(over)
            log.info("%s is transmitting", raw[6:].decode("ascii", "replace") or "someone")
        elif kind == K_END:
            over = self._finish(over)
        elif kind == K_VOICE:
            if mode not in MODES:
                log.info("voice packet in mode %d (2400 EC is not supported yet)", mode)
                return over
            size, count, c2 = MODES[mode]
            if len(raw) < 3 + size * count:
                return over
            if over and (mode != over[0] or seq + MAX_GAP < over[3]):      # another transmission began
                over = self._finish(over)
            if not over:
                over = [mode, self.codec(c2), self.speaker(self.device), seq, 0, 0]
            if seq < over[3]:
                return over                                              # heard already
            gap = min(seq - over[3], MAX_GAP)
            if gap:
                over[5] += gap
                over[2].write(bytes(int(gap * PACKET_S * 8000) * 2))
            over[2].write(b"".join(over[1].decode(raw[3 + i * size:3 + (i + 1) * size]) for i in range(count)))
            over[3], over[4] = seq + 1, over[4] + 1
        return over

    def _finish(self, over):
        if over:
            over[2].close()
            over[1].close()
            log.info("transmission over: %d packets played, %d lost", over[4], over[5])
        return None
