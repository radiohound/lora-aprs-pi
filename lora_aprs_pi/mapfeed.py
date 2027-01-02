"""Who hears whom, from the public LoRa map's data files: what stations that share their logs report.

The station reads one only while a page that needs it is open, at most once a minute (every ten minutes for the
week's file that "Who hears you" and "Compare both ways" use). It is a plain download of a public file; nothing
about this station is sent. It covers only stations whose logs reach the map, so a link that is missing says
nothing.
"""

import calendar
import json
import logging
import threading
import time
import urllib.request
import zlib

log = logging.getLogger("mapfeed")

URL = "https://lora-data.aivu.com/data/lora-{period}.json"     # period: 1h, 24h or 7d
EVERY_S = 60                     # read again no sooner than this, also after a failure
KEEP_S = 3600                    # a good copy is still used this long when later reads fail
TIMEOUT_S = 6
MAX_BYTES = 8 * 1024 * 1024


def download(period="24h"):
    request = urllib.request.Request(URL.format(period=period),
                                     headers={"User-Agent": "lora-aprs-pi", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        data = response.read(MAX_BYTES + 1)
        if response.headers.get("Content-Encoding") == "gzip":          # about a fifth of the size on the wire
            data = zlib.decompressobj(31).decompress(data, MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("the map's data file is too large")
    return data


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse(data):
    """The file's links as [{rx, tx, n, rssi, snr, sf, margin, t}]. Entries that are not as expected are left out.
    data: the file, or what json.loads made of it."""
    out = []
    for feature in (data if isinstance(data, dict) else json.loads(data))["features"]:
        p = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(p, dict) or p.get("kind") != "link":
            continue
        rx, tx, last = p.get("rx"), p.get("tx"), p.get("last")
        try:
            t = calendar.timegm(time.strptime(last, "%Y-%m-%dT%H:%M:%SZ"))
        except (TypeError, ValueError):
            continue
        if not (isinstance(rx, str) and isinstance(tx, str)):
            continue
        n = _number(p.get("n"))
        out.append({"rx": rx.upper()[:12], "tx": tx.upper()[:12], "n": None if n is None else int(n),
                    "rssi": _number(p.get("rssi")), "snr": _number(p.get("snr")), "sf": _number(p.get("sf")),
                    "margin": _number(p.get("margin")), "t": t,
                    "source": p["source"][:12] if isinstance(p.get("source"), str) else None})
    return out


def _call(value):
    return value.upper()[:12] if isinstance(value, str) else None


def positions(doc):
    """{call: (lat, lon)} for the stations the file places."""
    out = {}
    for feature in doc["features"]:
        p, g = (feature.get("properties"), feature.get("geometry")) if isinstance(feature, dict) else (None, None)
        if not isinstance(p, dict) or p.get("kind") != "station" or not isinstance(g, dict):
            continue
        at = g.get("coordinates")
        if not (_call(p.get("name")) and isinstance(at, list) and len(at) >= 2):
            continue
        lon, lat = _number(at[0]), _number(at[1])
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
            out[_call(p["name"])] = (lat, lon)
    return out


def tracks(doc):
    """{call: [(t, lat, lon, [who heard it directly])]} for the stations that moved."""
    out = {}
    found = doc.get("tracks")
    for name, points in (found.items() if isinstance(found, dict) else []):
        rows = []
        for point in points if isinstance(points, list) else []:
            try:
                rows.append((point[0] / 1000, float(point[1]), float(point[2]), [c for c in map(_call, point[3]) if c]))
            except (TypeError, ValueError, IndexError, KeyError):
                continue
        out[name.upper()[:12]] = rows
    return out


class MapFeed:
    def __init__(self, fetch=download, clock=time.monotonic, every=EVERY_S):
        self.fetch, self.clock, self.every = fetch, clock, every
        self.lock = threading.Lock()
        self._data, self._good_at, self._tried_at = None, None, None

    def links(self):
        """The links, or None when they can't be read (no internet, or the station keeps off it)."""
        data = self.read()
        return None if data is None else data["links"]

    def read(self):
        """{"links", "positions", "tracks"}, or None when the file can't be read."""
        now = self.clock()
        due = self._tried_at is None or now - self._tried_at >= self.every
        if due and self.lock.acquire(blocking=self._tried_at is None):       # later readers don't queue behind a slow one
            try:
                if self._tried_at is None or self.clock() - self._tried_at >= self.every:
                    self._read()
            finally:
                self.lock.release()
        if self._good_at is None or self.clock() - self._good_at > KEEP_S:
            return None
        return self._data

    def _read(self):
        try:
            data = self.fetch()
            if data is not None:
                doc = json.loads(data)
                self._data = {"links": parse(doc), "positions": positions(doc), "tracks": tracks(doc)}
                self._good_at = self.clock()
        except Exception as exc:                      # no route, a time-out, a changed file: the page says it can't tell
            log.info("could not read the map's data: %s", exc)
        self._tried_at = self.clock()
