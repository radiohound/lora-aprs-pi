"""The record behind the Stations pages: what counts as heard, what counts as "heard us",
the groups and tips built from it, keeping it across restarts, and the station hooks that feed it."""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from lora_aprs_pi import stationlog
from lora_aprs_pi.sim_radio import SimRadio
from lora_aprs_pi.station import Station
from lora_aprs_pi.web import serve

RADIO = {"sf": 12, "bw_khz": 125, "cr": 5}
HERE = (37.07, -121.56, None)


def packet(source, path="", info=">status", kind=None, rssi=-100.0, snr=2.0, dest="APLRT1", **extra):
    out = {"source": source, "dest": dest, "path": path, "info": info, "rssi": rssi, "snr": snr, "format": "standard",
           "type": kind or ("message" if info.startswith(":") else "position" if info.startswith("!") else "status"),
           "lat": None, "lon": None}
    out.update(extra)
    return out


class Book(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "stations.json")
        self.now = 1_000_000.0
        self.log = self.open()

    def open(self):
        return stationlog.StationLog(self.path, lambda: "N0ME-7", clock=lambda: self.now)

    def view(self, since=0):
        return {s["call"]: s for s in self.log.view(since, HERE, RADIO)}


class Paths(unittest.TestCase):
    def test_only_the_used_part_counts_and_aliases_are_not_stations(self):
        for path, want in (("", []), ("WIDE1-1", []), ("N0A*,WIDE2-1", [(0, "N0A")]), ("N0A,WIDE1*", [(0, "N0A")]),
                           ("N0A*,N0B*,WIDE2-1", [(0, "N0A"), (1, "N0B")]), ("WIDE1-1,N0B", []), ("TCPIP*", [])):
            self.assertEqual(stationlog.used_hops(path), want, path)

    def test_the_answer_to_the_signal_question(self):
        self.assertEqual(stationlog.signal_answer(" -95dBm / 6.00dB / 120Hz *ab*"), (-95, 6.0))
        self.assertEqual(stationlog.signal_answer("-131dBm / -14.25dB / -820Hz"), (-131, -14.25))
        self.assertIsNone(stationlog.signal_answer("see you at 5"))


class Groups(Book):
    def test_heard_directly_and_through_a_relay(self):
        self.log.packet(packet("N0FAR-1", path="N0HILL-1*", info="!3704.20N/12133.80W>car", lat=37.07, lon=-121.5633))
        got = self.view()
        self.assertEqual(got["N0FAR-1"]["group"], "relay")
        self.assertIsNone(got["N0FAR-1"]["you_hear"])
        self.assertEqual(got["N0HILL-1"]["group"], "you")                # its repeat is what we received
        self.assertEqual(got["N0HILL-1"]["you_hear"]["level"], 3)
        self.assertEqual(got["N0HILL-1"]["what"], "Digipeater")
        self.log.packet(packet("N0FAR-1", rssi=-135, snr=-18))
        got = self.view()
        self.assertEqual((got["N0FAR-1"]["group"], got["N0FAR-1"]["you_hear"]["level"]), ("you", 1))

    def test_our_own_and_nocall_are_not_listed(self):
        self.log.packet(packet("N0ME-7", path="N0ME-7*"))
        self.log.packet(packet("N0CALL"))
        self.assertEqual(self.view(), {})

    def test_the_period_drops_old_evidence(self):
        self.log.packet(packet("N0OLD-1"))
        self.now += 7200
        self.log.packet(packet("N0NEW-1"))
        self.assertEqual(list(self.view(since=self.now - 3600)), ["N0NEW-1"])
        self.assertEqual(sorted(self.view()), ["N0NEW-1", "N0OLD-1"])

    def test_capabilities_are_said_and_repeating_is_seen(self):
        cap = {"role": 5, "model": 0, "sf": 7, "bw": 1, "cr": 0, "power": 22, "frequency_id": 1}
        self.log.packet(packet("N0GATE-1", format="lacf3", lacf={"capabilities": cap}))
        d = self.log.detail("n0gate-1", HERE, RADIO)
        self.assertEqual(d["what"], "iGate and digipeater")
        rows = {name: (value, how) for name, value, how in d["can"]}
        self.assertEqual(rows["Repeats packets"], ("Yes", "says"))
        self.assertEqual(rows["Internet (APRS-IS)"], ("Yes", "says"))
        self.assertEqual(rows["Hears"], ("SF12, 125 kHz", "says"))
        self.assertEqual(rows["Power"], ("22 dBm", "says"))
        self.assertEqual(rows["Compact packets"], ("Yes", "heard"))
        self.assertEqual(rows["Voice"], (None, None))                     # not known is never "no"
        self.assertFalse(d["plain_only_so_far"])

    def test_a_plain_station_says_little(self):
        self.log.packet(packet("N0PLAIN-1", dest="APLRG1"))
        d = self.log.detail("N0PLAIN-1", HERE, RADIO)
        self.assertEqual([value for _, value, _ in d["can"]], [None] * 6)
        self.assertTrue(d["plain_only_so_far"])
        self.assertTrue(d["askable"])                                     # Ricardo's iGate, heard directly
        self.assertIsNone(d["hears_you"])


