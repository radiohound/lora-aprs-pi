"""What the LAPRS app asks over Bluetooth, beside packets (no Bluetooth or radio needed)."""

import os
import tempfile
import unittest

from lora_aprs_pi import ax25kiss as ax, ble_tnc, phonelink, voice
from lora_aprs_pi.station import Station

OPENING = bytes([0x11, 0, 0, 7, 0x60, 1]) + b"N0TEST-7"
SPEECH = bytes([0x21, 0, 0]) + bytes(50)
END = bytes([0x31, 0, 0, 1, 0]) + b"N0TEST-7"


class FakeBle(ble_tnc.BleTnc):
    def __init__(self):
        super().__init__("test")
        self.state, self._subscribed, self.said = "listening", True, []

    def reply(self, kiss):
        self.said += [body for cmd, body in ax.KissDecoder().feed(kiss) if cmd == 6]

    def wrote(self, *bodies):
        for b in bodies:
            k = bytearray(ax.kiss_encode(b))
            k[1] = 6
            self._written(bytes(k))


class TestVersion(unittest.TestCase):
    def test_answer(self):
        self.assertEqual(phonelink.version_text("9.9"), b"proto=1\nradio=pi\nfw=9.9\ncaps=get,beacon,voice\n")


class TestGate(unittest.TestCase):
    def test_call_notices(self):
        g = phonelink.Gate()
        self.assertTrue(g.allow(bytes([0x50, 0, 0]) + b"N0ABC-7", "N0ABC-4", 1.0))
        self.assertTrue(g.allow(bytes([0x60, 0, 0]) + b"N0ABC", "N0ABC", 1.0))
        self.assertFalse(g.allow(bytes([0x50, 0, 0]) + b"N0XYZ", "N0ABC", 1.0))
        self.assertFalse(g.allow(bytes([0x50, 0, 0]) + b"N0ABC", "N0CALL", 1.0))
        self.assertFalse(g.open)

    def test_a_transmission_opens_with_our_call(self):
        g = phonelink.Gate()
        self.assertFalse(g.allow(SPEECH, "N0TEST-9", 0))
        self.assertFalse(g.allow(OPENING, "K1ABC", 0))
        self.assertTrue(g.allow(OPENING, "N0TEST-9", 0))
        self.assertTrue(g.allow(SPEECH, "N0TEST-9", 0.2))
        self.assertTrue(g.allow(END, "N0TEST-9", 0.4))
        self.assertFalse(g.allow(SPEECH, "N0TEST-9", 0.5))

    def test_gap_and_length(self):
        g = phonelink.Gate()
        g.allow(OPENING, "N0TEST", 0)
        self.assertFalse(g.allow(SPEECH, "N0TEST", 3))
        self.assertFalse(g.allow(b"<\xff\x01N0TEST>APRS:x", "N0TEST", 0))


class TestStationWithTheApp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.st = Station(os.path.join(self.dir.name, "config.json"), simulate=True)
        self.st.cfg["station"]["callsign"] = "N0TEST-9"
        self.st.cfg["ble"]["tx"] = "any"
        self.st.radio = object()
        self.st.ble = FakeBle()

    def tearDown(self):
        self.st.ble = None
        self.dir.cleanup()

    def test_settings_give_the_call_sign(self):
        self.st.ble.wrote(b"G")
        self.st._phone_commands()
        self.assertEqual(self.st.ble.said[-1][:1], b"C")
        self.assertIn(b"call=N0TEST-9\n", self.st.ble.said[-1])
        self.assertIn(b"vfreq=433.2000\n", self.st.ble.said[-1])

    def test_voice_on_send_and_hear(self):
        ble = self.st.ble
        ble.wrote(b"V\x01\x00\x07")
        self.st._phone_commands()
        self.assertEqual(ble.said[-1], b"S\x01\x00N0TEST-9")
        self.assertEqual(self.st.voice_park(), (433.2, 7))
        ble.wrote(b"T" + OPENING, b"T" + SPEECH, b"T" + END)
        self.st._phone_commands()
        self.assertEqual(list(self.st.phone_voice.queue), [OPENING, SPEECH, END])
        self.st.radio = type("R", (), {"parked": (433.2, 7)})()
        self.st._received(SPEECH, -90, 5.0)
        self.assertEqual(ble.said[-1][:3], bytes([ord("R"), 256 - 90, 20]))
        self.assertEqual(ble.said[-1][3:], SPEECH)
        ble.wrote(b"V\x00\x00\x07")
        self.st._phone_commands()
        self.assertFalse(self.st.phone_voice.on)
        self.assertIsNone(self.st.voice_park())

    def test_refusals(self):
        self.st.cfg["ble"]["tx"] = "off"
        self.st.ble.wrote(b"V\x01\x00\x07", b"P" + b"call=K1ABC")
        self.st._phone_commands()
        self.assertEqual(self.st.ble.said[0][:3], bytes([ord("S"), 0, phonelink.TX_OFF]))
        self.assertEqual(self.st.ble.said[1][:1], b"E")

class TestAutoCodec(unittest.TestCase):
    def test_neural_only_when_everyone_heard_can(self):
        a = voice.AutoCodec()
        self.assertFalse(a.neural(0))
        a.note("N0TEST-7", True, 0)
        self.assertTrue(a.neural(10))
        self.assertFalse(a.neural(301))
        a.note("N0TEST-9", False, 20)
        self.assertFalse(a.neural(30))
        a.note("n0test-9", True, 60)
        self.assertTrue(a.neural(70))

    def test_a_phone_that_answers_calls(self):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            asked = []
            st.calls.on_control = lambda *a: asked.append(a) or True
            st.ble = type("B", (), {"state": "listening"})()
            st.phone_answers = True
            self.assertTrue(st._call_word("N0TEST-7", "VOICE? 433.200 SF7 2401"))
            self.assertEqual(asked, [])                          # taken, and nothing rang
            st.ble.state = "advertising"                         # the phone has gone
            st._call_word("N0TEST-7", "VOICE? 433.200 SF7 2401")
            self.assertEqual(len(asked), 1)
            st.ble = None

    def test_the_station_settles_auto(self):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            st.voice = type("P", (), {"auto": voice.AutoCodec()})()
            self.assertEqual(st.speech_mode("auto"), "2400ec")
            st.voice.auto.note("N0TEST-7", True, __import__("time").monotonic())
            self.assertEqual(st.speech_mode("auto"), "neural-ec")
            self.assertEqual(st.speech_mode("3200"), "3200")
            self.assertEqual(st.calls.choose("auto"), "neural-ec")
            st.voice = None


if __name__ == "__main__":
    unittest.main()
