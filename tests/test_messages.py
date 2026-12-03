"""APRS messages: parsing, conversations, acks, retries, duplicates, bulletins, groups, delete and undo, emoticons."""

import os
import tempfile
import unittest

from lora_aprs_pi import emoticons, messages as M

ME = "K6ATV-3"


def pkt(src, to, text, number=None, path="WIDE1-1"):
    info = M.build_info(to, text, number)
    return {"type": "message", "source": src, "dest": "APLRT1", "path": path, "info": info}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def adv(self, s):
        self.t += s
        return self.t


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "messages.json")
        self.clock = Clock()
        self.call = ME
        self.m = M.Messenger(self.path, lambda: self.call, clock=self.clock)

    def tearDown(self):
        self.dir.cleanup()

    def rx(self, src, to, text, number=None, **kw):
        self.m.on_rx(pkt(src, to, text, number, **kw), -90, 5.0, self.clock())

    def air(self):
        """Take the next thing off the queue and 'send' it; returns the item or None."""
        item = self.m.next_tx(self.clock())
        if item:
            self.m.tx_done(item, self.clock())
        return item


class TestParse(unittest.TestCase):
    def test_message_with_number(self):
        g = M.parse_info(":K6ATV-3  :hello there{12")
        self.assertEqual((g["addressee"], g["text"], g["number"], g["kind"]), ("K6ATV-3", "hello there", "12", "message"))

    def test_without_number(self):
        g = M.parse_info(":K6ATV-3  :hello")
        self.assertIsNone(g["number"])

    def test_ack_and_rej(self):
        self.assertEqual(M.parse_info(":K6ATV-3  :ack12")["kind"], "ack")
        self.assertEqual(M.parse_info(":K6ATV-3  :rej7")["kind"], "rej")

    def test_reply_ack_number(self):
        g = M.parse_info(":K6ATV-3  :see you{12}7")
        self.assertEqual((g["mm"], g["aa"], g["number"]), ("12", "7", "12}7"))
        g = M.parse_info(":K6ATV-3  :ok{12}")           # a bare } says "I can take reply-acks"
        self.assertEqual((g["mm"], g["aa"]), ("12", None))

    def test_not_a_message(self):
        for info in ("!3500.00N/12000.00W-", ":short", ":K6ATV-3 xno colon here", ""):
            self.assertIsNone(M.parse_info(info))

    def test_build_pads_to_nine(self):
        self.assertEqual(M.build_info("k6atv-3", "hi", "5"), ":K6ATV-3  :hi{5")
        self.assertEqual(M.build_info("CQ", "hi"), ":CQ       :hi")

    def test_text_rules(self):
        self.assertIsNone(M.check_text("a" * 67))
        self.assertIn("Too long", M.check_text("a" * 68))
        self.assertIn("Type a message", M.check_text("   "))
        for bad in ("a{b", "a|b", "a~b", "café", "two\nlines"):
            self.assertIsNotNone(M.check_text(bad), bad)
        self.assertIsNone(M.check_text("OK :) <3 (y)"))


class TestHeardEntry(unittest.TestCase):
    def test_parse_names_the_addressee(self):
        from lora_aprs_pi import aprs
        got = aprs.parse(b"K6ATV-3>APLPIK,WIDE1-1::K6ATV-4  :Test messaging :){1")
        self.assertEqual((got["type"], got["addressee"], got["comment"]), ("message", "K6ATV-4", "Test messaging :){1"))


