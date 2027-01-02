"""Two stations call each other over a pretend radio: the whole call, on their real radio loops."""

import json
import os
import queue
import tempfile
import time
import unittest

from lora_aprs_pi import hardware, parrot, sim_radio, talk, voice, voicecall, voicefec
from lora_aprs_pi.station import Station

AIR = []                                    # every radio on the air


class LinkedRadio(sim_radio.SimRadio):
    def __init__(self, prof):
        super().__init__(prof)
        self.inbox = queue.Queue()
        self.wide = hardware.is_concentrator(prof)
        AIR.append(self)

    def poll(self):
        self.damaged = None
        try:
            got = self.inbox.get_nowait()
        except queue.Empty:
            return None
        if got[0] == "damaged":                              # as SX126x: no payload, the bytes set aside
            self.damaged = got[1]
            return (None,) + got[2:]
        return got

    def channel(self):
        """(MHz, SF) a one-radio board is listening on."""
        return self.parked or (float(self.settings["freq_mhz"]), int(self.settings["sf"]))

    def deliver_damaged(self, payload, sent_on):
        """payload arrives at every other radio with a bad CRC."""
        heard = {"sf": sent_on[1], "bw_khz": 125, "cr": 5, "freq_mhz": sent_on[0], "damaged": payload}
        for other in AIR:
            if other is self:
                continue
            if other.wide:
                other.inbox.put((None, -70.0, -8.0, 0, heard))
            elif other.channel() == sent_on:
                other.inbox.put(("damaged", payload, -70.0, -8.0, 0))

    def transmit(self, payload, chip_dbm=None, sf=None, freq_mhz=None):
        sent_on = (freq_mhz or float(self.settings["freq_mhz"]), sf or int(self.settings["sf"]))
        heard = {"sf": sent_on[1], "bw_khz": 125, "cr": 5, "freq_mhz": sent_on[0]}
        self.sent.append(bytes(payload))
        time.sleep(0.02)
        for other in AIR:
            if other is self:
                continue
            if other.wide:                                   # a concentrator hears every channel
                other.inbox.put((bytes(payload), -70.0, 9.0, 0, heard))
            elif other.channel() == sent_on:                              # one radio: only the one it is on
                other.inbox.put((bytes(payload), -70.0, 9.0, 0))
        return 0.02


class Mic:
    def __init__(self, *a):
        pass

    def read(self, n):
        time.sleep(n / 16000)
        return bytes(n)

    def close(self):
        pass


class Codec:
    samples = 160

    def __init__(self, mode):
        self.size = 6 if mode == 1 else 8

    def encode(self, pcm):
        return b"\x11" * self.size

    def decode(self, frame):
        return bytes(320)

    def close(self):
        pass


class Speaker:
    volume = 1.0

    def __init__(self, device):
        pass

    def write(self, pcm):
        pass

    def close(self):
        pass


def wait(what, seconds=25):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if what():
            return True
        time.sleep(0.05)
    return False


