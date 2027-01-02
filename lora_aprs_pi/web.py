"""The setup web page and its small JSON API. Standard library only."""

import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config, gps, hardware, igate, sx1302

log = logging.getLogger("web")

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
FILES = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/messages.js": "messages.js", "/voice.js": "voice.js", "/stations.js": "stations.js", "/stationtabs.js": "stationtabs.js", "/channel.js": "channel.js", "/panel.js": "panel.js",
         "/map.js": "map.js",
         **{f"/symbols/symbols-{n}.png": f"symbols/symbols-{n}.png" for n in range(3)}}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".png": "image/png", ".pbf": "application/x-protobuf", ".txt": "text/plain; charset=utf-8"}
# the map's libraries and label fonts: large, and they never change under the same name, so a browser may keep them
KEPT = {"/" + os.path.relpath(os.path.join(folder, name), STATIC).replace(os.sep, "/"):
        os.path.relpath(os.path.join(folder, name), STATIC)
        for top in ("vendor", "fonts") for folder, _, names in os.walk(os.path.join(STATIC, top)) for name in names
        if os.path.splitext(name)[1] in TYPES}
MAX_BODY = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "LoRaAPRSPi"
    station = None
    wifi = None

    def log_message(self, fmt, *args):          # quiet: only errors go to the journal
        pass

    # ---- replies ----

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _download(self, body, ctype, name):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'{"inline" if ctype == "audio/wav" else "attachment"}; filename="{name}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code=200):
        self._send(code, json.dumps(data).encode(), "application/json")

    def _file(self, name):
        path = os.path.join(STATIC, name)
        with open(path, "rb") as f:
            self._send(200, f.read(), TYPES[os.path.splitext(name)[1]])

    def _kept(self, name):
        with open(os.path.join(STATIC, name), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", TYPES[os.path.splitext(name)[1]])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=604800")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _map_file(self, path):
        """A downloaded map: whole, or the one piece a Range header asks for, which is how the page reads it."""
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            asked = re.fullmatch(r"bytes=(\d*)-(\d*)", (self.headers.get("Range") or "").strip())
            start, end, code = 0, size - 1, 200
            if asked and (asked[1] or asked[2]):
                if asked[1]:
                    start, end = int(asked[1]), min(int(asked[2]) if asked[2] else size - 1, size - 1)
                else:
                    start = max(0, size - int(asked[2]))
                code = 206
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(code)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            f.seek(start)
            left = end - start + 1
            while left:
                piece = f.read(min(65536, left))
                if not piece:
                    break
                self.wfile.write(piece)
                left -= len(piece)

    # ---- who is asking ----

    def _host_ok(self):
        """True when the browser asked for this Pi by its address or its own name.

        Any other name means either a phone's captive-portal check (sent to the
        page) or a web page elsewhere trying to reach this one through DNS
        rebinding (refused)."""
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            host = host[1:host.find("]")]
        else:
            host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            pass
        name = socket.gethostname().lower()
        return host in ("localhost", name, name + ".local")

    def _same_origin(self):
        """A change must come from this page, not a form or script on another site."""
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlparse(origin).netloc.lower() != (self.headers.get("Host") or "").lower():
            return False
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        return ctype == "application/json"      # plain HTML forms can't send this type

    def _local_address(self):
        addr = self.connection.getsockname()[0]
        return f"[{addr}]" if ":" in addr else addr

    # ---- requests ----

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(url.query)
        st = self.station
        if not self._host_ok():
            if url.path.startswith("/api/"):
                return self._json({"error": "Open this page by the Pi's address or name"}, 403)
            # A phone checking for a sign-in page: send it to the setup page.
            self.send_response(302)
            port = self.server.server_address[1]
            where = self._local_address() + ("" if port == 80 else f":{port}")
            self.send_header("Location", f"http://{where}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            if url.path in FILES:
                return self._file(FILES[url.path])
            if url.path in KEPT:
                return self._kept(KEPT[url.path])
            if url.path.startswith("/maps/") and url.path.endswith(".pmtiles"):
                path = st.maps.path_of(url.path[len("/maps/"):-len(".pmtiles")])
                return self._map_file(path) if path else self._json({"error": "Not found"}, 404)
            if url.path.startswith(("/maps/", "/vendor/", "/fonts/")):      # never the page in a file's place
                return self._json({"error": "Not found"}, 404)
            if url.path == "/api/status":
                data = st.status()
                data["network"] = self.wifi.status() if self.wifi else None
                return self._json(data)
            if url.path == "/api/voice":
                return self._json(st.voice_status())
            if url.path == "/api/voice/recordings":
                return self._json({"recordings": st.recordings.list(limit=30), "total": st.recordings.count()})
            if url.path == "/api/voice/recordings.csv":
                return self._download(st.recordings.csv().encode(), "text/csv", "parrot-recordings.csv")
            if url.path.startswith("/api/voice/recordings/"):
                name = url.path.rsplit("/", 1)[1]
                path = st.recordings.path(name)
                if not path:
                    return self._json({"error": "Not found"}, 404)
                with open(path, "rb") as f:
                    return self._download(f.read(), "audio/wav" if name.endswith(".wav") else "application/json", name)
            if url.path == "/api/heard":
                since = int(q.get("since", ["0"])[0] or 0)
                return self._json({"heard": st.heard_since(since)})
            if url.path == "/api/stations":
                return self._json(st.stations_view(q.get("period", ["hour"])[0]))
            if url.path == "/api/station":
                found = st.station_view(q.get("call", [""])[0])
                return self._json(found) if found else self._json({"error": "Nothing is known about that station"}, 404)
            if url.path in ("/api/station/numbers", "/api/station/who", "/api/station/way"):
                view = {"numbers": st.station_numbers, "who": st.station_hears, "way": st.station_way}[url.path.rsplit("/", 1)[1]]
                found = view(q.get("call", [""])[0])
                return self._json(found) if found else self._json({"error": "Nothing is known about that station"}, 404)
            if url.path == "/api/map":
                return self._json(st.map_view(q.get("period", [""])[0], q.get("links", [""])[0] == "1"))
            if url.path == "/api/map/coverage":
                return self._json(st.coverage_view(q.get("period", [""])[0]))
            if url.path == "/api/maps":
                return self._json(st.maps_view())
            if url.path == "/api/maps/regions":
                return self._json({"regions": st.maps.region_list()})
            if url.path == "/api/channel":
                return self._json(st.channel_view(q.get("period", ["1h"])[0]))
            if url.path == "/api/compare":
                return self._json(st.compare_view())
            if url.path == "/api/hears-you":
                return self._json(st.hears_us_view(q.get("map", [""])[0] == "1"))
            if url.path == "/api/settings":
                settings = st.settings()
                call = settings["station"]["callsign"]
                return self._json({"settings": settings, "options": {
                    # the passcode for the station's own saved callsign only
                    "auto_passcode": igate.passcode(call) if call != "N0CALL" else None,
                    "profiles": {k: {"label": p["label"], "about": p.get("about"), "pa_gain_db": p["pa_gain_db"],
                                     "max_chip_dbm": p["max_chip_dbm"],
                                     "antenna_by_chip": hardware.antenna_by_chip(p),
                                     "power_levels": hardware.power_levels(p),
                                     "hat": p.get("hat"), "module": p.get("module"), "tried": p.get("tried"),
                                     # a concentrator's extra channels: the reach below and above
                                     # the main frequency, in MHz, and how close two may be
                                     "channels": ({"reach": [round(v, 4) for v in sx1302.extra_range_mhz(0, p)],
                                                   "min_khz": sx1302.MIN_SPACING_HZ // 1000}
                                                  if hardware.is_concentrator(p) else None)}
                                 for k, p in hardware.PROFILES.items()},
                    "hats": {k: {"label": h["label"], "about": h.get("about"), "wrong_pi": hardware.wrong_pi(h)}
                             for k, h in {**hardware.LORA_HATS, **hardware.CONCENTRATOR_HATS}.items()},
                    "modules": {k: {"label": m["label"], "about": m.get("about")}
                                for k, m in {**hardware.LORA_MODULES, **hardware.CONCENTRATOR_MODULES}.items()},
                    "symbols": config.SYMBOLS,
                    # shown in grey in an empty channel box
                    "default_channels": [r["mhz"] for r in config.DEFAULTS["radio"]["rx_channels"]],
                    "serial_ports": gps.serial_ports()}})
            if url.path.startswith("/api/messages"):
                return self._messages_get(url.path, q)
            if url.path == "/api/wifi":
                return self._json(self.wifi.status() if self.wifi else {"available": False})
            if url.path == "/api/wifi/scan":
                return self._json({"networks": self.wifi.scan() if self.wifi else []})
            if url.path.startswith("/api/"):                  # an open page newer than this program: say so plainly
                return self._json({"error": "Not found"}, 404)
            # Anything else gets the page, so a phone joining the hotspot pops it up as a sign-in page.
            return self._file("index.html")
        except (BrokenPipeError, ConnectionResetError):       # the browser went elsewhere part way through
            return None
        except Exception as exc:
            log.exception("GET %s", url.path)
            return self._json({"error": str(exc)}, 500)

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        if not self._host_ok() or not self._same_origin():
            return self._json({"error": "Changes are only accepted from this station's own page"}, 403)
        if not self._allowed():
            return self._json({"error": "Settings password needed"}, 401)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0:
                raise ValueError
            if length > MAX_BODY:
                return self._json({"error": "Request too large"}, 413)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json({"error": "Bad request"}, 400)

        try:
            if url.path == "/api/settings":
                errors = self.station.change_settings(body)
                return self._json({"errors": errors}, 200 if not errors else 422)
            if url.path == "/api/voice/call":
                why = self.station.calls.start(str(body.get("to", "")))
                return self._json({"ok": True} if why is None else {"error": why}, 200 if why is None else 409)
            if url.path in ("/api/voice/answer", "/api/voice/decline", "/api/voice/end"):
                getattr(self.station.calls, url.path.rsplit("/", 1)[1])()
                return self._json({"ok": True})
            if url.path == "/api/voice/listen":
                self.station.voice_listen()
                return self._json({"ok": True})
            if url.path == "/api/voice/start":
                ident, why = self.station.talk_start()
                return self._json({"id": ident} if why is None else {"error": why}, 200 if why is None else 409)
            if url.path == "/api/voice/keep":
                return self._json({"left_s": self.station.talk_keep(body.get("id"))})
            if url.path == "/api/voice/stop":
                self.station.talk_stop(body.get("id"))
                return self._json({"ok": True})
            if url.path in ("/api/maps/size", "/api/maps/download", "/api/maps/cancel", "/api/maps/delete"):
                what = url.path.rsplit("/", 1)[1]
                if what == "cancel":
                    why = self.station.maps.cancel()
                elif what == "download":
                    why = self.station.maps.download()
                else:
                    given = body.get("region" if what == "size" else "id")
                    why = getattr(self.station.maps, what)(given if isinstance(given, str) else "")
                return self._json({"error": why} if why else {"ok": True}, 409 if why else 200)
            if url.path == "/api/beacon":
                self.station.beacon_now()
                return self._json({"ok": True})
            if url.path == "/api/compare/ask":
                asked, why = self.station.ask_all()
                return self._json({"asked": asked} if asked else {"error": why}, 200 if asked else 409)
            if url.path == "/api/station/power":
                why = self.station.set_station_power(body.get("call"), body.get("dbm"))
                return self._json({"ok": True} if why is None else {"error": why}, 200 if why is None else 422)
            if url.path == "/api/station/ask":
                why = self.station.ask_signal(str(body.get("call", "")))
                return self._json({"ok": True} if why is None else {"error": why}, 200 if why is None else 409)
            if url.path.startswith("/api/messages/"):
                return self._messages_post(url.path[len("/api/messages/"):], body)
            if url.path == "/api/wifi/connect" and self.wifi:
                ssid = str(body.get("ssid", ""))
                if not ssid:
                    return self._json({"error": "Choose a network"}, 400)
                return self._json({"message": self.wifi.connect(ssid, str(body.get("password", "")))})
            if url.path == "/api/wifi/hotspot" and self.wifi:
                return self._json({"message": self.wifi.switch_to_hotspot()})
            return self._json({"error": "Not found"}, 404)
        except Exception as exc:
            log.exception("POST %s", url.path)
            return self._json({"error": str(exc)}, 500)

    # ---- messages ----

    def _messages_get(self, path, q):
        m = self.station.messenger
        if path == "/api/messages":
            return self._json(m.overview())
        if path == "/api/messages/thread":
            if "group" in q:
                g = m.group_thread(int(q["group"][0]))
                return self._json(g) if g else self._json({"error": "No such group message"}, 404)
            return self._json(m.thread(q.get("call", [""])[0]))
        if path == "/api/messages/bulletins":
            return self._json({"bulletins": m.bulletin_list()})
        if path == "/api/messages/estimate":
            return self._json(self.station.estimate_message(q.get("to", [""])[0].strip().upper(), q.get("text", [""])[0]))
        return self._json({"error": "Not found"}, 404)

    def _messages_post(self, action, body):
        m = self.station.messenger
        if action == "send":
            if body.get("group"):
                got, err = m.send_group(str(body["group"]), str(body.get("text", "")))
                return self._json({"error": err} if err else {"group": got}, 422 if err else 200)
            msg, err = m.send(str(body.get("to", "")), str(body.get("text", "")))
            return self._json({"error": err} if err else {"message": msg}, 422 if err else 200)
        if action == "read":
            m.mark_read(body.get("call"), bool(body.get("bulletins")))
            return self._json({"ok": True})
        if action == "delete":
            keys = body.get("bulletins")
            return self._json(m.delete(ids=[int(i) for i in body.get("ids", [])], call=body.get("call"),
                                       everything=bool(body.get("all")),
                                       bulletin_keys=keys if isinstance(keys, list) else None, all_bulletins=keys is True))
        if action == "undo":
            return self._json({"ok": m.undo(str(body.get("token", "")))})
        if action in ("cancel", "resend"):
            ok = getattr(m, action)(int(body.get("id", 0)))
            return self._json({"ok": ok})
        if action == "resend_group":
            return self._json({"resent": m.resend_group_missed(int(body.get("group_id", 0)))})
        if action == "group":
            err = m.set_group(str(body.get("name", "")), [str(c) for c in body.get("members", [])])
            return self._json({"error": err} if err else {"ok": True}, 422 if err else 200)
        if action == "group_delete":
            return self._json({"ok": m.delete_group(str(body.get("name", "")))})
        if action == "canned":
            err = m.set_canned([str(c) for c in body.get("lines", [])])
            return self._json({"error": err} if err else {"ok": True}, 422 if err else 200)
        return self._json({"error": "Not found"}, 404)

    def _allowed(self):
        want = self.station.password()
        if not want:
            return True
        given = self.headers.get("X-Station-Password", "")
        return hmac.compare_digest(given.encode(), want.encode())


class _Server(ThreadingHTTPServer):
    request_queue_size = 32        # a page asks for all its files at once: the default of 5 turns some away


def serve(station, wifi, host, port):
    Handler.station = station
    Handler.wifi = wifi
    server = _Server((host, port), Handler)
    server.daemon_threads = True
    log.info("web page on http://%s:%d", host or "0.0.0.0", port)
    return server
