"""The station page's Numbers, Who it hears and Way there tabs and Compare both ways: what is recorded for
them, what they make of it, the map's data file, and the web and station hooks."""

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from lora_aprs_pi import digi, mapfeed, stationlog
from lora_aprs_pi import station as station_mod
from lora_aprs_pi.sim_radio import SimRadio, pretend_map
from lora_aprs_pi.station import Station
from lora_aprs_pi.web import serve

RADIO = {"sf": 12, "bw_khz": 125, "cr": 5}
HERE = (37.07, -121.56, None)
NOON = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))          # local noon: a day's counts don't cross midnight
ME = "N0ME-7"


def packet(source, path="", rssi=-100.0, snr=2.0, dest="APLRT1", info=">status", rxt=None, cap=None, **extra):
    lacf = {}
    if rxt:
        lacf["rxt"] = [{"index": i, "bytes": list(digi.rxt_tuple(r, s, 100, 1500, 12, 125))} for i, r, s in rxt]
    if cap:
        lacf["capabilities"] = cap
    out = {"source": source, "dest": dest, "path": path, "info": info, "rssi": rssi, "snr": snr, "type": "status",
           "format": "lacf3" if lacf else "standard", "lat": None, "lon": None, "lacf": lacf or None}
    out.update(extra)
    return out


def sends(power_dbm, role=1):
    return {"role": role, "model": 0, "sf": 7, "bw": 1, "cr": 0, "power": power_dbm, "frequency_id": 1}


def link(tx, rx, rssi=-101.0, snr=-6.0, t=NOON - 300, n=4, **extra):
    return dict({"tx": tx, "rx": rx, "n": n, "rssi": rssi, "snr": snr, "sf": 12, "margin": snr + 20, "t": t}, **extra)


class Book(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "stations.json")
        self.now = NOON
        self.log = stationlog.StationLog(self.path, lambda: ME, clock=lambda: self.now, radio_fn=lambda: RADIO)

    def hear(self, source, ago=0, **kw):
        self.log.packet(packet(source, **kw), now=self.now - ago)


