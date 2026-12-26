"""Sends LoRa Voice from the headset's microphone while the web page's talk button is held.

The packets are the pager's (voice.py describes them; voicefec.py for 2400 EC): a CFG packet
with the call sign, the voice packets, then END. A pager or T-Deck hears it with "Monitor
voice channel". Nothing rings them and no call is set up.

A Talker records and encodes on a thread of its own and queues the packets; the station's
radio loop sends them. It stops when the button is let go, when the page stops saying it is
still held (DEAD_S), or after MAX_S.
"""

import logging
import queue
import subprocess
import threading
import time

from . import neural, voice, voicefec, voicelink

log = logging.getLogger("talk")

MAX_S = 30.0
DEAD_S = 1.5
MODE_NUMBERS = {"3200": 0, "2400": 1, "1600": 3, "2400ec": 4, "neural": voice.NEURAL, "neural-ec": voicefec.NEURAL_EC_MODE}
SLOW_CYCLE = voicelink.SLOW_CYCLE
EOT = b"\x04"
MIC_GAIN = {"low": 0.6, "normal": 1.2, "high": 2.4}


class Mic:
    """sox records at 48 kHz and hands over filtered 8 kHz speech."""

    def __init__(self, device, gain=1.2):
        self.proc = subprocess.Popen(["sox", "-q", "--buffer", "640", "-t", "alsa", "-r", "48000", "-c", "1", voice.find_device(device, "c") or "default",
                                      "-t", "raw", "-r", "8000", "-e", "signed", "-b", "16", "-c", "1", "-",
                                      "sinc", "-3600", "rate", "-v", "vol", str(gain)], stdout=subprocess.PIPE)

    def read(self, n):
        data = self.proc.stdout.read(n)
        return data if len(data) == n else None

    def close(self):
        self.proc.kill()
        self.proc.wait(timeout=5)


class CleanMic(Mic):
    """For neural voice: sox records at 48 kHz, RNNoise cleans it, 16 kHz comes out."""

    def __init__(self, device, gain=1.2, denoiser=neural.Denoiser):
        self.clean = denoiser()
        self.proc = subprocess.Popen(["sox", "-q", "--buffer", "1920", "-t", "alsa", "-r", "48000", "-c", "1", voice.find_device(device, "c") or "default",
                                      "-t", "raw", "-r", "48000", "-e", "signed", "-b", "16", "-c", "1", "-", "vol", str(gain)], stdout=subprocess.PIPE)

    def read(self, n):
        data = super().read(3 * n)
        return None if data is None else self.clean.process(data)

    def close(self):
        super().close()
        self.clean.close()


class Talker:
    def __init__(self, call, mode, device, ident, mic=Mic, codec=voice.Codec2, clock=time.monotonic,
                 sf=7, freq_mhz=433.200, gain="normal", peer="", position=None, heard=None):
        self.sf, self.freq_mhz, self.gain = sf, freq_mhz, gain
        self.peer, self.position, self.heard = peer, position, heard     # for the slow data
        self.call, self.mode, self.device, self.ident = call, MODE_NUMBERS[mode], device, ident
        self.mic, self.codec, self.clock = mic, codec, clock
        self.queue = queue.Queue()          # packets to send; None when there are no more
        self.held = True
        self.began = self.kept = clock()
        self.done = False
        self.thread = threading.Thread(target=self._run, name="talk", daemon=True)

    def start(self):
        self.thread.start()

    def keep(self):
        self.kept = self.clock()

    def release(self):
        self.held = False

    def left_s(self):
        return max(0, int(MAX_S - (self.clock() - self.began)))

    def _talking(self):
        now = self.clock()
        return self.held and now - self.kept < DEAD_S and now - self.began < MAX_S

    def _run(self):
        mic = codec = None
        try:
            who = self.call.encode("ascii", "replace")[:9]
            ec = self.mode in (voicefec.EC_MODE, voicefec.NEURAL_EC_MODE)
            clean = self.mode in (voice.NEURAL, voicefec.NEURAL_EC_MODE)
            size, count, c2 = voice.MODES[1 if ec else self.mode]
            if ec:
                count = voicefec.FRAMES
            codec = neural.Neural() if clean else self.codec(c2)
            make_mic = CleanMic if clean and self.mic is Mic else self.mic
            mic = make_mic(self.device) if self.gain == "normal" else make_mic(self.device, MIC_GAIN[self.gain])
            need = codec.samples * 2
            flags = 0x40 | (0x20 if neural.folder() else 0)      # 0x40: slow data follows; 0x20: we can play neural speech
            self.queue.put(bytes([voice.K_CFG << 4 | self.mode, 0, 0, self.sf, flags, self.mode]) + who)
            slow = voicelink.slow_block(self.call, self.peer, self.position, self.heard)
            silent = bytes(need)
            previous = [bytes(size)] * count
            frames, seq = [], 0

            def flush(last=False):
                nonlocal frames, previous, seq
                k = 2 * (seq % SLOW_CYCLE)
                head = voice.K_VOICE << 4 | self.mode
                if ec:
                    now = frames or [bytes(size)] * count
                    mixed = [now[i] if i % 2 == 0 else previous[i] for i in range(count)]
                    packet = voicefec.pack(head, seq, slow[k:k + 2], mixed)
                    previous = now
                else:
                    packet = bytes([head, seq & 255, seq >> 8]) + b"".join(frames) + slow[k:k + 2]
                self.queue.put(packet + (EOT if last else b""))
                frames, seq = [], seq + 1

            while self._talking():
                pcm = mic.read(need)
                if pcm is None:
                    log.warning("the microphone gave no sound")
                    break
                frames.append(codec.encode(pcm))
                if len(frames) == count:
                    flush()
            if ec:
                if frames:                      # finish the block, then one more packet with its odd frames
                    frames += [codec.encode(silent) for _ in range(count - len(frames))]
                    flush()
                if seq:
                    flush(True)
            elif frames or seq:
                frames += [codec.encode(silent) for _ in range(count - len(frames))]
                flush(True)
            self.queue.put(bytes([voice.K_END << 4 | self.mode, 0, 0, seq & 255, seq >> 8]) + who)
            log.info("talked: %d packets", seq)
        except Exception:
            log.exception("could not send voice")
        finally:
            if mic:
                mic.close()
            if codec:
                codec.close()
            self.done = True
            self.queue.put(None)
