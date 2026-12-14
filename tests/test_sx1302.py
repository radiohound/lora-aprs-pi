import os
import tempfile
import time
import unittest

from lora_aprs_pi import hardware
from lora_aprs_pi.sx126x import RadioError
from lora_aprs_pi.sx1302 import SX1302, channel_plan

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_lora_conc.py")


class FakeGpio:
    def __init__(self):
        self.writes = []

    def output(self, pin, level=0):
        self.writes.append((pin, level))

    def write(self, pin, level):
        self.writes.append((pin, level))

    def close(self):
        pass


def settings(**kw):
    s = {"freq_mhz": 433.775, "sf": 12, "bw_khz": 125, "cr": 5, "preamble": 8, "sync_word": 0x12,
         "chip_dbm": 20, "rx_extra_mhz": []}
    s.update(kw)
    return s


class ChannelPlanTest(unittest.TestCase):
    prof = hardware.PROFILES["rak2287_433"]

    def test_main_channel_off_centre(self):
        center, chans, std = channel_plan(settings(), self.prof)
        self.assertEqual(center, 433_975_000)
        self.assertEqual(chans, [433_775_000])
        self.assertIsNone(std)

    def test_extra_channels(self):
        _, chans, _ = channel_plan(settings(rx_extra_mhz=[433.9, 434.3]), self.prof)
        self.assertEqual(chans, [433_775_000, 433_900_000, 434_300_000])

    def test_channel_too_far(self):
        with self.assertRaises(RadioError):
            channel_plan(settings(rx_extra_mhz=[435.4]), self.prof)

    def test_centre_moves_to_fit_a_far_channel(self):
        center, chans, _ = channel_plan(settings(rx_extra_mhz=[434.855]), self.prof)
        self.assertTrue(all(abs(f - center) <= 737_500 for f in chans))

    def test_meshcom_and_voice_plan(self):
        center, chans, std = channel_plan(
            settings(rx_extra_mhz=[433.575, 433.975, 434.175, 434.375], rx_single="433.175,11,250,2b"), self.prof)
        self.assertEqual(std, (433_175_000, 11, 250, 0x2B))
        self.assertLessEqual(abs(std[0] - center), 675_000)            # 250 kHz channel inside the radio
        self.assertTrue(all(abs(f - center) <= 737_500 for f in chans))
        self.assertEqual(center, 433_850_000)

    def test_single_channel_and_wide_main_conflict(self):
        with self.assertRaises(RadioError):
            channel_plan(settings(bw_khz=250, rx_single="433.175,11,250,2b"), self.prof)

    def test_single_channel_sync_defaults_to_aprs(self):
        _, _, std = channel_plan(settings(rx_single="433.975,9,125"), self.prof)
        self.assertEqual(std[3], 0x12)

    def test_wide_bandwidth_uses_single_sf_channel(self):
        _, chans, std = channel_plan(settings(bw_khz=250, sf=9), self.prof)
        self.assertEqual(chans, [])
        self.assertEqual(std, (433_775_000, 9, 250, 0x12))


class NebraProfileTest(unittest.TestCase):
    def test_nebra_pins(self):
        prof = dict(hardware.PROFILES["nebra_cm3_rak2287_433"], helper=FAKE)
        os.environ["FAKE_CONC_ARGS"] = args = tempfile.mktemp()
        gpio = FakeGpio()
        radio = SX1302(prof, gpio=gpio)
        try:
            radio.begin(settings())
            self.assertIn("--spi /dev/spidev1.2", open(args).read())
            self.assertEqual(gpio.writes, [(38, 0), (38, 1), (38, 0)])
            self.assertEqual(prof["tx_lut"], hardware.PROFILES["rak2287_433"]["tx_lut"])
        finally:
            radio.close()
            os.environ.pop("FAKE_CONC_ARGS", None)
            os.path.exists(args) and os.remove(args)