class Recorded(Book):
    def test_chart_points_average_ten_minutes_and_keep_a_day(self):
        self.hear("N0CAR-1", ago=30 * 3600, snr=0.0)
        self.hear("N0CAR-1", ago=60, snr=-10.0)                    # 10 dB to spare
        self.hear("N0CAR-1", ago=30, snr=-6.0)                     # 14, in the same ten minutes
        points = self.log.numbers("n0car-1", RADIO, None)["heard"]
        self.assertEqual([m for _, m in points], [12.0])
        self.assertEqual(len(self.log.stations["N0CAR-1"]["hist"]), 1)       # yesterday's reading has gone

    def test_todays_counts_start_again_each_day(self):
        self.hear("N0CAR-1", ago=86400, path="N0HILL-1*")
        self.hear("N0CAR-1", path="N0HILL-1*")
        self.hear("N0CAR-1")
        self.assertEqual(self.log.numbers("N0CAR-1", RADIO, None)["today"], {"heard": 2, "passed": 0})
        self.assertEqual(self.log.numbers("N0HILL-1", RADIO, None)["today"]["passed"], 1)

    def test_a_relay_hears_the_one_before_it_in_the_path(self):
        self.hear("N0FAR-1", path="N0A*,N0B*", rxt=[(0, -121, -14), (1, -108, -8)])
        self.assertEqual(list(self.log.stations["N0A"]["hears"]), ["N0FAR-1"])
        self.assertEqual(list(self.log.stations["N0B"]["hears"]), ["N0A"])
        self.assertEqual(self.log.stations["N0A"]["hears"]["N0FAR-1"]["sig"]["rssi"], -121)
        self.assertEqual(self.log.stations["N0B"]["hears"]["N0A"]["sig"]["rssi"], -108)

    def test_a_nameless_relay_breaks_the_chain(self):
        self.hear("N0FAR-1", path="N0A*,WIDE1*,N0B*")
        self.assertEqual(list(self.log.stations["N0B"]["hears"]), [])          # it heard the nameless one, not N0A
        self.assertEqual(self.log.stations["N0FAR-1"]["routes"], {})            # so that way is not known either

    def test_our_own_packet_coming_back_shows_the_relay_hears_us(self):
        self.log.beacon_sent(">hi", 20, now=self.now - 5)
        self.hear(ME, path="N0HILL-1*", info=">hi", rxt=[(0, -99, 4)],
                  digi_report={"digi": "N0HILL-1", "rssi": -99, "snr": 4})
        self.assertEqual(list(self.log.stations["N0HILL-1"]["hears"]), [ME])
        self.assertNotIn(ME, self.log.stations)
        told = self.log.numbers("N0HILL-1", RADIO, None)["told"]
        self.assertEqual(len(told), 1)

    def test_it_is_all_kept_across_a_restart(self):
        self.hear("N0FAR-1", path="N0A*", rxt=[(0, -121, -14)])
        self.log.flush(force=True)
        again = stationlog.StationLog(self.path, lambda: ME, clock=lambda: self.now, radio_fn=lambda: RADIO)
        self.assertEqual(again.stations["N0A"]["hears"]["N0FAR-1"]["sig"]["rssi"], -121)
        self.assertEqual(list(again.stations["N0FAR-1"]["routes"]), ["N0A"])

    def test_a_record_from_before_these_pages_is_filled_in(self):
        with open(self.path, "w") as f:
            json.dump({"version": stationlog.VERSION,
                       "stations": {"N0OLD-1": {"call": "N0OLD-1", "first": NOON, "last": NOON, "events": {}, "got": []}}}, f)
        log = stationlog.StationLog(self.path, lambda: ME, clock=lambda: NOON, radio_fn=lambda: RADIO)
        self.assertEqual(log.numbers("N0OLD-1", RADIO, None)["heard"], [])
        log.packet(packet("N0OLD-1"))
        self.assertEqual(len(log.stations["N0OLD-1"]["hist"]), 1)


class Numbers(Book):
    def test_each_way_with_the_least_power_that_would_do(self):
        self.hear("N0GATE-1", rssi=-100.0, snr=-4.0, cap=sends(22), freq_err_hz=250)          # 16 dB to spare
        self.log.report("N0GATE-1", -105, -12.0, 12, 125, "answer", 20, freq_err_hz=-90)   # 8 dB to spare
        d = self.log.numbers("N0GATE-1", RADIO, None)
        self.assertEqual((d["rx"]["rssi"], d["rx"]["margin"], d["rx"]["fo_hz"], d["rx"]["with_dbm"]), (-100, 16, 250, 22))
        self.assertEqual(d["rx"]["least_dbm"], 22 - 16 + 10)
        self.assertEqual((d["tx"]["margin"], d["tx"]["with_dbm"], d["tx"]["least_dbm"], d["tx"]["fo_hz"]), (8, 20, 22, -90))
        self.assertEqual(d["radio"], {"sf": 12, "bw_khz": 125, "cr": "4/5", "how": "says"})

    def test_what_is_not_known_stays_unknown(self):
        self.hear("N0CAR-1", rssi=-100.0, snr=-4.0)
        d = self.log.numbers("N0CAR-1", RADIO, None)
        self.assertIsNone(d["tx"])
        self.assertIsNone(d["rx"]["least_dbm"])                   # it did not say what it sends
        self.assertEqual(d["radio"]["how"], "heard")
        self.assertIsNone(self.log.numbers("N0NOBODY", RADIO, None))

    def test_least_power_is_not_below_what_the_radio_can_send(self):
        self.hear("N0NEAR-1", rssi=-60.0, snr=9.0, cap=sends(20))          # strong: judged by RSSI, 77 dB to spare
        self.log.report("N0NEAR-1", -60, 9.0, 12, 125, "answer", 20)
        d = self.log.numbers("N0NEAR-1", RADIO, 5.0)
        self.assertEqual((d["tx"]["least_dbm"], d["rx"]["least_dbm"]), (5, -9))      # ours, and the chip's own for theirs


