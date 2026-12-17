"""Digipeater: path rules, and repeats from the station."""

import os
import tempfile
import time
import unittest

from lora_aprs_pi import digi, station
from lora_aprs_pi.station import Station

CALL = "N0TST-3"


class TestPathRules(unittest.TestCase):
    def path(self, p, mode="wide"):
        return digi.new_path(p, CALL, mode)

    def test_fill_in(self):
        self.assertEqual(self.path("WIDE1-1", "fill-in"), (f"{CALL}*", None))
        self.assertEqual(self.path("WIDE1-1,WIDE2-1", "fill-in"), (f"{CALL}*,WIDE2-1", None))
        self.assertIsNone(self.path("WIDE2-1", "fill-in")[0])        # fill-in leaves WIDE2 to wide digis

    def test_wide(self):
        self.assertEqual(self.path("WIDE2-1"), (f"{CALL}*", None))
        self.assertEqual(self.path("WIDE2-2"), (f"{CALL}*,WIDE2-1", None))
        self.assertEqual(self.path("N0DIGI*,WIDE2-1"), (f"N0DIGI*,{CALL}*", None))
        self.assertIsNone(self.path("WIDE7-7")[0])                    # big floods are not served

    def test_own_callsign_hop_any_mode(self):
        self.assertEqual(self.path(CALL, "fill-in"), (f"{CALL}*", None))
        self.assertEqual(self.path(f"N0DIGI*,{CALL}", "fill-in"), (f"N0DIGI*,{CALL}*", None))

    def test_never_twice(self):
        self.assertEqual(self.path(f"{CALL}*,WIDE2-1")[1], "already repeated by this station")

    def test_refusals(self):
        self.assertEqual(self.path("WIDE3-5")[1], "path breaks the WIDEn-N rule")
        self.assertEqual(self.path("")[1], "no hops left")
        self.assertEqual(self.path("WIDE1-1", "off")[1], "digipeater off")
        self.assertEqual(self.path("A,B,C,D,E,F,G,WIDE2-2")[1], "not a hop this digipeater serves (A)")
        self.assertEqual(self.path("A*,B*,C*,D*,E*,F*,G*,WIDE2-2")[1], "path too long")

    def test_nogate_and_rfonly_still_repeated(self):
        self.assertEqual(self.path("WIDE1-1,NOGATE", "fill-in"), (f"{CALL}*,NOGATE", None))
        self.assertEqual(self.path("WIDE1-1,RFONLY", "fill-in"), (f"{CALL}*,RFONLY", None))

    def test_decide(self):
        self.assertEqual(digi.decide(b"N0TEST-7>APLRT1,WIDE1-1:>hi", CALL, "fill-in"),
                         (f"N0TEST-7>APLRT1,{CALL}*:>hi".encode(), None))
        self.assertEqual(digi.decide(f"{CALL}>APLPIK,WIDE1-1:>me".encode(), CALL, "fill-in")[1], "our own packet")
        # a message (or an ack) addressed to this station is not repeated; one for somebody else still is
        to_us = f"N0TEST-7>APLRT1,WIDE1-1::{CALL:<9}:ack2".encode()
        self.assertEqual(digi.decide(to_us, CALL, "fill-in"), (None, "addressed to this station"))
        self.assertEqual(digi.decide(to_us.replace(CALL.encode(), CALL.lower().encode(), 1), CALL, "fill-in")[1], "addressed to this station")   # case does not matter
        to_other = b"N0TEST-7>APLRT1,WIDE1-1::N0OTHER-1:ack2"
        self.assertIsNotNone(digi.decide(to_other, CALL, "fill-in")[0])
        self.assertIsNotNone(digi.decide(f"N0TEST-7>APLRT1,WIDE1-1:>{CALL} is a status".encode(), CALL, "fill-in")[0])

    def test_decide_keeps_the_information_field_byte_for_byte(self):
        info = b">73\xb0 \x00\xff\xfe"                    # Latin-1 degree sign, NUL, not UTF-8
        new, _ = digi.decide(b"N0TEST-7>APLRT1,WIDE1-1:" + info, CALL, "fill-in")
        self.assertEqual(new, f"N0TEST-7>APLRT1,{CALL}*:".encode() + info)


class TestStationRepeats(unittest.TestCase):
    def setUp(self):
        self._delay = station.DIGI_DELAY_S
        station.DIGI_DELAY_S = (0, 0)
        self.dir = tempfile.TemporaryDirectory()
        self.st = Station(os.path.join(self.dir.name, "config.json"), simulate=True)
        self.st.start()
        self.assertEqual(self.st.change_settings({"station": {"callsign": CALL}, "digi": {"mode": "fill-in"}}), {})
        end = time.time() + 5
        while self.st.status()["radio"]["state"] != "ok" and time.time() < end:
            time.sleep(0.05)
        self.st.radio.next_rx = float("inf")    # the pretend radio stays quiet, so only our packets count

    def tearDown(self):
        station.DIGI_DELAY_S = self._delay
        self.st.stop()
        self.dir.cleanup()

    def wait_sent(self, n):
        end = time.time() + 5
        while time.time() < end:
            if self.st.radio and len(self.st.radio.sent) >= n:
                return self.st.radio.sent
            time.sleep(0.05)
        self.fail("nothing transmitted")

    def test_standard_packet_repeated(self):
        self.st._received(b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:>trail", -100.0, 2.0, 0)
        sent = self.wait_sent(1)
        self.assertEqual(sent[0], f"<\xff\x01N0TEST-7>APLRT1,{CALL}*:>trail".encode("latin-1"))
        tx = [e for e in self.st.heard_since(0) if e["dir"] == "tx"]
        self.assertEqual((tx[0]["kind"], tx[0]["source"]), ("repeat", "N0TEST-7"))

    def test_other_frame_types_are_not_repeated(self):
        self.st._received(b"<\xff\x02N0TEST-7>APLRT1,WIDE1-1:>trail", -80.0, -14.0, 0)
        time.sleep(0.3)
        self.assertEqual(self.st.radio.sent, [])

    def test_same_packet_only_once(self):
        self.st._received(b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:>once", -100.0, 2.0, 0)
        self.wait_sent(1)
        self.st._received(b"<\xff\x01N0TEST-7>APLRT1,WIDE1-1:>once", -100.0, 2.0, 0)
        time.sleep(0.3)
        self.assertEqual(len(self.st.radio.sent), 1)
        rx = [e for e in self.st.heard_since(0) if e["dir"] == "rx"]
        self.assertEqual(rx[0]["not_repeated"], "already repeated in the last 30 s")

    def test_hearing_our_repeat_back_does_nothing(self):
        self.st._received(f"<\xff\x01N0TEST-7>APLRT1,{CALL}*:>back".encode("latin-1"), -100.0, 2.0, 0)
        time.sleep(0.3)
        self.assertEqual(self.st.radio.sent, [])


if __name__ == "__main__":
    unittest.main()
