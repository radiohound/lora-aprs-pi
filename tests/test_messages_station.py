"""Messages through the real station (simulated radio) and the web API."""

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from lora_aprs_pi import aprs, frames, messages as M
from lora_aprs_pi.station import Station
from lora_aprs_pi.web import serve

ME = "K6ATV-3"


def rx_frame(src, to, text, number=None, path="WIDE1-1"):
    tnc2 = aprs.build(src, path, M.build_info(to, text, number))
    return frames.encode(tnc2, "standard")[0]


class TestMessagesStation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.dir.name, "config.json")
        cls.st = Station(cls.path, simulate=True)
        cls.st.change_settings({"station": {"callsign": ME}, "beacon": {"latitude": 37.07, "longitude": -121.56}})
        cls.st.start()
        cls.server = serve(cls.st, None, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.wait_for(lambda: cls.st.status()["radio"]["state"] == "ok")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.st.stop()
        cls.dir.cleanup()

    @staticmethod
    def wait_for(cond, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def sent_texts(self):
        return [frames.decode(f)["text"].decode() for f in self.st.radio.sent if frames.decode(f)["text"]]

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return json.loads(r.read())

    def post(self, path, body, password=None):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        if password is not None:
            req.add_header("X-Station-Password", password)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_incoming_numbered_message_is_acked_over_the_air(self):
        self.st._received(rx_frame("N0AAA-1", ME, "are you there", "31"), -100.0, 4.0)
        self.assertTrue(self.wait_for(lambda: any(t.endswith(":N0AAA-1  :ack31") for t in self.sent_texts())))
        thread = self.get("/api/messages/thread?call=N0AAA-1")
        self.assertEqual([m["text"] for m in thread["messages"]], ["are you there"])
        self.assertGreaterEqual(self.get("/api/status")["messages"]["unread"], 1)
        # the ack goes out in the station's own packet format: our callsign, the registered tocall, the beacon path
        ack = [t for t in self.sent_texts() if t.endswith(":ack31")][0]
        self.assertTrue(ack.startswith(f"{ME}>APLPIK,WIDE1-1::N0AAA-1  :ack31"), ack)

    def test_send_then_ack_ends_it(self):
        code, got = self.post("/api/messages/send", {"to": "n0hhh-8", "text": "meet at the gate :)"})
        self.assertEqual(code, 200)
        number = got["message"]["number"]
        self.assertTrue(self.wait_for(lambda: any(t.endswith(f":N0HHH-8  :meet at the gate :){{{number}") for t in self.sent_texts())))
        thread = self.get("/api/messages/thread?call=N0HHH-8")
        self.assertEqual(thread["messages"][0]["state"], "sending")
        self.assertEqual(thread["messages"][0]["tries"], 1)
        emo = [p for p in thread["messages"][0]["parts"] if "e" in p]
        self.assertEqual(emo[0]["e"], "smile")                          # the emoticon is drawn by the page; the text sent stays ASCII
        before = len(self.st.radio.sent)
        self.st._received(rx_frame("N0HHH-8", ME, f"ack{number}"), -95.0, 6.0)
        self.assertEqual(self.get("/api/messages/thread?call=N0HHH-8")["messages"][0]["state"], "acked")
        time.sleep(0.3)
        self.assertEqual(len(self.st.radio.sent), before)               # nothing more is sent for it
        tx = [e for e in self.st.heard_since(0) if e["dir"] == "tx" and e.get("type") == "message"]
        self.assertTrue(tx)
        self.assertIn("N0HHH-8", [e.get("addressee") for e in tx])      # the Heard tab says who a message went to

    def test_api_refuses_bad_input(self):
        code, got = self.post("/api/messages/send", {"to": "N0BBB-2", "text": "x" * 80})
        self.assertEqual(code, 422)
        self.assertIn("Too long", got["error"])
        code, got = self.post("/api/messages/send", {"to": "hello", "text": "hi"})
        self.assertEqual(code, 422)
        code, _ = self.post("/api/messages/nothing", {})
        self.assertEqual(code, 404)

    def test_estimate_and_overview(self):
        e = self.get("/api/messages/estimate?to=N0BBB-2&text=hello")
        self.assertGreater(e["bytes"], 40)
        self.assertGreater(e["air_s"], 0)
        self.assertEqual(e["sf"], 12)
        o = self.get("/api/messages")
        self.assertEqual(o["limits"]["max_text"], 67)
        self.assertEqual(o["me"], ME)

    def test_delete_and_undo_through_the_api(self):
        self.st._received(rx_frame("N0CCC-3", ME, "to delete"), -100.0, 4.0)
        self.assertEqual(len(self.get("/api/messages/thread?call=N0CCC-3")["messages"]), 1)
        code, r = self.post("/api/messages/delete", {"call": "N0CCC-3"})
        self.assertEqual((code, r["deleted"]), (200, 1))
        self.assertEqual(self.get("/api/messages/thread?call=N0CCC-3")["messages"], [])
        self.assertTrue(self.post("/api/messages/undo", {"token": r["undo"]})[1]["ok"])
        self.assertEqual(len(self.get("/api/messages/thread?call=N0CCC-3")["messages"]), 1)

    def test_bulletins_and_groups_through_the_api(self):
        self.st._received(rx_frame("N0DDD-4", "BLN1", "Gate closed"), -100.0, 4.0)
        b = self.get("/api/messages/bulletins")["bulletins"]
        self.assertTrue(any(x["source"] == "N0DDD-4" and x["text"] == "Gate closed" for x in b))
        code, got = self.post("/api/messages/group", {"name": "Hike", "members": ["N0EEE-5", "N0FFF-6"]})
        self.assertEqual(code, 200)
        code, got = self.post("/api/messages/send", {"group": "Hike", "text": "hello all"})
        self.assertEqual((code, got["group"]["count"]), (200, 2))
        gid = got["group"]["group_id"]
        view = self.get(f"/api/messages/thread?group={gid}")
        self.assertEqual((view["total"], view["name"]), (2, "Hike"))
        self.assertTrue(self.wait_for(lambda: any("hello all" in t and "N0EEE-5" in t for t in self.sent_texts())))

    def test_changes_need_the_settings_password_when_one_is_set(self):
        self.st.change_settings({"web": {"password": "pw123"}})
        try:
            code, _ = self.post("/api/messages/send", {"to": "N0III-9", "text": "hi"})
            self.assertEqual(code, 401)
            code, _ = self.post("/api/messages/send", {"to": "N0III-9", "text": "hi"}, password="pw123")
            self.assertEqual(code, 200)
            self.assertEqual(self.get("/api/messages")["me"], ME)        # reading stays open, like the heard list
        finally:
            self.st.change_settings({"web": {"clear_password": True}})

    def test_page_serves_the_messages_tab(self):
        with urllib.request.urlopen(self.base + "/messages.js") as r:
            self.assertTrue(r.headers["Content-Type"].startswith("text/javascript"))
        with urllib.request.urlopen(self.base + "/") as r:
            html = r.read().decode()
        self.assertIn('id="tab-messages"', html)
        self.assertIn('id="t-messages"', html)

    def test_messages_survive_a_restart(self):
        self.st._received(rx_frame("N0GGG-7", ME, "remember me"), -100.0, 4.0)
        self.st.messenger.flush(force=True)
        again = M.Messenger(os.path.join(self.dir.name, "messages.json"), lambda: ME)
        self.assertTrue(any(m["text"] == "remember me" for m in again.thread("N0GGG-7")["messages"]))


class TestAckOnTheSfHeard(unittest.TestCase):
    """On a multi-SF receiver the ack goes back on the SF the message came in on."""

    def _ack_sf(self, heard, source):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            st.change_settings({"station": {"callsign": ME}, "beacon": {"latitude": 37.07, "longitude": -121.56}})
            st.start()
            try:
                st._received(rx_frame(source, ME, "hello", "7", path="WIDE1-1"), -50.0, 9.0, None, heard)
                end = time.time() + 20
                while time.time() < end and not getattr(st.radio, "sent_sf", None):
                    time.sleep(0.05)
                acks = [t for t in (frames.decode(f)["text"] for f in st.radio.sent) if t and b"ack7" in t]
                self.assertTrue(acks)
                return st.radio.sent_sf[-1], st.radio.settings["sf"]
            finally:
                st.stop()

    def test_ack_uses_the_sf_the_message_was_heard_on(self):
        heard = {"sf": 5, "bw_khz": 125, "cr": 5, "freq_mhz": 433.775}
        self.assertEqual(self._ack_sf(heard, "N0AAA-1")[0], 5)

    def test_ack_without_a_multi_sf_report_uses_the_main_sf(self):
        sent, main = self._ack_sf(None, "N0AAA-2")
        self.assertEqual(sent, main)


class TestMessageOnTheSfHeard(unittest.TestCase):
    """A message we start, and its retries, go to a station on the SF it was last heard on."""

    def _sent_sf(self, to, heard_from="N0AAA-1"):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            st.change_settings({"station": {"callsign": ME}, "beacon": {"latitude": 37.07, "longitude": -121.56}})
            st.start()
            try:
                heard = {"sf": 5, "bw_khz": 125, "cr": 5, "freq_mhz": 433.775}
                pos = aprs.build(heard_from, "WIDE1-1", "!3700.15N/12134.95W[")
                st._received(frames.encode(pos, "standard")[0], -50.0, 9.0, None, heard)
                before = len(getattr(st.radio, "sent_sf", []))
                msg, err = st.messenger.send(to, "hello back")
                self.assertIsNone(err)
                end = time.time() + 20
                while time.time() < end and len(getattr(st.radio, "sent_sf", [])) == before:
                    time.sleep(0.05)
                return st.radio.sent_sf[-1], st.radio.settings["sf"]
            finally:
                st.stop()

    def test_message_goes_on_the_sf_the_station_was_heard_on(self):
        self.assertEqual(self._sent_sf("N0AAA-1")[0], 5)

    def test_message_to_a_station_never_heard_uses_the_main_sf(self):
        sent, main = self._sent_sf("N0ZZZ-9")
        self.assertEqual(sent, main)


class TestNoCallsign(unittest.TestCase):
    def test_nothing_is_sent_without_a_callsign(self):
        with tempfile.TemporaryDirectory() as d:
            st = Station(os.path.join(d, "config.json"), simulate=True)
            st.start()
            try:
                msg, err = st.messenger.send("N0BBB-2", "hi")
                self.assertIsNone(msg)
                self.assertIn("callsign", err)
                st._received(rx_frame("N0AAA-1", "N0CALL", "hello", "1"), -100.0, 4.0)
                time.sleep(0.5)
                self.assertEqual(st.radio.sent, [])
                self.assertEqual(st.messenger.overview()["conversations"], [])
            finally:
                st.stop()


if __name__ == "__main__":
    unittest.main()