class TestReceive(Base):
    def test_numbered_message_is_stored_and_acked(self):
        self.rx("N0TEST-7", ME, "hello", "12")
        t = self.m.thread("N0TEST-7")
        self.assertEqual(len(t["messages"]), 1)
        self.assertEqual(t["messages"][0]["text"], "hello")
        self.assertEqual(self.m.unread(), (1, 0))
        item = self.air()
        self.assertEqual(item["kind"], "ack")
        self.assertEqual(item["info"], ":N0TEST-7 :ack12")

    def test_unnumbered_message_is_never_acked(self):
        self.rx("N0TEST-7", ME, "no number")
        self.assertEqual(len(self.m.thread("N0TEST-7")["messages"]), 1)
        self.assertIsNone(self.m.next_tx(self.clock()))

    def test_duplicate_is_shown_once_acked_again_after_30_s(self):
        self.rx("N0TEST-7", ME, "again", "5")
        self.assertEqual(self.air()["kind"], "ack")
        self.clock.adv(5)
        self.rx("N0TEST-7", ME, "again", "5")                 # a retry arrives
        self.assertIsNone(self.m.next_tx(self.clock()))      # too soon after the last ack: no second ack yet
        self.clock.adv(30)
        self.rx("N0TEST-7", ME, "again", "5")
        self.assertEqual(self.air()["kind"], "ack")          # now every copy is acked again
        t = self.m.thread("N0TEST-7")["messages"]
        self.assertEqual(len(t), 1)                          # but shown once
        self.assertEqual(t[0]["copies"], 3)

    def test_same_number_different_text_is_a_new_message(self):
        self.rx("N0TEST-7", ME, "first", "5")
        self.rx("N0TEST-7", ME, "second", "5")
        self.assertEqual(len(self.m.thread("N0TEST-7")["messages"]), 2)

    def test_reply_ack_part_acks_our_message_and_is_cut_off(self):
        msg, _ = self.m.send("N0TEST-7", "are you there")
        self.air()
        number = msg["number"]
        self.rx("N0TEST-7", ME, "yes", "3}" + number)
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "acked")
        got = [x for x in self.m.thread("N0TEST-7")["messages"] if x["dir"] == "in"][0]
        self.assertEqual(got["number"], "3")                  # stored without the }AA, so duplicate checks still work
        self.assertEqual(self.air()["info"], ":N0TEST-7 :ack3}" + number)   # the ack is an exact copy of the number

    def test_ack_for_other_station_or_unknown_number_changes_nothing(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        self.rx("N0OTHER-1", ME, "ack" + msg["number"])
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "queued")

    def test_words_that_look_like_acks_are_ordinary_messages(self):
        self.rx("N0TEST-7", ME, "reject")
        self.rx("N0TEST-7", ME, "ackbar")
        t = self.m.thread("N0TEST-7")["messages"]
        self.assertEqual([x["text"] for x in t], ["reject", "ackbar"])
        self.assertIsNone(self.m.next_tx(self.clock()))      # and no ack for a number that was never sent

    def test_query_is_ignored(self):
        self.rx("N0TEST-7", ME, "?APRSP")
        self.assertEqual(self.m.overview()["conversations"], [])

    def test_messages_for_others_are_ignored(self):
        self.rx("N0TEST-7", "N0OTHER-1", "not for us", "9")
        self.assertEqual(self.m.overview()["conversations"], [])
        self.assertIsNone(self.m.next_tx(self.clock()))

    def test_messages_for_another_ssid_of_ours_are_ignored_too(self):
        # only messages addressed to this station's own full callsign are kept; the other SSIDs of the same callsign are other stations
        self.rx("N0TEST-7", "K6ATV-9", "wrong ssid", "4")
        self.assertEqual(self.m.overview()["conversations"], [])
        self.assertIsNone(self.m.next_tx(self.clock()))

    def test_other_ssid_messages_saved_by_an_older_version_are_dropped_on_load(self):
        import json
        with open(self.m.path, "w") as f:
            json.dump({"messages": [
                {"id": 1, "conv": "N0TEST-7", "dir": "in", "time": 1, "text": "old", "number": "4", "state": "other_ssid", "to": "K6ATV-9", "read": False},
                {"id": 2, "conv": "N0TEST-7", "dir": "in", "time": 2, "text": "keep", "number": None, "state": "received", "read": False}]}, f)
        self.m.load()
        self.assertEqual([x["text"] for x in self.m.thread("N0TEST-7")["messages"]], ["keep"])

    def test_our_own_packet_coming_back_is_ignored(self):
        self.rx(ME, "N0TEST-7", "echo", "1")
        self.assertEqual(self.m.overview()["conversations"], [])

    def test_via_digipeater_or_direct(self):
        self.rx("N0TEST-7", ME, "one")
        self.rx("N0TEST-9", ME, "two", path="K6ATV-10*,WIDE1")
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["via"], "direct")
        self.assertEqual(self.m.thread("N0TEST-9")["messages"][0]["via"], "digipeater")

    def test_unread_and_mark_read(self):
        self.rx("N0TEST-7", ME, "a")
        self.rx("N0TEST-9", ME, "b")
        self.assertEqual(self.m.unread()[0], 2)
        self.m.mark_read("N0TEST-7")
        self.assertEqual(self.m.unread()[0], 1)

    def test_long_text_is_kept_whole(self):
        self.rx("N0TEST-7", ME, "x" * 90)
        self.assertEqual(len(self.m.thread("N0TEST-7")["messages"][0]["text"]), 90)


