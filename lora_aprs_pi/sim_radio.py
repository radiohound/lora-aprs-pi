"""A pretend radio for trying the station without a HAT (--simulate).

It "hears" a few made-up stations now and then, and keeps
what the station transmits in `sent` so tests can check it.

With --simulate (chatty), pretend stations also react: a digipeater repeats
your beacon, stations acknowledge your messages, and an iGate answers ?APRSSR.
Tests leave it quiet.
"""

import json
import random
import time

from . import aprs, digi, frames, lacf3
from .sx126x import airtime_s

PLAIN = b"<\xff\x01"

SAMPLE_PACKETS = [
    b"N0TEST-7>APLRT1,WIDE1-1:!3704.20N/12133.80W>Test tracker on the trail",
    b"N0TEST-9>APLRT1,WIDE1-1:!3711.55N/12129.43W[Hiker /A=001820",
    b"N0DEMO-10>APLRG1,WIDE1-1:!3700.60N/12134.12WL LoRa iGate 433.775 MHz",
    b"N0DEMO-11>APLRT1,WIDE1-1:>Balloon payload test, all systems nominal",
    b"N0TEST-5>APLRT1:!3658.00N/12140.00W-Base station",
]

PRETEND_DIGI = "N0DEMO-1"
CHATTY_PACKETS = [                     # only with --simulate: the digipeater itself, and a station heard only through it
    b"N0DEMO-1>APLRG1:!3701.90N/12137.20W#Hill digipeater (pretend)",
    b"N0TEST-3>APZPGR,N0DEMO-1*:!3702.40N/12131.00W[Heard through the hill",
]
ASKED_STATION = "N0DEMO-10"            # the pretend iGate that answers ?APRSSR
PRETEND_PLACES = {                     # where the pretend map has them, as in the packets above
    "N0DEMO-1": (37.0317, -121.6200), "N0DEMO-10": (37.0100, -121.5687), "N0DEMO-3": (36.9300, -121.4500),
    "N0TEST-3": (37.0400, -121.5167), "N0TEST-5": (36.9667, -121.6667), "N0TEST-9": (37.1925, -121.4905),
    "N0TEST-21": (37.1200, -121.7500), "N0TEST-7": (37.0700, -121.5633),
}


def pretend_map(now=None):
    """The map's data file for the pretend stations, as the real one is laid out."""
    now = time.time() if now is None else now
    links = [("N0TEST-3", PRETEND_DIGI, 14, -101.0, 14.0, 300), ("N0TEST-9", PRETEND_DIGI, 6, -121.0, 1.5, 1200),
             ("N0TEST-5", PRETEND_DIGI, 3, -112.0, 7.0, 2400), ("N0TEST-21", PRETEND_DIGI, 1, -123.0, -0.5, 7200),
             ("N0TEST-7", ASKED_STATION, 9, -97.0, 20.0, 600), ("N0DEMO-3", PRETEND_DIGI, 31, -108.0, 9.0, 900)]
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"kind": "station", "name": name},
         "geometry": {"type": "Point", "coordinates": [lon, lat]}} for name, (lat, lon) in PRETEND_PLACES.items()] + [
        {"type": "Feature", "properties": {"kind": "link", "tx": tx, "rx": rx, "n": n, "rssi": rssi, "margin": margin,
                                           "snr": margin - 20, "sf": 12,          # as the real file: margin = SNR - limit
                                           "last": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - ago))}}
        for tx, rx, n, rssi, margin, ago in links]}).encode()


class SimRadio:
    chatty = False                     # set by --simulate (see __main__)

    def __init__(self, prof=None):
        self.parked = None                  # (MHz, SF) while on a voice channel
        self.settings = None
        self.sent = []
        self.sent_power = []
        self.next_rx = time.monotonic() + 3
        self.busy_for = 0                  # the next this-many channel checks find the channel busy
        self.cad_checks = 0
        self.replies = []              # (due, frame, rssi, snr), soonest first

    def begin(self, settings):
        self.configure(settings)

    def configure(self, settings):
        self.settings = dict(settings)

    def start_rx(self):
        pass

    def poll(self):
        if self.replies and time.monotonic() >= self.replies[0][0]:
            _, frame, rssi, snr = self.replies.pop(0)
            return (frame, rssi, snr, 120)
        if time.monotonic() < self.next_rx:
            return None
        self.next_rx = time.monotonic() + random.uniform(8, 20)
        text = random.choice(SAMPLE_PACKETS + (CHATTY_PACKETS if self.chatty else []))
        frame = PLAIN + text
        if self.chatty and text is CHATTY_PACKETS[0] and lacf3.available():      # it says what it is
            frame = lacf3.encode(text, lacf3.cap_pack(2, 0, 7, 1, 0, 22, 1)) or frame
        elif lacf3.available() and random.random() < 0.5:    # this test branch: half of the pretend traffic is LACF 3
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
        if self.chatty:
            self._react(bytes(payload), int(sf or s["sf"]), float(s["bw_khz"]))
        return t

    def _reply(self, delay, frame, rssi, snr):
        self.replies.append((time.monotonic() + delay, frame, rssi, snr))
        self.replies.sort(key=lambda r: r[0])

    def _react(self, frame, sf, bw_khz):
        """What the pretend stations do about a packet we just sent."""
        got = frames.decode(frame)
        pkt = aprs.parse(got["text"]) if got.get("text") else None
        if not pkt or "*" in pkt["path"]:
            return                                   # not one of our own packets
        me = pkt["source"]
        if pkt["type"] == "position":                # the digipeater repeats the beacon, if its path asks for one
            again, _ = digi.decide(got["text"], PRETEND_DIGI, "fill-in")
            if again is None:
                return
            if got["format"] == "lacf3":
                report = digi.rxt_tuple(-97, 6.5, 150, 1500, sf, bw_khz)
                repeat = digi.build_frame(frame, "lacf3", again, PRETEND_DIGI, report)
            else:
                repeat = frames.encode(again)
            if repeat:
                self._reply(3, repeat, -101.0, 7.25)
        elif pkt["type"] == "message":
            to, info = pkt["addressee"].upper(), pkt["info"]
            text, brace, number = info[11:].partition("{")
            if text == "?APRSSR" and to == ASKED_STATION:
                answer = f"{to}>APLRG1::{me:<9}: -108dBm / 3.50dB / 230Hz *ab*"
                self._reply(4, frames.encode(answer.encode()), -104.0, 5.0)
            elif brace and to.startswith("N0"):
                ack = f"{to}>APLRT1::{me:<9}:ack{number.partition('}')[0]}"
                self._reply(3, frames.encode(ack.encode()), -104.0, 5.0)

    def close(self):
        pass
