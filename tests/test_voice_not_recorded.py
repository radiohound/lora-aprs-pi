"""Voice is never recorded on MQTT, neither heard nor sent, and never digipeated or gated."""

import collections
import os
import tempfile
import unittest

from lora_aprs_pi import mqtt, voice
from lora_aprs_pi.station import Station


class Feed:
    def __init__(self):
        self.lines = []

    def publish(self, kind, event):
        if event is not None:
            self.lines.append((kind, event))


class TestVoiceNotRecorded(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.st = Station(os.path.join(self.dir.name, "config.json"), simulate=True)
        self.st.cfg["station"]["callsign"] = "N0TST-3"
        self.st.cfg["digi"]["mode"] = "wide"
        self.st._open_radio()
        self.st.events = mqtt.Events("N0TST-3", self.st.cfg["radio"])
        self.st.mqtt = self.feed = Feed()

    def tearDown(self):
        self.st.mqtt = None
        self.st.radio.close()
        self.dir.cleanup()

    def test_voice_heard_is_not_published_repeated_or_gated(self):
        packet = bytes([voice.K_VOICE << 4 | 1, 0, 0]) + bytes(50)      # 53 bytes, as heard on the air
        for sf in (None, 7):                                        # the main channel, and a multi-SF receiver
            heard = sf and {"sf": sf, "bw_khz": 125.0, "cr": 5, "freq_mhz": 434.1}
            self.st._received(packet, -90.0, 5.0, 0, heard)
        self.assertEqual(self.feed.lines, [])
        self.assertEqual(self.st.digi_jobs, [])
        self.assertEqual(self.st.counts["gated"], 0)

    def test_voice_sent_is_not_published(self):
        self.st.phone_voice.on, self.st.phone_voice.sf = True, 7
        self.st.phone_voice.queue = collections.deque([bytes(53)])
        self.st._phone_voice_send()                                 # a phone's push-to-talk
        self.st.calls._transmit(bytes(53))                          # calls and parrot replays
        self.assertEqual(len(self.st.radio.sent), 2)
        self.assertEqual(self.feed.lines, [])


if __name__ == "__main__":
    unittest.main()