class TestSend(Base):
    def test_send_needs_a_callsign_and_valid_input(self):
        self.call = "N0CALL"
        self.assertIn("callsign", self.m.send("N0TEST-7", "hi")[1])
        self.call = ME
        self.assertIn("not a callsign", self.m.send("hello there", "hi")[1])
        self.assertIn("Too long", self.m.send("N0TEST-7", "x" * 68)[1])
        self.assertIn("own callsign", self.m.send(ME, "hi")[1])

    def test_numbers_are_unique_and_the_packet_is_right(self):
        a, _ = self.m.send("N0TEST-7", "one")
        b, _ = self.m.send("N0TEST-9", "two")
        self.assertNotEqual(a["number"], b["number"])
        item = self.m.next_tx(self.clock())
        self.assertEqual(item["info"], M.build_info("N0TEST-7", "one", a["number"]))

    def test_retries_slow_down_then_fail(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        sends = []
        for _ in range(600):                                 # five-second steps, 50 minutes
            if self.air():
                sends.append(self.clock())
            self.clock.adv(5)
        self.assertEqual(len(sends), M.MAX_TRIES)
        gaps = [round(b - a) for a, b in zip(sends, sends[1:])]
        for got, want in zip(gaps, M.RETRY_S):               # each wait is the schedule's (the steps add up to 5 s)
            self.assertTrue(want <= got <= want + 5, (got, want))
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "failed")

    def test_ack_stops_the_retries(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        self.air()
        self.clock.adv(10)
        self.rx("N0TEST-7", ME, "ack" + msg["number"])
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "acked")
        self.clock.adv(3600)
        self.assertIsNone(self.m.next_tx(self.clock()))

    def test_rej_marks_rejected_and_resend_works(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        self.air()
        self.rx("N0TEST-7", ME, "rej" + msg["number"])
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "rejected")
        self.assertTrue(self.m.resend(msg["id"], self.clock()))
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "queued")

    def test_a_new_message_is_not_held_up_by_an_unacked_one(self):
        a, _ = self.m.send("N0TEST-7", "first")
        self.assertEqual(self.air()["id"], a["id"])
        b, _ = self.m.send("N0TEST-7", "second")             # the first is sent and still unacked
        self.assertIsNone(self.m.next_tx(self.clock()))      # only the 3 s gap between our messages
        self.clock.adv(M.MSG_GAP_S + 0.1)
        self.assertEqual(self.air()["id"], b["id"])          # the second goes now, not after the first's 31 minutes
        self.rx("N0TEST-7", ME, "ack" + b["number"])
        self.assertEqual(self.m._find(b["id"])["state"], "acked")
        self.assertEqual(self.m._find(a["id"])["state"], "sending")   # the first still has its own retries

    def test_the_unacked_message_keeps_its_own_retry_schedule(self):
        a, _ = self.m.send("N0TEST-7", "first")
        self.air()
        b, _ = self.m.send("N0TEST-7", "second")
        self.clock.adv(M.MSG_GAP_S + 0.1)
        self.air()
        self.clock.adv(M.RETRY_S[0] + 1)
        item = self.m.next_tx(self.clock())
        self.assertEqual(item["id"], a["id"])                # a's first retry is due, b's is not yet (or later)
        self.assertEqual(self.m._find(a["id"])["tries"], 1)

    def test_unsent_messages_to_one_station_keep_their_order(self):
        a, _ = self.m.send("N0TEST-7", "first")
        b, _ = self.m.send("N0TEST-7", "second")
        self.assertEqual(self.air()["id"], a["id"])
        self.clock.adv(M.MSG_GAP_S + 0.1)
        self.assertEqual(self.air()["id"], b["id"])

    def test_different_addressees_go_one_after_the_other_with_a_gap(self):
        self.m.send("N0TEST-7", "one")
        self.m.send("N0TEST-9", "two")
        self.assertIsNotNone(self.air())
        self.assertIsNone(self.m.next_tx(self.clock()))      # the gap
        self.clock.adv(M.MSG_GAP_S + 0.1)
        self.assertIsNotNone(self.air())

    def test_acks_go_before_messages(self):
        self.m.send("N0TEST-7", "mine")
        self.rx("N0TEST-9", ME, "theirs", "2")
        self.assertEqual(self.m.next_tx(self.clock())["kind"], "ack")

    def test_channel_busy_does_not_use_up_a_try(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        item = self.m.next_tx(self.clock())
        self.m.tx_failed(item, self.clock())
        self.assertIsNone(self.m.next_tx(self.clock()))
        self.clock.adv(M.BUSY_RETRY_S + 1)
        self.assertIsNotNone(self.m.next_tx(self.clock()))
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["tries"], 0)

    def test_cancel_stops_it(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        self.assertTrue(self.m.cancel(msg["id"]))
        self.assertIsNone(self.m.next_tx(self.clock()))

    def test_group_address_is_sent_once_without_an_ack(self):
        msg, _ = self.m.send("CQ", "anyone out there")
        self.assertIsNone(msg["number"])
        self.air()
        self.assertEqual(self.m.thread("CQ")["messages"][0]["state"], "sent")
        self.clock.adv(3600)
        self.assertIsNone(self.m.next_tx(self.clock()))

    def test_late_ack_after_failure_still_counts(self):
        msg, _ = self.m.send("N0TEST-7", "hi")
        for _ in range(500):
            self.air()
            self.clock.adv(5)
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "failed")
        self.rx("N0TEST-7", ME, "ack" + msg["number"])
        self.assertEqual(self.m.thread("N0TEST-7")["messages"][0]["state"], "acked")


