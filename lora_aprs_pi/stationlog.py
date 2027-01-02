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

from . import aprs, neighbours, power

log = logging.getLogger("stations")

VERSION = 1
MAX_STATIONS = 500
KEEP_S = 30 * 86400
SAVE_EVERY_S = 60
BEACONS = 12                     # how many of our own beacons "of your last 12" looks back on
BEACON_ECHO_S = 600              # a repeat counts for a beacon sent at most this long ago
RECENT_S = 24 * 3600             # "Who hears you" lists what is this recent
STRONG_DB, GOOD_DB = 12, 3       # dB above what the receiver needs

# path entries that are not stations
_ALIAS = re.compile(r"^(WIDE|TRACE|RELAY|ECHO|GATE)\d?(-\d{1,2})?$|^(RFONLY|NOGATE|TCPIP|TCPXX|IGATE|I|qA.)$", re.I)
_SIGNAL_ANSWER = re.compile(r"^\s*(-?\d{1,3})\s*dBm\s*/\s*(-?\d{1,2}(?:\.\d+)?)\s*dB\s*/\s*-?\d+\s*Hz")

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


def signal_answer(text):
    """(rssi, snr) from an answer to ?APRSSR such as " -95dBm / 6.00dB / 120Hz *ab*", or None."""
    m = _SIGNAL_ANSWER.match(text or "")
    return (int(m.group(1)), float(m.group(2))) if m else None


def grade(rssi, snr, sf, bw_khz):
    """3 strong, 2 good, 1 weak: how far above what a receiver needs at that speed."""
    m = power.margin_db(rssi, snr, sf if sf in power.REQUIRED_SNR else 12, bw_khz or 125)
    return 3 if m >= STRONG_DB else 2 if m >= GOOD_DB else 1


def _blank(call, now):
    return {"call": call, "first": now, "last": now, "direct": None, "via": None, "tocall": None, "symbol": None,
            "pos": None, "lacf_t": None, "plain_t": None, "cap": None, "cap_t": None, "repeats_t": None,
            "internet_t": None, "voice_t": None, "heard_us": None, "report": None, "got": [], "asked_t": None,
            "events": {}}


class StationLog:
    def __init__(self, path, call_fn, clock=time.time):
        self.path, self.call_fn, self.clock = path, call_fn, clock
        self.lock = threading.RLock()
        self.stations = {}
        self.beacons = []            # ours, oldest first: {"n", "t", "info", "power"}
        self.next_beacon = 1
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
            self.next_beacon = data.get("next_beacon", 1)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("could not read %s: %s", self.path, exc)
            self.stations, self.beacons = {}, []

    def flush(self, force=False):
        """Write what changed, at most once a minute: the SD card should not wear for a station list."""
        with self.lock:
            if not self.dirty or (not force and self.clock() - self.saved_at < SAVE_EVERY_S):
                return
            data = json.dumps({"version": VERSION, "stations": self.stations, "beacons": self.beacons,
                               "next_beacon": self.next_beacon}, separators=(",", ":"))
            self.dirty, self.saved_at = False, self.clock()
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(self.path + ".tmp", self.path)
        except OSError as exc:
            log.warning("could not save %s: %s", self.path, exc)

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
            # the last relay is the one whose transmission we received
            if used:
                relay = used[-1][1]
                if not self._mine(relay):
                    r = self._entry(relay, now)
                    r["direct"] = self._signal(pkt, now)
            for _, call in used:
                if not self._mine(call):
                    self._entry(call, now)["repeats_t"] = now
            if source == (self.call_fn() or "").upper():
                self._own_packet(pkt, used, now)
                return
            if self._mine(source):
                return
            if used and not self._mine(used[-1][1]):
                self.stations[used[-1][1]]["events"]["passed"] = {"t": now, "x": source}
            e = self._entry(source, now)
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
                to_us = pkt.get("type") == "message" and (pkt.get("addressee") or "").upper() == (self.call_fn() or "").upper()
                e["events"]["message" if to_us else "own"] = {"t": now, "x": pkt.get("type") or "packet"}

    @staticmethod
    def _signal(pkt, now):
        return {"t": now, "rssi": pkt.get("rssi"), "snr": pkt.get("snr"), "sf": pkt.get("sf"), "bw": pkt.get("bw_khz")}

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
                           "bw": pkt.get("bw_khz"), "how": "report", "power": beacon["power"] if beacon else None}
        if beacon and beacon["n"] not in e["got"]:
            oldest = self.beacons[0]["n"]
            e["got"] = [n for n in e["got"] if n >= oldest] + [beacon["n"]]
        what = "beacon" if beacon or pkt.get("type") == "position" else "message" if pkt.get("type") == "message" else "packet"
        e["events"]["repeated"] = {"t": now, "x": what, "exact": bool(exact)}

    def beacon_sent(self, info, power_dbm, now=None):
        now = self.clock() if now is None else now
        with self.lock:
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

    def report(self, call, rssi, snr, sf, bw_khz, how, power_dbm=None, now=None):
        """call said how strongly it received us (how: "answer" or "call")."""
        now, call = self.clock() if now is None else now, (call or "").upper()
        if self._mine(call):
            return
        with self.lock:
            e = self._entry(call, now)
            e["report"] = {"t": now, "rssi": rssi, "snr": snr, "sf": sf, "bw": bw_khz, "how": how, "power": power_dbm}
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

    def hears_us(self, here, radio, now=None):
        """The "Who hears you" page: who got the last beacon or has heard us since ("stations"), and who
        heard us only before it ("earlier"). "beacon" on a row: it is known to have got that beacon."""
        now = self.clock() if now is None else now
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
                (rows if row["beacon"] or not last or heard["t"] >= last["t"] else earlier).append(row)
        rows.sort(key=lambda r: (not r["beacon"], -((r["signal"] or {}).get("level") or 0), -r["got"]))
        earlier.sort(key=lambda r: -r["t"])
        return {"beacon": {"t": last["t"]} if last else None, "beacons": len(self.beacons), "stations": rows, "earlier": earlier}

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