class WhoCanBeCalled(Book):
    def test_only_those_heard_without_a_relay_newest_first(self):
        self.log.packet(packet("N0OLD-1", rssi=-135, snr=-18))
        self.now += 60
        self.log.packet(packet("N0FAR-1", path="N0HILL-1*", info="!3704.20N/12133.80W>car", lat=37.07, lon=-121.5633))
        self.now += 60
        self.log.packet(packet("N0NEW-1", info="!3709.00N/12133.60W>car", lat=37.15, lon=-121.56))
        got = self.log.heard_direct(HERE, RADIO)
        self.assertEqual([s["call"] for s in got], ["N0NEW-1", "N0HILL-1", "N0OLD-1"])     # N0FAR-1 only came by relay
        self.assertEqual((got[0]["level"], got[0]["rssi"], got[0]["time"], got[2]["level"]), (3, -100, self.now, 1))
        self.assertEqual((got[1]["what"], got[1]["distance_km"]), ("Digipeater", None))
        self.assertGreater(got[0]["distance_km"], 5)


class HearsUs(Book):
    def beacon(self, info="!3704.20N/12133.60W-me", power_dbm=20):
        self.log.beacon_sent(info, power_dbm)
        return info

    def repeat(self, info, path="N0HILL-1*", **extra):
        self.log.packet(packet("N0ME-7", path=path, info=info, **extra))

    def test_a_repeat_counts_for_the_beacon_and_the_first_relay_only(self):
        info = self.beacon()
        self.repeat(info, path="N0HILL-1*,N0SECOND-1*")
        page = self.log.hears_us(HERE, RADIO)
        self.assertEqual([(r["call"], r["got"], r["of"], r["beacon"]) for r in page["stations"]], [("N0HILL-1", 1, 1, True)])
        self.assertEqual(page["stations"][0]["tags"], ["repeated you"])
        self.assertIsNone(page["stations"][0]["signal"])
        got = self.view()
        self.assertEqual(got["N0HILL-1"]["group"], "them")               # we received the second relay, not this one
        self.assertEqual(got["N0SECOND-1"]["group"], "you")
        self.assertEqual(got["N0SECOND-1"]["hears_you"], None)

    def test_of_the_last_beacons(self):
        for i in range(14):
            self.now += 900
            info = self.beacon(f"!beacon {i}")
            if i % 2:
                self.repeat(info)
        row = self.log.hears_us(HERE, RADIO)["stations"][0]
        self.assertEqual((row["got"], row["of"]), (6, 12))

    def test_a_late_repeat_counts_for_no_beacon(self):
        info = self.beacon()
        self.now += stationlog.BEACON_ECHO_S + 1
        self.repeat(info)
        page = self.log.hears_us(HERE, RADIO)
        self.assertEqual([(r["got"], r["beacon"]) for r in page["stations"]], [(0, False)])   # heard us since the beacon

    def test_a_report_gives_the_strength_and_allows_less_power(self):
        info = self.beacon(power_dbm=20)
        self.repeat(info, digi_report={"digi": "N0HILL-1", "rssi": -90, "snr": 8.0})
        page = self.log.hears_us(HERE, RADIO)
        self.assertEqual(page["stations"][0]["signal"]["level"], 3)
        self.assertIn("said so", page["stations"][0]["tags"])
        tip = self.log.advice(RADIO, 20, 10, 5)
        self.assertEqual(tip["power"]["dbm"], 10)                        # 47 dB to spare: down to the floor, no lower
        self.assertEqual(tip["cr"], {"now": 5, "weak": False, "roomy": True})

    def test_a_weak_report_asks_for_no_less_power(self):
        info = self.beacon()
        self.repeat(info, digi_report={"digi": "N0HILL-1", "rssi": -133, "snr": -18.0})    # 2 dB to spare
        tip = self.log.advice(RADIO, 20, 10, 5)
        self.assertIsNone(tip["power"])
        self.assertTrue(tip["cr"]["weak"])

    def test_the_weakest_report_sets_the_power(self):
        info = self.beacon()
        self.repeat(info, digi_report={"digi": "N0HILL-1", "rssi": -90, "snr": 8.0})
        self.log.report("N0GATE-1", -130, -8.0, 12, 125, "answer", 20)   # 12 dB to spare
        self.log.packet(packet("N0ME-7", path="N0MUTE-1*", info=info))   # repeats, says nothing
        self.assertIsNone(self.log.advice(RADIO, 20, 10, 5)["power"])    # 18 dBm would save only 2 dB: not worth a tip
        tip = self.log.advice(RADIO, 27, 10, 5)["power"]
        self.assertEqual((tip["dbm"], tip["call"], tip["count"], tip["silent"]), (18, "N0GATE-1", 2, True))

    def test_an_ack_counts_only_when_it_came_directly(self):
        self.log.acked("N0FRIEND-1", direct=False)
        self.assertEqual(self.log.hears_us(HERE, RADIO)["stations"], [])
        self.log.acked("N0FRIEND-1", direct=True)
        page = self.log.hears_us(HERE, RADIO)
        self.assertEqual([(r["call"], r["tags"]) for r in page["stations"]], [("N0FRIEND-1", ["answered you"])])
        self.assertEqual(page["earlier"], [])
        self.now += 60
        self.beacon()
        page = self.log.hears_us(HERE, RADIO)                              # that was before this beacon
        self.assertEqual(([r["call"] for r in page["stations"]], [r["call"] for r in page["earlier"]]), ([], ["N0FRIEND-1"]))


