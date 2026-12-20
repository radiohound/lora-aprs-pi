"""Neural voice: 2400 bit/s speech rebuilt by FARGAN, with RNNoise cleaning the microphone.

It takes the place of Codec2 in the same packets as 2400 (8 frames of 6 bytes in 160 ms), as
mode 5. The sound is 16 kHz. A pager or T-Deck does not know the mode and stays quiet.

Needs the libraries tools/neural-voice/build.sh makes; without them the mode is not offered.
"""

import array
import ctypes
import os

from . import voicefec

FOLDERS = [os.environ.get("LVN_DIR"), "/usr/local/lib/lora-aprs-neural"]
FRAME_BYTES, FRAME_SAMPLES, RATE = 6, 320, 16000


def folder():
    for f in FOLDERS:
        if f and all(os.path.isfile(os.path.join(f, n)) for n in ("liblvn.so", "librnnoise.so", "tables.bin")):
            return f
    return None


def _lib():
    where = folder()
    if not where:
        raise OSError("the neural voice libraries are not installed (tools/neural-voice/build.sh)")
    lib = ctypes.CDLL(os.path.join(where, "liblvn.so"))
    for name in ("lvn_encoder", "lvn_decoder"):
        getattr(lib, name).restype = ctypes.c_void_p
    lib.lvn_load.argtypes = [ctypes.c_char_p]
    lib.lvn_encode.argtypes = lib.lvn_decode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    lib.lvn_free_encoder.argtypes = lib.lvn_free_decoder.argtypes = [ctypes.c_void_p]
    lib.lvn_features.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.lvn_synth.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    lib.lvn_down.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    if lib.lvn_load(os.path.join(where, "tables.bin").encode()):
        raise OSError("could not read the neural voice tables")
    return lib


class Neural:
    """The same calls as voice.Codec2, so the rest of the station does not care which it has."""

    samples, rate = FRAME_SAMPLES, RATE

    def __init__(self, mode=None):
        self.lib = _lib()
        self.enc = self.dec = None

    def encode(self, pcm):
        if not self.enc:
            self.enc = self.lib.lvn_encoder()
        out = ctypes.create_string_buffer(FRAME_BYTES)
        self.lib.lvn_encode(self.enc, ctypes.create_string_buffer(pcm, FRAME_SAMPLES * 2), out)
        return out.raw

    def features(self, frame):
        """What a frame stands for: two lists of 20 numbers, one for each 10 ms."""
        out = (ctypes.c_float * 40)()
        self.lib.lvn_features(ctypes.create_string_buffer(bytes(frame), FRAME_BYTES), out)
        return [out[:20], out[20:]]

    def decode(self, frame):
        """frame: the 6 bytes, or (for a filled-in frame) what features() gives."""
        if not self.dec:
            self.dec = self.lib.lvn_decoder()
        parts = frame if isinstance(frame, list) else self.features(frame)
        out = []
        for f in parts:
            pcm = (ctypes.c_int16 * (FRAME_SAMPLES // 2))()
            self.lib.lvn_synth(self.dec, (ctypes.c_float * 20)(*f), pcm)
            out.append(bytes(pcm))
        return b"".join(out)

    def close(self):
        if self.enc:
            self.lib.lvn_free_encoder(self.enc)
        if self.dec:
            self.lib.lvn_free_decoder(self.dec)
        self.enc = self.dec = None


class Receiver(voicefec.Receiver):
    """A neural EC transmission. A lost 20 ms frame is filled by moving evenly from the sound
    before it to the sound after it; with nothing after it, the last sound is faded out."""

    REACH = 3                       # frames: the furthest it looks ahead, and how long it holds on

    def __init__(self, codec):
        super().__init__()
        self.codec, self.gap = codec, 0

    def play(self, f):
        frame = self.frames.get(f)
        if frame is not None:
            self.last, self.gap = self.codec.features(frame)[1], 0
            return frame, None
        if self.last is None:
            return None, None
        for ahead in range(1, self.REACH + 1):
            if not self.known(f + ahead):
                break
            if f + ahead in self.frames:
                after = self.codec.features(self.frames[f + ahead])[0]
                # the 10 ms steps from the last sound to the next: 2 x ahead missing ones
                steps = [[a + (b - a) * i / (2 * ahead + 1) for a, b in zip(self.last, after)] for i in (1, 2)]
                self.last, self.gap = steps[1], 0
                return steps, None
        self.gap += 1
        if self.gap > self.REACH:
            return None, None
        fade = (1 - (self.gap - 1) / self.REACH, 1 - self.gap / self.REACH)
        return [self.last, self.last], fade


class Denoiser:
    """RNNoise on 48 kHz microphone sound, handed back at 16 kHz."""

    STEP = 480                      # RNNoise works on 10 ms

    def __init__(self):
        self.lib = _lib()
        self.rn = ctypes.CDLL(os.path.join(folder(), "librnnoise.so"))
        self.rn.rnnoise_create.restype = ctypes.c_void_p
        self.rn.rnnoise_create.argtypes = [ctypes.c_void_p]
        self.rn.rnnoise_destroy.argtypes = [ctypes.c_void_p]
        self.rn.rnnoise_process_frame.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        self.state = self.rn.rnnoise_create(None)
        self.hist = (ctypes.c_float * 48)()

    def process(self, pcm48):
        """16-bit 48 kHz bytes, whole 10 ms steps, to a third as many samples at 16 kHz."""
        samples = array.array("h", pcm48)
        out = []
        for at in range(0, len(samples) - self.STEP + 1, self.STEP):
            buf = (ctypes.c_float * self.STEP)(*samples[at:at + self.STEP])
            self.rn.rnnoise_process_frame(self.state, buf, buf)
            low = (ctypes.c_int16 * (self.STEP // 3))()
            self.lib.lvn_down(self.hist, buf, self.STEP, low)
            out.append(bytes(low))
        return b"".join(out)

    def close(self):
        if self.state:
            self.rn.rnnoise_destroy(self.state)
            self.state = None
