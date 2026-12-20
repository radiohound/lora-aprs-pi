"""On the Pi: a recording through the station's own talk and playback code, no radio and no sound card.

    LVN_DIR=folder python3 check.py speech16k.wav out.wav
"""
import array, os, subprocess, sys, time, wave

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from lora_aprs_pi import neural, talk, voice, voicefec

src, out = sys.argv[1], sys.argv[2]
pcm48 = subprocess.run(["sox", "-R", src, "-t", "raw", "-r", "48000", "-e", "signed", "-b", "16", "-c", "1", "-"], stdout=subprocess.PIPE, check=True).stdout
work = {"denoise": 0.0, "steps": 0}


class FileMic:
    def __init__(self, device, gain=1.2):
        self.clean, self.at, self.talker = neural.Denoiser(), 0, None

    def read(self, n):
        data = pcm48[self.at:self.at + 3 * n]
        self.at += 3 * n
        if self.at >= len(pcm48):
            talker.release()
        data += bytes(3 * n - len(data))
        t = time.perf_counter()
        low = self.clean.process(data)
        work["denoise"] += time.perf_counter() - t
        work["steps"] += 1
        return low

    def close(self):
        self.clean.close()


class FileSpeaker:
    pcm, rate = [], None

    def __init__(self, device, rate=8000):
        FileSpeaker.rate = rate

    def write(self, data):
        FileSpeaker.pcm.append(data)

    def close(self):
        pass


clock = lambda: 0.0                 # a file is read faster than speech: the 30 s limit must not cut it
talker = talk.Talker("N0CALL-1", "neural", "default", 1, mic=FileMic, clock=clock)
t = time.perf_counter()
talker._run()
sent_s = time.perf_counter() - t
packets = []
while True:
    p = talker.queue.get()
    if p is None:
        break
    packets.append(p)
speech = [p for p in packets if p[0] >> 4 == voice.K_VOICE]
player = voice.Player("default", speaker=FileSpeaker)
t = time.perf_counter()
for p in packets:
    player.packet(p)
    time.sleep(0.001)
player.stop()
played_s = time.perf_counter() - t
with wave.open(out, "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(FileSpeaker.rate)
    w.writeframes(b"".join(FileSpeaker.pcm))
audio = len(speech) * 0.160
print(f"{len(speech)} speech packets ({audio:.1f} s), lengths {sorted({len(p) for p in speech})}, mistaken for 2400 EC: {sum(voicefec.unpack(p) is not None for p in speech)}")
print(f"sending: {100 * sent_s / audio:.0f}% of one core, of it noise removal {100 * work['denoise'] / audio:.0f}%;  receiving: {100 * played_s / audio:.0f}% of one core")
print(f"played {sum(map(len, FileSpeaker.pcm)) / 2 / FileSpeaker.rate:.1f} s at {FileSpeaker.rate} Hz, level {int((sum(x * x for x in array.array('h', b''.join(FileSpeaker.pcm))) / (sum(map(len, FileSpeaker.pcm)) / 2)) ** .5)}")
