"""The Channel page: air time counted by minute and hour, what is made of it, and the station's hooks."""

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request

from lora_aprs_pi import channel, frames
from lora_aprs_pi.station import Station
from lora_aprs_pi.web import serve

HALF_PAST = time.mktime((2026, 6, 15, 12, 30, 0, 0, 0, -1))          # local: "today" doesn't cross midnight


class TestChannelLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "channel.json")
        self.now = HALF_PAST
        self.log = channel.ChannelLog(self.path, clock=lambda: self.now)

    def tearDown(self):
        self.dir.cleanup()

    def listen(self, minutes):
        """Listening for the last so many minutes, this one included."""
        for i in range(minutes):
            self.log.listened(60, self.now - i * 60)

    def view(self, period="1h", your_sf=7, multi=True, **kw):
        return self.log.view(period, your_sf, multi, **kw)

    def test_level_words(self):
        self.assertEqual([channel.level(x) for x in (0, 0.049, 0.05, 0.12, 0.25, 0.9)],
                         ["Quiet", "Quiet", "Normal", "Busy", "Crowded", "Crowded"])

    def test_no_figures_until_half_a_minute_of_listening(self):
        self.log.listened(20)
        self.log.packet(2.0, 12, who="N0ABC")
        v = self.view()
        self.assertEqual((v["tiles"][0]["busy"], v["tiles"][0]["level"], v["tiles"][1]["busy"]), (None, None, None))
        self.assertEqual(v["who"][0]["busy"], None)

    def test_shares_of_time_and_who_used_it(self):
        self.listen(60)
        for _ in range(100):
            self.log.packet(2.0, 12, who="N0BIG", kind="pos")
        for _ in range(20):
            self.log.packet(0.1, 7, who="N0RPT", kind="rep")
        self.log.packet(0.1, 7, who="N0SMALL", kind="msg")
        self.log.packet(0.4, 9, who="N0TINY")
        self.log.packet(0.1, 7)                                          # damaged: nobody's name
        for _ in range(5):
            self.log.packet(0.1, 7, who="")                              # our own
        v = self.view()
        self.assertEqual(v["listened_s"], 3600)
        self.assertEqual([(t["sf"], t["level"]) for t in v["tiles"]], [(7, "Quiet"), (12, "Normal")])
        self.assertAlmostEqual(v["tiles"][1]["busy"], 200 / 3600, places=4)
        self.assertEqual([(w["call"], w["sf"], w["what"]) for w in v["who"]],
                         [("N0BIG", 12, "a position every 36 s"), ("N0RPT", 7, "repeating others"), ("N0TINY", 9, "1 packet")])
        self.assertEqual((v["rest"]["n"], v["rest"]["sfs"]), (1, [7]))
        self.assertAlmostEqual(v["you"]["share"], 0.5 / 203.1, places=4)
        table = {r["sf"]: r for r in v["sfs"]}
        self.assertEqual({sf: r["stations"] for sf, r in table.items()}, {7: 2, 9: 1, 12: 1})
        self.assertAlmostEqual(table[12]["packets"], 100 / 128, places=4)
        self.assertAlmostEqual(table[12]["air"], 200 / 203.1, places=4)

    def test_hours_say_nothing_where_it_was_not_listening(self):
        self.listen(60)                                                  # 12:30 back to 11:31
        self.log.packet(186.0, 12, who="N0BIG")
        v = self.view(your_sf=12)
        hours = v["hours"]["12"]
        self.assertEqual(len(hours), 24)
        self.assertEqual(hours[-3:], [None, 0.0, 0.1])                   # 31 minutes of this hour: 186 of 1860 s
        self.assertEqual(v["hour_ends"] % 3600, 0)

    def test_today_starts_at_midnight(self):
        self.log.listened(600, self.now - 86400)
        self.log.listened(60, self.now - 7200)
        self.log.packet(3.0, 7, who="N0ABC", now=self.now - 7200)
        self.log.listened(60)
        v = self.view("today")
        self.assertEqual(v["listened_s"], 120)
        self.assertAlmostEqual(v["tiles"][0]["busy"], 0.025, places=4)
        self.assertEqual(self.view("10m")["listened_s"], 60)

    def test_a_clock_that_went_back_shows_nothing_from_the_future(self):
        self.listen(5)
        self.log.packet(2.0, 12, who="N0ABC", margin7=20)
        self.now -= 7200
        v = self.view()
        self.assertEqual((v["listened_s"], v["who"], v["advice"]["on12"]), (0, [], 0))

    def test_one_sf_radio_has_no_table_or_advice(self):
        self.listen(5)
        self.log.packet(2.0, 12, who="N0ABC")
        v = self.view(your_sf=12, multi=False)
        self.assertEqual(([t["sf"] for t in v["tiles"]], v["sfs"], v["advice"]), ([12], [], None))

    def test_other_frequencies_are_apart(self):
        self.listen(10)
        self.log.packet(6.0, 9, other_mhz=433.575, who="N0ELSE")
        v = self.view(other_mhz=[433.575, 433.2])
        self.assertEqual([(o["mhz"], o["busy"]) for o in v["other"]], [(433.575, 0.01), (433.2, 0.0)])
        self.assertEqual((v["who"], v["tiles"][0]["busy"]), ([], 0.0))

    def test_advice_goes_by_the_weakest_heard_and_the_latest_sf(self):
        self.listen(5)
        self.log.packet(1.0, 12, who="N0LOUD", margin7=20)
        self.log.packet(1.0, 12, who="N0FADES", margin7=20)
        self.log.packet(1.0, 12, who="N0FADES", margin7=4)               # the weakest counts
        self.log.packet(0.1, 7, who="N0WEAK", margin7=2)
        self.log.packet(0.1, 7, who="N0FINE", margin7=8)                 # between the two limits: leave it
        self.log.packet(1.0, 12, who="N0MOVED", margin7=20, now=self.now - 3600)
        self.log.packet(0.1, 7, who="N0MOVED", margin7=8)                # now on SF7
        self.log.packet(0.1, 7, who="")
        self.assertEqual(self.view()["advice"], {"on7": 3, "on12": 2, "to7": 1, "to12": 1})

    def test_kept_over_a_restart_and_dropped_after_two_days(self):
        self.listen(5)
        self.log.packet(2.0, 12, who="N0ABC", kind="pos", margin7=11)
        before = self.view()
        self.log.flush(force=True)
        self.log = channel.ChannelLog(self.path, clock=lambda: self.now)
        self.assertEqual(self.view(), before)
        self.now += 49 * 3600
        self.log = channel.ChannelLog(self.path, clock=lambda: self.now)
        self.assertEqual((self.log.minutes, self.log.hours), ({}, {}))

    def test_written_every_few_minutes_not_for_every_packet(self):
        self.listen(1)
        self.log.flush()
        self.assertFalse(os.path.exists(self.path))
        self.now += channel.SAVE_EVERY_S + 1
        self.log.flush()
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], channel.VERSION)

    def test_a_broken_file_is_started_over(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"version": 1, "minutes": 5')
        self.assertEqual(channel.ChannelLog(self.path).minutes, {})


def station_by_hand(directory):
    """A station with a pretend radio that says nothing by itself, its loop stopped so that a test drives it."""
    st = Station(os.path.join(directory, "config.json"), simulate=True)
    st.start()
    end = time.time() + 5
    while st.radio_state != "ok" and time.time() < end:
        time.sleep(0.02)
    st.radio.next_rx = float("inf")
    st._stop.set()
    st._thread.join(timeout=5)
    return st


class TestChannelInStation(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.st = station_by_hand(self.dir.name)
        self.st.channel.minutes.clear()
        self.st.channel.hours.clear()
        self.st.channel.listened(60)

    def tearDown(self):
        self.st.stop()
        self.dir.cleanup()

    def hear(self, tnc2, rssi=-90.0, snr=5.0):
        self.st._received(frames.PLAIN + tnc2, rssi, snr)

    def test_what_comes_in_is_counted_for_who_sent_it(self):
        self.hear(b"N0ABC-9>APLRT1:!3704.20N/12133.80W>trail")
        self.hear(b"N0ABC-9>APLRT1,N0RPT-1*,WIDE2-1:>by way of a digipeater")
        v = self.st.channel_view("10m")
        self.assertEqual({w["call"]: w["what"] for w in v["who"]}, {"N0ABC-9": "1 packet", "N0RPT-1": "repeating others"})
        self.assertGreater(v["tiles"][0]["busy"], 0)
        self.assertEqual((v["multi_sf"], v["freq_mhz"]), (False, self.st.cfg["radio"]["freq_mhz"]))

    def test_damaged_packets_count_without_a_name(self):
        self.st.radio.damaged = b"x" * 40
        self.st._received(None, -125.0, -12.0)
        v = self.st.channel_view("10m")
        self.assertEqual(v["who"], [])
        self.assertGreater(v["tiles"][0]["busy"], 0)
        self.assertEqual(v["rest"]["share"], 1.0)

    def test_what_we_send_counts_as_ours(self):
        self.st.radio.transmit(frames.PLAIN + b"N0CALL>APLPIK:>status")
        v = self.st.channel_view("10m")
        self.assertEqual((v["you"]["share"], v["who"]), (1.0, []))
        self.assertEqual(v["you"]["what"], "what this station sends")

    def test_away_on_a_voice_channel_nothing_is_counted(self):
        self.st.radio.parked = (433.0, 7)
        self.hear(b"N0ABC-9>APLRT1:>on the other channel")
        self.st.radio.transmit(b"speech")
        self.st._listened_from = time.monotonic() - 5
        self.st._channel_tick()
        v = self.st.channel.view("10m", 12, False)
        self.assertEqual((v["listened_s"], v["tiles"][0]["busy"], v["you"]["share"]), (60, 0.0, 0))

    def test_a_concentrator_says_how_each_packet_came_in(self):
        def heard(mhz, sf, **more):
            return dict({"freq_mhz": mhz, "sf": sf, "bw_khz": 125, "cr": 5, "if_chain": 0}, **more)
        main = self.st.cfg["radio"]["freq_mhz"]
        frame = frames.PLAIN + b"N0ABC-9>APLRT1:>from over there"
        self.st._received(frame, -90.0, 5.0, 0, heard(main, 9))
        self.st._received(frame, -90.0, 5.0, 0, heard(433.575, 7))
        self.st._received(None, -128.0, -14.0, 0, heard(main, 12, damaged=b"x" * 30))
        v = self.st.channel.view("10m", 12, True, [433.575])
        self.assertEqual([r["sf"] for r in v["sfs"]], [9, 12])            # the other frequency is not among them
        self.assertGreater(v["other"][0]["busy"], 0)
        self.assertEqual([(w["call"], w["sf"]) for w in v["who"]], [("N0ABC-9", 9)])

    def test_listening_time_adds_up(self):
        self.st._listened_from = None
        self.st._channel_tick()
        self.st._listened_from -= 3
        self.st._channel_tick()
        self.assertEqual(self.st.channel.view("10m", 12, False)["listened_s"], 63)

    def test_saved_when_the_station_stops(self):
        self.st.stop()
        self.assertTrue(os.path.exists(os.path.join(self.dir.name, "channel.json")))


class TestChannelWeb(unittest.TestCase):
    def test_the_page_can_read_it(self):
        with tempfile.TemporaryDirectory() as d:
            st = station_by_hand(d)
            server = serve(st, None, "127.0.0.1", 0)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                with urllib.request.urlopen(base + "/api/channel?period=today") as r:
                    got = json.load(r)
                self.assertEqual((got["period"], len(got["hours"][str(got["your_sf"])])), ("today", 24))
                with urllib.request.urlopen(base + "/api/channel?period=nonsense") as r:
                    self.assertEqual(json.load(r)["period"], "1h")
                with urllib.request.urlopen(base + "/channel.js") as r:
                    self.assertIn("renderChannel", r.read().decode())
            finally:
                server.shutdown()
                server.server_close()
                st.stop()


if __name__ == "__main__":
    unittest.main()
