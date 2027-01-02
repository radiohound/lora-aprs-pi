"""What this station has learned about the others: the record behind the Stations pages.

One entry per callsign, kept in stations.json beside the settings so a restart does not forget it.
Only what was seen is stored: when a station was heard directly and how strongly, what it did
that shows it heard us, and what it said about itself (the capability bytes of LACF 3). The pages
say "not known" for the rest. Nothing is guessed, and nothing is asked on air from here.

"Heard us" evidence, strongest first:
  report  a LACF relay's report on our beacon, or an answer to ?APRSSR: how strongly
  call    what a station in a voice call says it hears of us: how strongly
  repeat  it relayed one of our packets, first in the path
  ack     it acknowledged one of our messages, without a digipeater in between
"""

import json
import logging
import math
import os
import re
import threading
import time

from . import aprs, digi, hardware, neighbours, power

log = logging.getLogger("stations")

VERSION = 1
MAX_STATIONS = 500
KEEP_S = 30 * 86400
SAVE_EVERY_S = 60
BEACONS = 12                     # how many of our own beacons "of your last 12" looks back on
BEACON_ECHO_S = 600              # a repeat counts for a beacon sent at most this long ago
RECENT_S = 24 * 3600             # "Who hears you" lists what is this recent
STRONG_DB, GOOD_DB = 12, 3       # dB above what the receiver needs
POINT_S = 600                    # one point on a signal chart for each ten minutes
HISTORY_S = 24 * 3600            # how far back the signal charts and "Who it hears" go
HEARS_MAX = 40                   # stations one station is known to hear
TRAIL_S = 7 * 86400              # how long the places our beacons were sent from are kept, for the map
TRAIL_MAX = 2000                 # and how many of them at most
ROUTES_MAX = 8                   # ways one station's packets have reached us
ROUTE_DAYS = 7
TOLERANCE_DB = 6                 # two radios' readings differ by a few dB: less than this is not a difference
SATURATED_SNR = 5                # above this the SNR no longer follows the signal, so it says nothing of noise
MAP_S = 7 * 86400                # how old a report from the public map may be, and our reading beside it

# path entries that are not stations
_ALIAS = re.compile(r"^(WIDE|TRACE|RELAY|ECHO|GATE)\d?(-\d{1,2})?$|^(RFONLY|NOGATE|TCPIP|TCPXX|IGATE|I|qA.)$", re.I)
_SIGNAL_ANSWER = re.compile(r"^\s*(-?\d{1,3})\s*dBm\s*/\s*(-?\d{1,2}(?:\.\d+)?)\s*dB\s*/\s*(-?\d+)\s*Hz")

# what the destination address says about the program that sent a packet
APPS = {"APLRG1": "iGate or digipeater", "APLRT1": "Tracker", "APLPIK": "Pi station", "APZPGR": "Pager or T-Deck"}
SYMBOLS = {"/-": "Home station", "/>": "Car", "/[": "Person on foot", "/b": "Bicycle", "/O": "Balloon",
           "/_": "Weather station", "/y": "Home station", "/k": "Truck", "/<": "Motorcycle"}


def used_hops(path):
    """The stations that relayed a packet, in order, as [(position in the path, call)]."""
    hops = [h for h in (path or "").split(",") if h]
    last = max((i for i, h in enumerate(hops) if h.endswith("*")), default=-1)
    out = []
    for i, h in enumerate(hops[:last + 1]):
        call = h.rstrip("*").upper()
        if call and not _ALIAS.match(call):
            out.append((i, call))
    return out


def transmitter(entry):
    """Who put a received packet on the air, and what it was: (call, "pos", "msg", "rep" or None). The last relay for a
    repeated packet; (None, None) when that relay gave no name, or the packet could not be read."""
    source = (entry.get("source") or "").upper()
    if not source:
        return None, None
    used = used_hops(entry.get("path"))
    if used:
        return used[-1][1], "rep"
    if "*" in (entry.get("path") or ""):
        return None, None
    return source, {"position": "pos", "message": "msg"}.get(entry.get("type"))


def signal_answer(text):
    """(rssi, snr) from an answer to ?APRSSR such as " -95dBm / 6.00dB / 120Hz *ab*", or None."""
    m = _SIGNAL_ANSWER.match(text or "")
    return (int(m.group(1)), float(m.group(2))) if m else None


def answer_offset_hz(text):
    """The frequency error in the same answer, or None."""
    m = _SIGNAL_ANSWER.match(text or "")
    return int(m.group(3)) if m else None


def grade(rssi, snr, sf, bw_khz):
    """3 strong, 2 good, 1 weak: how far above what a receiver needs at that speed."""
    m = power.margin_db(rssi, snr, sf if sf in power.REQUIRED_SNR else 12, bw_khz or 125)
    return 3 if m >= STRONG_DB else 2 if m >= GOOD_DB else 1


def _link_margin(link):
    """dB to spare on a link from the map, by the same rule as our own readings (the map's figure where a part of it
    is missing)."""
    if link.get("rssi") is None or link.get("snr") is None or link.get("sf") not in power.REQUIRED_SNR:
        return link.get("margin")
    return power.margin_db(link["rssi"], link["snr"], link["sf"])


def _heard_by(public, me, now):
    """{call: link}: the stations the public map says heard us within a week, the latest report of each."""
    out = {}
    if not me or me == "N0CALL":
        return out
    for link in public or []:
        call = link["rx"]
        if link["tx"] != me or call in (me, "N0CALL") or now - link["t"] > MAP_S:
            continue
        if call not in out or link["t"] > out[call]["t"]:
            out[call] = link
    return out


def _map_signal(link):
    """A report from the map in the shape of StationLog._level."""
    margin, rssi = _link_margin(link), link.get("rssi")
    return {"t": link["t"], "rssi": None if rssi is None else round(rssi), "snr": link.get("snr"),
            "level": None if margin is None or rssi is None else _level_of(margin)}


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _level_of(margin):
    return 3 if margin >= STRONG_DB else 2 if margin >= GOOD_DB else 1


def _relay_report(pkt, position):
    """What the relay at this place in the path said it heard of the one before it (LACF 3), or None."""
    for t in (pkt.get("lacf") or {}).get("rxt") or []:
        if t.get("index") == position:
            signal = digi.rxt_signal(t["bytes"])
            if signal:
                return {"rssi": signal[0], "snr": signal[1], "fo": digi.rxt_offset_hz(t["bytes"])}
    return None


