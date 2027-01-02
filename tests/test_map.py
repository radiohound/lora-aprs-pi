"""The Map pages: cutting maps, keeping them, who hears whom, where our beacons were heard, and the web routes."""

import gzip
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from lora_aprs_pi import aprs, mapfeed, maps, pmtiles, stationlog
from lora_aprs_pi.sim_radio import pretend_map
from lora_aprs_pi.station import Station
from lora_aprs_pi.web import serve

from .test_station_tabs import HERE, ME, NOON, RADIO, link, packet

BOX = [[[-121.62, 37.05], [-121.56, 37.05], [-121.56, 37.09], [-121.62, 37.09]]]


def source_file(tiles, leaf_size=0, shared=()):
    """A PMTiles file holding the given {tile id: bytes}; ids in `shared` all point at one copy.
    leaf_size: split the directory into leaves of that many entries."""
    entries, data, at, once = [], bytearray(), 0, None
    for tid in sorted(tiles):
        body = tiles[tid]
        if tid in shared and once is not None:
            entries.append([tid, 1, once[1], once[0]])
            continue
        entries.append([tid, 1, len(body), at])
        if tid in shared:
            once = (at, len(body))
        data += body
        at += len(body)
    if leaf_size:
        top, leaves = [], bytearray()
        for i in range(0, len(entries), leaf_size):
            leaf = gzip.compress(pmtiles.serialize_directory(entries[i:i + leaf_size]))
            top.append([entries[i][0], 0, len(leaf), len(leaves)])
            leaves += leaf
        root = gzip.compress(pmtiles.serialize_directory(top))
    else:
        leaves = bytearray()
        root = gzip.compress(pmtiles.serialize_directory(entries))
    meta = gzip.compress(b'{"name":"test"}')
    meta_at = 127 + len(root)
    leaf_at = meta_at + len(meta)
    data_at = leaf_at + len(leaves)
    head = bytearray(127)
    head[:8] = b"PMTiles\x03"
    for o, value in ((8, 127), (16, len(root)), (24, meta_at), (32, len(meta)), (40, leaf_at), (48, len(leaves)),
                     (56, data_at), (64, len(data))):
        head[o:o + 8] = value.to_bytes(8, "little")
    head[97], head[98], head[99], head[101] = 2, 2, 1, 14
    for o, degrees in ((102, -180.0), (106, -85.0), (110, 180.0), (114, 85.0)):
        head[o:o + 4] = int(degrees * 1e7).to_bytes(4, "little", signed=True)
    return bytes(head) + root + meta + bytes(leaves) + bytes(data)


def read_tiles(blob, ids):
    """{tile id: bytes} of those ids that a file holds."""
    head = pmtiles.parse_header(blob)
    root = pmtiles.parse_directory(gzip.decompress(blob[head["root_at"]:head["root_at"] + head["root_len"]]))
    out = {}
    for tid in ids:
        entries = root
        for _ in range(4):
            e = next((x for x in reversed(entries) if x[0] <= tid), None)
            if e is None:
                break
            if e[1] == 0:
                at = head["leaf_at"] + e[3]
                entries = pmtiles.parse_directory(gzip.decompress(blob[at:at + e[2]]))
                continue
            if tid - e[0] < e[1]:
                out[tid] = blob[head["data_at"] + e[3]:head["data_at"] + e[3] + e[2]]
            break
    return out


def server_of(blob):
    def fetch(url, at, length):
        return blob[at:at + length]
    return fetch


