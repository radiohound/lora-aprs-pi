"""Packets, frames, settings and the station loop, using the simulated radio."""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

from lora_aprs_pi import aprs, config, frames, gps, hardware
from lora_aprs_pi.station import Station
from lora_aprs_pi.sx126x import RadioError


class TestFrames(unittest.TestCase):
    PKT = b"N0CALL-7>APLPIK,WIDE1-1:!3704.20N/12133.80W>trail test"

    def test_round_trip(self):
        frame = frames.encode(self.PKT)
        self.assertEqual(frame[:3], b"<\xff\x01")
        self.assertEqual(frames.decode(frame)["text"], self.PKT)

    def test_too_long_not_sent(self):
        with self.assertRaises(ValueError):
            frames.encode(self.PKT + b"x" * 250)

    def test_unknown_frame_never_shown_as_text(self):
        for kind in (b"\x02", b"\x81"):
            got = frames.decode(b"<\xff" + kind + b"N0CALL>APRS:>text")
            self.assertEqual((got["format"], got["text"]), ("unknown", None))


class TestAprs(unittest.TestCase):
    def test_position_format(self):
        info = aprs.position_info(37.07, -121.563, "/[", "Hiker", 1820)
        self.assertEqual(info, "!3704.20N/12133.78W[Hiker /A=001820")

    def test_minutes_never_round_to_60(self):
        self.assertTrue(aprs.position_info(36.99999999, -121.0, "/-").startswith("!3700.00N"))

    def test_southern_and_eastern(self):
        self.assertEqual(aprs.position_info(-33.5, 151.25, "/-")[:19], "!3330.00S/15115.00E")

    def test_parse_uncompressed(self):
        p = aprs.parse(b"N0CALL-9>APLRT1,WIDE1-1:!3711.55N/12129.43W[Hiker /A=001820")
        self.assertEqual((p["source"], p["path"], p["symbol"]), ("N0CALL-9", "WIDE1-1", "/["))
        self.assertAlmostEqual(p["lat"], 37.19250, places=4)
        self.assertAlmostEqual(p["lon"], -121.49050, places=4)
        self.assertEqual(p["altitude_ft"], 1820)

    def test_parse_compressed(self):
        p = aprs.parse(b"N0CALL>APZ:!/5L!!<*e7>7P[")      # spec example: 49.5N 72.75W
        self.assertAlmostEqual(p["lat"], 49.5, places=2)
        self.assertAlmostEqual(p["lon"], -72.75, places=2)

    def test_parse_with_timestamp(self):
        p = aprs.parse(b"N0CALL>APZ:@092345z3704.20N/12133.80W-home")
        self.assertAlmostEqual(p["lat"], 37.07, places=3)

    def test_not_a_packet(self):
        self.assertIsNone(aprs.parse(b"hello world"))

    def test_distance(self):
        self.assertAlmostEqual(aprs.distance_km(37.0, -121.5, 38.0, -121.5), 111.2, places=1)


class TestConfig(unittest.TestCase):
    def test_defaults_check_clean_except_callsign_stays_valid(self):
        self.assertEqual(config.check(config.load("/nonexistent")), {})

    def test_bad_values_reported(self):
        cfg = config.load("/nonexistent")
        new, errs = config.update(cfg, {"station": {"callsign": "not a call"},
                                        "beacon": {"path": "WIDE3-5", "latitude": "95"},
                                        "radio": {"sf": 13}})
        for key in ("station.callsign", "beacon.path", "beacon.latitude", "radio.sf"):
            self.assertIn(key, errs)

    def test_callsign_tidied(self):
        cfg, errs = config.update(config.load("/nonexistent"), {"station": {"callsign": " k6atv-12 "}})
        self.assertEqual((errs, cfg["station"]["callsign"]), ({}, "K6ATV-12"))

    def test_passwords_never_shown(self):
        cfg = config.load("/nonexistent")
        cfg["web"]["password"] = "secret"
        pub = config.public(cfg)
        self.assertEqual((pub["web"]["password"], pub["web"]["password_set"]), ("", True))
        self.assertEqual(pub["wifi"]["hotspot_password"], "")


class TestGps(unittest.TestCase):
    def test_rmc_and_gga(self):
        fix = {"valid": False, "lat": None, "lon": None, "alt_m": None, "sats": 0, "time": 0}
        self.assertTrue(gps.parse("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A", fix))
        self.assertTrue(fix["valid"])
        self.assertAlmostEqual(fix["lat"], 48.1173, places=4)
        self.assertAlmostEqual(fix["lon"], 11.5167, places=4)
        self.assertTrue(gps.parse("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47", fix))
        self.assertEqual((fix["sats"], fix["alt_m"]), (8, 545.4))

    def test_bad_checksum_ignored(self):
        fix = {"valid": False}
        self.assertFalse(gps.parse("$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*00", fix))


