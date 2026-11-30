import copy
import os
import tempfile
import time
import unittest

from lora_aprs_pi import config, hardware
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
            channel_plan(settings(rx_extra_mhz=[434.855]), self.prof)

    def test_wide_bandwidth_leaves_out_extra_channels(self):
        _, chans, std = channel_plan(settings(bw_khz=250, sf=9, rx_extra_mhz=[433.9, 439.0]), self.prof)
        self.assertEqual(chans, [])
        self.assertEqual(std, (433_775_000, 9, 250))

    def test_wide_bandwidth_uses_single_sf_channel(self):
        _, chans, std = channel_plan(settings(bw_khz=250, sf=9), self.prof)
        self.assertEqual(chans, [])
        self.assertEqual(std, (433_775_000, 9, 250))


class ExtraChannelSettingsTest(unittest.TestCase):
    def _errors(self, **radio):
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg["radio"].update(radio)
        return config.check(cfg), cfg["radio"]

    def test_check_and_driver_agree_at_the_edges(self):
        prof = hardware.PROFILES["rak2287_433"]
        for extra, ok in ((433.2374, False), (433.2375, True), (434.7125, True), (434.7126, False),
                          (433.175, False), (433.2, False), (434.6, True)):
            errs, rd = self._errors(profile="rak2287_433", rx_extra_mhz=[extra])
            self.assertEqual("radio.rx_extra_mhz" not in errs, ok, extra)
            if ok:
                channel_plan(settings(rx_extra_mhz=rd["rx_extra_mhz"]), prof)

    def test_unusable_values_rejected(self):
        for bad in (["nan"], ["inf"], ["x"], 5, [433.9] * 8):
            errs, _ = self._errors(profile="rak2287_433", rx_extra_mhz=bad)
            self.assertIn("radio.rx_extra_mhz", errs, bad)

    def test_other_boards_are_never_blocked(self):
        for left_over in ([433.9], ["nan"], "junk", 5):
            errs, rd = self._errors(profile="meshadv_m33s", freq_mhz=439.9125, rx_extra_mhz=left_over)
            self.assertEqual(errs, {}, left_over)
        self.assertEqual(self._errors(profile="meshadv_m33s", rx_extra_mhz=[433.9])[1]["rx_extra_mhz"], [433.9])
        self.assertEqual(self._errors(profile="meshadv_m33s", rx_extra_mhz=["nan"])[1]["rx_extra_mhz"], [])

    def test_wide_bandwidth_does_not_check_unused_channels(self):
        errs, _ = self._errors(profile="rak2287_433", bw_khz=250, rx_extra_mhz=[433.0])
        self.assertEqual(errs, {})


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


if __name__ == "__main__":
    unittest.main()