class WhoItHears(Book):
    def test_from_packets_passed_on_and_from_its_log(self):
        self.hear("N0ABC-1", path="N0HILL-1*", rxt=[(0, -121, -14)])
        self.hear("N0CAR-2", path="N0HILL-1*")
        self.hear("N0CAR-2")                                       # we hear this one too
        self.log.report("N0HILL-1", -86, 7.0, 12, 125, "report", 20)
        d = self.log.who_it_hears("n0hill-1", RADIO, [link("N0ABC-1", "N0HILL-1", n=9), link("N0XYZ-1", "N0HILL-1"),
                                                      link("N0OTHER-1", "N0ELSE-1"),
                                                      link("N0STALE-1", "N0HILL-1", t=NOON - 2 * 86400)])
        self.assertEqual(d["log"], "ok")
        rows = {r["call"]: r for r in d["stations"]}
        self.assertEqual(sorted(rows), ["N0ABC-1", "N0CAR-2", ME, "N0XYZ-1"])
        self.assertEqual(d["stations"][0]["call"], ME)             # us first
        self.assertEqual((rows[ME]["me"], rows[ME]["how"], rows[ME]["signal"]["rssi"]), (True, "report", -86))
        self.assertEqual((rows["N0ABC-1"]["how"], rows["N0ABC-1"]["n"], rows["N0ABC-1"]["you"]), ("log", 9, False))
        self.assertEqual((rows["N0CAR-2"]["how"], rows["N0CAR-2"]["signal"], rows["N0CAR-2"]["you"]), ("repeat", None, True))

    def test_the_maps_links_are_judged_like_our_own_readings(self):
        self.hear("N0HILL-1")
        d = self.log.who_it_hears("N0HILL-1", RADIO, [link("N0NEAR-1", "N0HILL-1", rssi=-128.0, snr=6.0)])
        self.assertEqual(d["stations"][0]["signal"]["level"], 2)          # by RSSI (9 dB), not the SNR's 26

    def test_without_the_map_it_says_why(self):
        self.hear("N0ABC-1", path="N0HILL-1*")
        self.assertEqual(self.log.who_it_hears("N0HILL-1", RADIO, None)["log"], "offline")
        self.assertEqual(self.log.who_it_hears("N0HILL-1", RADIO, [])["log"], "none")
        self.assertIsNone(self.log.who_it_hears("N0NOBODY", RADIO, []))

    def test_an_answered_message_is_not_called_a_repeat(self):
        self.hear("N0PAL-1")
        self.log.acked("N0PAL-1", True)
        rows = self.log.who_it_hears("N0PAL-1", RADIO, [])["stations"]
        self.assertEqual([(r["call"], r["how"]) for r in rows], [(ME, "ack")])

    def test_a_day_old_hearing_is_dropped(self):
        self.hear("N0ABC-1", ago=26 * 3600, path="N0HILL-1*")
        self.assertEqual(self.log.who_it_hears("N0HILL-1", RADIO, [])["stations"], [])