def nmea(body):
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return ("$%s*%02X\r\n" % (body, cs)).encode()


class TestGpsSteps(unittest.TestCase):
    """Connected, receiving, position: each step is told apart, using a pretend serial port."""

    def setUp(self):
        import pty
        self.master, slave = pty.openpty()
        self.path = os.ttyname(slave)
        self.slave = slave
        self.old_stale = gps.STALE_S
        gps.STALE_S = 0.6
        self.g = gps.Gps(self.path, 9600)

    def tearDown(self):
        self.g.stop()
        gps.STALE_S = self.old_stale
        os.close(self.master)
        os.close(self.slave)

    def state_becomes(self, want, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            if self.g.fix()["state"] == want:
                return True
            time.sleep(0.05)
        self.fail("GPS state stayed %r, wanted %r" % (self.g.fix()["state"], want))

    def test_steps(self):
        self.state_becomes("no data")
        os.write(self.master, b"\x8f\x13garbage at the wrong baud\x00\xff\n" * 3)
        self.state_becomes("garbled")
        os.write(self.master, nmea("GPGSV,2,1,07,01,40,083,,02,17,308,,") + nmea("GLGSV,1,1,02,65,40,083,,66,17,308,,")
                 + nmea("GPRMC,123519,V,,,,,,,230394,,"))
        self.state_becomes("no fix")
        self.assertEqual(self.g.fix()["in_view"], 9)
        os.write(self.master, nmea("GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,")
                 + nmea("GPGSA,A,3,04,05,,09,12,,,24,,,,,2.5,1.3,2.1")
                 + nmea("GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W"))
        self.state_becomes("good fix")
        f = self.g.fix()
        self.assertEqual((f["sats"], f["hdop"], f["fix_type"], f["fresh"]), (8, 0.9, 3, True))
        os.write(self.master, nmea("GPGSA,A,2,04,05,,09,,,,,,,,,2.5,1.3,2.1"))
        self.state_becomes("rough fix")
        self.state_becomes("no data")             # it stops sending

    def test_missing_device(self):
        g = gps.Gps("/dev/ttyNOPE9", 9600)
        try:
            time.sleep(0.3)
            f = g.fix()
            self.assertEqual(f["state"], "not connected")
            self.assertIn("No such file", g.error)
        finally:
            g.stop()


class TestStation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.json")
        self.st = Station(self.path, simulate=True)
        self.st.start()

    def tearDown(self):
        self.st.stop()
        self.dir.cleanup()

    def _setup_beacon(self, **beacon):
        bc = {"enabled": True, "latitude": 37.02, "longitude": -121.6, "format": "standard"}
        bc.update(beacon)
        errs = self.st.change_settings({"station": {"callsign": "K6ATV-10"}, "beacon": bc})
        self.assertEqual(errs, {})
        self.st.radio_dirty = False

    def test_serial_ports_offered_once_each(self):
        def ports(there, serial0):
            with mock.patch("glob.glob", return_value=[]), \
                    mock.patch("lora_aprs_pi.gps.os.path.exists", side_effect=lambda p: p in there), \
                    mock.patch("lora_aprs_pi.gps.os.path.realpath", return_value=serial0):
                return gps.serial_ports()
        both = ["/dev/serial0", "/dev/ttyS0"]
        self.assertEqual(ports(both, "/dev/ttyAMA0"), both)                      # a Nebra with uart1 turned on
        self.assertEqual(ports(both, "/dev/ttyS0"), ["/dev/serial0"])            # a Pi 4: the same port twice
        self.assertEqual(ports(["/dev/serial0"], "/dev/ttyAMA0"), ["/dev/serial0"])

    def test_result_shown_is_always_the_saved_boards(self):
        self.wait_for(lambda: self.st.status()["radio"]["state"] == "ok")
        self.st.stop()                                               # drive it by hand from here
        self.st.radio_dirty = False
        self.assertEqual(self.st.change_settings({"radio": {"profile": "meshadv_m30s"}}), {})
        r = self.st.status()["radio"]
        self.assertEqual((r["state"], r["profile"]), ("starting", "meshadv_m30s"))     # not the old board's "ok"
        self.st._open_radio()                                        # settings changed again while it was starting
        self.assertEqual(self.st.status()["radio"]["state"], "starting")
        self.st._radio_failed("from the old board")
        self.assertEqual((self.st.radio_state, self.st.radio_error), ("starting", None))
        self.st.radio_dirty = False
        self.st._radio_failed("from the new board")
        self.assertEqual((self.st.radio_state, self.st.radio_error), ("error", "from the new board"))

    def test_other_settings_do_not_restart_the_radio_result(self):
        self.wait_for(lambda: self.st.status()["radio"]["state"] == "ok")
        self.assertEqual(self.st.change_settings({"beacon": {"comment": "x"}}), {})
        self.assertEqual(self.st.status()["radio"]["state"], "ok")

    def test_nebra_outdoor_refuses_every_other_board(self):
        nebra = mock.patch.object(hardware, "is_nebra_outdoor", return_value=True)
        model = mock.patch.object(hardware, "pi_model", return_value="Raspberry Pi Compute Module 3 Rev 1.0")
        with nebra, model:
            for name, prof in hardware.PROFILES.items():
                wrong = hardware.wrong_pi(hardware.resolve({"profile": name, "custom": {"cs": 21}}))
                self.assertEqual(wrong is None, prof.get("hat") == "nebra_outdoor1", name)
            for hats in (hardware.LORA_HATS, hardware.CONCENTRATOR_HATS):
                for name, hat in hats.items():
                    self.assertEqual(hardware.wrong_pi(hat) is None, name == "nebra_outdoor1", name)
            free = {"cs": 8, "reset": 5, "irq": 6, "busy": 4, "tx_en": -1, "rx_en": 12}      # none of the slot's pins
            self.assertIsNone(hardware.wrong_pi(hardware.resolve({"profile": "custom", "custom": free})))
            self.st.stop()
            self.st.simulate = False
            with mock.patch("lora_aprs_pi.sx126x.SX126x") as driver, self.assertRaises(RadioError) as cm:
                self.st._open_radio()                                # what a new install is set to
            driver.assert_not_called()                               # so no pin was touched
            self.assertIn("Nebra Outdoor Gen 1 miner", str(cm.exception))
            errs = self.st.change_settings({"radio": {"profile": "rak2287_433"}})
            self.assertIn("gateway module", errs["radio.profile"])
            self.assertEqual(self.st.change_settings({"radio": {"profile": "nebra_e106_433"}}), {})

    def test_other_pis_are_not_taken_for_a_nebra(self):
        for model, spi, want in (("Raspberry Pi 4 Model B Rev 1.4", True, False), ("", True, False),
                                 ("Raspberry Pi Compute Module 3 Rev 1.0", False, False),
                                 ("Raspberry Pi Compute Module 3 Plus Rev 1.0", True, True)):
            with mock.patch.object(hardware, "pi_model", return_value=model), \
                    mock.patch("lora_aprs_pi.hardware.os.path.exists", return_value=spi):
                self.assertEqual(hardware.is_nebra_outdoor(), want, model)

    def test_comment_every_n_beacons(self):
        self._setup_beacon(comment="Hill digi", comment_every=3)
        self.wait_for(lambda: self.st.radio is not None)
        sent = []
        for _ in range(7):
            self.st._beacon(manual=True)
            sent.append(self.st.last_beacon["text"])
        with_comment = ["Hill digi" in t for t in sent]
        self.assertEqual(with_comment, [True, False, False, True, False, False, True])

    def test_status_message_over_the_air_and_to_aprsis(self):
        class FakeIs:
            state, logins = "connected", 0
            def __init__(self): self.lines = []
            def send(self, line): self.lines.append(line)
            def stop(self): pass
            def status(self): return {"state": "connected"}
        self._setup_beacon(status_text="Hill  digi + iGate", status_every_h=6)
        self.wait_for(lambda: self.st.radio is not None)
        self.st.aprsis = FakeIs()
        self.st.aprs_status_due = 0
        self.assertTrue(self.wait_for(lambda: self.st.last_status is not None))
        self.assertEqual(self.st.last_status["text"], "Hill digi + iGate")        # spaces tidied
        self.assertIn("K6ATV-10>APLPIK,TCPIP*:>Hill digi + iGate", self.st.aprsis.lines)
        sent = [frames.decode(f)["text"] for f in self.st.radio.sent]
        self.assertTrue(any(t and t.endswith(b":>Hill digi + iGate") for t in sent))
        nxt = self.st.status()["beacon"]["status"]["next_in_s"]
        self.assertGreater(nxt, 5 * 3600)

    def test_status_text_rules(self):
        for bad in ("x" * 63, "a | b", "tilde ~"):
            errs = self.st.change_settings({"beacon": {"status_text": bad}})
            self.assertIn("beacon.status_text", errs)
        self.assertIn("beacon.comment_every", self.st.change_settings({"beacon": {"comment_every": 0}}))

    def test_position_goes_to_aprsis_soon_after_a_callsign_change_or_beacon_now(self):
        from lora_aprs_pi import station as station_mod
        self.st.is_position_due = time.time() + 3600            # as if the last one just went out
        errs = self.st.change_settings({"station": {"callsign": "K6ATV-10"},
                                        "igate": {"enabled": True, "server": "127.0.0.1", "port": 9}})
        self.assertEqual(errs, {})
        self.assertLessEqual(self.st.is_position_due, time.time() + station_mod.APRSIS_SOON_S + 1)
        self.st.is_position_due = time.time() + 3600
        self.st.beacon_now()
        self.assertLessEqual(self.st.is_position_due, time.time() + station_mod.APRSIS_SOON_S + 1)

    def wait_for(self, cond, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_radio_comes_up(self):
        self.assertTrue(self.wait_for(lambda: self.st.status()["radio"]["state"] == "ok"))

    def test_no_beacon_without_callsign(self):
        self.st.beacon_now()
        self.assertTrue(self.wait_for(lambda: self.st.beacon_note is not None))
        self.assertIn("callsign", self.st.beacon_note)
        self.assertEqual(self.st.radio.sent, [])

    def test_settings_saved_and_beacon_sent(self):
        errs = self.st.change_settings({"station": {"callsign": "N0TST-3"},
                                        "beacon": {"latitude": 37.07, "longitude": -121.56}})
        self.assertEqual(errs, {})
        with open(self.path) as f:
            self.assertEqual(json.load(f)["station"]["callsign"], "N0TST-3")
        self.assertTrue(self.wait_for(lambda: self.st.status()["radio"]["state"] == "ok"))
        self.st.beacon_now()
        self.assertTrue(self.wait_for(lambda: self.st.radio and self.st.radio.sent))
        frame = self.st.radio.sent[0]
        got = frames.decode(frame)
        self.assertEqual(got["format"], "standard")
        self.assertTrue(got["text"].startswith(b"N0TST-3>APLPIK,WIDE1-1:!3704.20N/12133.60W"))
        self.assertEqual(self.st.heard_since(0)[0]["dir"], "tx")

    def test_settings_from_an_older_version_still_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump({"station": {"callsign": "N0TST-3"},
                           "beacon": {"enabled": True, "latitude": 37.07, "longitude": -121.56,
                                      "format": "old", "auto_reduce_power": True, "interval_min": 20}}, f)
            cfg = config.load(path)
            self.assertEqual((cfg["station"]["callsign"], cfg["beacon"]["interval_min"]), ("N0TST-3", 20))
            self.assertEqual(cfg["beacon"]["format"], "standard")      # an unknown format never sends LACF
            self.assertTrue(cfg["beacon"]["auto_reduce_power"])           # a saved choice carries over
            self.assertEqual(cfg["digi"]["timing"], "standard")
            self.assertFalse(cfg["radio"]["listen_first"])
            self.assertEqual(config.check(cfg), {})

    def test_settings_from_the_2026_11_16_build_carry_over(self):
        saved = {"station": {"callsign": "N0TST-3"},
                 "beacon": {"enabled": True, "latitude": 37.07, "longitude": -121.56, "format": "lacf3", "auto_reduce_power": True,
                            "sb_turn_min_deg": 28, "sb_turn_slope": 240, "sb_heard_retry": False},
                 "digi": {"mode": "wide", "timing": "early"}}
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w") as f:
                json.dump(saved, f)
            cfg = config.load(path)
            self.assertEqual(config.check(cfg), {})
            self.assertTrue(cfg["radio"]["listen_first"])                 # that build always listened first
            self.assertTrue(cfg["beacon"]["sb_airtime_limits"])
            config.save(path, cfg)
            again = config.load(path)
        for section, values in saved.items():
            for key, value in values.items():
                self.assertEqual(again[section][key], value, f"{section}.{key}")

    def test_bad_settings_rejected_and_not_saved(self):
        errs = self.st.change_settings({"radio": {"freq_mhz": "abc"}})
        self.assertIn("radio.freq_mhz", errs)
        self.assertFalse(os.path.exists(self.path))

    def test_empty_password_keeps_old(self):
        self.st.change_settings({"web": {"password": "pw123"}})
        self.st.change_settings({"web": {"password": ""}})
        self.assertEqual(self.st.password(), "pw123")
        self.st.change_settings({"web": {"clear_password": True}})
        self.assertEqual(self.st.password(), "")

    def test_received_packets_listed(self):
        frame = frames.encode(b"N0TEST-7>APLRT1,WIDE1-1:!3704.20N/12133.80W>trail")
        self.st._received(frame, -101.0, -3.25)
        self.st._received(None, -125.0, -15.0)
        rx = [e for e in self.st.heard_since(0) if e["dir"] == "rx"]
        self.assertEqual(rx[1]["source"], "N0TEST-7")
        self.assertEqual(rx[1]["format"], "standard")
        self.assertIn("CRC", rx[0]["error"])


if __name__ == "__main__":
    unittest.main()
