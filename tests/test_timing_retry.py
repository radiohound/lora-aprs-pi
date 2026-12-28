"""Early or late digipeater, and SmartBeaconing's "was I heard?" retry."""

import os
import tempfile
import time
import unittest

from lora_aprs_pi import capability, config, station
from lora_aprs_pi.station import Station
from lora_aprs_pi.sx126x import airtime_s
from tests.test_smartbeacon import FakeGps
from tests.test_lbt import LbtCase

CALL = "K6ATV-7"


class TestDigiTiming(unittest.TestCase):
    def test_default_is_standard_and_checked(self):
        self.assertEqual(config.DEFAULTS["digi"]["timing"], "standard")
        cfg = config.load("/nonexistent")
        cfg["digi"]["timing"] = "sometimes"
        self.assertIn("digi.timing", config.check(cfg))

    def test_roles(self):
        cfg = config.load("/nonexistent")
        cfg["digi"]["mode"] = "wide"
        for timing in ("late", "early"):             # early or late is local: the same role goes out
            cfg["digi"]["timing"] = timing
            self.assertEqual(capability.role(cfg), capability.ROLE_DIGI)
        cfg["igate"]["enabled"] = True
        for timing in ("late", "early"):
            cfg["digi"]["timing"] = timing
            self.assertEqual(capability.role(cfg), capability.ROLE_IGATE_DIGI)
        cfg["digi"]["mode"] = "off"                   # an iGate that does not relay: role 4 is reserved, so "listens"
        self.assertEqual(capability.role(cfg), capability.ROLE_LISTENS)
        self.assertNotIn(capability.role(cfg), (3, 4, 6))

    def test_waits_scale_with_the_air_time(self):
        d = tempfile.TemporaryDirectory()
        saved = station.DIGI_DELAY_S
        station.DIGI_DELAY_S = None
        try:
            st = Station(os.path.join(d.name, "config.json"), simulate=True)
            for sf in (7, 12):
                st.cfg["radio"]["sf"] = sf
                rd = st.cfg["radio"]
                air = airtime_s(60 + 13, rd["sf"], rd["bw_khz"], rd["cr"], config.PREAMBLE)
                for timing, (lo, hi) in station.DIGI_WINDOWS.items():
                    st.cfg["digi"]["timing"] = timing
                    waits = [st._digi_delay(60) for _ in range(300)]
                    self.assertGreaterEqual(min(waits), lo * air - 1e-9)
                    self.assertLessEqual(max(waits), hi * air + 1e-9)
                st.cfg["digi"]["timing"] = "early"
                early = max(st._digi_delay(60) for _ in range(300))
                st.cfg["digi"]["timing"] = "late"
                self.assertGreater(min(st._digi_delay(60) for _ in range(300)), early)       # late never goes before early
        finally:
            station.DIGI_DELAY_S = saved
            d.cleanup()


class TestEarlyNeverCancels(LbtCase):
    ORIGINAL = b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:>trail"
    REPEATED = b"<\xff\x01N0TEST-7>APLRT1,K6ATV-14*:>trail"

    def heard_other_repeat(self, timing):
        station.DIGI_DELAY_S = (1.0, 1.0)
        self.assertEqual(self.st.change_settings({"digi": {"timing": timing}}), {})
        self.st.radio_dirty = False
        self.st._received(self.ORIGINAL, -100.0, 2.0, 0)
        time.sleep(0.2)
        self.st._received(self.REPEATED, -90.0, 3.0, 0)
        time.sleep(1.6)
        return self.st.radio.sent

    def test_late_cancels(self):
        self.assertEqual(self.heard_other_repeat("late"), [])
        self.assertEqual(self.st.status()["counts"]["cancelled"], 1)

    def test_early_repeats_anyway(self):
        self.assertEqual(len(self.heard_other_repeat("early")), 1)
        self.assertEqual(self.st.status()["counts"]["cancelled"], 0)