class Format(unittest.TestCase):
    def test_tile_numbers_follow_the_hilbert_curve(self):
        self.assertEqual([pmtiles.tile_id(1, x, y) for x, y in ((0, 0), (0, 1), (1, 1), (1, 0))], [1, 2, 3, 4])
        self.assertEqual((pmtiles.tile_id(0, 0, 0), pmtiles.tile_id(2, 0, 0)), (0, 5))

    def test_a_directory_as_the_format_writes_it(self):
        entries = [[5, 1, 10, 0], [6, 1, 10, 10], [9, 2, 300, 50]]
        raw = pmtiles.serialize_directory(entries)
        # count, id steps, run lengths, lengths (300 takes two bytes), offsets + 1 with 0 for "right after"
        self.assertEqual(raw, bytes([3, 5, 1, 3, 1, 1, 2, 10, 10, 0xAC, 0x02, 1, 0, 51]))
        self.assertEqual(pmtiles.parse_directory(raw), entries)
        with self.assertRaises(pmtiles.MapError):
            pmtiles.parse_directory(raw[:-1])

    def test_an_area_covers_its_tiles_at_every_zoom(self):
        got = pmtiles.tiles(BOX)
        self.assertEqual([t[0] for t in got], sorted(t[0] for t in got))
        self.assertEqual({t[1] for t in got}, set(range(15)))
        self.assertEqual(len([t for t in got if t[1] == 0]), 1)
        x = int(pmtiles.tile_x(-121.59, 14))
        y = int(pmtiles.tile_y(37.07, 14))
        self.assertIn((pmtiles.tile_id(14, x, y), 14, x, y), got)
        with self.assertRaises(pmtiles.MapError):                  # far too big to hold
            pmtiles.tiles([[[-170, 20], [-60, 20], [-60, 70], [-170, 70]]])


