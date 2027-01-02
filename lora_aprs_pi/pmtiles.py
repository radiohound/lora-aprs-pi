"""Cuts a rectangle or a state out of the big public PMTiles v3 maps, piece by piece over HTTP, into one
small PMTiles file on the Pi.

A port of PMTiles.swift in the iPhone app (itself from the pager's map maker), so the Pi keeps the same
maps as the phone. Only map pieces are asked for; nothing about the station is sent.
"""

import bisect
import concurrent.futures
import gzip
import http.client
import logging
import math
import time
import urllib.error
import urllib.request
import zlib

log = logging.getLogger("maps")

BASE = "https://tiles.aivu.com/pager-maps/base/20261128/"
SOURCES = tuple(BASE + name + "_z14.pmtiles" for name in ("us-west", "us-east", "alaska", "hawaii", "europe"))
MAX_ZOOM = 14
TILES_MOST = 400_000             # zoom 14 tiles in one area: enough for Texas; Alaska is too large
ROOT_MOST = 16384 - 127          # header and root directory fit the first 16 KB, as the format asks

TOO_BIG = "That area is too large."
NOTHING = "There is no map data for this area."
DAMAGED = "The map file on the server could not be read."


class MapError(Exception):
    pass


class Cancelled(Exception):
    pass


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


# ---------- tiles ----------

def tile_x(lon, z):
    return (lon + 180.0) / 360.0 * (1 << z)


def tile_y(lat, z):
    r = math.radians(max(-85.05112878, min(85.05112878, lat)))
    return (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * (1 << z)


def tile_id(z, x, y):
    """A tile's number in the file: all lower zooms first, then along a Hilbert curve."""
    d, s, n = 0, (1 << z) // 2, 1 << z
    while s >= 1:
        rx, ry = (x // s) % 2, (y // s) % 2
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = n - 1 - x, n - 1 - y
            x, y = y, x
        s //= 2
    return ((1 << (2 * z)) - 1) // 3 + d


def _cover(ring, out):
    """The zoom 14 tiles a ring ([[lon, lat]]) touches, as x << 14 | y: every tile the outline passes
    through, and every one inside."""
    z, n = MAX_ZOOM, 1 << MAX_ZOOM
    pts = [(tile_x(p[0], z), tile_y(p[1], z)) for p in ring]
    if len(pts) < 3:
        return

    def add(tx, ty):
        if 0 <= tx < n and 0 <= ty < n:
            out.add(tx << 14 | ty)
            if len(out) > TILES_MOST:
                raise MapError(TOO_BIG)

    for i, a in enumerate(pts):
        b = pts[(i + 1) % len(pts)]
        cuts = [0.0, 1.0]
        for p, q in ((a[0], b[0]), (a[1], b[1])):
            if p == q:
                continue
            low, high = min(p, q), max(p, q)
            if high - low > 2000:
                raise MapError(TOO_BIG)
            g = float(math.ceil(low))
            while g <= high:
                cuts.append((g - p) / (q - p))
                g += 1
        cuts.sort()
        for k in range(len(cuts) - 1):
            t = (cuts[k] + cuts[k + 1]) / 2
            add(int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t))
        add(int(a[0]), int(a[1]))
    # row by row, between pairs of crossings of the outline
    top, bottom = int(min(p[1] for p in pts)), int(max(p[1] for p in pts))
    if bottom - top > 2000:
        raise MapError(TOO_BIG)
    for ty in range(top, bottom + 1):
        y = ty + 0.5
        xs = []
        for i, a in enumerate(pts):
            b = pts[(i + 1) % len(pts)]
            if (a[1] <= y) != (b[1] <= y):
                xs.append(a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]))
        xs.sort()
        for k in range(0, len(xs) - 1, 2):
            for tx in range(math.ceil(xs[k] - 0.5), math.floor(xs[k + 1] - 0.5) + 1):
                add(tx, ty)