class BandProfileTest(unittest.TestCase):
    def test_915_profile_from_rak(self):
        p = hardware.PROFILES["rak2287_915"]
        self.assertEqual((p["single_input"], p["rssi_offset"], p["max_chip_dbm"]), (False, -215.4, 27))
        self.assertEqual(p["tx_lut"][0], (12, 1, 6))
        self.assertEqual((p["spi_bus"], p["reset"]), (0, 17))
        self.assertEqual(hardware.PROFILES["nebra_cm3_rak2287_915"]["reset"], 38)

    def test_433_profile_single_input(self):
        self.assertTrue(hardware.PROFILES["rak2287_433"]["single_input"])

    def test_custom_stays_last(self):
        self.assertEqual(list(hardware.PROFILES)[-1], "custom")

    def test_915_arguments(self):
        prof = dict(hardware.PROFILES["rak2287_915"], helper=FAKE)
        os.environ["FAKE_CONC_ARGS"] = args = tempfile.mktemp()
        radio = SX1302(prof, gpio=FakeGpio())
        try:
            radio.begin(settings(freq_mhz=915.0))
            got = open(args).read()
            for part in ("--single-input 0", "--rssi-offset -215.4", "--center 915200000",
                         "--chan 915000000", "--tx-min 902000000", "--lut 12:1:6,"):
                self.assertIn(part, got)
        finally:
            radio.close()
            os.environ.pop("FAKE_CONC_ARGS", None)
            os.path.exists(args) and os.remove(args)


class DriverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.args = os.path.join(self.tmp.name, "args")
        os.environ["FAKE_CONC_ARGS"] = self.args
        self.prof = dict(hardware.PROFILES["rak2287_433"], helper=FAKE)
        self.gpio = FakeGpio()
        self.radio = SX1302(self.prof, gpio=self.gpio)

    def tearDown(self):
        self.radio.close()
        os.environ.pop("FAKE_CONC_ARGS", None)
        os.environ.pop("FAKE_CONC_FAIL", None)
        self.tmp.cleanup()

    def _poll(self, n):
        got, deadline = [], time.monotonic() + 5
        while len(got) < n and time.monotonic() < deadline:
            p = self.radio.poll()
            if p:
                got.append(p)
            else:
                time.sleep(0.01)
        return got

    def test_start_reset_and_arguments(self):
        self.radio.begin(settings())
        self.assertEqual(self.radio.eui, "0016C001FF10ABCD")
        self.assertEqual(self.gpio.writes, [(17, 0), (17, 1), (17, 0)])   # RAK: pulse high
        args = open(self.args).read()
        for part in ("--center 433975000", "--chan 433775000", "--radio sx1250", "--sf-min 5",
                     "--sf-max 12", "--tx-min 433050000", "--lut -6:0:0,"):
            self.assertIn(part, args)

    def test_receives_every_sf(self):
        self.radio.begin(settings())
        got = self._poll(3)
        self.assertEqual([g[4]["sf"] for g in got], [12, 7, 9])
        raw, rssi, snr, fo, meta = got[0]
        self.assertTrue(raw.startswith(b"<\xff\x01N0TEST-11>"))
        self.assertEqual((rssi, snr, fo), (-118.5, -14.25, -312))
        self.assertIsNone(got[2][0])                 # the CRC error

    def test_transmit(self):
        self.radio.begin(settings())
        self.assertEqual(self.radio.transmit(b"<\xff\x01hello", chip_dbm=14), 1.234)

    def test_out_of_band(self):
        with self.assertRaises(RadioError):
            self.radio.begin(settings(freq_mhz=439.0))

    def test_start_failure_reported(self):
        os.environ["FAKE_CONC_FAIL"] = "1"
        with self.assertRaises(RadioError) as cm:
            self.radio.begin(settings())
        self.assertIn("could not start", str(cm.exception))

    def test_stopped_program_raises_on_poll(self):
        self.radio.begin(settings())
        self._poll(3)
        self.radio.proc.stdin.write("QUIT\n")
        self.radio.proc.stdin.flush()
        self.radio.proc.wait(timeout=3)
        with self.assertRaises(RadioError):
            self.radio.poll()