class WayThere(Book):
    def test_the_latest_way_leg_by_leg_and_the_others(self):
        self.hear("N0FAR-1", ago=2 * 86400, rssi=-119.0, snr=-15.0)                          # once direct
        for ago in (3600, 60):
            self.hear("N0FAR-1", ago=ago, path="N0RIDGE-1*,N0HILL-1*", rssi=-104.0, snr=-9.0, rxt=[(0, -121, -14)],
                      lat=36.75, lon=-121.03)
        d = self.log.way("n0far-1", HERE, RADIO, [link("N0RIDGE-1", "N0HILL-1", rssi=-108.0, snr=-11.0)])
        self.assertEqual([n["call"] for n in d["nodes"]], [ME, "N0HILL-1", "N0RIDGE-1", "N0FAR-1"])    # from us outwards
        self.assertEqual([(leg["how"], leg["rssi"]) for leg in d["legs"]], [("measured", -104), ("log", -108), ("report", -121)])
        self.assertEqual([bool(leg.get("weakest")) for leg in d["legs"]], [False, False, True])
        self.assertEqual((d["week"], d["also"][0]["via"], d["also"][0]["n"]), (2, [], 1))
        self.assertEqual(d["without"], {"relay": "N0RIDGE-1", "way": []})
        self.assertGreater(d["nodes"][-1]["distance_km"], 50)

    def test_a_leg_nobody_measured_says_so(self):
        self.hear("N0FAR-1", path="N0HILL-1*")
        d = self.log.way("N0FAR-1", HERE, RADIO, None)
        self.assertEqual(d["legs"][1], {"how": None, "rssi": None, "margin": None, "level": None})
        self.assertEqual(d["without"], {"relay": "N0HILL-1", "way": None})

    def test_not_known_until_a_packet_arrives(self):
        self.log.report("N0GATE-1", -105, -12.0, 12, 125, "answer", 20)
        self.assertEqual(self.log.way("N0GATE-1", HERE, RADIO, []), {"call": "N0GATE-1", "known": False})
        self.assertIsNone(self.log.way("N0NOBODY", HERE, RADIO, []))

    def test_only_a_week_is_counted(self):
        self.hear("N0FAR-1", ago=9 * 86400, path="N0OLD-1*")
        self.hear("N0FAR-1", ago=60)
        d = self.log.way("N0FAR-1", HERE, RADIO, [])
        self.assertEqual((d["week"], d["also"], d["without"]), (1, [], None))


class Verdicts(unittest.TestCase):
    def test_the_powers_explain_the_difference_or_not(self):
        judge = stationlog.judge
        self.assertEqual(judge(-102, -2, -94, 4, None, 20)[0], "unknown")
        self.assertEqual(judge(-102, -2, -94, 4, 30, None)[0], "unknown")
        self.assertEqual(judge(-102, -2, -94, 4, 30, 20)[:2], ("normal", -2))        # 8 dB apart, 10 dB more power
        self.assertEqual(judge(-86, 7, -109, -11, 22, 20)[:2], ("check", -25))

    def test_as_strong_both_ways_but_noisier_on_one_side(self):
        self.assertEqual(stationlog.judge(-104, -1, -104, -11, 20, 20), ("noise", 0, 10))
        self.assertEqual(stationlog.judge(-104, -11, -104, -1, 20, 20), ("noise", 0, -10))
        self.assertEqual(stationlog.judge(-80, 8, -80, 9, 20, 20)[0], "normal")      # strong: the SNR says nothing

    def row(self, call, verdict, them, you, extra=0, theirs=20, noise=None):
        return {"call": call, "verdict": verdict, "them": them, "you": you, "extra": extra, "noise": noise,
                "their_dbm": theirs, "our_dbm": 20}

    def test_who_to_suspect_depends_on_how_the_others_came_out(self):
        bad, fine = self.row("A", "check", -86, -109, -25, 22), self.row("B", "normal", -100, -101)
        stationlog._explain([bad, fine])
        self.assertEqual(bad["text"], "It sends 22 dBm and you 20, yet you hear it 23 dB weaker than it hears you. "
                                      "No other station shows this: check its transmitter.")
        self.assertEqual(fine["text"], "About the same both ways.")
        two = [self.row("A", "check", -86, -109, -23), self.row("B", "check", -90, -105, -15)]
        stationlog._explain(two)
        self.assertIn("Others come in weak too: check your receiver.", two[0]["text"])
        deaf = self.row("C", "check", -115, -90, 25)
        stationlog._explain([deaf])
        self.assertEqual(deaf["text"], "It sends 20 dBm and you 20, yet it hears you 25 dB weaker than you hear it. "
                                       "Check your transmitter, or its receiver.")

    def test_the_other_sentences(self):
        rows = [self.row("A", "unknown", -108, -104, theirs=None), self.row("B", "noise", -104, -103, noise=10.4),
                self.row("C", "normal", -102, -94, theirs=30)]
        stationlog._explain(rows)
        self.assertEqual([r["text"] for r in rows], [
            "4 dB apart, but how much power it sends is not known.",
            "As strong both ways, but 10 dB closer to the noise where you are.",
            "It sends 30 dBm and you send 20. That explains the difference."])


