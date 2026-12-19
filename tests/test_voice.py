import os
import tempfile
import unittest

from lora_aprs_pi import voice, voicefec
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


# one transmission made by the pager's own code (voicefec.h), and the frames its receiver played
EC_PACKETS = (
    "1004bce501902584008050108290eb820092c8090000910000134d0000e6014148114100288c052049040160a80c0000b70401642e",
    "0487fd39891359355f3389082316e98e53d4a1ebc120221406e642a98aba256d0676df68d960764c40cfac42cb2b65557e913ded04",
    "4030c100682208018f00a1401924008c090481223100108c118800470300c4381302d60180102248000a12010281015c08288b080404",
)
EC_FRAMES = (
    "2fda4561b988", "6e1603f4ee87", "18f86e683a4a", "5ec7a517339e", "f19c25cbdfed", "489f3372de83",
    "a5f54e1a6680", "eb92100c13b1", "fc608b035acb", "9d4f1cec95e6", "ae93178a51e0", "ec86c985f787",
)


class EcTest(unittest.TestCase):
    def test_frames_come_out_as_the_pager_has_them(self):
        rx = voicefec.Receiver()
        for text in EC_PACKETS:
            self.assertTrue(rx.store(voicefec.unpack(bytes.fromhex(text))))
        self.assertEqual([rx.frames[f].hex() for f in range(len(EC_FRAMES))], list(EC_FRAMES))

    def test_damage_is_repaired(self):
        raw = bytearray(bytes.fromhex(EC_PACKETS[0]))
        clean = voicefec.unpack(bytes(raw))
        raw[10] ^= 0x04
        hurt = voicefec.unpack(bytes(raw))
        self.assertEqual((hurt["seq"], hurt["ok"]), (clean["seq"], clean["ok"]))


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
            st.voice = type("V", (), {"packet": lambda self, raw, good: taken.append(raw) or True})()
            heard = {"sf": 7, "bw_khz": 125, "cr": 5, "freq_mhz": 433.200}
            st._received(packet(0), -80.0, 9.0, 0, heard)
            self.assertEqual((len(taken), len(st.heard)), (1, 0))
            st._received(packet(0), -80.0, 9.0, 0, dict(heard, freq_mhz=433.775))
            self.assertEqual((len(taken), len(st.heard)), (1, 1))


if __name__ == "__main__":
    unittest.main()
