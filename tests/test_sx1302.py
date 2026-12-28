import copy
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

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

    def test_centre_moves_below_only_when_a_channel_needs_it(self):
        center, chans, _ = channel_plan(settings(rx_extra_mhz=[433.2]), self.prof)
        self.assertEqual((center, chans), (433_575_000, [433_775_000, 433_200_000]))
        center, _, _ = channel_plan(settings(rx_extra_mhz=[433.2, 433.575]), self.prof)
        self.assertEqual(center, 433_475_000)          # not on top of the 433.575 channel
        with self.assertRaises(RadioError):
            channel_plan(settings(rx_extra_mhz=[433.2, 434.7]), self.prof)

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

    @staticmethod
    def _rows(*items):
        rows = [{"mhz": m, "on": on} for m, on in items]
        return rows + [{"mhz": None, "on": False}] * (7 - len(rows))

    def test_check_and_driver_agree_at_the_edges(self):
        prof = hardware.PROFILES["rak2287_433"]
        for extra, ok in ((432.8374, False), (432.8375, True), (434.7125, True), (434.7126, False),
                          (433.2, True), (434.6, True)):
            errs, rd = self._errors(profile="rak2287_433", rx_channels=self._rows((extra, True)))
            self.assertEqual("radio.rx_channels.0" not in errs, ok, extra)
            if ok:
                self.assertEqual(rd["rx_extra_mhz"], [])
                _, chans, _ = channel_plan(settings(rx_extra_mhz=radio_extra(rd)), prof)
                self.assertIn(round(extra * 1e6), chans)

    def test_only_ticked_rows_listen(self):
        _, rd = self._errors(profile="rak2287_433", rx_channels=self._rows((433.9, True), (434.2, False), (434.4, True)))
        self.assertEqual(radio_extra(rd), [433.9, 434.4])
        self.assertEqual(rd["rx_channels"][1], {"mhz": 434.2, "on": False})   # kept, but not listened to

    def test_unticked_rows_are_not_range_checked(self):
        errs, _ = self._errors(profile="rak2287_433", rx_channels=self._rows((439.0, False)))
        self.assertEqual(errs, {})

    def test_too_close_and_same(self):
        errs, _ = self._errors(profile="rak2287_433", rx_channels=self._rows((433.9, True), (433.95, True), (433.775, True)))
        self.assertNotIn("radio.rx_channels.0", errs)
        self.assertIn("channel 2", errs["radio.rx_channels.1"])
        self.assertIn("50 kHz", errs["radio.rx_channels.1"])
        self.assertIn("same frequency as channel 1", errs["radio.rx_channels.2"])
        errs, _ = self._errors(profile="rak2287_433", rx_channels=self._rows((433.9, True), (433.9, True)))
        self.assertIn("same frequency as channel 2", errs["radio.rx_channels.1"])

    def test_exactly_125_khz_apart_is_allowed(self):
        errs, _ = self._errors(profile="rak2287_433", rx_channels=self._rows((433.9, True)))
        self.assertEqual(errs, {})
        with self.assertRaises(RadioError):
            channel_plan(settings(rx_extra_mhz=[433.85]), hardware.PROFILES["rak2287_433"])

    def test_ticked_without_frequency(self):
        errs, rd = self._errors(profile="rak2287_433", rx_channels=self._rows((None, True)))
        self.assertIn("enter a frequency", errs["radio.rx_channels.0"])
        self.assertEqual(radio_extra(rd), [])

    def test_unusable_values_rejected(self):
        for bad in ("nan", "inf", "x"):
            errs, _ = self._errors(profile="rak2287_433", rx_channels=self._rows((bad, True)))
            self.assertIn("radio.rx_channels.0", errs, bad)
        errs, _ = self._errors(profile="rak2287_433", rx_extra_mhz=[433.9] * 8)
        self.assertIn("radio.rx_extra_mhz", errs)

    def test_suggested_channels_start_unticked(self):
        rows = config.DEFAULTS["radio"]["rx_channels"]
        self.assertEqual(rows[:2], [{"mhz": 433.575, "on": False}, {"mhz": 433.375, "on": False}])
        self.assertEqual(rows[2:], [{"mhz": None, "on": False}] * 5)
        errs, rd = self._errors(profile="rak2287_433")
        self.assertEqual(errs, {})
        self.assertEqual(radio_extra(rd), [])                        # nothing listened to until ticked
        for ticked in ((True, True), (True, False)):
            cfg_rows = [dict(r, on=on) for r, on in zip(rows, ticked + (False,) * 5)]
            errs, rd = self._errors(profile="rak2287_433", rx_channels=cfg_rows)
            self.assertEqual(errs, {}, ticked)

    def test_old_list_moves_into_the_rows(self):
        errs, rd = self._errors(profile="rak2287_433", rx_extra_mhz=[433.9, 434.2])
        self.assertEqual(errs, {})
        self.assertEqual(rd["rx_extra_mhz"], [])
        self.assertEqual(rd["rx_channels"][:3], [{"mhz": 433.9, "on": True}, {"mhz": 434.2, "on": True},
                                                 {"mhz": None, "on": False}])
        errs, rd = self._errors(profile="rak2287_433", rx_extra_mhz="433.9, 434.2")
        self.assertEqual(radio_extra(rd), [433.9, 434.2])

    def test_other_boards_are_never_blocked(self):
        for left_over in (self._rows((433.9, True)), self._rows(("nan", True)), "junk", 5, [{"on": True}]):
            errs, rd = self._errors(profile="meshadv_m33s", freq_mhz=439.9125, rx_channels=left_over)
            self.assertEqual(errs, {}, left_over)
            self.assertEqual(len(rd["rx_channels"]), 7)
        for left_over in ([433.9], ["nan"], "junk", 5):
            errs, _ = self._errors(profile="meshadv_m33s", freq_mhz=439.9125, rx_extra_mhz=left_over)
            self.assertEqual(errs, {}, left_over)

    def test_sf5_and_sf6_only_on_the_concentrator(self):
        for sf in (5, 6):
            self.assertNotIn("radio.sf", self._errors(profile="rak2287_433", sf=sf)[0])
            self.assertIn("concentrator", self._errors(profile="meshadv_m33s", sf=sf)[0]["radio.sf"])
        self.assertIn("radio.sf", self._errors(profile="rak2287_433", sf=4)[0])
        self.assertNotIn("radio.sf", self._errors(profile="meshadv_m33s", sf=7)[0])

    def test_wide_bandwidth_does_not_check_unused_channels(self):
        errs, _ = self._errors(profile="rak2287_433", bw_khz=250, rx_channels=self._rows((433.0, True)))
        self.assertEqual(errs, {})


