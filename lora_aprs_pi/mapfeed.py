"""Who hears whom, from the public LoRa map's data file: what stations that share their logs report.

The station reads it only while a page that needs it is open, at most once a minute. It is a plain
download of a public file; nothing about this station is sent. It covers only stations whose logs
reach the map, so a link that is missing says nothing.
"""

import calendar
import json
import logging
import threading
import time
import urllib.request

log = logging.getLogger("mapfeed")

URL = "https://lora-data.aivu.com/data/lora-24h.json"
EVERY_S = 60                     # read again no sooner than this, also after a failure
KEEP_S = 3600                    # a good copy is still used this long when later reads fail
TIMEOUT_S = 6
MAX_BYTES = 8 * 1024 * 1024


def download():
    request = urllib.request.Request(URL, headers={"User-Agent": "lora-aprs-pi"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("the map's data file is too large")
    return data


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse(data):
    """The file's links as [{rx, tx, n, rssi, snr, sf, margin, t}]. Entries that are not as expected are left out."""
    out = []
    for feature in json.loads(data)["features"]:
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
                    "margin": _number(p.get("margin")), "t": t})
    return out


class MapFeed:
    def __init__(self, fetch=download, clock=time.monotonic):
        self.fetch, self.clock = fetch, clock
        self.lock = threading.Lock()
        self._links, self._good_at, self._tried_at = None, None, None

    def links(self):
        """The links, or None when they can't be read (no internet, or the station keeps off it)."""
        now = self.clock()
        due = self._tried_at is None or now - self._tried_at >= EVERY_S
        if due and self.lock.acquire(blocking=self._tried_at is None):       # later readers don't queue behind a slow one
            try:
                if self._tried_at is None or self.clock() - self._tried_at >= EVERY_S:
                    self._read()
            finally:
                self.lock.release()
        if self._good_at is None or self.clock() - self._good_at > KEEP_S:
            return None
        return self._links

    def _read(self):
        try:
            data = self.fetch()
            if data is not None:
                self._links, self._good_at = parse(data), self.clock()
        except Exception as exc:                      # no route, a time-out, a changed file: the page says it can't tell
            log.info("could not read the map's data: %s", exc)
        self._tried_at = self.clock()