class TwoStations(unittest.TestCase):
    profile = None                  # the default board: one SX1262

    def setUp(self):
        AIR.clear()
        saved = (sim_radio.SimRadio, talk.Talker.__init__.__defaults__, voice.Player.__init__.__defaults__, voice.Speaker)
        sim_radio.SimRadio = LinkedRadio
        defaults = list(saved[1])
        defaults[0:3] = [Mic, Codec, time.monotonic]
        talk.Talker.__init__.__defaults__ = tuple(defaults)
        voice.Player.__init__.__defaults__ = (Codec, Speaker, lambda: None)
        voice.Speaker = Speaker

        def restore():
            sim_radio.SimRadio, talk.Talker.__init__.__defaults__, voice.Player.__init__.__defaults__, voice.Speaker = saved
        self.addCleanup(restore)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.stations = []
        for call in ("K6ATV-1", "K6ATV-4"):
            os.mkdir(os.path.join(folder.name, call))
            path = os.path.join(folder.name, call, "config.json")
            with open(path, "w") as f:
                cfg = {"station": {"callsign": call}, "voice": {"play": True, "ring": False}, "beacon": {"enabled": False}}
                if self.profile:
                    cfg["radio"] = {"profile": self.profile}
                json.dump(cfg, f)
            station = Station(path, simulate=True)
            station.start()
            self.addCleanup(station.stop)
            self.stations.append(station)
        self.assertTrue(wait(lambda: all(s.radio for s in self.stations)))

    def test_a_whole_call(self):
        a, b = self.stations
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: b.calls.state() == voicecall.RINGING), "never rang")
        self.assertEqual(b.calls.call.peer, "K6ATV-1")
        b.calls.answer()
        self.assertTrue(wait(lambda: a.calls.state() == b.calls.state() == voicecall.IN_CALL), (a.calls.state(), b.calls.state()))
        self.assertTrue(wait(lambda: a.calls.call.peer_heard and b.calls.call.peer_heard), "no hello")
        ident, why = a.talk_start()
        self.assertIsNone(why)
        for _ in range(5):
            time.sleep(0.3)
            a.talk_keep(ident)
        a.talk_stop(ident)
        self.assertTrue(wait(lambda: a.voice_status()["call"]["report"]), "no report")
        report = a.voice_status()["call"]["report"]
        self.assertEqual(report["got"], report["total"])
        self.assertGreater(report["got"], 5)
        b.calls.end()
        self.assertTrue(wait(lambda: a.calls.state() == b.calls.state() == voicecall.IDLE), "did not hang up")
        self.assertEqual(a.calls.call.reason, "Call ended")
        for s in self.stations:                                   # nothing of it shows in Messages
            self.assertEqual(s.messenger.messages, [])

    def test_auto_goes_neural_in_a_call(self):
        a, b = self.stations
        a.cfg["voice"]["mode"] = "auto"
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: b.calls.state() == voicecall.RINGING))
        b.calls.answer()
        self.assertTrue(wait(lambda: a.calls.state() == b.calls.state() == voicecall.IN_CALL))
        for heard, mode in ((False, "2400ec"), (True, "neural-ec")):
            if heard:
                a.voice.auto.note("K6ATV-4", True, time.monotonic())
            ident, why = a.talk_start()
            self.assertIsNone(why)
            self.assertEqual(a.talker.mode, voicefec.NEURAL_EC_MODE if mode == "neural-ec" else voicefec.EC_MODE)
            self.assertEqual(a.voice_status()["call"]["mode"], mode)       # what the screen says
            a.talk_stop(ident)
            self.assertTrue(wait(lambda: a.talker is None))
        b.calls.end()

    def test_a_lost_hello(self):
        a, b = self.stations
        radio, send = a.radio, a.radio.transmit
        lost = []

        def transmit(payload, *args, **kw):
            if payload[0] == 0x60 and not lost:               # a's first hello never arrives
                lost.append(payload)
                return 0.02
            return send(payload, *args, **kw)
        radio.transmit = transmit
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: b.calls.state() == voicecall.RINGING))
        b.calls.answer()
        self.assertTrue(wait(lambda: a.calls.call.peer_heard and b.calls.call.peer_heard, 10), "no hello")
        self.assertTrue(lost)

    def test_declined(self):
        a, b = self.stations
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: b.calls.state() == voicecall.RINGING))
        b.calls.decline()
        self.assertTrue(wait(lambda: a.calls.state() == voicecall.IDLE))
        self.assertEqual(a.calls.call.reason, "Declined")

    def test_talking_on_the_channel_without_a_call(self):
        a, b = self.stations

        def b_listens():
            b.voice_listen()
            return b.voice_park() is None or b.radio.parked is not None
        a.voice_listen()
        self.assertTrue(wait(lambda: b_listens() and (a.voice_park() is None or a.radio.parked is not None)))
        ident, why = a.talk_start()
        self.assertIsNone(why)
        for _ in range(3):
            time.sleep(0.3)
            a.talk_keep(ident)
            b.voice_listen()
        self.assertTrue(wait(lambda: b.voice.who == "K6ATV-1", 3), "not heard")
        a.talk_stop(ident)
        if not self.profile:                                  # and back to APRS when the screen is left
            self.assertTrue(wait(lambda: a.radio.parked is None and b.radio.parked is None, 8))

    def test_the_pagers_message_words(self):
        kind, params, _ = voicecall.parse("VOICE? 433.200 SF7 2401")
        self.assertEqual((kind, params.text()), ("request", "433.200 SF7 2401"))
        self.assertIsNone(voicecall.parse("VOICE? 433.200 SF9 3200")[1])
        self.assertEqual(voicecall.parse("voice no busy"), ("decline", None, "busy"))
        self.assertIsNone(voicecall.parse("Voices carry"))


