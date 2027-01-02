"""Reports from the public map on "Who hears you" and Compare both ways, and the power a user says a station
sends with."""

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from lora_aprs_pi import mapfeed, stationlog
from lora_aprs_pi.station import Station
from lora_aprs_pi.web import serve
from tests.test_station_tabs import HERE, ME, NOON, RADIO, Book, link

DAY = 86400


class Compare(Book):
    def test_a_report_from_the_map_is_set_beside_our_reading(self):
        self.hear("N0HILL-1", rssi=-86.0, snr=9.0)
        public = [link(ME, "N0HILL-1", rssi=-95.0, snr=5.5, t=NOON - 4 * DAY, n=232, source="events")]
        row = self.log.compare(public=public, our_dbm=20)["stations"][0]
        self.assertEqual((row["them"], row["you"], row["verdict"], row["source"], row["their_dbm"], row["our_dbm"]),
                         (-95, -86, "unknown", "events", None, 20))                    # its power: nobody has said
        self.log.set_power("N0HILL-1", 20)
        row = self.log.compare(public=public, our_dbm=20)["stations"][0]
        self.assertEqual((row["verdict"], row["their_dbm"]), ("check", 20))
        self.assertIn("it hears you 9 dB weaker than you hear it", row["text"])

    def test_an_announced_power_counts_before_the_users_word(self):      # LACF 3
        self.hear("N0HILL-1", rssi=-86.0, snr=9.0)
        self.log.stations["N0HILL-1"]["cap"] = {"power_dbm": 27}
        self.log.set_power("N0HILL-1", 20)
        row = self.log.compare(public=[link(ME, "N0HILL-1", rssi=-95.0, snr=5.5)], our_dbm=20)["stations"][0]
        self.assertEqual((row["their_dbm"], row["announced"]), (27, True))

    def test_what_the_station_told_us_counts_before_the_map(self):
        self.hear("N0HILL-1")
        self.log.report("N0HILL-1", -99, 3.0, 12, 125, "answer", 20)
        row = self.log.compare(public=[link(ME, "N0HILL-1", rssi=-80.0)], our_dbm=14)["stations"][0]
        self.assertEqual((row["them"], row["source"], row["our_dbm"]), (-99, "answer", 20))

    def test_stations_that_hear_us_which_we_have_not_heard(self):
        public = [link(ME, "N0FAR-1", rssi=-91.0, snr=-17.0, n=58, source="link9"),
                  link(ME, "N0OLD-1", t=NOON - 8 * DAY),                     # more than a week ago
                  link("N0OTHER-1", "N0X-1"), link("N0X-1", ME)]             # not about who hears us
        d = self.log.compare(public=public, our_dbm=20)
        self.assertEqual([(r["call"], r["rssi"], r["snr"], r["source"], r["n"]) for r in d["heard_only"]],
                         [("N0FAR-1", -91, -17.0, "link9", 58)])
        self.assertEqual((d["stations"], d["one_way"]), ([], 0))

    def test_a_reading_of_a_few_days_ago_serves_beside_a_map_report(self):
        self.hear("N0HILL-1", ago=3 * DAY)
        self.assertEqual(self.log.compare()["stations"], [])
        self.assertEqual(self.log.compare()["one_way"], 0)                   # "one way" speaks of the last day
        d = self.log.compare(public=[link(ME, "N0HILL-1")], our_dbm=20)
        self.assertEqual([r["call"] for r in d["stations"]], ["N0HILL-1"])


class WhoHearsYou(Book):
    PUBLIC = [link(ME, "N0DIGI-1", rssi=-95.0, snr=5.5, source="events"),
              link(ME, "N0FAR-1", rssi=-91.0, snr=-18.0, source="link9")]

    def test_a_missing_strength_comes_from_the_map_and_the_others_are_listed(self):
        self.log.beacon_sent(">hi", 20)
        self.log.acked("N0DIGI-1", True)
        page = self.log.hears_us(HERE, RADIO, public=self.PUBLIC, positions={"N0FAR-1": (37.2, -121.5)})
        row = page["stations"][0]
        self.assertEqual((row["call"], row["signal"]["rssi"], row["signal"]["level"], row["mapped"]["source"]),
                         ("N0DIGI-1", -95, 3, "events"))
        far = page["mapped"][0]
        self.assertEqual((far["call"], far["what"], far["signal"]["level"], far["beacon"]), ("N0FAR-1", None, 1, False))
        self.assertGreater(far["distance_km"], 10)
        self.assertEqual(len(page["mapped"]), 1)
        plain = self.log.hears_us(HERE, RADIO)
        self.assertEqual((plain["stations"][0]["signal"], plain["mapped"]), (None, []))

    def test_a_strength_the_station_told_us_stays(self):
        self.log.report("N0DIGI-1", -101, -4.0, 12, 125, "answer", 20)
        row = self.log.hears_us(HERE, RADIO, public=self.PUBLIC)["stations"][0]
        self.assertEqual((row["signal"]["rssi"], "mapped" in row), (-101, False))