def radio_extra(rd):
    return config.radio_settings({"radio": rd})[1]["rx_extra_mhz"]


class PowerAndBandwidthTest(unittest.TestCase):
    prof = hardware.PROFILES["rak2287_433"]

    def test_only_table_levels(self):
        for asked, sent in ((-20, -6), (2, 0), (19, 16), (20, 20), (22, 20), (24, 23), (40, 27)):
            self.assertEqual(hardware.chip_power(asked, self.prof), sent, asked)

    def test_other_boards_keep_1_db_steps(self):
        prof = hardware.PROFILES["meshadv_m30s"]
        self.assertIsNone(hardware.power_levels(prof))
        self.assertEqual(hardware.chip_power(27, prof), 17)         # from the measured curve (chip 17 is about 27.0)

    def test_status_shows_the_level_sent(self):
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            self.assertEqual(st.change_settings({"radio": {"profile": "rak2287_433", "power_dbm": 22}}), {})
            s = st.status()
            self.assertEqual(s["radio"]["antenna_dbm"], 20)

    def test_62_5_khz_refused_for_the_concentrator_only(self):
        for profile, refused in (("rak2287_433", True), ("meshadv_m33s", False)):
            cfg = copy.deepcopy(config.DEFAULTS)
            cfg["radio"].update(profile=profile, bw_khz=62.5)
            self.assertEqual("radio.bw_khz" in config.check(cfg), refused, profile)
        with self.assertRaises(RadioError):
            channel_plan(settings(bw_khz=62.5), self.prof)