class Compare(Book):
    def test_only_stations_heard_both_ways_are_compared_and_the_worst_come_first(self):
        for call, theirs, ours in (("N0OK-1", -90, -90), ("N0BAD-1", -86, -112)):
            self.hear(call, rssi=ours, snr=-8.0, cap=sends(20))
            self.log.report(call, theirs, -8.0, 12, 125, "answer", 20)
        self.hear("N0GATE-1", dest="APLRG1")
        self.log.report("N0ONLYTHEY-1", -90, 3.0, 12, 125, "answer", 20)      # it told us, but we never heard it
        d = self.log.compare()
        self.assertEqual([(r["call"], r["verdict"]) for r in d["stations"]], [("N0BAD-1", "check"), ("N0OK-1", "normal")])
        self.assertEqual((d["one_way"], d["askable"]), (1, ["N0GATE-1"]))


class MapData(unittest.TestCase):
    def test_only_well_formed_links_are_taken(self):
        good = {"kind": "link", "tx": "n0a", "rx": "N0B", "n": 3, "rssi": -100, "snr": -6, "sf": 12, "margin": 14,
                "last": "2026-06-15T12:00:00Z"}
        bad = [dict(good, kind="station"), dict(good, last="yesterday"), dict(good, last=None), dict(good, tx=7), "text",
               None]
        data = json.dumps({"features": [{"properties": p} for p in [good, *bad]] + ["junk"]})
        out = mapfeed.parse(data)
        self.assertEqual([(l["tx"], l["rx"], l["n"], l["rssi"], l["snr"], l["sf"], l["margin"]) for l in out],
                         [("N0A", "N0B", 3, -100, -6, 12, 14)])
        self.assertEqual(mapfeed.parse(json.dumps({"features": [{"properties": dict(good, rssi="loud", n=True)}]}))[0]["rssi"], None)

    def test_the_pretend_map_reads(self):
        self.assertEqual(len(mapfeed.parse(pretend_map())), 6)

    def test_read_at_most_once_a_minute_and_a_good_copy_lasts_an_hour(self):
        now, calls, answer = [1000.0], [], [pretend_map()]
        def fetch():
            calls.append(now[0])
            if isinstance(answer[0], Exception):
                raise answer[0]
            return answer[0]
        feed = mapfeed.MapFeed(fetch=fetch, clock=lambda: now[0])
        self.assertEqual(len(feed.links()), 6)
        now[0] += 30
        feed.links()
        self.assertEqual(len(calls), 1)
        answer[0] = OSError("no route")
        now[0] += 60
        self.assertEqual(len(feed.links()), 6)                     # the last good copy
        self.assertEqual(len(calls), 2)
        now[0] += mapfeed.KEEP_S
        self.assertIsNone(feed.links())

    def test_no_internet_and_a_broken_file_are_not_fatal(self):
        def down():
            raise OSError("no route")
        self.assertIsNone(mapfeed.MapFeed(fetch=down).links())
        self.assertIsNone(mapfeed.MapFeed(fetch=lambda: b"<html>").links())
        self.assertIsNone(mapfeed.MapFeed(fetch=lambda: None).links())           # keeps off the internet


