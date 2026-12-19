import os
import tempfile
import unittest

from lora_aprs_pi import voice
from lora_aprs_pi.station import Station

log = []


class FakeCodec:
    def __init__(self, mode):
        log.append(("codec", mode))

    def decode(self, frame):
        return b"%d" % len(frame)

    def close(self):
        pass


class FakeSpeaker:
    def __init__(self, device):
        log.append(("open", device))

    def write(self, pcm):
        log.append(("write", pcm))

    def close(self):
        log.append(("close",))


def packet(seq, mode=0):
    size, count, _ = voice.MODES[mode]
    return bytes([voice.K_VOICE << 4 | mode, seq & 255, seq >> 8]) + bytes(size * count) + b"xx"


class PlayerTest(unittest.TestCase):
    def play(self, packets):
        del log[:]
        p = voice.Player("dev", codec=FakeCodec, speaker=FakeSpeaker)
        for raw in packets:
            self.assertTrue(p.packet(raw))
        p.stop()
        return [e[1] for e in log if e[0] == "write"]

    def test_speech_is_decoded_frame_by_frame_and_gaps_are_silent(self):
        out = self.play([packet(0), packet(2)])
        self.assertEqual(out, [b"8" * 8, bytes(2560), b"8" * 8])
        self.assertEqual(log[-1], ("close",))

    def test_end_closes_and_the_next_one_opens_again(self):
        self.play([packet(0, 1), bytes([voice.K_END << 4, 1, 0]), packet(0, 1)])
        self.assertEqual([e for e in log if e[0] == "open"], [("open", "dev")] * 2)

    def test_not_voice_and_unsupported_mode(self):
        p = voice.Player("dev", codec=FakeCodec, speaker=FakeSpeaker)
        self.assertFalse(p.packet(b"<\xff\x01hello"))
        self.assertFalse(p.packet(b"\x00\x00\x00"))
        p.stop()
        self.assertEqual(self.play([packet(0)[:0] + bytes([0x24, 0, 0]) + bytes(50)]), [])


class StationTest(unittest.TestCase):
    def test_voice_on_its_channel_is_not_listed_as_a_packet(self):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            taken = []
            st.voice = type("V", (), {"packet": lambda self, raw: taken.append(raw) or True})()
            heard = {"sf": 7, "bw_khz": 125, "cr": 5, "freq_mhz": 433.200}
            st._received(packet(0), -80.0, 9.0, 0, heard)
            self.assertEqual((len(taken), len(st.heard)), (1, 0))
            st._received(packet(0), -80.0, 9.0, 0, dict(heard, freq_mhz=433.775))
            self.assertEqual((len(taken), len(st.heard)), (1, 1))


if __name__ == "__main__":
    unittest.main()
