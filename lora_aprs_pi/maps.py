"""The maps kept on the Pi: what has been downloaded, the one being sized or downloaded, and the states and
countries that can be. The page draws them the way the iPhone app draws its saved map."""

import errno
import json
import logging
import os
import secrets
import shutil
import threading
import time

from . import pmtiles

log = logging.getLogger("maps")

# state outlines from the US Census, country outlines from Natural Earth (both public domain), as in the iPhone app
REGIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "regions.json")
GROUPS = {"United States": "US", "Europe": "EU"}
SPARE_BYTES = 500_000_000        # always left free on the Pi's card
NO_ROOM = "There is not enough free space on the Pi's card."


def _inside(ring, x, y):
    inside = False
    for i, (ax, ay) in enumerate(ring):
        bx, by = ring[i - 1]
        if (ay > y) != (by > y) and x < ax + (bx - ax) * (y - ay) / (by - ay):
            inside = not inside
    return inside


class Maps:
    def __init__(self, folder, plan=pmtiles.plan_area, build=pmtiles.build_area, regions=REGIONS, clock=time.time):
        self.folder = folder
        self.plan_area, self.build_area, self.regions_path, self.clock = plan, build, regions, clock
        self.lock = threading.RLock()
        self.areas = []              # what is on the card: {"id", "region", "name", "bytes", "date", "bounds"}
        self.job = None              # {"region", "name", "state", "bytes", "progress", "error"}
        self._plan = None
        self._cancel = threading.Event()
        self._regions = None
        self._here = None            # ((lat, lon), region) as last looked up
        self._load()

    # ---- what is kept ----

    def _index(self):
        return os.path.join(self.folder, "areas.json")

    def _file(self, area_id):
        return os.path.join(self.folder, area_id + ".pmtiles")

    def _load(self):
        try:
            with open(self._index(), encoding="utf-8") as f:
                self.areas = [a for a in json.load(f) if os.path.exists(self._file(a["id"]))]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("could not read %s: %s", self._index(), exc)
        try:
            for name in os.listdir(self.folder):
                if name.endswith(".pmtiles.part"):           # a download that was cut off leaves its half file
                    os.remove(os.path.join(self.folder, name))
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("could not clear %s: %s", self.folder, exc)

    def _save(self):
        tmp = self._index() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.areas, f)
        os.replace(tmp, self._index())

    def path_of(self, area_id):
        """The file of a downloaded area, or None. Only ids from the list are ever turned into a path."""
        with self.lock:
            return self._file(area_id) if any(a["id"] == area_id for a in self.areas) else None

    def free_bytes(self):
        folder = self.folder
        while folder and not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        try:
            return shutil.disk_usage(folder or "/").free
        except OSError:
            return None

    # ---- states and countries ----

    def regions(self):
        with self.lock:
            if self._regions is None:
                with open(self.regions_path, encoding="utf-8") as f:
                    self._regions = {f"{GROUPS.get(r['group'], r['group'])}-{r['code']}": r for r in json.load(f)}
            return self._regions

    def region_list(self):
        return [{"id": key, "name": r["name"], "group": r["group"]} for key, r in self.regions().items()]

    def region_at(self, lat, lon):
        """The state or country a point is in, as {"id", "name"}, or None."""
        spot = (round(lat, 3), round(lon, 3))
        with self.lock:
            if self._here is None or self._here[0] != spot:
                found = next(({"id": key, "name": r["name"]} for key, r in self.regions().items()
                              if any(_inside(ring, lon, lat) for ring in r["rings"])), None)
                self._here = (spot, found)
            return self._here[1]

    def covered(self, lat, lon):
        """Whether a saved map has the tile at a place: the outlines name the state, the maps themselves say this."""
        with self.lock:
            files = [self._file(a["id"]) for a in self.areas]
        for path in files:
            try:
                if pmtiles.holds(path, lat, lon):
                    return True
            except (OSError, pmtiles.MapError) as exc:
                log.warning("could not read %s: %s", path, exc)
        return False

    def status(self, position=None):
        with self.lock:
            areas = [dict(a) for a in self.areas]
            job = dict(self.job) if self.job else None
        return {"areas": areas, "job": job, "free": self.free_bytes(),
                "here": self.region_at(position[0], position[1]) if position else None,
                "covered": self.covered(position[0], position[1]) if position else None}

    # ---- sizing and downloading ----

    def size(self, region_id):
        """Work out how big a region's map is, before any of it is downloaded. Returns why not, or None."""
        region = self.regions().get(region_id)
        if not region:
            return "There is no such area."
        with self.lock:
            if self.job and self.job["state"] == "downloading":
                return "A map is downloading. Wait for it, or cancel it."
            self._cancel.set()
            self._cancel = cancel = threading.Event()
            self._plan = None
            job = self.job = {"region": region_id, "name": region["name"], "state": "sizing", "bytes": None,
                              "progress": 0.0, "error": None}
        threading.Thread(target=self._size, args=(job, region, cancel), name="map size", daemon=True).start()
        return None

    def _size(self, job, region, cancel):
        try:
            plan = self.plan_area(region["rings"], cancel=cancel)
        except pmtiles.Cancelled:
            return
        except Exception as exc:
            self._fail(job, cancel, exc)
            return
        with self.lock:
            if not cancel.is_set():
                self._plan = plan
                job.update(state="ready", bytes=plan.size)

    def download(self):
        """Download the area that has been sized. Returns why not, or None."""
        with self.lock:
            job, plan = self.job, self._plan
            if not job or job["state"] != "ready" or plan is None:
                return "Choose an area first."
            try:
                os.makedirs(self.folder, exist_ok=True)
            except OSError as exc:
                return f"Could not make the folder for maps: {exc}"
            free = self.free_bytes()
            if free is not None and plan.size + SPARE_BYTES > free:
                return NO_ROOM
            job.update(state="downloading", progress=0.0)
            cancel = self._cancel
        threading.Thread(target=self._download, args=(job, plan, cancel), name="map download", daemon=True).start()
        return None

    def _download(self, job, plan, cancel):
        area_id = secrets.token_hex(6)
        part = self._file(area_id) + ".part"
        try:
            self.build_area(plan, part, progress=lambda done: job.__setitem__("progress", round(done, 3)),
                            cancel=cancel)
            with self.lock:
                if cancel.is_set():
                    raise pmtiles.Cancelled()
                os.replace(part, self._file(area_id))
                self.areas.append({"id": area_id, "region": job["region"], "name": job["name"], "bytes": plan.size,
                                   "date": int(self.clock()), "bounds": list(pmtiles.parse_header(plan.head)["bounds"])})
                self._save()
                self._plan = None
                job.update(state="done", progress=1.0)
        except pmtiles.Cancelled:
            self._remove(part)
        except Exception as exc:
            self._remove(part)
            self._fail(job, cancel, exc)

    def _fail(self, job, cancel, exc):
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            why = NO_ROOM
        else:
            why = str(exc)
            if not isinstance(exc, pmtiles.MapError):
                log.warning("map: %s", exc, exc_info=exc)
        with self.lock:
            if not cancel.is_set():
                job.update(state="failed", error=why)

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("could not remove %s: %s", path, exc)

    def cancel(self):
        """Stop the sizing or download under way, or put away what it ended with."""
        with self.lock:
            self._cancel.set()
            self._cancel = threading.Event()
            self.job = self._plan = None

    def delete(self, area_id):
        with self.lock:
            area = next((a for a in self.areas if a["id"] == area_id), None)
            if not area:
                return "That map is not on the Pi."
            self._remove(self._file(area_id))
            self.areas.remove(area)
            self._save()
            if self.job and self.job["state"] == "done" and self.job["region"] == area.get("region"):
                self.job = None
        return None