class TestAMainSettingsFileBehavesAsBefore(LbtCase):
    """An upgrade from the main program: none of the ported behaviour is on until it is chosen."""

    def test_nothing_new_is_on(self):
        saved = station.DIGI_DELAY_S
        self.assertEqual(self.st.change_settings({"digi": {"timing": "standard"}, "radio": {"listen_first": False}}), {})
        self.st.radio_dirty = False
        station.DIGI_DELAY_S = None
        waits = [self.st._digi_delay(60) for _ in range(300)]
        self.assertTrue(all(0.5 <= w <= 2.0 for w in waits))
        station.DIGI_DELAY_S = (0.3, 0.3)
        self.st._received(b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:>trail", -100.0, 2.0, 0)
        self.st._received(b"<\xff\x01N0TEST-7>APLRT1,K6ATV-14*:>trail", -90.0, 3.0, 0)
        self.assertEqual(len(self.wait_sent()), 1)                  # not cancelled
        self.assertEqual(self.st.radio.cad_checks, 0)               # not listened first
        station.DIGI_DELAY_S = saved
        bc = config.load("/nonexistent")["beacon"]
        self.assertEqual((bc["sb_heard_retry"], bc["sb_airtime_limits"], bc["auto_reduce_power"], bc["format"]),
                         (False, False, False, "standard"))
        self.assertEqual((bc["sb_turn_min_deg"], bc["sb_turn_slope"]), (25, 255))


class TestFastRateScalesWithAirTime(unittest.TestCase):
    BC = dict(config.DEFAULTS["beacon"], smart_beaconing=True, use_gps=True)

    def test_the_floor_only_raises_the_fast_rate(self):
        from lora_aprs_pi import smartbeacon
        r = smartbeacon.rate_s
        self.assertEqual(r(self.BC, 70, 0), 60)
        self.assertEqual(r(self.BC, 70, 30), 60)                 # a floor below the setting changes nothing
        self.assertEqual(r(self.BC, 70, 120), 120)
        self.assertAlmostEqual(r(self.BC, 30, 120), 240)         # half the high speed: twice the gap, from the raised rate
        self.assertEqual(r(self.BC, 2, 120), 30 * 60)            # slow rate untouched

    def test_station_floor_at_sf7_and_sf12(self):
        d = tempfile.TemporaryDirectory()
        try:
            st = Station(os.path.join(d.name, "config.json"), simulate=True)
            self.assertEqual(st._fast_floor_s(), 0)              # off unless ticked
            st.cfg["beacon"]["sb_airtime_limits"] = True
            st.cfg["radio"]["sf"] = 7
            self.assertLess(st._fast_floor_s(), 60)              # no effect at SF7
            st.cfg["radio"]["sf"] = 12
            air = airtime_s(40, 12, st.cfg["radio"]["bw_khz"], st.cfg["radio"]["cr"], config.PREAMBLE)
            self.assertAlmostEqual(st._fast_floor_s(), station.FAST_AIRTIMES * air)
            self.assertGreater(st._fast_floor_s(), 55)           # 40 bytes before the first beacon: about 59 s
            st.last_beacon = {"bytes": 60}
            self.assertGreater(st._fast_floor_s(), 60)           # a 60-byte beacon: about 79 s
            self.assertLess(st._fast_floor_s(), 100)
        finally:
            d.cleanup()


class TestHeardRetry(unittest.TestCase):
    def setUp(self):
        self._saved = (station.HEARD_WINDOW_EXTRA_S, station.RETRY_DELAY_S)
        self.dir = tempfile.TemporaryDirectory()
        path = os.path.join(self.dir.name, "config.json")
        cfg = config.load(path)
        cfg["station"]["callsign"] = CALL
        cfg["beacon"].update(enabled=True, use_gps=True, smart_beaconing=True, symbol="/>", format="standard", path="WIDE1-1")
        cfg["gps"]["device"] = "/dev/fake"
        cfg["radio"].update(sf=12)
        cfg["beacon"].update(sb_heard_retry=True, sb_airtime_limits=True)
        config.save(path, cfg)
        self.st = Station(path, simulate=True)
        self.st.gps = FakeGps()
        self.st._open_radio()

    def tearDown(self):
        station.HEARD_WINDOW_EXTRA_S, station.RETRY_DELAY_S = self._saved
        self.st.radio.close()
        self.dir.cleanup()

    def beacon(self):
        self.st.beacon_due = 0
        self.st._beacon(manual=False)

    def window_over(self):
        self.st._hb["sent"] -= 1000
        self.st._heard_tick()

    def repeat_heard(self):
        self.st._own_repeat({"source": CALL, "path": "WIDE1-1,N0DIGI*"})

    def test_heard_means_no_retry(self):
        self.beacon()
        self.assertIsNotNone(self.st._hb)
        self.repeat_heard()
        self.window_over()
        self.assertIsNone(self.st._retry_at)
        self.assertEqual(self.st.unheard_run, 0)

    def test_not_heard_means_one_retry(self):
        self.beacon()
        self.window_over()
        self.assertIsNotNone(self.st._retry_at)
        self.assertEqual(self.st.unheard_run, 1)
        self.assertGreaterEqual(self.st._retry_at - time.time(), station.RETRY_DELAY_S[0] - 1)
        self.st._retry_at = time.time() - 1
        self.st.beacon_due = 0
        self.assertTrue(self.st._beacon_wanted())
        n = len(self.st.radio.sent)
        self.st._beacon(manual=False)
        self.assertEqual(len(self.st.radio.sent), n + 1)
        self.assertEqual(self.st.smart.reason, "retry (not heard)")
        self.window_over()                                   # the retry is not heard either: no second retry
        self.assertIsNone(self.st._retry_at)
        self.assertEqual(self.st.unheard_run, 1)

    def test_two_unheard_in_a_row_stops_the_retries_until_heard(self):
        self.beacon()
        self.window_over()
        self.st._retry_at = None
        self.beacon()                                        # the next regular beacon, also not repeated
        self.window_over()
        self.assertEqual(self.st.unheard_run, 2)
        self.assertIsNone(self.st._retry_at)
        self.beacon()
        self.repeat_heard()                                   # out of the dead zone
        self.window_over()
        self.assertEqual(self.st.unheard_run, 0)
        self.beacon()
        self.window_over()
        self.assertIsNotNone(self.st._retry_at)

    def test_a_new_regular_beacon_replaces_a_waiting_retry(self):
        self.beacon()
        self.window_over()
        self.assertIsNotNone(self.st._retry_at)
        self.beacon()
        self.assertIsNone(self.st._retry_at)

    def test_off_or_without_a_path_nothing_is_watched(self):
        self.assertEqual(self.st.change_settings({"beacon": {"sb_heard_retry": False}}), {})
        self.beacon()
        self.assertIsNone(self.st._hb)
        self.assertEqual(self.st.change_settings({"beacon": {"sb_heard_retry": True, "path": ""}}), {})
        self.beacon()
        self.assertIsNone(self.st._hb)

    def test_beacons_keep_a_duty_gap(self):
        self.beacon()
        air = airtime_s(self.st.last_beacon["bytes"], 12, 125.0, self.st.cfg["radio"]["cr"], config.PREAMBLE)
        self.assertGreaterEqual(self.st.beacon_due - time.time(), station.DUTY_AIRTIMES * air - 1)
        self.assertGreater(station.DUTY_AIRTIMES * air, self.st.cfg["beacon"]["sb_turn_time_s"])     # SF12: longer than the 15 s minimum

    def test_status_shows_it(self):
        self.beacon()
        self.window_over()
        s = self.st.status()["beacon"]["smart"]["heard"]
        self.assertEqual((s["retry_on"], s["unheard_in_a_row"], s["retry_pending"]), (True, 1, True))


if __name__ == "__main__":
    unittest.main()