class Keeping(Book):
    def test_kept_across_a_restart(self):
        self.log.beacon_sent("!b", 20)
        self.log.packet(packet("N0ME-7", path="N0HILL-1*", info="!b"))
        self.log.flush(force=True)
        again = self.open()
        page = again.hears_us(HERE, RADIO)
        self.assertEqual([(r["call"], r["got"], r["beacon"]) for r in page["stations"]], [("N0HILL-1", 1, True)])

    def test_written_at_most_once_a_minute(self):
        self.log.packet(packet("N0ONE-1"))
        self.log.flush()
        self.log.packet(packet("N0TWO-1"))
        self.now += 10
        self.log.flush()
        with open(self.path) as f:
            self.assertEqual(list(json.load(f)["stations"]), ["N0ONE-1"])
        self.now += 60
        self.log.flush()
        with open(self.path) as f:
            self.assertEqual(sorted(json.load(f)["stations"]), ["N0ONE-1", "N0TWO-1"])

    def test_old_stations_are_dropped_and_the_table_is_bounded(self):
        self.log.packet(packet("N0GONE-1"))
        self.log.flush(force=True)
        self.now += stationlog.KEEP_S + 1
        self.assertEqual(self.open().stations, {})
        for i in range(stationlog.MAX_STATIONS + 5):
            self.now += 1
            self.log.packet(packet(f"N0A-{i}"))
        self.assertEqual(len(self.log.stations), stationlog.MAX_STATIONS)
        self.assertNotIn("N0A-0", self.log.stations)

    def test_a_damaged_file_is_not_fatal(self):
        with open(self.path, "w") as f:
            f.write("{nonsense")
        self.assertEqual(self.open().stations, {})