class HatAndModuleTest(unittest.TestCase):
    def test_saved_names_still_mean_the_same_boards(self):
        rak, nebra = hardware.PROFILES["rak2287_433"], hardware.PROFILES["nebra_e106_433"]
        self.assertEqual((rak["spi_bus"], rak["spi_dev"], rak["reset"], rak["power_en"], rak["max_chip_dbm"]),
                         (0, 0, 17, -1, 27))
        self.assertEqual((nebra["spi_bus"], nebra["spi_dev"], nebra["reset"], nebra["power_en"],
                          nebra["max_chip_dbm"]), (1, 2, 38, -1, 24))

    def test_every_pairing_exists_once(self):
        pairs = [(p["hat"], p["module"]) for p in hardware.PROFILES.values() if p.get("hat")]
        want = [(h, m) for h in hardware.CONCENTRATOR_HATS for m in hardware.CONCENTRATOR_MODULES]
        want += [("meshadv", "e22_m33s"), ("meshadv", "e22_m30s")]
        self.assertEqual(sorted(pairs), sorted(want))
        self.assertEqual(len([p for p in hardware.PROFILES.values() if p.get("tried")]), 2)

    def test_board_and_module_names_are_not_mixed(self):
        modules = {**hardware.LORA_MODULES, **hardware.CONCENTRATOR_MODULES}
        for hat in {**hardware.LORA_HATS, **hardware.CONCENTRATOR_HATS}.values():
            for word in ("E22", "E106", "RAK2287", "RAK5146", "WM1302", "LR1302", "dBm", "MHz"):
                self.assertNotIn(word, hat["label"])
        for mod in modules.values():
            for word in ("HAT", "board", "dBm", "MeshAdv", "Nebra"):
                self.assertNotIn(word, mod["label"])

    def test_meshadv_modules_keep_their_power_limits(self):
        m33, m30 = hardware.PROFILES["meshadv_m33s"], hardware.PROFILES["meshadv_m30s"]
        self.assertEqual((m33["pa_gain_db"], m33["max_chip_dbm"]), (13, 22))
        self.assertEqual((m30["pa_gain_db"], m30["max_chip_dbm"]), (8, 22))
        first = next(k for k, p in hardware.PROFILES.items() if p.get("hat") == "meshadv")
        self.assertEqual(first, "meshadv_m33s")      # what a newly picked MeshAdv starts with

    def test_hat_gives_the_pins_and_module_the_power(self):
        for p in hardware.PROFILES.values():
            if hardware.is_concentrator(p):
                hat, mod = hardware.CONCENTRATOR_HATS[p["hat"]], hardware.CONCENTRATOR_MODULES[p["module"]]
                self.assertEqual((p["reset"], p["power_en"]), (hat["reset"], -1))
                self.assertEqual((p["tx_lut"], p["max_chip_dbm"]), (mod["tx_lut"], mod["max_chip_dbm"]))
                self.assertEqual(max(r[0] for r in p["tx_lut"]), p["max_chip_dbm"])

    def test_setup_page_refuses_the_nebra_on_another_pi(self):
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"))
            pick = {"radio": {"profile": "nebra_e106_433"}}
            with mock.patch.object(hardware, "pi_model", return_value="Raspberry Pi 4 Model B Rev 1.4"):
                self.assertIn("only for the Nebra miner", st.change_settings(pick)["radio.profile"])
                self.assertEqual(st.settings()["radio"]["profile"], hardware.DEFAULT_PROFILE)
            with mock.patch.object(hardware, "pi_model", return_value="Raspberry Pi Compute Module 3 Rev 1.0"):
                self.assertEqual(st.change_settings(pick), {})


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
        for name in ("FAKE_CONC_FAIL", "FAKE_CONC_CRASH", "FAKE_CONC_BADLINES"):
            os.environ.pop(name, None)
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

    def _begin_as(self, profile, model):
        self.radio = SX1302(dict(hardware.PROFILES[profile], helper=FAKE), gpio=self.gpio)
        with mock.patch.object(hardware, "pi_model", return_value=model):
            self.radio.begin(settings())
        return open(self.args).read().split()

    def test_nebra_e106_pins_and_power_limit(self):
        args = self._begin_as("nebra_e106_433", "Raspberry Pi Compute Module 3 Plus Rev 1.0")
        self.assertEqual(self.gpio.writes, [(38, 0), (38, 1), (38, 0)])
        self.assertEqual(args[args.index("--spi") + 1], "/dev/spidev1.2")
        rows = [r.split(":") for r in args[args.index("--lut") + 1].split(",")]
        self.assertEqual(max(int(r[2]) for r in rows), 19)           # nothing above what was measured
        self.assertEqual(len(rows), 16)                              # the radio library's limit
        for asked, sent in ((27, 24), (14, 14), (9, 0), (-20, 0)):
            self.assertEqual(hardware.chip_power(asked, self.radio.p), sent, asked)
        self.assertEqual(self.radio.transmit(b"<\xff\x01hello", chip_dbm=14), 1.234)

    def test_nebra_choice_touches_no_pin_on_another_pi(self):
        """GPIO 38 is a WiFi line on ordinary Pis."""
        for model in ("Raspberry Pi 3 Model B Rev 1.2", "Raspberry Pi 4 Model B Rev 1.4",
                      "Raspberry Pi Compute Module 4 Rev 1.0", "Raspberry Pi 5 Model B Rev 1.0", ""):
            for profile in ("nebra_e106_433", "nebra_outdoor1+rak2287_433"):
                with self.assertRaises(RadioError) as cm:
                    self._begin_as(profile, model)
                self.assertIn("only for the Nebra miner", str(cm.exception), model)
                self.assertEqual(self.gpio.writes, [], model)
                self.assertFalse(os.path.exists(self.args), model)   # the radio program wasn't started

    def test_other_hats_start_on_any_pi(self):
        for profile, pin in (("rak2287_433", 17), ("rak_hat+e106_433", 17), ("seeed_wm1302+rak2287_433", 17),
                             ("elecrow_lr1302+e106_433", 17), ("nebra_hat+e106_433", 22)):
            self.gpio.writes.clear()
            args = self._begin_as(profile, "Raspberry Pi 4 Model B Rev 1.4")
            self.radio.close()
            self.assertEqual(self.gpio.writes, [(pin, 0), (pin, 1), (pin, 0)], profile)
            self.assertEqual(args[args.index("--spi") + 1], "/dev/spidev0.0", profile)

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

    def test_transmit_on_another_channel(self):
        self.radio.begin(settings())
        self.assertEqual(self.radio.transmit(b"<\xff\x01hello", freq_mhz=433.575), 1.234)
        with self.assertRaises(RadioError) as cm:
            self.radio.transmit(b"<\xff\x01hello", freq_mhz=435.0)
        self.assertIn("outside what this board can send on", str(cm.exception))

    def test_sf5_and_sf6_get_a_12_symbol_preamble(self):
        self.radio.begin(settings())
        lines = []
        real = self.radio.proc.stdin

        class Tap:
            def write(self, text):
                lines.append(text)
                return real.write(text)

            def flush(self):
                return real.flush()
        self.radio.proc.stdin = Tap()
        for sf, want in ((5, "12"), (6, "12"), (7, "8"), (12, "8")):
            self.radio.transmit(b"<\xff\x01hello", sf=sf)
            self.assertEqual(lines[-1].split()[6], want, sf)
        self.radio.proc.stdin = real

    def test_out_of_band(self):
        with self.assertRaises(RadioError):
            self.radio.begin(settings(freq_mhz=439.0))

    def test_start_failure_reported(self):
        os.environ["FAKE_CONC_FAIL"] = "1"
        with mock.patch("os.path.exists", return_value=True), self.assertLogs("sx1302", "WARNING") as logs:
            with self.assertRaises(RadioError) as cm:
                self.radio.begin(settings())
        self.assertIn("No answer from the gateway module", str(cm.exception))
        self.assertIn("could not start", logs.output[-1])             # the details are in the log

    def test_start_failure_without_spi_says_so(self):
        os.environ["FAKE_CONC_FAIL"] = "1"
        with mock.patch("os.path.exists", return_value=False), self.assertRaises(RadioError) as cm:
            self.radio.begin(settings())
        self.assertIn("SPI isn't on yet", str(cm.exception))

    def test_exit_without_a_reason_is_reported_at_once(self):
        os.environ["FAKE_CONC_CRASH"] = "1"
        started = time.monotonic()
        with mock.patch("os.path.exists", return_value=True), self.assertLogs("sx1302", "WARNING") as logs:
            with self.assertRaises(RadioError) as cm:
                self.radio.begin(settings())
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("No answer from the gateway module", str(cm.exception))
        self.assertIn("exited with code 3", logs.output[-1])
        self.assertIn("something broke in the HAL", logs.output[-1])

    def test_restart_is_not_upset_by_the_old_run(self):
        for _ in range(5):
            self.radio.close()
            self.radio.gpio = self.gpio                              # close() lets go of the pins
            self.radio.begin(settings())
        self.assertEqual(len(self._poll(3)), 3)

    def test_bad_lines_do_not_stop_reception_and_hal_errors_are_logged(self):
        os.environ["FAKE_CONC_BADLINES"] = "1"
        with self.assertLogs("sx1302", level="WARNING") as logs:
            self.radio.begin(settings())
            got = self._poll(3)
            time.sleep(0.3)
        self.assertEqual([g[4]["sf"] for g in got], [12, 7, 9])
        self.assertEqual(sum("unreadable line" in m for m in logs.output), 3)
        self.assertEqual(sum("hal: ERROR: SPI read failed" in m for m in logs.output), 1)   # not five

    def test_lost_output_raises_on_poll(self):
        self.radio.begin(settings())
        self._poll(3)
        real = self.radio._threads[0]
        self.radio._threads[0] = threading.Thread(target=lambda: None)   # a reader that has ended
        with self.assertRaises(RadioError):
            self.radio.poll()
        self.radio._threads[0] = real

    def test_stopped_program_raises_on_poll(self):
        self.radio.begin(settings())
        self._poll(3)
        self.radio.proc.stdin.write("QUIT\n")
        self.radio.proc.stdin.flush()
        self.radio.proc.wait(timeout=3)
        with self.assertRaises(RadioError):
            self.radio.poll()