def judge(them_rssi, them_snr, you_rssi, you_snr, their_dbm, our_dbm):
    """(verdict, extra dB, noise dB) for a station heard both ways. them_*: what it said it heard of us;
    you_*: what we heard of it. The path is the same both ways, so the two strengths should differ by the two
    transmit powers only. extra > 0: we hear it better than it hears us. noise > 0: more noise here."""
    if their_dbm is None or our_dbm is None:
        return "unknown", None, None
    extra = (you_rssi - their_dbm) - (them_rssi - our_dbm)
    # Below the noise some radios report the signal's own strength, and others mostly that of the noise (then
    # rssi + snr is the signal). We can't tell which, so a difference counts only if it holds either way.
    other = extra + min(you_snr, 0) - min(them_snr, 0)
    if min(abs(extra), abs(other)) > TOLERANCE_DB and (extra > 0) == (other > 0):
        return "check", extra, None
    weak, strong = min(them_snr, you_snr), max(them_snr, you_snr)
    if strong < SATURATED_SNR or weak < 0:
        noise = (them_snr - our_dbm) - (you_snr - their_dbm)
        # a saturated SNR only means "at least this much", so then it can only count against the other end
        holds = strong < SATURATED_SNR or (them_snr > you_snr) == (noise > 0)
        if holds and abs(noise) > TOLERANCE_DB:
            return "noise", extra, noise
    return "normal", extra, None


def _explain(rows):
    """The sentence under each compared station. Who to suspect depends on how the others came out."""
    fine = any(r["verdict"] in ("normal", "noise") for r in rows)
    for r in rows:
        gap, mine, theirs = r["you"] - r["them"], r["our_dbm"], r["their_dbm"]
        if r["verdict"] == "unknown":
            unknown = "how much power it sends" if theirs is None else "what power you sent"
            apart = f"{abs(gap)} dB apart" if gap else "The same both ways"
            text = f"{apart}, but {unknown} is not known."
        elif r["verdict"] == "normal" and r.get("weak"):
            text = "The two agree, allowing for the power each sends."
        elif r["verdict"] == "noise" and r.get("weak"):
            here = r["noise"] > 0
            text = (f"Below the noise, so only clearness can be compared: {abs(round(r['noise']))} dB worse at "
                    + ("your end: more noise here, or it sends less than set." if here
                       else "its end: more noise there, or you send less than set."))
        elif r["verdict"] == "normal":
            text = (f"It sends {theirs} dBm and you send {mine}. That explains the difference."
                    if abs(gap) > TOLERANCE_DB else "About the same both ways.")
        elif r["verdict"] == "noise":
            lead = "As strong both ways" if abs(gap) <= TOLERANCE_DB else "The powers explain the strengths"
            text = f"{lead}, but {abs(round(r['noise']))} dB closer to the noise where {'you are' if r['noise'] > 0 else 'it is'}."
        else:
            weak_here = r["extra"] < 0                           # we hear it worse than the powers say we should
            same = any(o is not r and o["verdict"] == "check" and (o["extra"] < 0) == weak_here for o in rows)
            if weak_here:
                text = f"It sends {theirs} dBm and you {mine}, yet you hear it " + (
                    f"{-gap} dB weaker than it hears you." if gap < 0 else f"only {gap} dB stronger than it hears you.")
                text += (" Others come in weak too: check your receiver." if same else
                         " No other station shows this: check its transmitter." if fine else " Check its transmitter, or your receiver.")
            else:
                text = f"It sends {theirs} dBm and you {mine}, yet it hears you " + (
                    f"{gap} dB weaker than you hear it." if gap > 0 else f"only {-gap} dB stronger than you hear it.")
                text += (" Others hear you weakly too: check your transmitter." if same else
                         " No other station shows this: check its receiver." if fine else " Check your transmitter, or its receiver.")
        r["text"] = text


def _blank(call, now):
    return {"call": call, "first": now, "last": now, "direct": None, "via": None, "tocall": None, "symbol": None,
            "pos": None, "lacf_t": None, "plain_t": None, "cap": None, "cap_t": None, "repeats_t": None,
            "internet_t": None, "voice_t": None, "heard_us": None, "report": None, "got": [], "asked_t": None,
            "events": {}, "hist": [], "told": [], "today": None, "hears": {}, "routes": {}}