class InTheStation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = os.path.join(self.dir.name, "config.json")
        with open(path, "w") as f:
            json.dump({"station": {"callsign": "N0ME-7"}, "beacon": {"latitude": 37.07, "longitude": -121.56}}, f)
        self.st = Station(path, simulate=True)
        self.st.radio = SimRadio()
        self.st.radio.configure({"sf": 12, "bw_khz": 125, "cr": 5, "preamble": 8, "chip_dbm": 10, "freq_mhz": 433.775,
                                 "listen_first": False})

    def hear(self, tnc2, rssi=-100.0, snr=4.0):
        self.st._received(b"<\xff\x01" + tnc2, rssi, snr)

    def test_a_beacon_its_repeat_and_the_answers(self):
        self.st._beacon(manual=True)
        sent = self.st.radio.sent[-1][3:]
        head, _, info = sent.partition(b":")
        self.hear(b"N0ME-7>APLPIK,N0HILL-1*:" + info)
        page = self.st.hears_us_view()
        self.assertEqual([(r["call"], r["got"], r["of"]) for r in page["stations"]], [("N0HILL-1", 1, 1)])

        self.hear(b"N0GATE-1>APLRG1:>iGate here")
        self.st.radio_state = "ok"
        self.assertIsNone(self.st.ask_signal("n0gate-1"))
        self.assertIsNotNone(self.st.ask_signal("N0GATE-1"))             # already waiting to go
        self.st._ask_tick()
        self.assertEqual(self.st.radio.sent[-1][3:], b"N0ME-7>APLPIK::N0GATE-1 :?APRSSR")
        self.assertIsNotNone(self.st.ask_signal("N0GATE-1"))             # a moment ago
        self.hear(b"N0GATE-1>APLRG1::N0ME-7   : -104dBm / 5.00dB / 90Hz *xy*")
        d = self.st.station_view("N0GATE-1")
        self.assertEqual((d["hears_you"]["signal"]["rssi"], d["hears_you"]["signal"]["snr"]), (-104, 5.0))
        self.assertEqual(self.st.messenger.overview()["conversations"], [])   # it answered the button, not a message

    def test_an_answer_nobody_asked_for_here_stays_a_message(self):
        self.hear(b"N0GATE-1>APLRG1::N0ME-7   : -104dBm / 5.00dB / 90Hz *xy*")
        self.assertEqual(len(self.st.messenger.overview()["conversations"]), 1)
        self.assertEqual(self.st.station_view("N0GATE-1")["hears_you"]["signal"]["rssi"], -104)

    def test_acks_are_noted_and_still_reach_messages(self):
        msg, _ = self.st.messenger.send("N0PAL-1", "hello")
        self.hear(b"N0PAL-1>APLRT1::N0ME-7   :ack" + str(msg["number"]).encode())
        self.assertEqual([r["call"] for r in self.st.hears_us_view()["stations"]], ["N0PAL-1"])
        self.assertEqual(self.st.messenger.thread("N0PAL-1")["messages"][-1]["state"], "acked")

    def test_voice_heard_and_what_a_call_says_about_us(self):
        self.st.voice = type("V", (), {"who": "N0TALK-1", "packet": lambda self, raw, good: True})()
        heard = {"sf": 7, "bw_khz": 125, "cr": 5, "freq_mhz": self.st.cfg["voice"]["freq_mhz"]}
        self.st._received(b"\x10\x00\x00abc", -90.0, 8.0, 0, heard)
        self.st.voice = None
        d = self.st.station_view("N0TALK-1")
        self.assertIn(["Voice", "Yes", "heard"], d["can"])
        self.assertEqual(d["you_hear"]["rssi"], -90)

        self.st.calls.call.peer = "N0TALK-1"
        self.st.calls._note_report(-95, 6.0)
        d = self.st.station_view("N0TALK-1")
        self.assertEqual(d["hears_you"]["signal"]["rssi"], -95)
        self.assertEqual([r["tags"] for r in self.st.hears_us_view()["stations"]], [["on a call"]])

    def test_a_pretend_radio_run_by_hand_stays_off_the_internet(self):
        self.st.offline = True
        self.st.cfg["igate"]["enabled"] = self.st.cfg["mqtt"]["enabled"] = True
        self.st._start_igate()
        self.st._start_mqtt()
        self.assertEqual((self.st.aprsis, self.st.mqtt, self.st.events), (None, None, None))

    def test_the_calls_list_is_who_was_heard_directly_and_outlives_a_restart(self):
        self.hear(b"N0FAR-1>APLRT1,N0HILL-1*:>car", rssi=-110.0, snr=-2.0)
        self.hear(b"N0PAL-4>APZPGR:>pager")
        got = {s["call"]: s for s in self.st.voice_status()["stations"]}
        self.assertEqual(sorted(got), ["N0HILL-1", "N0PAL-4"])
        self.assertEqual((got["N0PAL-4"]["what"], got["N0PAL-4"]["level"], got["N0PAL-4"]["rssi"]), ("Pager or T-Deck", 3, -100))
        self.st.stationlog.flush(force=True)
        again = Station(os.path.join(self.dir.name, "config.json"), simulate=True)
        self.assertEqual(sorted(s["call"] for s in again.voice_status()["stations"]), ["N0HILL-1", "N0PAL-4"])

    def test_who_cannot_be_asked(self):
        self.hear(b"N0CAR-9>APLRT1:>driving")
        self.st.radio_state = "ok"
        self.assertIsNotNone(self.st.ask_signal("N0CAR-9"))              # a tracker does not answer
        self.assertIsNotNone(self.st.ask_signal("N0NOBODY"))


class Requests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.st = Station(os.path.join(cls.dir.name, "config.json"), simulate=True)
        cls.st.stationlog.packet(packet("N0HILL-1", dest="APLRG1"))
        cls.server = serve(cls.st, None, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.st.stop()
        cls.dir.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.read()

    def test_pages_and_requests(self):
        code, body = self.get("/stations.js")
        self.assertEqual(code, 200)
        self.assertIn(b"renderAround", body)
        for period in ("hour", "today", "all", "nonsense"):
            data = json.loads(self.get(f"/api/stations?period={period}")[1])
            self.assertIn(data["period"], ("hour", "today", "all"))
        self.assertEqual(json.loads(self.get("/api/station?call=N0HILL-1")[1])["call"], "N0HILL-1")
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/station?call=N0NOBODY")
        self.assertEqual(e.exception.code, 404)
        self.assertIn("stations", json.loads(self.get("/api/hears-you")[1]))
        self.assertEqual(json.loads(self.get("/api/voice/recordings")[1]), {"recordings": [], "total": 0})
        req = urllib.request.Request(self.base + "/api/station/ask", data=b'{"call":"N0NOBODY"}',
                                     headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 409)


if __name__ == "__main__":
    unittest.main()