class TestGroups(Base):
    def test_group_text_is_one_acked_message_per_member(self):
        self.assertIsNone(self.m.set_group("Hike", ["n0test-7", "N0TEST-9", "N0TEST-5", ME]))
        got, err = self.m.send_group("Hike", "meet at the gate")
        self.assertIsNone(err)
        self.assertEqual(got["count"], 3)                    # not ourselves
        view = self.m.group_thread(got["group_id"])
        self.assertEqual((view["total"], view["delivered"], view["waiting"]), (3, 0, 3))
        first = self.air()
        self.rx(first["to"], ME, "ack" + first["ref"]["number"])
        view = self.m.group_thread(got["group_id"])
        self.assertEqual((view["delivered"], view["waiting"]), (1, 2))
        self.assertEqual(len(view["members"]), 3)

    def test_failed_members_can_be_resent_alone(self):
        self.m.set_group("Hike", ["N0TEST-7", "N0TEST-9"])
        got, _ = self.m.send_group("Hike", "hello")
        for _ in range(800):
            item = self.air()
            if item and item["to"] == "N0TEST-7":
                self.rx("N0TEST-7", ME, "ack" + item["ref"]["number"])
            self.clock.adv(5)
        view = self.m.group_thread(got["group_id"])
        self.assertEqual((view["delivered"], view["failed"]), (1, 1))
        self.assertEqual(self.m.resend_group_missed(got["group_id"], self.clock()), 1)

    def test_group_rules(self):
        self.assertIn("not a callsign", self.m.set_group("Bad", ["hello"]))
        self.assertIn("at least one", self.m.set_group("Empty", []))
        self.assertIn("at most", self.m.set_group("Big", [f"N0TES{i % 10}-{i}" for i in range(1, 14)]))
        self.assertIn("1 to 20", self.m.set_group("", ["N0TEST-7"]))
        self.assertIn("no group", self.m.send_group("Nope", "x")[1])
        self.m.set_group("Many", [f"N0TES{i}-{i}" for i in range(1, 10)])
        got, _ = self.m.send_group("Many", "x")
        self.assertIsNotNone(got["warning"])                 # over the soft cap: a warning, not a refusal


