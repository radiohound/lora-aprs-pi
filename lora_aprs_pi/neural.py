"""Neural voice: 2400 bit/s speech rebuilt by FARGAN, with RNNoise cleaning the microphone.

It takes the place of Codec2 in the same packets as 2400 (8 frames of 6 bytes in 160 ms), as
mode 5. The sound is 16 kHz. A pager or T-Deck does not know the mode and stays quiet.

Needs the libraries tools/neural-voice/build.sh makes; without them the mode is not offered.
"""

import array
import ctypes
import os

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

    def decode(self, frame):
        if not self.dec:
            self.dec = self.lib.lvn_decoder()
        out = (ctypes.c_int16 * FRAME_SAMPLES)()
        self.lib.lvn_decode(self.dec, ctypes.create_string_buffer(bytes(frame), FRAME_BYTES), out)
        return bytes(out)

    def close(self):
        if self.enc:
            self.lib.lvn_free_encoder(self.enc)
        if self.dec:
            self.lib.lvn_free_decoder(self.dec)
        self.enc = self.dec = None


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
