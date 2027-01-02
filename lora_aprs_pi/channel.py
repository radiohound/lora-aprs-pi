"""How busy the channel has been: the time on air of what the radio heard and sent, by minute and by hour, for each
spreading factor, frequency and station. Kept over a restart. Time the radio was not listening is left out of the sums.

The figure is a lower bound: a packet too weak to be heard at all, and anything that is not LoRa as we are set, is not
counted.
"""

import json
import logging
import os
import threading
import time

log = logging.getLogger("channel")

VERSION = 1
KEEP_MIN = 70                     # minute buckets, for "10 min" and "Last hour"
KEEP_HOURS = 48                   # hour buckets, for "Today" and the chart by hour
SAVE_EVERY_S = 300
PERIODS = {"10m": 600, "1h": 3600}            # and "today", from local midnight
CHART_HOURS = 24
MIN_LISTENED_S = 30               # less than this and no share of the time is worked out
TOP = 3                           # stations named under "Who is using the air"
LEVELS = ((0.05, "Quiet"), (0.12, "Normal"), (0.25, "Busy"))          # from 0.25 up: "Crowded"
# "SF7 or SF12": a station heard with this much to spare on SF7 could use it; one on SF7 with less than the lower
# figure is better on SF12. The gap between the two keeps the advice from flipping.
SF7_OK_DB, SF7_WEAK_DB = 10, 7


def level(busy):
    return next((word for limit, word in LEVELS if busy < limit), "Crowded")


def _every(seconds):
    if seconds < 45:
        return f"{seconds:.0f} s"
    return "minute" if seconds < 90 else f"{seconds / 60:.0f} min"


def what_it_does(w, listened_s):
    """A few words on what a station's packets were."""
    n = w["n"]
    for kind, words in (("rep", "repeating others"), ("voice", "talking"), ("msg", "messages")):
        if w.get(kind, 0) * 2 > n:
            return words
    if w.get("pos", 0) >= 2:
        return f"a position every {_every(listened_s / w['pos'])}"
    return "1 packet" if n == 1 else f"{n} packets"


def _bucket():
    return {"up": 0.0, "sf": {}, "other": {}, "who": {}}


def _merge(buckets):
    """Several buckets as one."""
    out = _bucket()
    for b in buckets:
        out["up"] += b["up"]
        for sf, (air, n) in b["sf"].items():
            s = out["sf"].setdefault(sf, [0.0, 0])
            s[0] += air
            s[1] += n
        for f, air in b["other"].items():
            out["other"][f] = out["other"].get(f, 0.0) + air
        for key, w in b["who"].items():
            m = out["who"].setdefault(key, {"air": 0.0, "n": 0, "t": 0})
            for k, v in w.items():
                if k == "m7":
                    m[k] = min(v, m.get(k, v))
                elif k == "t":
                    m[k] = max(v, m[k])
                else:
                    m[k] = m.get(k, 0) + v
    return out


