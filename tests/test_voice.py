import os
import tempfile
import unittest

from lora_aprs_pi import talk, voice, voicecall, voicefec, voicelink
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


class FakeMic:
    def __init__(self, device, frames=15):
        self.frames = frames

    def read(self, n):
        self.frames -= 1
        return bytes(n) if self.frames >= 0 else None

    def close(self):
        pass


class FakeEncoder:
    samples = 160

    def __init__(self, mode):
        self.size = 6 if mode == 1 else 8

    def encode(self, pcm):
        return b"\x5a" * self.size

    def close(self):
        pass


def said(mode, **kw):
    t = talk.Talker("K6ATV-1", mode, "dev", 1, mic=kw.pop("mic", FakeMic), codec=FakeEncoder, **kw)
    t.start()
    out = []
    while True:
        p = t.queue.get(timeout=5)
        if p is None:
            return out
        out.append(p)


class FindDevice(unittest.TestCase):
    def proc(self, cards):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        lines = []
        for n, (name, driver, pcms) in enumerate(cards):
            lines.append(f" {n} [{name:<15}]: {driver} - something\n                      longer name\n")
            os.mkdir(os.path.join(d.name, f"card{n}"))
            for p in pcms:
                os.mkdir(os.path.join(d.name, f"card{n}", p))
        with open(os.path.join(d.name, "cards"), "w") as f:
            f.write("".join(lines))
        return d.name

    def test_picks_the_usb_card(self):
        proc = self.proc([("Headphones", "bcm2835_headpho", ["pcm0p"]), ("Speaker", "USB-Audio", ["pcm0p"]),
                          ("Mic", "USB-Audio", ["pcm0c"])])
        self.assertEqual(voice.find_device("auto", "p", proc), "plughw:CARD=Speaker")
        self.assertEqual(voice.find_device("auto", "c", proc), "plughw:CARD=Mic")

    def test_a_named_card_wins_only_while_it_is_there(self):
        proc = self.proc([("A", "USB-Audio", ["pcm0p", "pcm0c"]), ("B", "USB-Audio", ["pcm0p", "pcm0c"])])
        self.assertEqual(voice.find_device("plughw:CARD=B", "c", proc), "plughw:CARD=B")
        self.assertEqual(voice.find_device("plughw:CARD=III", "c", proc), "plughw:CARD=A")

    def test_none_plugged_in(self):
        proc = self.proc([("Headphones", "bcm2835_headpho", ["pcm0p"])])
        self.assertIsNone(voice.find_device("auto", "c", proc))


class TalkTest(unittest.TestCase):
    def test_2400ec_packets_read_back(self):
        out = said("2400ec")
        cfg, speech, end = out[0], out[1:-1], out[-1]
        self.assertEqual((cfg[0], cfg[3], cfg[5], cfg[6:]), (0x14, 7, 4, b"K6ATV-1"))
        self.assertEqual([len(p) for p in speech], [53, 53, 53, 54])      # 15 frames: three blocks and the closing packet
        self.assertEqual([voicefec.unpack(p)["seq"] for p in speech], [0, 1, 2, 3])
        self.assertEqual(end, bytes([0x34, 0, 0, 4, 0]) + b"K6ATV-1")

    def test_3200_packets(self):
        out = said("3200")
        self.assertEqual([len(p) for p in out[1:-1]], [3 + 64 + 2, 3 + 64 + 2 + 1])
        self.assertEqual(out[1][3:11], b"\x5a" * 8)
        self.assertEqual(out[1][67:69], voicelink.pack_call("K6ATV-1")[:2])

    def test_stops_when_the_page_goes_quiet(self):
        now = [0.0]

        def clock():
            now[0] += 0.1
            return now[0]
        out = said("3200", mic=lambda d: FakeMic(d, frames=10 ** 6), clock=clock)
        self.assertLess(len(out), 6)

    def test_station_refuses_then_allows(self):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            self.assertIsNone(st.talk_start()[0])                       # voice is off
            st.cfg["voice"]["play"] = True
            st.cfg["station"]["callsign"] = "K6ATV"
            st.radio = object()
            ident, why = st.talk_start()
            self.assertIsNone(why)
            self.assertEqual(st.talk_start()[1], "Already talking.")
            self.assertIsNone(st.talk_keep(ident + 1))
            self.assertIsNotNone(st.talk_keep(ident))
            st.talk_stop(ident)
            self.assertIsNone(st.talk_keep(ident))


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


class NeuralTest(unittest.TestCase):
    """Mode 5 with a stand-in for the neural library."""

    class Fake:
        samples, rate = 320, 16000

        def decode(self, frame):
            return bytes(640)

        def close(self):
            pass

    def test_packets_are_the_size_of_2400_and_play_at_16_khz(self):
        rates, written = [], []

        class Speaker:
            def __init__(self, device, rate=8000):
                rates.append(rate)

            def write(self, pcm):
                written.append(pcm)

            def close(self):
                pass

        real, voice.neural.Neural = voice.neural.Neural, self.Fake
        try:
            player = voice.Player("x", codec=FakeCodec, speaker=Speaker)
            size, count, _ = voice.MODES[voice.NEURAL]
            for seq in (0, 2):                      # one packet lost between them
                player.packet(bytes([voice.K_VOICE << 4 | voice.NEURAL, seq, 0]) + bytes(size * count) + b"xx")
            player.stop()
        finally:
            voice.neural.Neural = real
        self.assertEqual((size * count, rates), (48, [16000]))
        self.assertEqual([len(w) for w in written], [5120, 5120, 5120])     # 160 ms each, the lost one silent

    def test_a_call_can_ask_for_it_and_sf8_cannot(self):
        self.assertTrue(voice.NEURAL == 5 and voicecall.Params(433.2, 7, 2402).valid())
        self.assertFalse(voicecall.Params(433.2, 8, 2402).valid())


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
