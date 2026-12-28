"""A pretend radio for trying the station without a HAT (--simulate).

It "hears" a few made-up stations now and then, and keeps
what the station transmits in `sent` so tests can check it.
"""

import random
import time

from . import lacf3
from .sx126x import airtime_s

PLAIN = b"<\xff\x01"

SAMPLE_PACKETS = [
    b"N0TEST-7>APLRT1,WIDE1-1:!3704.20N/12133.80W>Test tracker on the trail",
    b"N0TEST-9>APLRT1,WIDE1-1:!3711.55N/12129.43W[Hiker /A=001820",
    b"N0DEMO-10>APLRG1,WIDE1-1:!3700.60N/12134.12WL LoRa iGate 433.775 MHz",
    b"N0DEMO-11>APLRT1,WIDE1-1:>Balloon payload test, all systems nominal",
    b"N0TEST-5>APLRT1:!3658.00N/12140.00W-Base station",
]


class SimRadio:
    def __init__(self, prof=None):
        self.parked = None                  # (MHz, SF) while on a voice channel
        self.settings = None
        self.sent = []
        self.sent_power = []
        self.next_rx = time.monotonic() + 3
        self.busy_for = 0                  # the next this-many channel checks find the channel busy
        self.cad_checks = 0

    def begin(self, settings):
        self.configure(settings)

    def configure(self, settings):
        self.settings = dict(settings)

    def start_rx(self):
        pass

    def poll(self):
        if time.monotonic() < self.next_rx:
            return None
        self.next_rx = time.monotonic() + random.uniform(8, 20)
        text = random.choice(SAMPLE_PACKETS)
        frame = PLAIN + text
        if lacf3.available() and random.random() < 0.5:    # this test branch: half of the pretend traffic is LACF 3
            frame = lacf3.encode(text) or frame
        if random.random() < 0.05:
            return (None, -128.0, -14.5, 0)                # an occasional CRC error
        return (frame, round(random.uniform(-125, -80), 1), round(random.uniform(-12, 9), 2),
                random.randint(-400, 400))

    def channel_busy(self):
        """Listen before talk: the pretend channel is busy for the next `busy_for` checks (tests set it)."""
        self.cad_checks += 1
        if self.busy_for > 0:
            self.busy_for -= 1
            return True
        return False

    def rssi_now(self):
        return round(random.gauss(-112, 2), 1)

    def park(self, channel):
        self.parked = channel

    def transmit(self, payload, chip_dbm=None, sf=None, freq_mhz=None):
        s = self.settings
        self.sent_freq = getattr(self, "sent_freq", []) + [freq_mhz or float(s["freq_mhz"])]
        self.sent_power.append(s["chip_dbm"] if chip_dbm is None else min(chip_dbm, s["chip_dbm"]))
        self.sent_sf = getattr(self, "sent_sf", []) + [int(sf or s["sf"])]
        t = airtime_s(len(payload), int(sf or s["sf"]), float(s["bw_khz"]), int(s["cr"]), int(s["preamble"]))
        self.sent.append(bytes(payload))
        return t

    def close(self):
        pass