class TestDelete(Base):
    def setUp(self):
        super().setUp()
        self.rx("N0TEST-7", ME, "one", "1")
        self.rx("N0TEST-7", ME, "two", "2")
        self.rx("N0TEST-9", ME, "three", "3")

    def test_delete_one_message_and_undo(self):
        mid = self.m.thread("N0TEST-7")["messages"][0]["id"]
        r = self.m.delete(ids=[mid])
        self.assertEqual(r["deleted"], 1)
        self.assertEqual(len(self.m.thread("N0TEST-7")["messages"]), 1)
        self.assertTrue(self.m.undo(r["undo"]))
        self.assertEqual(len(self.m.thread("N0TEST-7")["messages"]), 2)

    def test_delete_a_whole_conversation_only(self):
        r = self.m.delete(call="N0TEST-7")
        self.assertEqual(r["deleted"], 2)
        self.assertEqual([c["call"] for c in self.m.overview()["conversations"]], ["N0TEST-9"])

    def test_delete_everything(self):
        self.assertEqual(self.m.delete(everything=True)["deleted"], 3)
        self.assertEqual(self.m.overview()["conversations"], [])

    def test_undo_expires(self):
        r = self.m.delete(call="N0TEST-9")
        self.clock.adv(M.UNDO_S + 1)
        self.assertFalse(self.m.undo(r["undo"]))
        self.assertEqual(len(self.m.thread("N0TEST-9")["messages"]), 0)

    def test_deleting_an_open_message_stops_its_retries(self):
        msg, _ = self.m.send("N0TEST-5", "pending")
        self.m.delete(call="N0TEST-5")
        while True:                                          # (the acks owed for the setUp messages go first)
            item = self.m.next_tx(self.clock())
            self.assertNotEqual(item and item["kind"], "msg")
            if not item:
                break
            self.m.tx_done(item, self.clock())
        self.assertEqual(self.m.pending(), 0)

    def test_deleting_nothing(self):
        self.assertEqual(self.m.delete(call="N0NONE-1")["deleted"], 0)


class TestBulletins(Base):
    def test_bulletin_is_kept_not_acked_and_replaced_by_the_same_id(self):
        self.rx("N0TEST-7", "BLN3", "Gate closed")
        self.rx("N0TEST-7", "BLN3", "Gate closed")                 # a repeat: same line
        b = self.m.bulletin_list()
        self.assertEqual((len(b), b[0]["count"], b[0]["changed"]), (1, 2, False))
        self.rx("N0TEST-7", "BLN3", "Gate open again")
        b = self.m.bulletin_list()
        self.assertEqual((len(b), b[0]["text"], b[0]["changed"], b[0]["unread"]), (1, "Gate open again", True, True))
        self.assertIsNone(self.m.next_tx(self.clock()))
        self.assertEqual(self.m.overview()["conversations"], [])

    def test_different_station_or_id_is_a_different_line(self):
        self.rx("N0TEST-7", "BLN3", "a")
        self.rx("N0TEST-9", "BLN3", "b")
        self.rx("N0TEST-7", "BLN4WX", "c")
        self.assertEqual(len(self.m.bulletin_list()), 3)
        kinds = {x["ident"]: x["kind"] for x in self.m.bulletin_list()}
        self.assertEqual(kinds["BLN4WX"], "bulletin")

    def test_announcement_and_group_messages(self):
        self.rx("N0TEST-7", "BLNQ", "Digi down this weekend")
        self.rx("N0TEST-7", "CQ", "anyone on?")
        self.rx("N0TEST-7", "CQ", "anyone on?")
        kinds = sorted(b["kind"] for b in self.m.bulletin_list())
        self.assertEqual(kinds, ["announcement", "group"])

    def test_clear_and_unread(self):
        self.rx("N0TEST-7", "BLN3", "x")
        self.assertEqual(self.m.unread()[1], 1)
        self.m.mark_read(bulletins=True)
        self.assertEqual(self.m.unread()[1], 0)
        r = self.m.delete(all_bulletins=True)
        self.assertEqual(r["deleted"], 1)
        self.assertTrue(self.m.undo(r["undo"]))
        self.assertEqual(len(self.m.bulletin_list()), 1)


