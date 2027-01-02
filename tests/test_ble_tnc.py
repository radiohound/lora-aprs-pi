"""Bluetooth LE TNC: AX.25/KISS conversion, the rules for what a phone may send, and the station's side of it (no Bluetooth needed)."""

import os
import tempfile
import time
import unittest

from lora_aprs_pi import ax25kiss as ax, ble_tnc
from lora_aprs_pi import config, frames
from lora_aprs_pi.sim_radio import SimRadio
from lora_aprs_pi.station import Station

BEACON = b"K6ATV>APFII0,WIDE1-1,WIDE2-1:@144902h3700.16N/12134.96Wb/A=000210!wL$!"   # what the aprs.fi app was seen to write
MESSAGE = b"K6ATV-7>APFII0,WIDE1-1::N0TEST-9 :hello{12"


class TestConversion(unittest.TestCase):
    def test_round_trip(self):
        for pkt in (BEACON, MESSAGE, b"N0CALL>APLPIK:>status", b"A1B>C2D,DIGI-3*,WIDE2-1:\x00\xc0\xdb\xff"):
            frame = ax.tnc2_to_ax25(pkt)
            self.assertEqual(ax.ax25_to_tnc2(frame), pkt)

    def test_known_frame_bytes(self):
        frame = ax.tnc2_to_ax25(b"K6ATV>APRS:hi")
        self.assertEqual(frame[:7], bytes(c << 1 for c in b"APRS  ") + b"\xe0")       # destination: C bit + reserved bits
        self.assertEqual(frame[7:14], bytes(c << 1 for c in b"K6ATV ") + b"\x61")     # source, last address
        self.assertEqual(frame[14:], b"\x03\xf0hi")

    def test_used_digipeater_star(self):
        frame = ax.tnc2_to_ax25(b"A1B>C2D,DIGI*,WIDE2-1:x")
        self.assertTrue(frame[14 + 6] & 0x80)
        self.assertFalse(frame[21 + 6] & 0x80)

    def test_bad_input(self):
        for bad in (b"no colon", b">APRS:x", b"TOOLONGCALL>APRS:x", b"A1B>APRS,,X:x", b"A1B-16>APRS:x",
                    b"A1B>D0,D1,D2,D3,D4,D5,D6,D7,D8,D9:x", b"A1B>APRS:" + b"x" * 256):
            self.assertIsNone(ax.tnc2_to_ax25(bad), bad)
        self.assertIsNone(ax.ax25_to_tnc2(b"\x00" * 10))
        frame = ax.tnc2_to_ax25(b"A1B>APRS:x")
        self.assertIsNone(ax.ax25_to_tnc2(frame[:14] + b"\x03\xcc" + b"x"))      # not PID F0


class TestKiss(unittest.TestCase):
    def test_escape_and_back(self):
        data = bytes([0xC0, 0xDB, 1, 2, 0xDC, 0xDD])
        k = ax.kiss_encode(data)
        self.assertEqual(k[:2], b"\xc0\x00")
        self.assertNotIn(0xC0, k[1:-1])
        self.assertEqual(ax.KissDecoder().feed(k), [(0, data)])

    def test_split_over_writes_and_several_frames_in_one(self):
        a, b = ax.kiss_encode(b"one"), ax.kiss_encode(b"two")
        d = ax.KissDecoder()
        out = []
        for i in range(0, len(a + b), 3):
            out += d.feed((a + b)[i:i + 3])
        self.assertEqual(out, [(0, b"one"), (0, b"two")])

    def test_junk_before_first_fend_and_oversize_dropped(self):
        d = ax.KissDecoder()
        self.assertEqual(d.feed(b"junk" + ax.kiss_encode(b"ok")), [(0, b"ok")])
        self.assertEqual(d.feed(ax.kiss_encode(b"x" * 800)), [])
        self.assertEqual(d.feed(ax.kiss_encode(b"fine")), [(0, b"fine")])

    def test_command_byte_is_reported(self):
        self.assertEqual(ax.KissDecoder().feed(b"\xc0\x01\x05\xc0"), [(1, b"\x05")])