class Parrot(TwoStations):
    """b is left at home in parrot mode; a calls it."""

    def parrot(self, calls=""):
        a, b = self.stations
        for s, lat in ((a, 37.20), (b, 37.07)):
            self.assertEqual(s.change_settings({"beacon": {"latitude": lat, "longitude": -121.56}}), {})
        self.assertEqual(b.change_settings({"voice": {"parrot": True, "parrot_calls": calls, "parrot_delay_s": 2}}), {})
        b.recordings.codec = Codec
        self.assertTrue(wait(lambda: all(s.radio and not s.radio_dirty for s in self.stations)))
        return a, b

    def test_records_and_sends_it_back(self):
        a, b = self.parrot()
        echoed, heard = [], a.calls.voice_rx

        def voice_rx(raw, *args):
            echoed.append(bytes(raw))
            heard(raw, *args)
        a.calls.voice_rx = voice_rx
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: a.calls.state() == b.calls.state() == voicecall.IN_CALL), "not answered by itself")
        self.assertTrue(wait(lambda: a.calls.call.peer_heard and b.calls.call.peer_heard), "no hello")
        send, spoken = a.radio.transmit, []

        def transmit(payload, *args, **kw):
            if voicefec.unpack(payload):
                spoken.append(bytes(payload))
                if len(spoken) == 4:                          # the fourth packet never arrives
                    return 0.02
            return send(payload, *args, **kw)
        a.radio.transmit = transmit
        ident, why = a.talk_start()
        self.assertIsNone(why)
        for _ in range(7):
            time.sleep(0.3)
            a.talk_keep(ident)
        a.talk_stop(ident)
        self.assertTrue(wait(lambda: b.recordings.list() and b.recordings.list()[0]["echo_sent"], 15), "no echo")
        rec = b.recordings.list()[0]
        self.assertEqual((rec["call"], rec["lost_numbers"]), (a._my_call(), [3]))
        self.assertEqual(rec["received"], rec["total"] - 1)
        self.assertEqual(rec["echo_sent"], rec["received"])
        self.assertAlmostEqual(rec["distance_km"], 14.46, delta=0.1)
        self.assertIsNotNone(rec["rssi_avg"])
        back = [p for p in echoed if voicefec.unpack(p)]
        self.assertEqual(back, spoken[:3] + spoken[4:])         # unchanged, the lost one still missing
        self.assertTrue(wait(lambda: b.recordings.list()[0]["audio"]), "no audio")
        self.assertIsNotNone(b.recordings.path(rec["name"] + ".wav"))
        self.assertIsNone(b.recordings.path("../config.json"))
        self.assertIn(rec["name"], b.recordings.csv())
        self.assertEqual(a.recordings.list(), [])

    def test_a_damaged_packet_is_repaired(self):
        a, b = self.parrot()
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: a.calls.call.peer_heard and b.calls.call.peer_heard), "no hello")
        send, spoken = a.radio.transmit, []

        def transmit(payload, *args, **kw):
            if voicefec.unpack(payload):
                spoken.append(bytes(payload))
                if len(spoken) == 4:                          # a few bits of the fourth are wrong
                    bad = bytearray(payload)
                    for i in (5, 20, 40):
                        bad[i] ^= 1
                    a.radio.deliver_damaged(bytes(bad), (kw["freq_mhz"], kw["sf"]))
                    return 0.02
            return send(payload, *args, **kw)
        a.radio.transmit = transmit
        ident, why = a.talk_start()
        self.assertIsNone(why)
        for _ in range(7):
            time.sleep(0.3)
            a.talk_keep(ident)
        a.talk_stop(ident)
        self.assertTrue(wait(lambda: b.recordings.list() and b.recordings.list()[0]["echo_sent"], 15), "no echo")
        rec = b.recordings.list()[0]
        self.assertEqual((rec["lost_numbers"], rec["broken"], rec["repaired"]), ([], 1, 1))
        self.assertEqual(rec["received"], rec["total"])

    def test_both_ends_keep_a_record(self):
        a, b = self.parrot()
        self.assertEqual(a.change_settings({"voice": {"record": True}}), {})
        a.recordings.codec = Codec
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: a.calls.call.peer_heard and b.calls.call.peer_heard), "no hello")
        ident, why = a.talk_start()
        self.assertIsNone(why)
        for _ in range(5):
            time.sleep(0.3)
            a.talk_keep(ident)
        a.talk_stop(ident)
        done = lambda: a.recordings.list() and a.recordings.list()[0]["received"] is not None and a.recordings.list()[0]["audio"]
        self.assertTrue(wait(done, 15), "no record of the echo")
        records = a.recordings.list()
        self.assertEqual(len(records), 1)                      # what was sent and what came back are one record
        rec = records[0]
        self.assertEqual((rec["kind"], rec["call"]), ("mine", "K6ATV-4"))
        self.assertEqual(rec["received"], rec["total"])
        self.assertEqual(rec["identical"], rec["total"])
        self.assertEqual(rec["base_heard"]["got"], rec["total"])
        self.assertAlmostEqual(rec["distance_km"], 14.46, delta=0.1)
        self.assertEqual(rec["position_from"], "the fixed position")
        self.assertIn("mine", a.recordings.csv())

    def test_a_call_that_gets_nowhere_is_recorded(self):
        a, b = self.parrot(calls="N6ABC")
        self.assertEqual(a.change_settings({"voice": {"record": True}}), {})
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: a.calls.state() == voicecall.IDLE and a.calls.call.reason))
        a.calls.call.reason = ""                              # declined is not a failure of the link
        self.assertEqual(a.recordings.list(), [])
        a.radio.transmit = lambda *args, **kw: 0.02           # nothing gets out
        a.messenger.send_control = lambda to, text: {"state": "failed", "to": to}
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: a.recordings.list(), 10), "not recorded")
        self.assertEqual(a.recordings.list()[0]["failed"], "No answer")

    def test_answers_nobody_else(self):
        a, b = self.parrot(calls="N6ABC")
        self.assertIsNone(a.calls.start("K6ATV-4"))
        self.assertTrue(wait(lambda: a.calls.state() == voicecall.IDLE and a.calls.call.reason), "no answer")
        self.assertEqual((a.calls.call.reason, b.calls.state()), ("Declined", voicecall.IDLE))


for name in [n for n in dir(TwoStations) if n.startswith("test_")]:
    setattr(Parrot, name, None)                 # already run above


class ParrotConcentrator(Parrot):
    profile = "rak2287_433"


class TwoConcentrators(TwoStations):
    profile = "rak2287_433"


class Recordings(unittest.TestCase):
    def test_the_count_is_of_all_of_them_not_only_those_listed(self):
        with tempfile.TemporaryDirectory() as folder:
            store = parrot.Store(folder)
            for i in range(3):
                store.save({"name": store.new_name("N0PAL-4", 1_000_000 + i), "call": "N0PAL-4", "packets": []})
            self.assertEqual((store.count(), len(store.list(limit=2))), (3, 2))


if __name__ == "__main__":
    unittest.main()