class TestKeeping(Base):
    def test_everything_survives_a_restart(self):
        self.rx("N0TEST-7", ME, "kept", "1")
        msg, _ = self.m.send("N0TEST-9", "pending")
        self.m.set_group("Hike", ["N0TEST-7"])
        self.m.set_canned(["Hello", "Bye"])
        self.rx("N0TEST-7", "BLN1", "board")
        self.m.flush(force=True)
        again = M.Messenger(self.path, lambda: ME, clock=self.clock)
        self.assertEqual(len(again.thread("N0TEST-7")["messages"]), 1)
        self.assertEqual(again.thread("N0TEST-9")["messages"][0]["state"], "queued")
        self.assertEqual(again.groups, {"Hike": ["N0TEST-7"]})
        self.assertEqual(again.canned, ["Hello", "Bye"])
        self.assertEqual(len(again.bulletin_list()), 1)
        n2, _ = again.send("N0TEST-5", "next")
        self.assertNotEqual(n2["number"], msg["number"])    # numbers go on counting

    def test_a_broken_file_is_set_aside_not_fatal(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        again = M.Messenger(self.path, lambda: ME, clock=self.clock)
        self.assertEqual(again.messages, [])
        self.assertTrue(os.path.exists(self.path + ".bad"))

    def test_the_file_is_private(self):
        self.m.send("N0TEST-7", "hi")
        self.m.flush(force=True)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_store_is_limited_but_open_messages_stay(self):
        old = M.MAX_MESSAGES
        M.MAX_MESSAGES = 10
        try:
            keep, _ = self.m.send("N0TEST-7", "still open")
            for i in range(30):
                self.rx("N0TEST-9", ME, f"m{i}")
            self.assertLessEqual(len(self.m.messages), 11)
            self.assertIn(keep["id"], [m["id"] for m in self.m.messages])
        finally:
            M.MAX_MESSAGES = old


class TestEmoticons(unittest.TestCase):
    def names(self, text):
        return [p["e"] for p in emoticons.split(text) if "e" in p]

    def test_matches(self):
        self.assertEqual(self.names("on my way :)"), ["smile"])
        self.assertEqual(self.names("</3"), ["broken heart"])
        self.assertEqual(self.names("great (y) and (n)"), ["thumbs up", "thumbs down"])
        self.assertEqual(self.names("lol XD :P!"), ["laughing", "tongue"])
        self.assertEqual(self.names("bad day :(."), ["sad"])

    def test_non_matches(self):
        for t in ("meet at 10:30", "see http://example.com", "copyright (c) 2026", "re:) fine", "ratio 3:1", ":)) double", "K6ATV-14:)"):
            self.assertEqual(self.names(t), [], t)

    def test_parts_rebuild_the_text(self):
        text = "ok :) see you <3 soon"
        self.assertEqual("".join(p.get("t") or p["a"] for p in emoticons.split(text)), text)


if __name__ == "__main__":
    unittest.main()