class TestRules(unittest.TestCase):
    def check(self, mode, text, call="K6ATV"):
        return ax.phone_may_transmit(mode, call, text)

    def test_default_allows_messages_only(self):
        self.assertIsNone(self.check("messages", MESSAGE))
        self.assertEqual(self.check("messages", BEACON), "not_message")

    def test_any_and_off(self):
        self.assertIsNone(self.check("any", BEACON))
        self.assertEqual(self.check("off", MESSAGE), "off")

    def test_other_call_and_no_call(self):
        self.assertEqual(self.check("any", b"N0TEST>APRS:x"), "not_my_call")
        self.assertEqual(self.check("any", BEACON, "N0CALL"), "no_call")
        self.assertIsNone(self.check("any", b"k6atv-9>APRS:x"))                     # any SSID, any case

    def test_third_party_internet_and_long(self):
        self.assertEqual(self.check("any", b"K6ATV>APRS:}N0TEST>APRS,TCPIP*:x"), "third_party")
        for path in (b"TCPIP", b"qAC", b"IGATE", b"TCPXX*"):
            self.assertEqual(self.check("any", b"K6ATV>APRS," + path + b":x"), "internet_path", path)
        self.assertEqual(self.check("any", b"K6ATV>APRS:" + b"x" * 250), "too_long")

    def test_limiter(self):
        t = [0.0]
        lim = ax.SendLimiter(clock=lambda: t[0])
        for _ in range(8):
            self.assertTrue(lim.allow())
            lim.note()
        self.assertFalse(lim.allow())
        t[0] = 61
        self.assertTrue(lim.allow())


class FakeBle:
    def __init__(self):
        self.forwarded, self.queue = [], []

    def forward(self, tnc2):
        self.forwarded.append(tnc2)

    def take(self):
        return self.queue.pop(0) if self.queue else None

    def stop(self):
        pass

    def status(self):
        return {"state": "listening"}