class InTheStation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = os.path.join(self.dir.name, "config.json")
        with open(path, "w") as f:
            json.dump({"station": {"callsign": ME}, "beacon": {"latitude": 37.07, "longitude": -121.56}}, f)
        self.st = Station(path, simulate=True)
        self.st.radio = SimRadio()
        self.st.radio.configure({"sf": 12, "bw_khz": 125, "cr": 5, "preamble": 8, "chip_dbm": 10, "freq_mhz": 433.775,
                                 "listen_first": False})
        self.st.radio_state = "ok"

    def hear(self, tnc2, rssi=-100.0, snr=-4.0):
        self.st._received(b"<\xff\x01" + tnc2, rssi, snr)

    def test_asking_all_goes_one_at_a_time_with_a_gap(self):
        for call in ("N0G-1", "N0G-2"):
            self.hear(call.encode() + b">APLRG1:>iGate here")
        self.assertEqual(self.st.compare_view()["askable"], ["N0G-1", "N0G-2"])
        self.assertEqual(self.st.ask_all(), (2, None))
        self.assertEqual(self.st.compare_view()["askable"], [])           # queued ones are not offered again
        self.assertEqual(self.st.ask_all(), (0, "No station can be asked just now."))
        self.st._ask_tick()
        self.st._ask_tick()                                               # too soon for the second
        self.assertEqual(len(self.st.radio.sent), 1)
        self.st.asked_at -= station_mod.ASK_GAP_S
        self.st._ask_tick()
        self.assertEqual([s[3:] for s in self.st.radio.sent],
                         [b"N0ME-7>APLPIK::N0G-1    :?APRSSR", b"N0ME-7>APLPIK::N0G-2    :?APRSSR"])

    def test_an_answer_keeps_its_frequency_error(self):
        self.hear(b"N0G-1>APLRG1:>iGate here")
        self.st.ask_signal("N0G-1")
        self.st._ask_tick()
        self.hear(b"N0G-1>APLRG1::N0ME-7   :-104dBm / -12.00dB / -230Hz")
        d = self.st.station_numbers("N0G-1")
        self.assertEqual((d["tx"]["rssi"], d["tx"]["fo_hz"]), (-104, -230))

    def test_the_views_and_the_pretend_map(self):
        self.hear(b"N0FAR-1>APLRT1,N0DEMO-1*:>hello")
        self.assertEqual(self.st.station_hears("N0DEMO-1")["log"], "ok")
        self.assertEqual(self.st.station_way("N0FAR-1")["legs"][0]["how"], "measured")
        self.st.simulate, self.st.offline = False, True                   # offline: never fetched
        self.st.mapfeed = mapfeed.MapFeed(fetch=self.st._map_data)
        self.assertEqual(self.st.station_hears("N0DEMO-1")["log"], "offline")

    def test_speech_power_for_a_calls_report(self):
        self.st.cfg["voice"]["power_dbm"] = 99
        self.assertEqual(self.st.voice_antenna_dbm(), self.st._antenna_dbm())


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        path = os.path.join(cls.dir.name, "config.json")
        with open(path, "w") as f:
            json.dump({"station": {"callsign": ME}}, f)
        cls.st = Station(path, simulate=True)
        cls.st.stationlog.packet(packet("N0FAR-1", path="N0HILL-1*"))
        cls.server = serve(cls.st, None, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.dir.cleanup()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_the_tabs_and_compare(self):
        code, body = self.get("/stationtabs.js")
        self.assertEqual(code, 200)
        self.assertIn(b"renderCompare", body)
        for name, key in (("numbers", "heard"), ("who", "log"), ("way", "known")):
            code, body = self.get(f"/api/station/{name}?call=N0HILL-1")
            self.assertEqual(code, 200, name)
            self.assertIn(key, json.loads(body))
            self.assertEqual(self.get(f"/api/station/{name}?call=N0NOBODY")[0], 404)
        self.assertEqual(json.loads(self.get("/api/compare")[1])["stations"], [])
        req = urllib.request.Request(self.base + "/api/compare/ask", data=b"{}", headers={"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 409)

    def test_an_unknown_request_is_not_answered_with_the_page(self):
        code, body = self.get("/api/from-a-newer-page")
        self.assertEqual((code, json.loads(body)), (404, {"error": "Not found"}))


if __name__ == "__main__":
    unittest.main()