def tiles(rings):
    """All tiles of all zooms that touch the shape, in file order, as (id, z, x, y). The wider zooms are the
    parents of the closest ones."""
    level = set()
    for ring in rings:
        _cover(ring, level)
    if not level:
        raise MapError(NOTHING)
    out = []
    for z in range(MAX_ZOOM, -1, -1):
        for k in level:
            out.append((tile_id(z, k >> 14, k & 0x3FFF), z, k >> 14, k & 0x3FFF))
        level = {(k >> 15) << 14 | ((k & 0x3FFF) >> 1) for k in level}
    out.sort()
    return out


def bounds_of(rings):
    """(west, south, east, north) of the rings."""
    points = [p for ring in rings for p in ring]
    if not points:
        raise MapError(NOTHING)
    return (min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points))


# ---------- the format ----------

def _gzip(data):
    return gzip.compress(data, 6, mtime=0)


def _gunzip(data):
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, zlib.error) as exc:
        raise MapError(DAMAGED) from exc


def parse_header(data):
    if len(data) < 127 or data[:7] != b"PMTiles" or data[7] != 3:
        raise MapError(DAMAGED)

    def u64(at):
        return int.from_bytes(data[at:at + 8], "little")

    def e7(at):
        return int.from_bytes(data[at:at + 4], "little", signed=True) / 1e7

    return {"root_at": u64(8), "root_len": u64(16), "meta_at": u64(24), "meta_len": u64(32), "leaf_at": u64(40),
            "data_at": u64(56), "internal": data[97], "tile_compression": data[98], "tile_type": data[99],
            "bounds": (e7(102), e7(106), e7(110), e7(114))}


def parse_directory(data):
    """A directory's entries as [[id, run, length, offset]]."""
    at = 0

    def varint():
        nonlocal at
        value = shift = 0
        while True:
            if at >= len(data) or shift >= 63:
                raise MapError(DAMAGED)
            c = data[at]
            at += 1
            value |= (c & 0x7F) << shift
            if c < 0x80:
                return value
            shift += 7

    n = varint()
    if n > len(data):
        raise MapError(DAMAGED)
    out, last = [], 0
    for _ in range(n):
        last += varint()
        out.append([last, 0, 0, 0])
    for e in out:
        e[1] = varint()
    for e in out:
        e[2] = varint()
    for k, e in enumerate(out):
        v = varint()
        e[3] = out[k - 1][3] + out[k - 1][2] if v == 0 and k > 0 else v - 1
    return out


def serialize_directory(entries):
    out = bytearray()

    def put(value):
        while value >= 0x80:
            out.append(value & 0x7F | 0x80)
            value >>= 7
        out.append(value)

    put(len(entries))
    last = 0
    for e in entries:
        put(e[0] - last)
        last = e[0]
    for e in entries:
        put(e[1])
    for e in entries:
        put(e[2])
    for k, e in enumerate(entries):
        put(0 if k > 0 and e[3] == entries[k - 1][3] + entries[k - 1][2] else e[3] + 1)
    return bytes(out)


# ---------- reading pieces over HTTP ----------