class StationHeardTest(unittest.TestCase):
    def test_sf_recorded_with_packet(self):
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            frame = b"<\xff\x01N0TEST-11>APLRT1,WIDE1-1:!3704.20N/12133.80WO Balloon"
            st._received(frame, -118.5, -14.25, -312, {"sf": 12, "bw_khz": 125, "cr": 5, "freq_mhz": 433.775})
            entry = st.heard_since(0)[0]
            self.assertEqual((entry["sf"], entry["freq_mhz"]), (12, 433.775))

    def _digi_station(self, d):
        from lora_aprs_pi.sim_radio import SimRadio
        from lora_aprs_pi.station import Station
        st = Station(os.path.join(d, "config.json"), simulate=True)
        self.assertEqual(st.change_settings({"station": {"callsign": "K6ATV-10"}, "digi": {"mode": "wide"}}), {})
        st.radio = SimRadio()
        st.radio.begin({"freq_mhz": 433.775, "sf": 12, "bw_khz": 125, "cr": 5, "preamble": 8, "chip_dbm": 20})
        return st

    def test_repeat_on_the_sf_heard(self):
        with tempfile.TemporaryDirectory() as d:
            st = self._digi_station(d)
            frame = b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:!3711.55N/12129.43W>Car"
            st._received(frame, -90.0, 8.5, 120, {"sf": 7, "bw_khz": 125, "cr": 5, "freq_mhz": 433.775})
            self.assertEqual(len(st.digi_jobs), 1)
            st.digi_jobs[0]["due"] = 0
            st._run_digi_jobs()
            self.assertEqual(st.radio.sent_sf, [7])
            self.assertEqual(st.heard_since(0)[0]["sf"], 7)          # the repeat, as listed

    def test_repeat_without_heard_sf_uses_setting(self):
        with tempfile.TemporaryDirectory() as d:
            st = self._digi_station(d)
            st._received(b"<\xff\x01N0TEST-9>APLRT1,WIDE1-1:!3711.55N/12129.43W[Hiker", -100.0, 1.0, 0)
            st.digi_jobs[0]["due"] = 0
            st._run_digi_jobs()
            self.assertEqual(st.radio.sent_sf, [12])


class DualSfBeaconTest(unittest.TestCase):
    def test_beacon_on_sf12_and_sf7(self):
        from lora_aprs_pi.sim_radio import SimRadio
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            errs = st.change_settings({"station": {"callsign": "K6ATV-10"},
                                       "beacon": {"enabled": True, "use_gps": False, "latitude": 37.0,
                                                  "longitude": -121.5, "also_sf": 7}})
            self.assertEqual(errs, {})
            st.radio = SimRadio()
            st.radio.begin({"freq_mhz": 433.775, "sf": 12, "bw_khz": 125, "cr": 5, "preamble": 8, "chip_dbm": 20})
            st._beacon(manual=True)
            self.assertEqual(st.radio.sent_sf, [12, 7])
            self.assertEqual(st.radio.sent[0], st.radio.sent[1])          # the same frame both times

    def test_meshcom_args(self):
        prof = dict(hardware.PROFILES["rak2287_433"], helper=FAKE)
        os.environ["FAKE_CONC_ARGS"] = args = tempfile.mktemp()
        radio = SX1302(prof, gpio=FakeGpio())
        try:
            radio.begin(settings(rx_single="433.175,11,250,2b"))
            self.assertIn("--std 433175000,11,250,2b", open(args).read())
        finally:
            radio.close()
            os.environ.pop("FAKE_CONC_ARGS", None)
            os.path.exists(args) and os.remove(args)

    def test_rx_single_validated(self):
        from lora_aprs_pi import config
        _, errs = config.update(config.load("/nonexistent"), {"radio": {"rx_single": "433.175,13,250"}})
        self.assertIn("radio.rx_single", errs)
        cfg, errs = config.update(config.load("/nonexistent"), {"radio": {"rx_single": "433.175,11,250,2b"}})
        self.assertNotIn("radio.rx_single", errs)

    def test_bad_value_refused(self):
        from lora_aprs_pi import config
        _, errs = config.update(config.load("/nonexistent"), {"beacon": {"also_sf": 13}})
        self.assertIn("beacon.also_sf", errs)


if __name__ == "__main__":
    unittest.main()