class ChannelLog:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = path, clock
        self.lock = threading.RLock()
        self.minutes, self.hours = {}, {}            # {number since 1970: bucket}
        self.dirty = False
        self.saved_at = clock()
        self.load()

    # ---- keeping it ----

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if data.get("version") != VERSION:
                return
            self.minutes = {int(k): b for k, b in data["minutes"].items()}
            self.hours = {int(k): b for k, b in data["hours"].items()}
            self._prune(self.clock())
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("could not read %s: %s", self.path, exc)
            self.minutes, self.hours = {}, {}

    def flush(self, force=False):
        """Write what changed, every few minutes: the SD card should not wear for a chart."""
        with self.lock:
            if not self.dirty or (not force and self.clock() - self.saved_at < SAVE_EVERY_S):
                return
            data = json.dumps({"version": VERSION, "minutes": self.minutes, "hours": self.hours}, separators=(",", ":"))
            self.dirty, self.saved_at = False, self.clock()
        try:
            with open(self.path + ".tmp", "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(self.path + ".tmp", self.path)
        except OSError as exc:
            log.warning("could not save %s: %s", self.path, exc)

    def _prune(self, now):
        for store, oldest in ((self.minutes, int(now // 60) - KEEP_MIN), (self.hours, int(now // 3600) - KEEP_HOURS)):
            for k in [k for k in store if k <= oldest]:
                del store[k]

    def _at(self, now):
        """The minute's and the hour's bucket for this moment."""
        m, h = int(now // 60), int(now // 3600)
        if m not in self.minutes:
            self._prune(now)
        self.dirty = True
        return self.minutes.setdefault(m, _bucket()), self.hours.setdefault(h, _bucket())

    # ---- what was seen ----

    def listened(self, seconds, now=None):
        """The radio was listening for this long."""
        with self.lock:
            for b in self._at(self.clock() if now is None else now):
                b["up"] += seconds

    def packet(self, air_s, sf, other_mhz=None, who=None, kind=None, margin7=None, now=None):
        """One packet, heard or sent. other_mhz: its frequency, when it is not ours. who: the station that transmitted
        it (the relay, for a repeated packet), "" for us, None when it cannot be told. kind: "pos", "msg", "voice" or
        "rep". margin7: dB it would have to spare on SF7."""
        now = self.clock() if now is None else now
        with self.lock:
            for b in self._at(now):
                if other_mhz:
                    key = f"{other_mhz:.4f}"
                    b["other"][key] = b["other"].get(key, 0.0) + air_s
                    continue
                s = b["sf"].setdefault(str(sf), [0.0, 0])
                s[0] += air_s
                s[1] += 1
                if who is None:
                    continue
                w = b["who"].setdefault(f"{who}|{sf}", {"air": 0.0, "n": 0, "t": 0})
                w["air"] += air_s
                w["n"] += 1
                w["t"] = int(now)
                if kind:
                    w[kind] = w.get(kind, 0) + 1
                if margin7 is not None:
                    w["m7"] = round(min(margin7, w.get("m7", margin7)), 1)

    # ---- the page's view ----

    def _window(self, period, now):
        # nothing from after "now": a Pi has no clock of its own, and may come up behind the one it went down with
        if period == "today":
            t = time.localtime(now)
            start = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)) // 3600)
            return [b for k, b in self.hours.items() if start <= k <= int(now // 3600)]
        start = int((now - PERIODS[period]) // 60)
        return [b for k, b in self.minutes.items() if start < k <= int(now // 60)]

    def view(self, period, your_sf, multi, other_mhz=(), now=None):
        """What the Channel page draws. multi: this radio hears every SF, not just its own."""
        now = self.clock() if now is None else now
        period = period if period in PERIODS else "today" if period == "today" else "1h"
        with self.lock:
            total = _merge(self._window(period, now))
            day = _merge([b for k, b in self.hours.items() if 0 <= int(now // 3600) - k < CHART_HOURS])
            hours = [self.hours.get(k) for k in range(int(now // 3600) - CHART_HOURS + 1, int(now // 3600) + 1)]
            hours = [None if b is None else {"up": b["up"], "sf": {k: v[0] for k, v in b["sf"].items()}} for b in hours]
        up = total["up"]
        enough = up >= MIN_LISTENED_S

        def share(seconds):
            return round(min(seconds / up, 1.0), 4) if enough else None

        heard = {int(sf): v for sf, v in total["sf"].items()}
        busy_and_level = lambda seconds: {"busy": share(seconds), "level": level(share(seconds)) if enough else None}
        tiles = [your_sf]
        if multi:
            others = [sf for sf in heard if sf != your_sf]
            tiles.append(max(others, key=lambda sf: heard[sf][0]) if others else 12 if your_sf != 12 else 7)

        calls = {}                                                        # each station, over its SFs
        for key, w in total["who"].items():
            call, sf = key.rsplit("|", 1)
            c = calls.setdefault(call, {"air": 0.0, "n": 0, "sfs": {}})
            for k, v in w.items():
                if k not in ("m7", "t"):
                    c[k] = c.get(k, 0) + v
            c["sfs"][int(sf)] = w["air"]
        all_air = sum(v[0] for v in heard.values())
        all_packets = sum(v[1] for v in heard.values())
        part = lambda seconds: round(seconds / all_air, 4) if all_air else 0

        you = calls.pop("", None)
        ranked = sorted(calls, key=lambda c: -calls[c]["air"])
        main_sf = lambda c: max(c["sfs"], key=c["sfs"].get)
        who = [{"call": call, "sf": main_sf(calls[call]), "share": part(calls[call]["air"]),
                "busy": share(calls[call]["sfs"][main_sf(calls[call])]), "what": what_it_does(calls[call], up)}
               for call in ranked[:TOP]]
        named = sum(calls[c]["air"] for c in ranked[:TOP]) + (you["air"] if you else 0)
        rest = {"n": len(ranked) - len(who), "share": part(max(all_air - named, 0)),
                "sfs": sorted({sf for c in ranked[TOP:] for sf in calls[c]["sfs"]})}

        table = [dict(busy_and_level(heard[sf][0]), sf=sf, stations=sum(1 for c in calls.values() if sf in c["sfs"]),
                      packets=round(heard[sf][1] / all_packets, 4), air=part(heard[sf][0])) for sf in sorted(heard)] if multi else []

        by_hour = {str(sf): [None if b is None or b["up"] < MIN_LISTENED_S else round(min(b["sf"].get(str(sf), 0) / b["up"], 1.0), 4)
                             for b in hours] for sf in tiles}

        return {"period": period, "listened_s": round(up), "your_sf": your_sf, "multi_sf": multi,
                "tiles": [dict(busy_and_level(heard.get(sf, [0])[0]), sf=sf) for sf in tiles],
                "who": who, "rest": rest, "you": {"share": part(you["air"]) if you else 0, "sf": your_sf},
                "sfs": table, "hours": by_hour, "hour_ends": (int(now // 3600) + 1) * 3600,
                "other": [{"mhz": f, "busy": share(sum(v for k, v in total["other"].items() if abs(float(k) - f) < 0.01))}
                          for f in other_mhz],
                "advice": self._advice(day) if multi else None}

    @staticmethod
    def _advice(day):
        """Who would do better on the other of SF7 and SF12, judged by the weakest we heard them in the last day."""
        latest, weakest = {}, {}
        for key, w in day["who"].items():
            call, sf = key.rsplit("|", 1)
            if not call or "m7" not in w:
                continue
            if w["t"] >= latest.get(call, (0, 0))[0]:
                latest[call] = (w["t"], int(sf))
            weakest[call] = min(w["m7"], weakest.get(call, w["m7"]))
        on = {sf: [c for c, (_, s) in latest.items() if s == sf] for sf in (7, 12)}
        return {"on7": len(on[7]), "on12": len(on[12]),
                "to7": sum(1 for c in on[12] if weakest[c] >= SF7_OK_DB),
                "to12": sum(1 for c in on[7] if weakest[c] < SF7_WEAK_DB)}