class StationLog:
    def __init__(self, path, call_fn, clock=time.time, radio_fn=lambda: {"sf": 12, "bw_khz": 125}):
        self.path, self.call_fn, self.clock = path, call_fn, clock
        self.radio_fn = radio_fn         # our SF and bandwidth, for packets whose radio does not say
        self.lock = threading.RLock()
        self.stations = {}
        self.beacons = []            # ours, oldest first: {"n", "t", "info", "power"}
        self.trail = []              # where they were sent from: {"n", "t", "lat", "lon", "by": {call: [level, rssi]}}
        self.next_beacon = 1
        self.powers = {}             # what the user says a station sends with: {call: dBm}
        self.dirty = False
        self.saved_at = 0.0
        self.load()

    # ---- keeping it ----

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("version") != VERSION:
                return
            now = self.clock()
            for call, e in data["stations"].items():
                if now - e["last"] < KEEP_S:
                    self.stations[call] = dict(_blank(call, e["last"]), **e)
            self.beacons = data.get("beacons", [])[-BEACONS:]
            self.trail = [p for p in data.get("trail", []) if now - p["t"] < TRAIL_S][-TRAIL_MAX:]
            self.next_beacon = data.get("next_beacon", 1)
            self.powers = {str(c): v for c, v in data.get("powers", {}).items() if type(v) is int}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("could not read %s: %s", self.path, exc)
            self.stations, self.beacons, self.trail, self.powers = {}, [], [], {}

    def flush(self, force=False):
        """Write what changed, at most once a minute: the SD card should not wear for a station list."""
        with self.lock:
            if not self.dirty or (not force and self.clock() - self.saved_at < SAVE_EVERY_S):
                return
            data = json.dumps({"version": VERSION, "stations": self.stations, "beacons": self.beacons,
                               "next_beacon": self.next_beacon, "trail": self.trail, "powers": self.powers},
                              separators=(",", ":"))
            self.dirty, self.saved_at = False, self.clock()
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(self.path + ".tmp", self.path)
        except OSError as exc:
            log.warning("could not save %s: %s", self.path, exc)

    def set_power(self, call, dbm):
        """The user's word for what call sends with, for Compare both ways. None forgets it."""
        with self.lock:
            self.powers.pop(call, None)
            if dbm is not None:
                self.powers[call] = dbm
                while len(self.powers) > MAX_STATIONS:
                    del self.powers[next(iter(self.powers))]
            self.dirty = True
        self.flush(force=True)                                  # typed in by hand: don't leave it to the minute

    def _entry(self, call, now):
        e = self.stations.get(call)
        if e is None:
            if len(self.stations) >= MAX_STATIONS:
                del self.stations[min(self.stations, key=lambda c: self.stations[c]["last"])]
            e = self.stations[call] = _blank(call, now)
        e["last"] = now
        self.dirty = True
        return e

    def _mine(self, call):
        me = (self.call_fn() or "").upper()
        return not call or call == me or call == "N0CALL"

    # ---- what was seen ----

    def packet(self, pkt, now=None):
        """A packet received from the air: the station's own entry dict (parsed header, signal, LACF details)."""
        now = self.clock() if now is None else now
        source = (pkt.get("source") or "").upper()
        if not source:
            return
        used = used_hops(pkt.get("path"))
        with self.lock:
            self._relays_heard(pkt, source, used, now)
            # the last relay is the one whose transmission we received
            if used:
                relay = used[-1][1]
                if not self._mine(relay):
                    r = self._entry(relay, now)
                    r["direct"] = self._signal(pkt, now)
                    self._point(r["hist"], now, self._margin(r["direct"]))
            for _, call in used:
                if not self._mine(call):
                    self._entry(call, now)["repeats_t"] = now
            if source == (self.call_fn() or "").upper():
                self._own_packet(pkt, used, now)
                return
            if self._mine(source):
                return
            if used and not self._mine(used[-1][1]):
                last = self.stations[used[-1][1]]
                last["events"]["passed"] = {"t": now, "x": source}
                self._count(last, "passed", now)
            e = self._entry(source, now)
            self._count(e, "heard", now)
            self._route(e, pkt, used, now)
            dest = (pkt.get("dest") or "").upper()
            if dest:
                e["tocall"] = dest
            e["lacf_t" if pkt.get("format") == "lacf3" else "plain_t"] = now
            cap = (pkt.get("lacf") or {}).get("capabilities")
            if cap:
                e["cap"], e["cap_t"] = neighbours.describe(cap), now      # the sender's, also after a relay
            if pkt.get("lat") is not None and pkt.get("type") != "object":
                e["pos"] = {"lat": pkt["lat"], "lon": pkt["lon"], "t": now}
                e["symbol"] = pkt.get("symbol")
            # a third-party packet on the air is an iGate passing on something from the internet
            info = pkt.get("info") or ""
            if info.startswith("}") and "TCPIP" in info and not used:
                e["internet_t"] = now
                e["events"]["internet"] = {"t": now}
            if used:
                e["via"] = {"t": now, "by": used[-1][1]}
                e["events"]["relayed"] = {"t": now, "x": used[-1][1]}
            else:
                e["direct"] = self._signal(pkt, now)
                self._point(e["hist"], now, self._margin(e["direct"]))
                to_us = pkt.get("type") == "message" and (pkt.get("addressee") or "").upper() == (self.call_fn() or "").upper()
                e["events"]["message" if to_us else "own"] = {"t": now, "x": pkt.get("type") or "packet"}

    @staticmethod
    def _signal(pkt, now):
        return {"t": now, "rssi": pkt.get("rssi"), "snr": pkt.get("snr"), "sf": pkt.get("sf"), "bw": pkt.get("bw_khz"),
                "fo": pkt.get("freq_err_hz")}

    def _margin(self, signal, radio=None):
        """dB to spare on a signal, reckoned as everywhere else here (power.margin_db), at the speed it came in
        (ours, where the radio does not say)."""
        if not signal or signal.get("rssi") is None or signal.get("snr") is None:
            return None
        radio = radio or self.radio_fn()
        sf = signal.get("sf") or radio["sf"]
        return power.margin_db(signal["rssi"], signal["snr"], sf if sf in power.REQUIRED_SNR else 12,
                               signal.get("bw") or radio["bw_khz"])

    @staticmethod
    def _point(series, now, margin):
        """One more reading for a chart, as [time, dB to spare, how many]: readings within the same ten minutes
        are averaged into one point, and points older than a day go."""
        if margin is None:
            return
        if series and now // POINT_S == series[-1][0] // POINT_S:
            t, mean, n = series[-1]
            series[-1] = [t, round((mean * n + margin) / (n + 1), 1), n + 1]
        else:
            series.append([int(now), round(margin, 1), 1])
        while series and series[0][0] < now - HISTORY_S:
            series.pop(0)

    @staticmethod
    def _count(e, what, now):
        day = _day(now)
        if not e["today"] or e["today"]["day"] != day:
            e["today"] = {"day": day, "heard": 0, "passed": 0}
        e["today"][what] += 1

    def _relays_heard(self, pkt, source, used, now):
        """Each relay in a path heard the one before it: kept by the hour, for "Who it hears"."""
        before, at = source, -1
        for position, call in used:
            # only where both are next to each other: a relay that gave no name in between breaks the chain
            if position == at + 1 and not self._mine(call) and before not in (call, "N0CALL"):
                e = self._entry(call, now)
                h = e["hears"].get(before)
                if h is None:
                    if len(e["hears"]) >= HEARS_MAX:
                        del e["hears"][min(e["hears"], key=lambda c: e["hears"][c]["t"])]
                    h = e["hears"][before] = {"t": now, "h": {}, "sig": None}
                h["t"] = now
                hour = int(now // 3600)
                h["h"][str(hour)] = h["h"].get(str(hour), 0) + 1
                for old in [k for k in h["h"] if int(k) <= hour - HISTORY_S // 3600]:
                    del h["h"][old]
                report = _relay_report(pkt, position)
                if report:
                    h["sig"] = dict(report, t=now, sf=pkt.get("sf"), bw=pkt.get("bw_khz"))
            before, at = call, position

    def _route(self, e, pkt, used, now):
        """The way a station's packet reached us, leg by leg, for "Way there". Not kept when a relay that gave no
        name was in between, or when we were one of the relays."""
        relays = [call for _, call in used]
        if [p for p, _ in used] != list(range(len(used))) or e["call"] in relays or any(self._mine(c) for c in relays):
            return
        key = ",".join(relays)                                  # "" : heard directly
        route = e["routes"].get(key)
        if route is None:
            if len(e["routes"]) >= ROUTES_MAX:
                del e["routes"][min(e["routes"], key=lambda k: e["routes"][k]["t"])]
            route = e["routes"][key] = {"t": now, "d": {}, "legs": [None] * (len(relays) + 1)}
        route["t"] = now
        route["d"][_day(now)] = route["d"].get(_day(now), 0) + 1
        for old in [d for d in route["d"] if d < _day(now - (ROUTE_DAYS - 1) * 86400)]:
            del route["d"][old]
        for i in range(len(relays)):                            # leg i: how relay i heard the one before it
            report = _relay_report(pkt, i)
            if report:
                route["legs"][i] = dict(report, t=now, sf=pkt.get("sf"), bw=pkt.get("bw_khz"))
        route["legs"][-1] = self._signal(pkt, now)              # the last leg: how we heard it

    def _own_packet(self, pkt, used, now):
        """One of ours came back: the first relay heard it from us."""
        if not used:
            return
        index, call = used[0]
        if self._mine(call):
            return
        e = self._entry(call, now)
        beacon = next((b for b in reversed(self.beacons)
                       if b["info"] == pkt.get("info") and now - b["t"] <= BEACON_ECHO_S), None)
        e["heard_us"] = {"t": now, "how": "repeat"}
        exact = pkt.get("digi_report")
        if exact and exact.get("digi", "").upper() == call:
            e["report"] = {"t": now, "rssi": exact["rssi"], "snr": exact["snr"], "sf": pkt.get("sf"),
                           "bw": pkt.get("bw_khz"), "how": "report", "power": beacon["power"] if beacon else None,
                           "fo": (_relay_report(pkt, index) or {}).get("fo")}
            self._point(e["told"], now, self._margin(e["report"]))
        if beacon and beacon["n"] not in e["got"]:
            oldest = self.beacons[0]["n"]
            e["got"] = [n for n in e["got"] if n >= oldest] + [beacon["n"]]
        if beacon:
            point = next((p for p in reversed(self.trail) if p["n"] == beacon["n"]), None)
            if point is not None:
                if exact and exact.get("digi", "").upper() == call:
                    margin = self._margin(e["report"])
                    point["by"][call] = [0 if margin is None else _level_of(margin), round(exact["rssi"])]
                else:
                    point["by"].setdefault(call, [0, None])      # it passed it on, without saying how strong
        what = "beacon" if beacon or pkt.get("type") == "position" else "message" if pkt.get("type") == "message" else "packet"
        e["events"]["repeated"] = {"t": now, "x": what, "exact": bool(exact)}

    def beacon_sent(self, info, power_dbm, now=None, position=None):
        now = self.clock() if now is None else now
        with self.lock:
            if position is not None:
                self.trail = [p for p in self.trail if now - p["t"] < TRAIL_S][-(TRAIL_MAX - 1):]
                self.trail.append({"n": self.next_beacon, "t": int(now), "lat": round(position[0], 5),
                                   "lon": round(position[1], 5), "by": {}})
            self.beacons = (self.beacons + [{"n": self.next_beacon, "t": now, "info": info, "power": power_dbm}])[-BEACONS:]
            self.next_beacon += 1
            self.dirty = True

    def acked(self, call, direct, only_ack=True, now=None):
        """call acknowledged one of our messages. Only a direct ack shows that it heard us itself.
        only_ack: the packet was nothing but the ack (not a message of its own carrying one)."""
        now, call = self.clock() if now is None else now, (call or "").upper()
        if self._mine(call):
            return
        with self.lock:
            e = self._entry(call, now)
            if only_ack:
                e["events"].pop("message", None)
            e["events"]["ack"] = {"t": now, "direct": direct}
            if direct:
                e["heard_us"] = {"t": now, "how": "ack"}

    def report(self, call, rssi, snr, sf, bw_khz, how, power_dbm=None, now=None, freq_err_hz=None):
        """call said how strongly it received us (how: "answer" or "call")."""
        now, call = self.clock() if now is None else now, (call or "").upper()
        if self._mine(call):
            return
        with self.lock:
            e = self._entry(call, now)
            e["report"] = {"t": now, "rssi": rssi, "snr": snr, "sf": sf, "bw": bw_khz, "how": how, "power": power_dbm,
                           "fo": freq_err_hz}
            self._point(e["told"], now, self._margin(e["report"]))
            e["heard_us"] = {"t": now, "how": how}
            e["events"][how] = {"t": now, "rssi": rssi, "snr": snr}
            if how == "answer":
                e["events"].pop("message", None)           # the answer was that message

    def asked(self, call, now=None):
        now, call = self.clock() if now is None else now, call.upper()
        with self.lock:
            e = self.stations.get(call)                    # asking is not hearing it: "last" stays
            if e:
                e["asked_t"] = now
                e["events"]["asked"] = {"t": now}
                self.dirty = True

    def asked_recently(self, call, within_s, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            e = self.stations.get((call or "").upper())
            return bool(e and e["asked_t"] and now - e["asked_t"] < within_s)

    def voice(self, call, rssi, snr, sf, bw_khz=125, now=None):
        """We heard call talking, directly."""
        now, call = self.clock() if now is None else now, (call or "").upper()
        if self._mine(call):
            return
        with self.lock:
            e = self._entry(call, now)
            e["voice_t"] = now
            e["direct"] = {"t": now, "rssi": rssi, "snr": snr, "sf": sf, "bw": bw_khz}
            self._point(e["hist"], now, self._margin(e["direct"]))
            e["events"]["voice"] = {"t": now}

    # ---- for the web page ----

    def view(self, since, here, radio, now=None):
        """Every station with something to show since `since`, grouped for "Around you".

        here: our position as (lat, lon, ...) or None. radio: our sf and bw_khz, used where a
        packet did not say at what speed it came."""
        now = self.clock() if now is None else now
        with self.lock:
            out = []
            for e in self.stations.values():
                s = self._summary(e, since, here, radio)
                if s:
                    out.append(s)
        out.sort(key=lambda s: -s["t"])
        return out

    def _summary(self, e, since, here, radio):
        direct = e["direct"] if e["direct"] and e["direct"]["t"] >= since else None
        heard = e["heard_us"] if e["heard_us"] and e["heard_us"]["t"] >= since else None
        via = e["via"] if e["via"] and e["via"]["t"] >= since else None
        if not (direct or heard or via):
            return None
        group = "both" if direct and heard else "them" if heard else "you" if direct else "relay"
        report = e["report"] if heard and e["report"] and e["report"]["t"] >= since else None
        s = {"call": e["call"], "what": self._what(e), "group": group,
             "t": max(x["t"] for x in (direct, heard, via) if x),
             "you_hear": self._level(direct, radio), "hears_you": None,
             "can": (["VOICE"] if e["voice_t"] else []) + (["COMPACT"] if self._compact(e)[0] else [])}
        if heard:
            s["hears_you"] = self._level(report, radio) if report else {"t": heard["t"], "level": None}
        s.update(self._where(e, here))
        return s

    def heard_direct(self, here, radio):
        """The stations we have heard without a relay, newest first: the ones a voice call can reach."""
        with self.lock:
            out = []
            for e in sorted((e for e in self.stations.values() if e["direct"]), key=lambda e: -e["direct"]["t"]):
                d = e["direct"]
                out.append(dict(self._where(e, here), call=e["call"], what=self._what(e), time=d["t"],
                                rssi=None if d.get("rssi") is None else round(d["rssi"]),
                                level=self._level(d, radio)["level"]))
            return out

    @staticmethod
    def _level(signal, radio):
        if not signal or signal.get("rssi") is None or signal.get("snr") is None:
            return {"t": signal["t"], "level": None} if signal else None
        sf, bw = signal.get("sf") or radio["sf"], signal.get("bw") or radio["bw_khz"]
        return {"t": signal["t"], "rssi": round(signal["rssi"]), "snr": signal["snr"], "level": grade(signal["rssi"], signal["snr"], sf, bw)}

    @staticmethod
    def _where(e, here):
        if not here or not e["pos"]:
            return {"distance_km": None, "bearing": None}
        p = e["pos"]
        return {"distance_km": round(aprs.distance_km(here[0], here[1], p["lat"], p["lon"]), 1),
                "bearing": round(aprs.bearing_deg(here[0], here[1], p["lat"], p["lon"]))}

    @staticmethod
    def _what(e):
        """What to call it: what we saw it do, else what it said, else what its packets say it is."""
        role = (e["cap"] or {}).get("role")
        digi = bool(e["repeats_t"]) or role in ("digipeater", "iGate and digipeater")
        igate = bool(e["internet_t"]) or role == "iGate and digipeater"
        if digi and igate:
            return "iGate and digipeater"
        if digi:
            return "Digipeater"
        if igate:
            return "iGate"
        return APPS.get(e["tocall"]) or SYMBOLS.get(e["symbol"]) or "Station"

    @staticmethod
    def _compact(e):
        """Does it read compact (LACF) packets? (answer or None, how we know)"""
        if e["lacf_t"]:
            return True, "heard"
        cap = e["cap"]
        if cap:
            return (False if cap.get("plain_only") else True), "says"
        return None, None

    def _can(self, e, radio):
        """The capability rows of the station page: name, value to show (None: not known), and how we know."""
        cap = e["cap"] or {}
        role = cap.get("role")
        if e["repeats_t"]:
            repeats = ("Yes", "heard")
        elif role:
            repeats = ("Yes", "says") if role in ("digipeater", "iGate and digipeater") else ("No", "says")
        else:
            repeats = (None, None)
        if e["internet_t"]:
            internet = ("Yes", "heard")
        elif role == "iGate and digipeater":
            internet = ("Yes", "says")
        elif role == "digipeater":                      # a relay that is an iGate says so (role 5)
            internet = ("Not connected", "says")
        else:
            internet = (None, None)
        if cap.get("sf"):
            hears = (f"SF{cap['sf']}, {cap['bw_khz']} kHz", "says")
        elif e["heard_us"]:
            hears = (f"Your SF{radio['sf']}", "heard")
        else:
            hears = (None, None)
        compact, how = self._compact(e)
        dbm = cap.get("power_dbm")
        return [["Repeats packets", *repeats], ["Internet (APRS-IS)", *internet], ["Hears", *hears],
                ["Compact packets", None if compact is None else "Yes" if compact else "No", how],
                ["Voice", "Yes" if e["voice_t"] else None, "heard" if e["voice_t"] else None],
                ["Power", None if dbm is None else f"{dbm} dBm", None if dbm is None else "says"]]

    def _got(self, e):
        """(how many of our last beacons it is known to have got, how many there were)"""
        ids = {b["n"] for b in self.beacons}
        return len(ids.intersection(e["got"])), len(ids)

    def detail(self, call, here, radio, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            e = self.stations.get((call or "").upper())
            if not e:
                return None
            got, of = self._got(e)
            heard = e["heard_us"]
            events = sorted(({"kind": k, **v} for k, v in e["events"].items()), key=lambda v: -v["t"])[:6]
            out = {"call": e["call"], "what": self._what(e), "t": e["last"],
                   "plain_only_so_far": bool(e["plain_t"]) and not e["lacf_t"],
                   "you_hear": self._level(e["direct"], radio),
                   "via": e["via"],
                   "hears_you": {"t": heard["t"], "signal": self._level(e["report"], radio)} if heard else None,
                   "got": got, "of": of,
                   "can": self._can(e, radio), "events": events,
                   # only Ricardo's iGates and digipeaters answer ?APRSSR, and the question goes without a relay
                   "askable": e["tocall"] == "APLRG1" and bool(e["direct"]) and now - e["direct"]["t"] <= RECENT_S,
                   "asked_t": e["asked_t"]}
            out.update(self._where(e, here))
            return out

    def hears_us(self, here, radio, now=None, public=None, positions=None):
        """The "Who hears you" page: who got the last beacon or has heard us since ("stations"), and who
        heard us only before it ("earlier"). "beacon" on a row: it is known to have got that beacon.

        public, positions: the public map's links and where it puts stations. A strength a station has not told us
        itself is taken from there (the row's "mapped": whose report, and when), and "mapped" lists the other
        stations the map says heard us."""
        now = self.clock() if now is None else now
        found = _heard_by(public, (self.call_fn() or "").upper(), now)
        with self.lock:
            last = self.beacons[-1] if self.beacons else None
            rows, earlier = [], []
            for e in self.stations.values():
                heard = e["heard_us"]
                if not heard or now - heard["t"] > RECENT_S:
                    continue
                got, of = self._got(e)
                report = e["report"] if e["report"] and now - e["report"]["t"] <= RECENT_S else None
                tags = [tag for kind, tag in (("repeated", "repeated you"), ("ack", "answered you"), ("answer", "told you"),
                                              ("call", "on a call"))
                        if kind in e["events"] and now - e["events"][kind]["t"] <= RECENT_S
                        and (kind != "ack" or e["events"][kind].get("direct"))]
                if report and report["how"] == "report":
                    tags.append("said so")
                row = {"call": e["call"], "what": self._what(e), "t": heard["t"], "got": got, "of": of,
                       "signal": self._level(report, radio) if report else None, "tags": tags}
                row.update(self._where(e, here))
                row["beacon"] = bool(last and last["n"] in e["got"])
                link = found.pop(e["call"], None)
                if link and not (row["signal"] or {}).get("level"):
                    row["signal"] = _map_signal(link)
                    row["mapped"] = {"t": link["t"], "source": link.get("source")}
                (rows if row["beacon"] or not last or heard["t"] >= last["t"] else earlier).append(row)
            mapped = []
            for call, link in found.items():
                e = self.stations.get(call)
                ours = e if e and e["direct"] and now - e["direct"]["t"] <= MAP_S else None     # we hear it too
                row = {"call": call, "what": self._what(ours) if ours else None, "t": link["t"], "got": 0, "of": 0,
                       "signal": _map_signal(link), "tags": [], "beacon": False,
                       "mapped": {"t": link["t"], "source": link.get("source")}}
                at = (positions or {}).get(call)
                place = e if e and e["pos"] else {"pos": {"lat": at[0], "lon": at[1]} if at else None}
                row.update(self._where(place, here))
                mapped.append(row)
        mapped.sort(key=lambda r: -r["t"])
        rows.sort(key=lambda r: (not r["beacon"], -((r["signal"] or {}).get("level") or 0), -r["got"]))
        earlier.sort(key=lambda r: -r["t"])
        return {"beacon": {"t": last["t"]} if last else None, "beacons": len(self.beacons), "stations": rows,
                "earlier": earlier, "mapped": mapped}

    def advice(self, radio, power_dbm, min_dbm, cr, now=None):
        """The two tips on "Who hears you", from reports with a strength on our packets in the last day.

        power: how low the power could go (never under min_dbm) and still reach every station that
        reported with the margin auto reduced power keeps. Only reports whose sending power is known
        count (beacon reports and answers)."""
        now = self.clock() if now is None else now
        with self.lock:
            reports = [(e["call"], e["report"]) for e in self.stations.values()
                       if e["report"] and now - e["report"]["t"] <= RECENT_S]
            silent = any(e["heard_us"] and now - e["heard_us"]["t"] <= RECENT_S
                         and not (e["report"] and now - e["report"]["t"] <= RECENT_S) for e in self.stations.values())
        if not reports:
            return {"power": None, "cr": None}
        margins, need = [], []
        for call, r in reports:
            sf = r.get("sf") or radio["sf"]
            m = power.margin_db(r["rssi"], r["snr"], sf if sf in power.REQUIRED_SNR else 12, r.get("bw") or radio["bw_khz"])
            margins.append((m, call))
            if r.get("power") is not None:
                need.append((r["power"] - m + power.TARGET_MARGIN_DB, call))
        out = {"power": None, "cr": None}
        if need:
            wanted, limiting = max(need)
            wanted = max(math.ceil(wanted), math.ceil(min_dbm))
            if power_dbm - wanted >= 6:
                out["power"] = {"dbm": wanted, "now": power_dbm, "call": limiting, "count": len(need), "silent": silent}
        weakest = min(margins)[0]
        out["cr"] = {"now": cr, "weak": weakest < GOOD_DB, "roomy": weakest >= STRONG_DB}
        return out

    # ---- the station page's tabs, and Compare both ways ----

    def numbers(self, call, radio, min_dbm, now=None):
        """The latest signal each way, the day's readings, and what the station has done. min_dbm: the least
        our radio can send."""
        now = self.clock() if now is None else now
        with self.lock:
            e = self.stations.get((call or "").upper())
            if not e:
                return None
            cap = e["cap"] or {}
            today = e["today"] if e["today"] and e["today"]["day"] == _day(now) else {"heard": 0, "passed": 0}
            if cap.get("sf"):
                speed = {"sf": cap["sf"], "bw_khz": cap["bw_khz"], "cr": cap["cr"], "how": "says"}
            elif e["direct"]:
                speed = {"sf": e["direct"].get("sf") or radio["sf"], "bw_khz": e["direct"].get("bw") or radio["bw_khz"],
                         "cr": None, "how": "heard"}
            else:
                speed = None
            report = e["report"]
            return {"call": e["call"], "first": e["first"], "today": {"heard": today["heard"], "passed": today["passed"]},
                    "tx": self._side(report, report.get("power") if report else None, min_dbm, radio),
                    # no radio of theirs is known to go lower than the chip itself does
                    "rx": self._side(e["direct"], cap.get("power_dbm"), hardware.CHIP_MIN_DBM, radio),
                    "radio": speed,
                    # in time order even if this Pi's clock was set back meanwhile (it may have no clock of its own)
                    "heard": sorted([t, m] for t, m, _ in e["hist"] if t >= now - HISTORY_S),
                    "told": sorted([t, m] for t, m, _ in e["told"] if t >= now - HISTORY_S)}

    def _side(self, signal, sent_dbm, min_dbm, radio):
        """One direction: the signal, its room to spare, and the least power that would keep enough of it."""
        margin = self._margin(signal, radio)
        if margin is None:
            return None
        least = None
        if sent_dbm is not None:
            least = math.ceil(sent_dbm - margin + power.TARGET_MARGIN_DB)
            if min_dbm is not None:
                least = max(least, math.ceil(min_dbm))
        return {"t": signal["t"], "rssi": round(signal["rssi"]), "snr": signal["snr"], "margin": round(margin),
                "fo_hz": signal.get("fo"), "with_dbm": sent_dbm, "least_dbm": least}

    def who_it_hears(self, call, radio, links, now=None):
        """The stations `call` is known to hear in the last day: from packets that came through it to us, and
        from the log it shares with the map (links; None when that could not be read). A station missing here
        is not one it cannot hear."""
        now = self.clock() if now is None else now
        call, me, since = (call or "").upper(), (self.call_fn() or "").upper(), now - HISTORY_S
        with self.lock:
            e = self.stations.get(call)
            if not e:
                return None
            rows = {}
            for other, h in e["hears"].items():
                n = sum(c for hour, c in h["h"].items() if int(hour) >= int(since // 3600))
                if not n or h["t"] < since:
                    continue
                signal = self._level(h["sig"], radio) if h["sig"] and h["sig"]["t"] >= since else None
                rows[other] = {"n": n, "t": h["t"], "signal": signal, "how": "report" if signal else "repeat"}
            logged = 0
            for link in links or []:
                if link["rx"] != call or link["tx"] == call or link["t"] < since:
                    continue
                logged += 1
                seen = rows.get(link["tx"])
                margin = _link_margin(link)
                signal = None if link["rssi"] is None or margin is None else {
                    "t": link["t"], "rssi": round(link["rssi"]), "level": _level_of(margin)}
                rows[link["tx"]] = {"n": link["n"], "t": max(link["t"], seen["t"] if seen else 0), "signal": signal, "how": "log"}
            heard = e["heard_us"]
            if me not in rows and me != "N0CALL" and heard and heard["t"] >= since:
                report = e["report"] if e["report"] and e["report"]["t"] >= since else None
                rows[me] = {"n": None, "t": heard["t"], "signal": self._level(report, radio) if report else None,
                            "how": "report" if report else heard["how"]}
            for other, row in rows.items():
                known = self.stations.get(other)
                row.update(call=other, me=other == me,
                           what="you" if other == me else self._what(known) if known else "Station",
                           you=None if other == me else bool(known and known["direct"] and known["direct"]["t"] >= since))
        out = sorted(rows.values(), key=lambda r: (not r["me"], -r["t"]))
        return {"call": call, "stations": out, "log": "offline" if links is None else "ok" if logged else "none"}

    def way(self, call, here, radio, links, now=None):
        """How the station's latest packet reached us, leg by leg, and the other ways seen this week."""
        now = self.clock() if now is None else now
        call, me = (call or "").upper(), (self.call_fn() or "").upper()
        with self.lock:
            e = self.stations.get(call)
            if not e:
                return None
            routes = {k: r for k, r in e["routes"].items() if r["t"] >= now - ROUTE_DAYS * 86400}
            if not routes:
                return {"call": call, "known": False}
            first_day = _day(now - (ROUTE_DAYS - 1) * 86400)
            count = {k: sum(n for d, n in r["d"].items() if d >= first_day) for k, r in routes.items()}
            key = max(routes, key=lambda k: routes[k]["t"])
            relays = key.split(",") if key else []
            chain = [call] + relays + [me]                          # from the station to us
            legs = []
            for i, (sender, hearer) in enumerate(zip(chain, chain[1:])):
                signal, how = routes[key]["legs"][i], "measured" if hearer == me else "report"
                if not signal:
                    link = next((x for x in links or [] if x["tx"] == sender and x["rx"] == hearer), None)
                    signal, how = link, "log"
                legs.append(self._leg(signal, how, radio))
            known = [i for i, leg in enumerate(legs) if leg["margin"] is not None]
            if len(known) > 1:
                legs[min(known, key=lambda i: legs[i]["margin"])]["weakest"] = True
            nodes = []
            for c in chain:
                station = self.stations.get(c)
                node = {"call": c, "what": "you" if c == me else self._what(station) if station else "Station"}
                if station and c != me:
                    node.update(self._where(station, here))
                nodes.append(node)
            others = sorted((k for k in routes if k != key), key=lambda k: (-count[k], -routes[k]["t"]))
            without = None
            if relays:
                # what is left if the relay nearest the station were off
                alt = next((k for k in others if relays[0] not in k.split(",")), None)
                without = {"relay": relays[0], "way": None if alt is None else alt.split(",") if alt else []}
            return {"call": call, "known": True, "nodes": nodes[::-1], "legs": legs[::-1], "week": count[key],
                    "t": routes[key]["t"], "without": without,
                    "also": [{"via": k.split(",") if k else [], "n": count[k], "t": routes[k]["t"]} for k in others[:2]]}

    def _leg(self, signal, how, radio):
        """One hop of a way: how strong, and how we know. signal: a reading, or a link from the map."""
        margin = _link_margin(signal) if how == "log" and signal else self._margin(signal, radio)
        if margin is None:
            return {"how": None, "rssi": None, "margin": None, "level": None}
        rssi = signal.get("rssi")
        return {"how": how, "rssi": None if rssi is None else round(rssi), "margin": round(margin, 1),
                "level": _level_of(margin)}

    # ---- the map ----

    def _level_number(self, signal, radio):
        """3 strong, 2 good, 1 weak, 0 when there are no figures."""
        margin = self._margin(signal, radio)
        return 0 if margin is None else _level_of(margin)

    def _links(self, since, me, radio, public):
        """{(tx, rx): {"level", "n", "t"}}: who heard whom since then, from what we heard and were told and from
        the logs other stations share (public). Where two say how strong, the better source wins: our own
        reading, then a shared log, then what a relay or the station said."""
        out = {}

        def put(tx, rx, level, n, t, source):
            if tx == rx or not tx or not rx or ("N0CALL" in (tx, rx) and me != "N0CALL"):
                return
            link = out.setdefault((tx, rx), {"level": 0, "n": 0, "t": 0, "source": 0})
            link["n"], link["t"] = max(link["n"], n), max(link["t"], t)
            if level and source >= link["source"]:
                link["level"], link["source"] = level, source

        said, logged, measured = 1, 2, 3
        for call, e in self.stations.items():
            if call == me:
                continue
            direct = e["direct"]
            if direct and direct["t"] >= since:
                n = sum(point[2] for point in e["hist"] if point[0] >= since - POINT_S)
                put(call, me, self._level_number(direct, radio), n or 1, direct["t"], measured)
            heard = e["heard_us"]
            if heard and heard["t"] >= since:
                report = e["report"] if e["report"] and e["report"]["t"] >= since else None
                n = sum(point[2] for point in e["told"] if point[0] >= since - POINT_S)
                put(me, call, self._level_number(report, radio), n or 1, heard["t"], said)
            for other, h in e["hears"].items():
                if h["t"] < since:
                    continue
                n = sum(c for hour, c in h["h"].items() if int(hour) >= int(since // 3600))
                signal = h["sig"] if h["sig"] and h["sig"]["t"] >= since else None
                put(other, call, self._level_number(signal, radio), n or 1, h["t"], said)
        for link in public:
            if link["t"] < since:
                continue
            margin = _link_margin(link)
            put(link["tx"], link["rx"], 0 if margin is None else _level_of(margin), link["n"] or 1, link["t"], logged)
        return {key: {"level": v["level"], "n": v["n"], "t": v["t"]} for key, v in out.items()}

    def _through(self, since, me):
        """{relay: [stations whose packets have all come to us through it since then]}."""
        out = {}
        for call, e in self.stations.items():
            ways = [key for key, route in e["routes"].items() if route["t"] >= since]
            if call == me or not ways or "" in ways or (e["direct"] and e["direct"]["t"] >= since):
                continue
            every = set(ways[0].split(","))
            for way in ways[1:]:
                every &= set(way.split(","))
            for relay in every:
                out.setdefault(relay, []).append(call)
        return out

    def _dot(self, call, lat, lon, here, t, what, known, heard=False):
        """known: we have a page for it. heard: t is when we heard it, not when a link was last reported."""
        dot = {"call": call, "lat": lat, "lon": lon, "t": t, "what": what, "known": known, "heard": heard,
               "distance_km": None, "bearing": None}
        if here:
            dot["distance_km"] = round(aprs.distance_km(here[0], here[1], lat, lon), 1)
            dot["bearing"] = round(aprs.bearing_deg(here[0], here[1], lat, lon))
        return dot

    def map_view(self, since, here, radio, feed, with_links, now=None):
        """The stations with a place on the map heard since `since`; with_links also who heard whom then, and the
        places of stations only the public map (feed) knows."""
        now = self.clock() if now is None else now
        me = (self.call_fn() or "").upper()
        feed = feed or {"links": [], "positions": {}, "tracks": {}}
        with self.lock:
            dots = {}
            for call, e in self.stations.items():
                summary = self._summary(e, since, here, radio) if call != me and e["pos"] else None
                if summary:
                    dots[call] = self._dot(call, e["pos"]["lat"], e["pos"]["lon"], here, summary["t"], summary["what"], True, True)
            links = self._links(since, me, radio, feed["links"]) if with_links else {}
            through = self._through(since, me) if with_links else {}
            newest = {}
            for (tx, rx), link in links.items():
                for call in (tx, rx):
                    newest[call] = max(newest.get(call, 0), link["t"])
            for call, t in newest.items():
                if call == me or call in dots:
                    continue
                e = self.stations.get(call)
                if e and e["pos"]:
                    dots[call] = self._dot(call, e["pos"]["lat"], e["pos"]["lon"], here, t, self._what(e), True)
                elif call in feed["positions"]:
                    at = feed["positions"][call]
                    dots[call] = self._dot(call, at[0], at[1], here, t, self._what(e) if e else "Station", bool(e))
        mine = (here[0], here[1]) if here else feed["positions"].get(me)
        return {"now": now, "call": me, "me": {"lat": mine[0], "lon": mine[1]} if mine else None,
                "stations": list(dots.values()), "through": through,
                "links": [dict(v, tx=tx, rx=rx) for (tx, rx), v in links.items()]}

    def coverage(self, since, here, feed, now=None):
        """Where our beacons were sent from since `since`, and who is known to have heard each one."""
        now = self.clock() if now is None else now
        me = (self.call_fn() or "").upper()
        with self.lock:
            points = [dict(p, by={call: list(v) for call, v in p["by"].items()}) for p in self.trail if p["t"] >= since]
        # a station that shares its log and heard a beacon directly says so on the public map
        for t, lat, lon, heard in ((feed or {}).get("tracks") or {}).get(me, []):
            point = next((p for p in points if abs(p["t"] - t) <= 90
                          and aprs.distance_km(lat, lon, p["lat"], p["lon"]) <= 0.1), None)
            if point:
                for call in heard:
                    if call != me:
                        point["by"].setdefault(call, [0, None])
        for p in points:
            p["by"] = sorted(({"call": call, "level": v[0], "rssi": v[1]} for call, v in p["by"].items()),
                             key=lambda r: (-r["level"], r["call"]))
            del p["n"]
        first = points[0] if points else None
        return {"now": now, "call": me, "me": {"lat": here[0], "lon": here[1]} if here else None, "points": points,
                "sent": len(points), "heard": sum(1 for p in points if p["by"]),
                "one_place": bool(first) and all(aprs.distance_km(first["lat"], first["lon"], p["lat"], p["lon"]) < 0.2
                                                 for p in points)}

    def compare(self, now=None, public=None, our_dbm=None):
        """Every station known to hear us, beside how we hear it.

        What it heard of us is what it told us in the last day, or else what the public map holds from the last
        week (public: the map's links; our_dbm: what we send with now, the only figure there is for those).
        "heard_only": stations that hear us which we have not heard directly."""
        now = self.clock() if now is None else now
        found = _heard_by(public, (self.call_fn() or "").upper(), now)
        rows, heard_only, one_way, askable = [], [], 0, []

        def figures(x):
            return x if x and x.get("rssi") is not None and x.get("snr") is not None else None

        def said_by(report, link):
            if figures(report):
                return dict(report, source=report["how"], n=None, dbm=report.get("power"))
            if figures(link):
                return dict(link, source=link.get("source"), dbm=our_dbm)
            return None

        def only(call, said):
            heard_only.append({"call": call, "rssi": round(said["rssi"]), "snr": said["snr"], "t": said["t"],
                               "source": said["source"], "n": said.get("n")})

        with self.lock:
            for e in self.stations.values():
                call = e["call"]
                d = e["direct"] if e["direct"] and e["direct"]["t"] >= now - MAP_S else None
                recent = bool(d and d["t"] >= now - RECENT_S)
                report = e["report"] if e["report"] and e["report"]["t"] >= now - RECENT_S else None
                said = said_by(report, found.pop(call, None))
                if recent and e["tocall"] == "APLRG1":            # only Ricardo's iGates and digipeaters answer
                    askable.append(call)
                if d and not figures(d):
                    continue
                if not said:
                    one_way += recent
                    continue
                if not d:
                    only(call, said)
                    continue
                announced = (e["cap"] or {}).get("power_dbm")             # a LACF 3 station says what it sends with
                theirs = self.powers.get(call) if announced is None else announced
                ours = said["dbm"]
                verdict, extra, noise = judge(said["rssi"], said["snr"], d["rssi"], d["snr"], theirs, ours)
                rows.append({"call": call, "t": max(d["t"], said["t"]), "them": round(said["rssi"]),
                             "you": round(d["rssi"]), "their_dbm": theirs, "our_dbm": ours, "verdict": verdict,
                             "extra": extra, "noise": noise, "weak": min(said["snr"], d["snr"]) < 0,
                             "them_t": said["t"], "you_t": d["t"], "source": said["source"], "n": said.get("n"),
                             "announced": announced is not None})
        for call, link in found.items():                          # never heard by us at all
            if figures(link):
                only(call, said_by(None, link))
        _explain(rows)
        order = {"check": 0, "noise": 1, "normal": 2, "unknown": 3}
        rows.sort(key=lambda r: (order[r["verdict"]], -r["t"]))
        heard_only.sort(key=lambda r: -r["t"])
        return {"stations": rows, "heard_only": heard_only, "one_way": one_way, "askable": sorted(askable)}