class TestStationSide(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.st = Station(os.path.join(self.dir.name, "config.json"), simulate=True)
        self.st.cfg["station"]["callsign"] = "K6ATV"
        prof, settings = config.radio_settings(self.st.cfg)
        self.st.radio = SimRadio(prof)
        self.st.radio.begin(settings)
        self.st.ble = FakeBle()

    def tearDown(self):
        self.dir.cleanup()

    def test_changing_what_the_phone_may_send_leaves_bluetooth_running(self):
        starts = []
        self.st._start_ble = lambda: starts.append(1)
        self.st.cfg["ble"]["enabled"] = True
        self.assertEqual(self.st.change_settings({"ble": {"tx": "any"}}), {})
        self.assertEqual(self.st.change_settings({"station": {"callsign": "K6ATV-7"}}), {})
        self.assertEqual((starts, self.st.cfg["ble"]["tx"]), ([], "any"))
        self.assertEqual(self.st.change_settings({"ble": {"enabled": False}}), {})
        self.assertEqual(self.st.change_settings({"ble": {"enabled": True}}), {})
        self.assertEqual(len(starts), 2)

    def test_what_the_radio_hears_goes_to_the_phone(self):
        pkt = b"N0TEST-7>APLRT1,WIDE1-1:!3704.20N/12133.80W>trail"
        self.st._received(frames.PLAIN + pkt, -100.0, 5.0)
        self.assertEqual(self.st.ble.forwarded, [pkt])

    def test_damaged_packet_is_not_forwarded(self):
        self.st._received(None, -120.0, -15.0)
        self.assertEqual(self.st.ble.forwarded, [])

    def test_phone_message_goes_on_the_air_as_a_standard_frame(self):
        self.st.ble.queue.append(MESSAGE)
        self.st._ble_tick()
        self.assertEqual(self.st.radio.sent, [frames.PLAIN + MESSAGE])
        self.assertEqual(self.st.ble_sent, 1)
        self.assertEqual(self.st.ble.forwarded, [])                 # not echoed back to the phone
        self.assertEqual(self.st.heard[-1]["kind"], "phone")

    def test_beacon_from_phone_refused_by_default(self):
        self.st.ble.queue.append(BEACON)
        self.st._ble_tick()
        self.assertEqual((self.st.radio.sent, self.st.ble_refused), ([], 1))
        self.assertEqual(self.st.ble_last_refusal, "only messages are allowed")
        self.assertIn(self.st._ble_status(self.st.cfg)["refused_s_ago"], (0, 1))      # the front panel says so for a minute

    def test_eight_a_minute(self):
        for _ in range(10):
            self.st.ble.queue.append(MESSAGE)
            self.st._ble_tick()
        self.assertEqual(len(self.st.radio.sent), 8)

    def test_message_uses_the_sf_the_addressee_was_heard_on(self):
        sent = []
        self.st.radio.transmit = lambda frame, chip=None, **extra: sent.append(extra) or 0.1
        to = MESSAGE.partition(b"::")[2][:9].decode().strip()
        self.st.heard.appendleft({"dir": "rx", "source": to, "sf": 9, "bw_khz": 125, "channel": 1})
        self.st.ble.queue.append(MESSAGE)
        self.st._ble_tick()
        self.assertEqual(sent, [{"sf": 9}])


class TestPairing(unittest.TestCase):
    def test_only_a_connected_unpaired_device_counts(self):
        def objects(**dev):
            return {"/org/bluez/hci0": {"org.bluez.Adapter1": {}}, "/org/bluez/hci0/dev_1": {"org.bluez.Device1": dev}}
        self.assertTrue(ble_tnc.has_unpaired(objects(Connected=True, Paired=False)))
        self.assertFalse(ble_tnc.has_unpaired(objects(Connected=True, Paired=True)))
        self.assertFalse(ble_tnc.has_unpaired(objects(Connected=False, Paired=False)))


class TestPasskey(unittest.TestCase):
    """What the page's pairing window is drawn from."""

    def test_the_number_is_offered_for_a_minute_with_the_time_left(self):
        tnc = ble_tnc.BleTnc("LoRa APRS Pi 0001")
        s = tnc.status()
        self.assertEqual((s["passkey"], s["passkey_left"], s["paired_s_ago"]), (None, 0, None))
        tnc._passkey = (4213, time.monotonic() - 15)
        s = tnc.status()
        self.assertEqual(s["passkey"], "004213")                  # six figures, leading zeros kept
        self.assertAlmostEqual(s["passkey_left"], 0.75, delta=0.02)
        tnc._passkey = (4213, time.monotonic() - ble_tnc.PASSKEY_SHOWN_S - 1)
        self.assertEqual((tnc.status()["passkey"], tnc.status()["passkey_left"]), (None, 0))

    def test_a_finished_pairing_takes_the_number_down_and_says_so(self):
        tnc = ble_tnc.BleTnc("LoRa APRS Pi 0001")
        tnc._passkey = (123456, time.monotonic())
        tnc._note_paired()
        s = tnc.status()
        self.assertEqual((s["passkey"], s["paired_s_ago"]), (None, 0))
        tnc.stop()
        self.assertIsNone(tnc.status()["paired_s_ago"])

    def test_a_phone_bluez_remembers_is_known_to_have_paired_by_its_first_write(self):
        tnc = ble_tnc.BleTnc("LoRa APRS Pi 0001")
        tnc._note_write("/org/bluez/hci0/dev_AA")                 # an ordinary write, nobody pairing
        self.assertIsNone(tnc.status()["paired_s_ago"])
        tnc._passkey, tnc._pairing_device = (123456, time.monotonic()), "/org/bluez/hci0/dev_AA"
        tnc._note_write("/org/bluez/hci0/dev_BB")                 # another phone, already paired
        self.assertEqual(tnc.status()["passkey"], "123456")
        tnc._note_write("/org/bluez/hci0/dev_AA")
        self.assertEqual((tnc.status()["passkey"], tnc.status()["paired_s_ago"]), (None, 0))


class TestSettings(unittest.TestCase):
    def test_defaults_and_checks(self):
        cfg = config.load("/nonexistent")
        self.assertEqual(cfg["ble"], {"enabled": False, "tx": "messages"})
        new, errs = config.update(cfg, {"ble": {"enabled": True}})
        self.assertIn("station.callsign", errs)
        new, errs = config.update(cfg, {"station": {"callsign": "K6ATV"}, "ble": {"enabled": True, "tx": "all"}})
        self.assertIn("ble.tx", errs)


if __name__ == "__main__":
    unittest.main()