class BelowTheNoise(unittest.TestCase):
    """There a radio's strength may be that of the signal or mostly that of the noise, and we can't tell which."""

    def test_a_difference_must_hold_either_way(self):
        # 9 dB apart in strength, but not if these are noise-bound readings: only the clearness differs
        self.assertEqual(stationlog.judge(-110, -2, -101, -12, 20, 20), ("noise", 9, 10))
        self.assertEqual(stationlog.judge(-117, -22, -109, -17.5, 20, 20)[0], "check")         # either way

    def test_a_saturated_reading_only_counts_against_the_other_end(self):
        self.assertEqual(stationlog.judge(-105, 6, -101, -3, 20, 20), ("noise", 4, 9))
        self.assertEqual(stationlog.judge(-90, 6, -110, -3, 14, 30), ("normal", -4, None))

    def test_the_sentence_does_not_speak_of_strengths(self):
        row = {"call": "A", "verdict": "noise", "them": -110, "you": -101, "extra": 9, "noise": 10, "their_dbm": 20,
               "our_dbm": 20, "weak": True}
        stationlog._explain([row])
        self.assertEqual(row["text"], "Below the noise, so only clearness can be compared: 10 dB worse at your end: "
                                      "more noise here, or it sends less than set.")


class Powers(Book):
    def test_kept_over_a_restart_until_forgotten(self):
        self.log.set_power("N0HILL-1", 17)
        again = stationlog.StationLog(self.path, lambda: ME, clock=lambda: self.now)
        self.assertEqual(again.powers, {"N0HILL-1": 17})
        again.set_power("N0HILL-1", None)
        self.assertEqual(stationlog.StationLog(self.path, lambda: ME, clock=lambda: self.now).powers, {})


class Web(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = os.path.join(self.dir.name, "config.json")
        with open(path, "w") as f:
            json.dump({"station": {"callsign": ME}}, f)
        self.st = Station(path, simulate=True)
        self.reads = 0
        self.st.weekfeed = mapfeed.MapFeed(fetch=self.week)
        server = serve(self.st, None, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def week(self):
        self.reads += 1
        return json.dumps({"features": [{"properties": {
            "kind": "link", "tx": ME, "rx": "N0FAR-1", "n": 3, "rssi": -99, "snr": -8, "sf": 12, "source": "link9",
            "last": mapfeed.time.strftime("%Y-%m-%dT%H:%M:%SZ", mapfeed.time.gmtime())}}]})

    def call(self, path, body=None):
        request = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_the_map_is_read_only_for_the_pages_that_show_it(self):
        self.assertEqual(self.call("/api/hears-you")[1]["mapped"], [])           # the front panel's question
        self.assertEqual(self.reads, 0)
        self.assertEqual([r["call"] for r in self.call("/api/hears-you?map=1")[1]["mapped"]], ["N0FAR-1"])
        d = self.call("/api/compare")[1]
        self.assertEqual(([r["source"] for r in d["heard_only"]], d["map"], self.reads), (["link9"], True, 1))

    def test_setting_a_stations_power(self):
        self.assertEqual(self.call("/api/station/power", {"call": "n0hill-1", "dbm": 17}), (200, {"ok": True}))
        self.assertEqual(self.st.stationlog.powers, {"N0HILL-1": 17})
        for bad in ({"call": "", "dbm": 17}, {"call": "N0A", "dbm": 99}, {"call": "N0A", "dbm": "17"},
                    {"call": "N0A", "dbm": True}, {"call": "two words", "dbm": 5}):
            self.assertEqual(self.call("/api/station/power", bad)[0], 422, bad)
        self.assertEqual(self.call("/api/station/power", {"call": "N0HILL-1", "dbm": None})[0], 200)
        self.assertEqual(self.st.stationlog.powers, {})


if __name__ == "__main__":
    unittest.main()