class NoiseFloorTest(unittest.TestCase):
    def test_the_page_is_told_the_concentrator_has_no_noise_reading(self):
        from lora_aprs_pi.sim_radio import SimRadio
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            st.radio = SimRadio()
            self.assertTrue(st.status()["radio"]["measures_noise"])
            st.radio = SX1302(dict(hardware.PROFILES["rak2287_433"], helper=FAKE), gpio=FakeGpio())
            self.assertFalse(st.status()["radio"]["measures_noise"])


class StationHeardTest(unittest.TestCase):
    def test_sf_recorded_with_packet(self):
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            frame = b"<\xff\x01N0TEST-11>APLRT1,WIDE1-1:!3704.20N/12133.80WO Balloon"
            st._received(frame, -118.5, -14.25, -312, {"sf": 12, "bw_khz": 125, "cr": 5, "freq_mhz": 433.775})
            entry = st.heard_since(0)[0]
            self.assertEqual((entry["sf"], entry["freq_mhz"]), (12, 433.775))

    def test_channel_number_with_packet(self):
        from lora_aprs_pi.station import Station
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            rows = [{"mhz": 433.9, "on": True}, {"mhz": 434.2, "on": False}, {"mhz": 434.4, "on": True}]
            rows += [{"mhz": None, "on": False}] * 4
            self.assertEqual(st.change_settings({"radio": {"profile": "rak2287_433", "rx_channels": rows}}), {})
            frame = b"<\xff\x01N0TEST-11>APLRT1,WIDE1-1:!3704.20N/12133.80WO Balloon"
            for mhz, want in ((433.775, 1), (433.9, 2), (434.4, 4), (434.2, None), (433.5, None)):
                st._received(frame, -100.0, 5.0, 0, {"sf": 9, "bw_khz": 125, "cr": 5, "freq_mhz": mhz})
                self.assertEqual(st.heard_since(0)[0].get("channel"), want, mhz)

    def test_channel_number_with_wide_bandwidth(self):
        rd = dict(config.DEFAULTS["radio"], bw_khz=250, rx_channels=[{"mhz": 433.9, "on": True}] + [{}] * 6)
        self.assertEqual(config.channel_number(rd, 433.775), 1)
        self.assertIsNone(config.channel_number(rd, 433.9))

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

    def _channel_station(self, d):
        st = self._digi_station(d)
        rows = [{"mhz": 433.575, "on": True}, {"mhz": 433.375, "on": True}] + [{"mhz": None, "on": False}] * 5
        self.assertEqual(st.change_settings({"radio": {"profile": "rak2287_433", "rx_channels": rows}}), {})
        st.radio = type(st.radio)()
        st.radio.begin({"freq_mhz": 433.775, "sf": 12, "bw_khz": 125, "cr": 5, "preamble": 8, "chip_dbm": 20})
        return st

    def test_repeat_on_the_channel_heard(self):
        frame = b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:!3711.55N/12129.43W>Car"
        with tempfile.TemporaryDirectory() as d:
            st = self._channel_station(d)
            for mhz in (433.775, 433.575, 433.375):
                st._received(frame, -90.0, 8.5, 120, {"sf": 7, "bw_khz": 125, "cr": 5, "freq_mhz": mhz})
            self.assertEqual(len(st.digi_jobs), 3)                   # once per channel, not once in all
            for job in st.digi_jobs:
                job["due"] = 0
            st._run_digi_jobs()
            self.assertEqual(st.radio.sent_freq, [433.775, 433.575, 433.375])
            tx = [e for e in st.heard_since(0) if e["dir"] == "tx"]
            self.assertEqual(sorted(e.get("channel") or 1 for e in tx), [1, 2, 3])
            self.assertEqual(sorted(e["freq_mhz"] for e in tx if e.get("channel")), [433.375, 433.575])

    def test_same_packet_twice_on_one_channel_is_repeated_once(self):
        frame = b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:!3711.55N/12129.43W>Car"
        with tempfile.TemporaryDirectory() as d:
            st = self._channel_station(d)
            for _ in range(2):
                st._received(frame, -90.0, 8.5, 120, {"sf": 7, "bw_khz": 125, "cr": 5, "freq_mhz": 433.575})
            self.assertEqual(len(st.digi_jobs), 1)

    def test_repeat_without_heard_sf_uses_setting(self):
        with tempfile.TemporaryDirectory() as d:
            st = self._digi_station(d)
            st._received(b"<\xff\x01N0TEST-9>APLRT1,WIDE1-1:!3711.55N/12129.43W[Hiker", -100.0, 1.0, 0)
            st.digi_jobs[0]["due"] = 0
            st._run_digi_jobs()
            self.assertEqual(st.radio.sent_sf, [12])


if __name__ == "__main__":
    unittest.main()