class Cutting(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.wanted = [t[0] for t in pmtiles.tiles(BOX)]
        elsewhere = pmtiles.tile_id(14, 100, 100)
        self.tiles = {tid: b"tile %d" % tid * 3 for tid in self.wanted + [elsewhere]}
        self.same = self.wanted[-2:]                 # two places with the very same tile, such as open sea
        for tid in self.same:
            self.tiles[tid] = b"sea"

    def cut(self, **how):
        blob = source_file(self.tiles, shared=set(self.same), **how)
        plan = pmtiles.plan_area(BOX, sources=("one",), fetch=server_of(blob))
        path = os.path.join(self.dir.name, "out.pmtiles")
        seen = []
        pmtiles.build_area(plan, path, progress=seen.append, fetch=server_of(blob))
        with open(path, "rb") as f:
            out = f.read()
        self.assertEqual(len(out), plan.size)
        self.assertAlmostEqual(seen[-1], 1.0)
        return plan, out

    def test_every_tile_of_the_area_and_no_other(self):
        for how in ({}, {"leaf_size": 4}):
            plan, out = self.cut(**how)
            got = read_tiles(out, list(self.tiles))
            self.assertEqual(got, {tid: self.tiles[tid] for tid in self.wanted})
            self.assertEqual(len(plan.order), len(self.wanted) - 1)              # the sea is stored once
            head = pmtiles.parse_header(out)
            self.assertEqual([round(v, 2) for v in head["bounds"]], [-121.62, 37.05, -121.56, 37.09])

    def test_no_data_there(self):
        blob = source_file({pmtiles.tile_id(14, 100, 100): b"x"})
        with self.assertRaises(pmtiles.MapError):
            pmtiles.plan_area(BOX, sources=("one",), fetch=server_of(blob))

    def test_cancel_stops_it(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(pmtiles.Cancelled):
            pmtiles.plan_area(BOX, sources=("one",), fetch=server_of(source_file(self.tiles)), cancel=cancel)


def wait_for(check, seconds=5):
    until = time.time() + seconds
    while not check():
        if time.time() > until:
            raise AssertionError("timed out")
        time.sleep(0.01)


class Kept(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.folder = os.path.join(self.dir.name, "maps")
        tiles = {t[0]: b"t%d" % t[0] for t in pmtiles.tiles(BOX)}
        blob = source_file(tiles)
        self.plan = lambda rings, cancel=None: pmtiles.plan_area(BOX, sources=("one",), fetch=server_of(blob), cancel=cancel)
        self.build = lambda plan, path, progress=None, cancel=None: pmtiles.build_area(
            plan, path, progress=progress, fetch=server_of(blob), cancel=cancel)

    def maps(self, **kw):
        return maps.Maps(self.folder, plan=kw.get("plan", self.plan), build=kw.get("build", self.build))

    def test_size_then_download_then_delete(self):
        m = self.maps()
        self.assertEqual(m.download(), "Choose an area first.")
        self.assertIsNone(m.size("US-RI"))
        wait_for(lambda: m.job["state"] == "ready")
        self.assertGreater(m.job["bytes"], 127)
        self.assertIsNone(m.download())
        wait_for(lambda: m.job["state"] == "done")
        status = m.status()
        self.assertEqual([(a["name"], a["region"]) for a in status["areas"]], [("Rhode Island", "US-RI")])
        area = status["areas"][0]
        self.assertIsNone(status["covered"])
        self.assertTrue(m.status((37.07, -121.59, None))["covered"])
        self.assertFalse(m.status((37.30, -121.20, None))["covered"])
        path = m.path_of(area["id"])
        self.assertEqual(os.path.getsize(path), area["bytes"])
        self.assertIsNone(m.path_of("../areas"))
        # a new start finds it again, and clears a half-finished download
        with open(os.path.join(self.folder, "abc.pmtiles.part"), "w") as f:
            f.write("half")
        again = self.maps()
        self.assertEqual([a["id"] for a in again.areas], [area["id"]])
        self.assertEqual(sorted(os.listdir(self.folder)), sorted(["areas.json", area["id"] + ".pmtiles"]))
        self.assertIsNone(again.delete(area["id"]))
        self.assertEqual(os.listdir(self.folder), ["areas.json"])
        self.assertIsNotNone(again.delete(area["id"]))

    def test_no_room_and_failures_are_said(self):
        m = self.maps()
        self.assertEqual(m.size("XX-YY"), "There is no such area.")
        m.size("US-RI")
        wait_for(lambda: m.job["state"] == "ready")
        m.free_bytes = lambda: 1000
        self.assertEqual(m.download(), maps.NO_ROOM)

        def broken(rings, cancel=None):
            raise pmtiles.MapError("Could not read from the map server: it answered 500")
        m = self.maps(plan=broken)
        m.size("US-RI")
        wait_for(lambda: m.job["state"] == "failed")
        self.assertIn("500", m.job["error"])

    def test_cancel_leaves_nothing(self):
        started, stop = threading.Event(), threading.Event()

        def slow(plan, path, progress=None, cancel=None):
            with open(path, "wb") as f:
                f.write(b"part")
            started.set()
            cancel.wait(5)
            stop.set()
            raise pmtiles.Cancelled()
        m = self.maps(build=slow)
        m.size("US-RI")
        wait_for(lambda: m.job["state"] == "ready")
        m.download()
        started.wait(5)
        self.assertEqual(m.size("US-DE"), "A map is downloading. Wait for it, or cancel it.")
        m.cancel()
        stop.wait(5)
        wait_for(lambda: not os.listdir(self.folder))
        self.assertIsNone(m.job)
        self.assertEqual(m.areas, [])

    def test_states_and_countries(self):
        m = self.maps()
        listed = m.region_list()
        self.assertEqual(len(listed), len({r["id"] for r in listed}))
        self.assertEqual(len(listed), 101)
        self.assertEqual(m.region_at(37.07, -121.56), {"id": "US-CA", "name": "California"})
        self.assertEqual(m.region_at(48.137, 11.575), {"id": "EU-DE", "name": "Germany"})
        self.assertIsNone(m.region_at(0.0, -140.0))


class Book(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "stations.json")
        self.now = NOON
        self.log = stationlog.StationLog(self.path, lambda: ME, clock=lambda: self.now, radio_fn=lambda: RADIO)

    def hear(self, source, ago=0, lat=None, lon=None, **kw):
        if lat is not None:
            kw.update(type="position", lat=lat, lon=lon)
        self.log.packet(packet(source, **kw), now=self.now - ago)

    def view(self, since=3600, feed=None, with_links=True):
        out = self.log.map_view(self.now - since, HERE, RADIO, feed, with_links, self.now)
        return out, {(l["tx"], l["rx"]): l for l in out["links"]}, {s["call"]: s for s in out["stations"]}


class WhoHearsWhom(Book):
    def test_what_we_heard_and_were_told(self):
        self.hear("N0DIGI-1", ago=30, lat=37.03, lon=-121.62, snr=2.0)
        self.hear("N0FAR-1", ago=20, path="N0DIGI-1*", lat=37.04, lon=-121.52, snr=-2.0, rxt=[(0, -121, -14)])
        self.log.report("N0DIGI-1", -95, 7.0, 12, 125, "answer", now=self.now - 10)
        self.log.voice("N0NOPOS-1", -130.0, -18.0, 12, now=self.now - 5)
        out, links, stations = self.view()
        self.assertEqual(out["me"], {"lat": HERE[0], "lon": HERE[1]})
        self.assertEqual(sorted(stations), ["N0DIGI-1", "N0FAR-1"])               # N0NOPOS-1 has no place
        self.assertEqual(stations["N0DIGI-1"]["what"], "Digipeater")
        self.assertAlmostEqual(stations["N0DIGI-1"]["distance_km"], 7, delta=1)
        self.assertEqual(links[("N0DIGI-1", ME)]["level"], 3)                     # we hear it: strong
        self.assertEqual(links[(ME, "N0DIGI-1")]["level"], 3)                     # it said how it hears us
        self.assertEqual(links[("N0FAR-1", "N0DIGI-1")]["level"], 2)              # the relay's report of it
        self.assertIn(("N0NOPOS-1", ME), links)                                   # counted, though not drawn
        self.assertEqual(out["through"], {"N0DIGI-1": ["N0FAR-1"]})
        # links off: only stations, and nothing about who hears whom
        out, links, stations = self.view(with_links=False)
        self.assertEqual((links, out["through"]), ({}, {}))
        self.assertEqual(sorted(stations), ["N0DIGI-1", "N0FAR-1"])

    def test_the_public_map_adds_links_and_places(self):
        self.hear("N0DIGI-1", ago=30, lat=37.03, lon=-121.62, snr=2.0)
        feed = {"links": [link("N0THERE-1", "N0DIGI-1", snr=-19.0, t=self.now - 100, n=9),
                          link("N0DIGI-1", ME, snr=-19.0, t=self.now - 100, n=40),
                          link(ME, "N0THERE-1", snr=2.0, t=self.now - 100),
                          link("N0OLD-1", "N0DIGI-1", t=self.now - 7200)],
                "positions": {"N0THERE-1": (37.2, -121.4)}, "tracks": {}}
        out, links, stations = self.view(feed=feed)
        self.assertEqual(links[("N0THERE-1", "N0DIGI-1")]["level"], 1)
        self.assertEqual(links[("N0DIGI-1", ME)]["level"], 3)          # our own reading beats the map's
        self.assertEqual(links[("N0DIGI-1", ME)]["n"], 40)             # with the packets the map counted
        self.assertEqual(links[(ME, "N0THERE-1")]["level"], 3)
        self.assertEqual((stations["N0THERE-1"]["lat"], stations["N0THERE-1"]["known"]), (37.2, False))
        self.assertNotIn(("N0OLD-1", "N0DIGI-1"), links)

    def test_only_the_period_asked_for(self):
        self.hear("N0DIGI-1", ago=7200, lat=37.03, lon=-121.62)
        _, links, stations = self.view(since=3600)
        self.assertEqual((links, stations), ({}, {}))
        _, links, stations = self.view(since=86400)
        self.assertEqual(list(stations), ["N0DIGI-1"])


class WhereHeard(Book):
    def beacon(self, ago, lat, lon, reports=(), repeats=()):
        info = aprs.position_info(lat, lon, "/>", "")
        self.log.beacon_sent(info, 22, now=self.now - ago, position=(lat, lon))
        for call, rssi, snr in reports:
            self.log.packet(packet(ME, path=f"{call}*", info=info, digi_report={"digi": call, "rssi": rssi, "snr": snr}),
                            now=self.now - ago + 3)
        for call in repeats:
            self.log.packet(packet(ME, path=f"{call}*", info=info), now=self.now - ago + 4)

    def test_each_beacon_keeps_who_heard_it(self):
        self.beacon(900, 37.00, -121.60, reports=[("N0HILL-1", -132, -19.5)], repeats=["N0TOWN-1"])
        self.beacon(600, 37.02, -121.60, reports=[("N0HILL-1", -100, 8.0)])
        self.beacon(300, 37.04, -121.60)
        self.log.flush(force=True)
        self.log = stationlog.StationLog(self.path, lambda: ME, clock=lambda: self.now, radio_fn=lambda: RADIO)
        out = self.log.coverage(self.now - 3600, HERE, None, self.now)
        self.assertEqual((out["sent"], out["heard"], out["one_place"]), (3, 2, False))
        first, second, third = out["points"]
        self.assertEqual([(r["call"], r["level"], r["rssi"]) for r in first["by"]], [("N0HILL-1", 1, -132), ("N0TOWN-1", 0, None)])
        self.assertEqual(second["by"][0]["level"], 3)
        self.assertEqual(third["by"], [])
        self.assertEqual(self.log.coverage(self.now - 400, HERE, None, self.now)["sent"], 1)

    def test_a_sharing_station_that_heard_it_directly(self):
        self.beacon(300, 37.04, -121.60)
        self.beacon(200, 37.05, -121.60)
        feed = {"tracks": {ME: [(self.now - 297, 37.04, -121.60, ["N0EARS-1", ME])]}}
        points = self.log.coverage(self.now - 3600, HERE, feed, self.now)["points"]
        self.assertEqual([r["call"] for r in points[0]["by"]], ["N0EARS-1"])
        self.assertEqual(points[1]["by"], [])

    def test_a_fixed_station_says_so(self):
        self.beacon(600, 37.07, -121.56)
        self.beacon(300, 37.07, -121.56)
        self.assertTrue(self.log.coverage(self.now - 3600, HERE, None, self.now)["one_place"])

    def test_without_a_position_nothing_is_kept(self):
        self.log.beacon_sent("=info", 22, now=self.now)
        self.assertEqual(self.log.trail, [])
        self.assertEqual(self.log.coverage(self.now - 3600, None, None, self.now)["points"], [])


class Feed(unittest.TestCase):
    def test_places_and_tracks_are_read(self):
        data = {"features": [
            {"properties": {"kind": "station", "name": "n0a-1"}, "geometry": {"coordinates": [-121.5, 37.0]}},
            {"properties": {"kind": "station", "name": "N0BAD"}, "geometry": {"coordinates": [200, 37.0]}},
            {"properties": {"kind": "link"}}, "nonsense"],
            "tracks": {"N0A-1": [[1000000, 37.0, -121.5, ["N0B"], None], ["bad"]]}}
        self.assertEqual(mapfeed.positions(data), {"N0A-1": (37.0, -121.5)})
        self.assertEqual(mapfeed.tracks(data), {"N0A-1": [(1000.0, 37.0, -121.5, ["N0B"])]})
        feed = mapfeed.MapFeed(fetch=lambda: pretend_map())
        self.assertIn("N0DEMO-1", feed.read()["positions"])
        self.assertEqual(len(feed.links()), 6)


class Download(unittest.TestCase):
    def test_the_public_file_is_asked_for_compressed(self):
        body, asked = b'{"features": []}' * 100, []

        class Answer:
            def __init__(self, sent, headers):
                self.sent, self.headers = sent, headers

            def read(self, limit):
                return self.sent[:limit]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        for sent, headers in ((gzip.compress(body), {"Content-Encoding": "gzip"}), (body, {})):
            def urlopen(request, timeout):
                asked.append((request.full_url, request.get_header("Accept-encoding")))
                return Answer(sent, headers)
            with mock.patch.object(mapfeed.urllib.request, "urlopen", urlopen):
                self.assertEqual(mapfeed.download("7d"), body)
        self.assertEqual(asked[0], ("https://lora-data.aivu.com/data/lora-7d.json", "gzip"))


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.st = Station(os.path.join(cls.dir.name, "config.json"), simulate=True)
        cls.st.offline = True
        blob = source_file({t[0]: b"t" for t in pmtiles.tiles(BOX)})
        cls.st.maps = maps.Maps(
            os.path.join(cls.dir.name, "maps"),
            plan=lambda rings, cancel=None: pmtiles.plan_area(BOX, sources=("one",), fetch=server_of(blob), cancel=cancel),
            build=lambda plan, path, progress=None, cancel=None: pmtiles.build_area(plan, path, progress, server_of(blob), cancel))
        cls.server = serve(cls.st, None, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.st.stop()
        cls.dir.cleanup()

    def get(self, path, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.base + path, headers=headers or {})) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def post(self, path, body):
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_the_map_pages_files(self):
        for path, kind in (("/map.js", "text/javascript"), ("/vendor/maplibre-gl-5.24.2.js", "text/javascript"),
                           ("/vendor/maplibre-gl-5.24.2.css", "text/css"), ("/vendor/pmtiles-4.5.0.js", "text/javascript"),
                           ("/fonts/NotoSans-Regular/0-255.pbf", "application/x-protobuf"), ("/fonts/OFL.txt", "text/plain")):
            code, headers, body = self.get(path)
            self.assertEqual((code, headers["Content-Type"].split(";")[0]), (200, kind), path)
            self.assertTrue(body)
        for path in ("/fonts/NotoSans-Regular/20000-20255.pbf", "/vendor/nothing.js", "/maps/none.pmtiles",
                     "/fonts/../config.json", "/maps/../../config.json.pmtiles"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_the_map_and_coverage_data(self):
        code, _, body = self.get("/api/map?period=7d&links=1")
        data = json.loads(body)
        self.assertEqual((code, data["period"], data["feed"]), (200, "7d", "ok"))        # the pretend map
        self.assertIn("N0DEMO-1", [s["call"] for s in data["stations"]])
        data = json.loads(self.get("/api/map?period=nonsense")[2])
        self.assertEqual((data["period"], data["feed"], data["links"]), ("24h", "off", []))
        data = json.loads(self.get("/api/map/coverage?period=1h")[2])
        self.assertEqual((data["period"], data["points"]), ("1h", []))

    def test_add_read_and_delete_a_map(self):
        self.assertIn("US-RI", [r["id"] for r in json.loads(self.get("/api/maps/regions")[2])["regions"]])
        self.assertEqual(self.post("/api/maps/size", {"region": "US-XX"}), (409, {"error": "There is no such area."}))
        self.assertEqual(self.post("/api/maps/download", {}), (409, {"error": "Choose an area first."}))
        self.assertEqual(self.post("/api/maps/size", {"region": "US-RI"}), (200, {"ok": True}))
        wait_for(lambda: self.st.maps.job["state"] == "ready")
        self.assertEqual(self.post("/api/maps/download", {})[0], 200)
        wait_for(lambda: self.st.maps.job["state"] == "done")
        status = json.loads(self.get("/api/maps")[2])
        area = status["areas"][0]
        path = f"/maps/{area['id']}.pmtiles"
        code, headers, whole = self.get(path)
        self.assertEqual((code, len(whole), headers["Accept-Ranges"]), (200, area["bytes"], "bytes"))
        code, headers, piece = self.get(path, {"Range": "bytes=0-6"})
        self.assertEqual((code, piece, headers["Content-Range"]), (206, b"PMTiles", f"bytes 0-6/{area['bytes']}"))
        self.assertEqual(self.get(path, {"Range": "bytes=-4"})[2], whole[-4:])
        self.assertEqual(self.get(path, {"Range": f"bytes={area['bytes']}-"})[0], 416)
        self.assertEqual(self.post("/api/maps/cancel", {}), (200, {"ok": True}))
        self.assertEqual(self.post("/api/maps/delete", {"id": area["id"]}), (200, {"ok": True}))
        self.assertEqual(self.get(path)[0], 404)


if __name__ == "__main__":
    unittest.main()