def fetch_range(url, at, length, cancel=None):
    """One piece of a file. The answer must be just that piece (206): the big files have been seen to answer
    with the whole file (200), which is dropped before its body is read."""
    problem = ""
    for attempt in range(5):
        _check(cancel)
        request = urllib.request.Request(url, headers={"Range": f"bytes={at}-{at + length - 1}",
                                                       "User-Agent": "lora-aprs-pi"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                if response.status != 206:
                    problem = ("it sent the whole file instead of a piece" if response.status == 200
                               else f"it answered {response.status}")
                else:
                    data = response.read(length + 1)
                    if len(data) == length:
                        return data
                    problem = "a piece arrived incomplete"
        except urllib.error.HTTPError as exc:
            problem = f"it answered {exc.code}"
            if exc.code in (403, 404):
                break
        except (OSError, http.client.HTTPException) as exc:
            problem = "it could not be reached. Is the Pi on the internet?"
            log.info("map server: %s", getattr(exc, "reason", exc))
        if cancel is not None:
            cancel.wait(0.4 * 2 ** attempt)
        else:
            time.sleep(0.4 * 2 ** attempt)
    raise MapError(f"Could not read from the map server: {problem}")


def _join(pieces, gap, most):
    """Pieces (at, length, key) that lie close together, as [at, length, pieces] to ask for in one go."""
    out = []
    for piece in sorted(pieces):
        at, length = piece[0], piece[1]
        if out:
            group = out[-1]
            if at - (group[0] + group[1]) <= gap and at >= group[0] and at + length - group[0] <= most:
                group[1] = max(group[1], at + length - group[0])
                group[2].append(piece)
                continue
        out.append([at, length, [piece]])
    return out


def _fetch_all(fetch, wanted, take, cancel):
    """wanted: [(url, [at, length, pieces])]. Fetched four at a time, handed over in order."""
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for i in range(0, len(wanted), 4):
            _check(cancel)
            batch = wanted[i:i + 4]
            for (_, group), data in zip(batch, pool.map(lambda w: fetch(w[0], w[1][0], w[1][1]), batch)):
                take(group, data)


def _locate(fetch, url, header, root, wanted_tiles, cancel):
    """Where the wanted tiles are in one map file, as {tile id: (offset in the tile data, length)}."""
    found, leaves = {}, {}
    waiting = [(t[0], root) for t in wanted_tiles]
    for _ in range(4):                                  # a directory is at most this deep
        if not waiting:
            break
        deeper, missing = [], {}
        for tid, (ids, entries) in waiting:
            low = bisect.bisect_right(ids, tid)
            if low == 0:
                continue
            start, run, length, offset = entries[low - 1]
            if run == 0:                                # a leaf directory
                deeper.append((tid, offset))
                if offset not in leaves:
                    missing[offset] = (header["leaf_at"] + offset, length, offset)
            elif tid - start < run:
                found[tid] = (offset, length)

        def take(group, data):
            for at, length, key in group[2]:
                entries = parse_directory(_gunzip(data[at - group[0]:at - group[0] + length]))
                leaves[key] = ([e[0] for e in entries], entries)

        _fetch_all(fetch, [(url, g) for g in _join(missing.values(), 65536, 8 << 20)], take, cancel)
        waiting = [(tid, leaves[key]) for tid, key in deeper if key in leaves]
    return found


def holds(path, lat, lon):
    """Whether a map file has the street-level tile at a place."""
    def read(path, at, length):
        with open(path, "rb") as f:
            f.seek(at)
            return f.read(length)

    header = parse_header(read(path, 0, 127))
    entries = parse_directory(_gunzip(read(path, header["root_at"], header["root_len"])))
    wanted = [(tile_id(MAX_ZOOM, int(tile_x(lon, MAX_ZOOM)), int(tile_y(lat, MAX_ZOOM))),)]
    return bool(_locate(read, path, header, ([e[0] for e in entries], entries), wanted, None))


# ---------- planning and writing an area ----------

class Plan:
    """What one area's file is made of, worked out before anything large is downloaded."""

    def __init__(self, head, order, size, sources):
        self.head = head              # header, directories, metadata
        self.order = order            # the tile data as it goes into the file: [(source, at, length)]
        self.size = size
        self.sources = sources


def plan_area(rings, sources=SOURCES, fetch=None, cancel=None):
    """rings: the area's outline, [[[lon, lat]]]: a box, or a state's parts. fetch(url, at, length) -> bytes."""
    fetch = fetch or (lambda url, at, length: fetch_range(url, at, length, cancel))
    west, south, east, north = bounds_of(rings)
    left = tiles(rings)
    found, headers, metadata, first = [], {}, None, None
    for n, url in enumerate(sources):
        if not left:
            break
        _check(cancel)
        header = parse_header(fetch(url, 0, 127))
        if header["internal"] != 2:
            raise MapError(DAMAGED)
        # tiles outside this file's own rectangle are not asked for
        w, s, e, nn = header["bounds"]
        edges = [(tile_x(w, z), tile_x(e, z), tile_y(nn, z), tile_y(s, z)) for z in range(MAX_ZOOM + 1)]
        ask = [t for t in left if t[2] + 1 > edges[t[1]][0] and t[2] < edges[t[1]][1]
               and t[3] + 1 > edges[t[1]][2] and t[3] < edges[t[1]][3]]
        # only the wide zooms touching a far-off file do not make it worth reading
        if not any(t[1] == MAX_ZOOM for t in ask):
            continue
        entries = parse_directory(_gunzip(fetch(url, header["root_at"], header["root_len"])))
        got = _locate(fetch, url, header, ([x[0] for x in entries], entries), ask, cancel)
        if not got:
            continue
        headers[n] = header
        if first is None:
            first = header
            if header["meta_len"] > 0:
                metadata = fetch(url, header["meta_at"], header["meta_len"])
        found.extend((t, n, got[t[0]]) for t in left if t[0] in got)
        left = [t for t in left if t[0] not in got]
    if first is None or not any(f[0][1] == MAX_ZOOM for f in found):
        raise MapError(NOTHING)
    found.sort(key=lambda f: f[0][0])

    place, order, entries, at = {}, [], [], 0
    for tile, n, (offset, length) in found:
        key = (n, offset)
        p = place.get(key)
        if p is None:
            p = place[key] = at
            at += length
            order.append((n, headers[n]["data_at"] + offset, length))
        last = entries[-1] if entries else None
        if last and last[3] == p and last[0] + last[1] == tile[0]:
            last[1] += 1
        else:
            entries.append([tile[0], 1, length, p])

    root, leaves, size = _gzip(serialize_directory(entries)), bytearray(), 4096
    while len(root) > ROOT_MOST:
        top, leaves = [], bytearray()
        for i in range(0, len(entries), size):
            leaf = _gzip(serialize_directory(entries[i:i + size]))
            top.append([entries[i][0], 0, len(leaf), len(leaves)])
            leaves += leaf
        root = _gzip(serialize_directory(top))
        size *= 2
    meta = metadata if metadata is not None else _gzip(b"{}")
    meta_at = 127 + len(root)
    leaf_at = meta_at + len(meta)
    data_at = leaf_at + len(leaves)

    h = bytearray(127)
    h[:7] = b"PMTiles"
    h[7] = 3

    def u64(o, value):
        h[o:o + 8] = value.to_bytes(8, "little")

    def e7(o, degrees):
        value = degrees * 1e7
        h[o:o + 4] = int(math.copysign(math.floor(abs(value) + 0.5), value)).to_bytes(4, "little", signed=True)

    for o, value in ((8, 127), (16, len(root)), (24, meta_at), (32, len(meta)), (40, leaf_at), (48, len(leaves)),
                     (56, data_at), (64, at), (72, len(found)), (80, len(entries)), (88, len(order))):
        u64(o, value)
    h[96], h[97], h[98], h[99], h[100], h[101] = 1, 2, first["tile_compression"], first["tile_type"], 0, MAX_ZOOM
    for o, degrees in ((102, west), (106, south), (110, east), (114, north)):
        e7(o, degrees)
    h[118] = 10
    e7(119, (west + east) / 2)
    e7(123, (south + north) / 2)
    return Plan(bytes(h) + root + meta + bytes(leaves), order, data_at + at, tuple(sources))


def build_area(plan, path, progress=None, fetch=None, cancel=None):
    """Downloads the tile data into the file at path. progress gets 0...1."""
    fetch = fetch or (lambda url, at, length: fetch_range(url, at, length, cancel))
    wanted, last = [], None                             # (source, [at, length, [(at, length)]])
    for source, at, length in plan.order:
        if last is not None:
            group = last[1]
            end = group[0] + group[1]
            if source == last[0] and at >= end and at - end <= 65536 and at + length - group[0] <= 4 << 20:
                group[1] = at + length - group[0]
                group[2].append((at, length))
                continue
        last = (source, [at, length, [(at, length)]])
        wanted.append(last)
    with open(path, "wb") as out:
        out.write(plan.head)
        written = len(plan.head)

        def take(group, data):
            nonlocal written
            for at, length in group[2]:
                out.write(data[at - group[0]:at - group[0] + length])
                written += length
            if progress:
                progress(written / plan.size)

        _fetch_all(fetch, [(plan.sources[source], group) for source, group in wanted], take, cancel)
    if written != plan.size:
        raise MapError(DAMAGED)
