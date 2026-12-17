"""The station: owns the radio, keeps the list of heard packets, sends beacons."""

import collections
import copy
import logging
import math
import os
import random
import threading
import time

from . import aprs, config, digi, frames, hardware, igate, lacf, messages, mqtt, power, smartbeacon
from .sx126x import airtime_s
from .gps import Gps
from .sx126x import RadioError

log = logging.getLogger("station")

VERSION = "0.4.0"
DIGI_DELAY_S = (0.5, 2.0)      # random wait before repeating, so digipeaters don't all key up at once
FIRST_BEACON_DELAY_S = 60
RADIO_RETRY_S = 15
STATUS_AFTER_BEACON_S = 15     # the first status message follows the first beacon by this much
APRSIS_SOON_S = 20             # after a login or "Send beacon now": the position on APRS-IS this soon


class Station:
    def __init__(self, cfg_path, simulate=False):
        self.cfg_path = cfg_path
        self.simulate = simulate
        self.cfg = config.load(cfg_path)
        self.lock = threading.RLock()
        self.heard = collections.deque(maxlen=200)
        self.next_id = 1
        self.counts = {"rx_ok": 0, "rx_dropped": 0, "crc": 0, "tx": 0, "gated": 0, "repeated": 0}
        self.noise = collections.deque(maxlen=60)     # idle-channel RSSI, once a second, for the last minute
        self.started = time.time()

        self.radio = None
        self.radio_state = "starting"
        self.radio_error = None
        self.radio_dirty = False
        self.radio_retry_at = 0

        self.gps = None
        self.beacon_due = time.time() + FIRST_BEACON_DELAY_S
        self.beacon_now_flag = threading.Event()
        self.beacon_number = 0
        self.smart = smartbeacon.SmartBeacon()
        self.aprs_status_due = time.time() + FIRST_BEACON_DELAY_S + STATUS_AFTER_BEACON_S
        self.last_status = None
        self.last_beacon = None
        self.beacon_note = None

        self.aprsis = None                   # APRS-IS connection when the iGate is on
        self._announced_logins = 0           # the connection's login count we last announced ourselves for
        self.digi_seen = igate.Dedupe()     # packets already repeated (or queued) in the last 30 s
        self.digi_jobs = []                  # repeats waiting for their moment
        state_dir = os.path.dirname(os.path.abspath(cfg_path))
        self.auto_power = power.AutoPower(self.cfg["radio"]["power_dbm"],
                                          os.path.join(state_dir, "power-state.json"))
        self.messenger = messages.Messenger(os.path.join(state_dir, "messages.json"), self._my_call, self._heard_info)
        self.is_position_due = time.time() + FIRST_BEACON_DELAY_S
        self.mqtt = None                     # MQTT connection to the collector, when ticked
        self.events = None                   # the event lines and counts it sends
        self.status_due = 0
        self.noise_due = 0

        self.on_wifi_settings = None       # set by the program to apply hotspot changes
        self._stop = threading.Event()
        self._thread = None

    # ---- running ----

    def start(self):
        self._start_gps()
        self._start_igate()
        self._start_mqtt()
        self._thread = threading.Thread(target=self._loop, name="radio", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        if self.gps:
            self.gps.stop()
        if self.aprsis:
            self.aprsis.stop()
        if self.mqtt:
            self.mqtt.stop()
        self._close_radio()
        self.messenger.flush(force=True)

    def _my_call(self):
        return self.cfg["station"]["callsign"]

    def _heard_info(self, call):
        """When we last heard a station, for the Messages page (newest first in self.heard)."""
        call = call.upper()
        with self.lock:
            for e in self.heard:
                if e.get("dir") == "rx" and (e.get("source") or "").upper() == call:
                    return {"time": e["time"], "rssi": e.get("rssi"), "snr": e.get("snr"), "distance_km": e.get("distance_km"),
                            "bearing": e.get("bearing"), "via": "digipeater" if "*" in (e.get("path") or "") else "direct"}
        return None

    def _start_gps(self):
        old = self.gps
        dev = self.cfg["gps"]["device"]
        self.gps = Gps(dev, self.cfg["gps"]["baud"]) if dev else None
        if old:
            old.stop()

    def _start_igate(self):
        old = self.aprsis
        with self.lock:
            ig, call = dict(self.cfg["igate"]), self.cfg["station"]["callsign"]
        self.aprsis = None
        self._announced_logins = 0
        if ig["enabled"] and call != "N0CALL":
            code = ig["passcode"] if ig["passcode"] != "" else igate.passcode(call)
            self.aprsis = igate.AprsIs(ig["server"], ig["port"], call, code)
            # announce the station on APRS-IS soon after (re)connecting, e.g. after a callsign change
            self.is_position_due = min(self.is_position_due, time.time() + APRSIS_SOON_S)
        if old:
            old.stop()

    def _start_mqtt(self):
        old = self.mqtt
        with self.lock:
            mq, call = dict(self.cfg["mqtt"]), self.cfg["station"]["callsign"]
            rd = dict(self.cfg["radio"])
        self.mqtt, self.events = None, None
        if old:                                  # closed first: the new one has the same client id
            old.stop(wait_s=2)
        if mq["enabled"] and call != "N0CALL":
            self.events = mqtt.Events(call, rd)
            # the broker lets a station write only under its client id, so the client id is the callsign
            self.mqtt = mqtt.Mqtt(mq["server"], mq["port"], call, mq["username"], mq["password"], mq["topic"])
            self.status_due = time.monotonic() + 10

    def _feed(self, kind, event):
        if self.mqtt and event:
            self.mqtt.publish(kind, event)

    def _mqtt_tick(self):
        """Once a second: a noise-floor reading; once a minute: the MQTT status line."""
        events, now = self.events, time.monotonic()
        if now >= self.noise_due and self.radio and hasattr(self.radio, "rssi_now"):
            self.noise_due = now + 1
            dbm = self.radio.rssi_now()             # None while a packet is arriving
            if dbm is not None and -160 <= dbm < 0:
                self.noise.append(dbm)
                if events:
                    events.noise(dbm)
        if events and now >= self.status_due:
            self.status_due = now + mqtt.STATUS_EVERY_S
            self._feed("status", events.status())

    def _open_radio(self):
        with self.lock:
            prof, settings = config.radio_settings(self.cfg)
        if self.simulate:
            from .sim_radio import SimRadio
            radio = SimRadio(prof)
        elif hardware.is_concentrator(prof):
            from .sx1302 import SX1302
            radio = SX1302(prof)
        else:
            from .sx126x import SX126x
            radio = SX126x(prof)
        try:
            radio.begin(settings)
            radio.start_rx()
        except Exception:
            radio.close()
            raise
        self.radio = radio
        self.radio_state = "ok"
        self.radio_error = None
        log.info("radio ready: %s, %.3f MHz SF%d", prof["label"], settings["freq_mhz"], settings["sf"])

    def _close_radio(self):
        if self.radio:
            try:
                self.radio.close()
            except Exception:
                pass
        self.radio = None

    def _loop(self):
        while not self._stop.is_set():
            pass_start = time.monotonic()
            try:
                if self.radio is None or self.radio_dirty:
                    if time.time() < self.radio_retry_at and not self.radio_dirty:
                        self._stop.wait(0.5)
                        continue
                    self.radio_dirty = False
                    self._close_radio()
                    self._open_radio()

                got = self.radio.poll()
                if got:
                    try:
                        self._received(*got)
                    except Exception:                 # a strange packet must never take the radio down
                        log.exception("could not process a received packet")

                if self.beacon_now_flag.is_set():
                    self.beacon_now_flag.clear()
                    self._beacon(manual=True)
                elif self._beacon_wanted():
                    self._beacon(manual=False)
                if time.time() >= self.aprs_status_due:
                    self._status()
                self._run_digi_jobs()
                self._messages_tick()
                conn = self.aprsis
                if conn and conn.logins != self._announced_logins:      # just logged in: position and status now, not later
                    self._announced_logins = conn.logins
                    self._position_to_aprsis()
                    self._status_to_aprsis()
                elif conn and conn.state == "connected" and time.time() >= self.is_position_due:
                    self._position_to_aprsis()
                self._mqtt_tick()
                events = self.events
                if events:                           # how long the radio could not listen in this pass
                    events.loop_pass((time.monotonic() - pass_start) * 1000)

                self._stop.wait(0.02)
            except (RadioError, OSError) as exc:
                self._radio_failed(str(exc))
            except Exception as exc:              # keep the station alive whatever happens
                log.exception("radio loop error")
                self._radio_failed(f"unexpected error: {exc}")

    def _radio_failed(self, msg):
        log.error("radio: %s", msg)
        self.radio_state = "error"
        self.radio_error = msg
        self._close_radio()
        self.radio_retry_at = time.time() + RADIO_RETRY_S

    # ---- receiving ----

    def _received(self, raw, rssi, snr, freq_offset=None, heard=None):
        """heard: what a multi-SF receiver (the SX1302) reports about how the packet came in -
        its SF, bandwidth, coding rate and channel - when that can differ from the settings."""
        entry = {"dir": "rx", "rssi": rssi, "snr": snr}
        if heard:
            entry.update(sf=heard["sf"], bw_khz=heard["bw_khz"], freq_mhz=round(heard["freq_mhz"], 4))
            channel = config.channel_number(self.cfg["radio"], heard["freq_mhz"])
            if channel:
                entry["channel"] = channel
        if raw is None:
            entry.update(format="-", error="CRC error (damaged packet)", text=None)
        else:
            got = frames.decode(raw)
            entry.update(format=got["format"], error=got["error"], bytes=len(raw),
                         text=got["text"].decode("utf-8", "replace") if got["text"] else None)
            if got["lacf"]:
                entry["lacf"] = got["lacf"]
            if got["text"]:
                pkt = aprs.parse(got["text"])
                if pkt:
                    entry.update(pkt)
                    self._add_distance(entry)
                    self._own_repeat(entry)
                    self.messenger.on_rx(pkt, rssi, snr)
                self._gate(entry, got["text"])
                self._maybe_repeat(entry, got["text"], raw, rssi, snr, freq_offset, heard)
        with self.lock:
            self.counts["rx_ok" if entry.get("text") else "rx_dropped"] += 1
            if raw is None:
                self.counts["crc"] += 1
        events = self.events
        if events:
            text = got["text"] if raw is not None else None
            self._feed("rx", events.rx(raw, rssi, snr, freq_offset, text, heard))
        self._remember(entry)
        log.info("RX %s%s %s (RSSI %.0f, SNR %.1f)", entry["format"], f" SF{heard['sf']}" if heard else "",
                 entry.get("text") or entry["error"], rssi, snr)

    def _own_repeat(self, entry):
        """Our own packet coming back from a digipeater: note who repeated it and, for LACF,
        how well that digipeater heard us (its RXT report)."""
        call = self.cfg["station"]["callsign"]
        if entry.get("source", "").upper() != call:
            return
        hops = [h for h in entry.get("path", "").split(",") if h]
        used = [h.rstrip("*") for h in hops if h.endswith("*")]
        entry["own_repeat"] = True
        entry["repeated_by"] = used[-1] if used else None
        rxt = (entry.get("lacf") or {}).get("rxt") or []
        if rxt:
            first = min(rxt, key=lambda t: t["index"])        # the first relay heard us directly
            if first["index"] < len(hops):
                rssi, snr = digi.rxt_signal(first["bytes"])
                digi_call = hops[first["index"]].rstrip("*")
                entry["digi_report"] = {"digi": digi_call, "rssi": rssi, "snr": snr}
                rd = self.cfg["radio"]
                if self.cfg["beacon"]["auto_reduce_power"]:
                    before = self.auto_power.base
                    level = self.auto_power.report(entry.get("info"), digi_call, rssi, snr, rd["sf"], rd["bw_khz"])
                    if level is not None:
                        entry["power_next"] = {"from": before, "to": level}

    def _gate(self, entry, tnc2):
        """Pass a received packet to APRS-IS when the iGate is on, and note why if not.

        tnc2 is the packet in bytes, exactly as received (or as the LACF codec rebuilt it);
        entry["text"] is only the decoded copy for the screen. Every copy heard is gated,
        duplicates included: the APRS-IS servers dedupe, and use the copies."""
        conn = self.aprsis
        if not conn:
            with self.lock:
                ig, call = self.cfg["igate"], self.cfg["station"]["callsign"]
            entry["not_gated"] = "iGate needs a callsign" if ig["enabled"] and call == "N0CALL" else "iGate is off"
            return
        call = self.cfg["station"]["callsign"]
        text, reason = igate.check(tnc2, call)
        if text is None:
            entry["not_gated"] = reason
            return
        if conn.status()["state"] != "connected":
            entry["not_gated"] = "APRS-IS not connected"
            return
        conn.send(igate.upload_line(text, call))
        entry["gated"] = True
        with self.lock:
            self.counts["gated"] += 1

    def _maybe_repeat(self, entry, tnc2, raw, rssi, snr, freq_offset, heard=None):
        """Queue a repeat when the digipeater serves this packet's path.
        On a multi-SF receiver the repeat goes out on the SF the packet was heard on."""
        mode = self.cfg["digi"]["mode"]
        if mode == "off" or entry.get("format") not in ("standard", "lacf"):
            return
        call = self.cfg["station"]["callsign"]
        if call == "N0CALL":
            return
        new_tnc2, reason = digi.decide(tnc2, call, mode)
        if new_tnc2 is None:
            if reason not in ("digipeater off", "no hops left"):
                entry["not_repeated"] = reason
            return
        # on a concentrator the repeat goes out on the channel it was heard on, never another one
        channel = entry.get("channel")
        freq = round(heard["freq_mhz"], 4) if heard and channel and channel != 1 else None
        if not self.digi_seen.is_new(tnc2, scope=entry.get("channel")):
            entry["not_repeated"] = "already repeated in the last 30 s"
            return
        self.digi_jobs.append({
            "due": time.monotonic() + random.uniform(*DIGI_DELAY_S), "heard": time.monotonic(),
            "format": entry["format"], "raw": raw, "tnc2": new_tnc2, "source": entry.get("source"),
            "rssi": rssi, "snr": snr, "freq_offset": freq_offset,
            "sf": heard["sf"] if heard else None, "freq_mhz": freq, "channel": entry.get("channel")})
        entry["repeating"] = True

    def _run_digi_jobs(self):
        now = time.monotonic()
        due = [j for j in self.digi_jobs if j["due"] <= now]
        if not due:
            return
        self.digi_jobs = [j for j in self.digi_jobs if j["due"] > now]
        for job in due:
            self._repeat(job)

    def _repeat(self, job):
        """Send one repeat. The RXT tuple is filled in now, as spec 11 asks: its time to hop
        runs from the end of reception to the end of this transmission."""
        with self.lock:
            call = self.cfg["station"]["callsign"]
            rd = dict(self.cfg["radio"])
        if job.get("sf"):
            rd["sf"] = job["sf"]                     # repeat on the SF it was heard on

        def tuple_for(length):
            on_air = airtime_s(length, rd["sf"], rd["bw_khz"], rd["cr"], config.PREAMBLE)
            tth_ms = (time.monotonic() - job["heard"] + on_air) * 1000
            return digi.rxt_tuple(job["rssi"], job["snr"], job["freq_offset"], tth_ms, rd["sf"], rd["bw_khz"])

        frame = digi.build_frame(job["raw"], job["format"], job["tnc2"], call, tuple_for(len(job["raw"]) + 13))
        if frame and job["format"] == "lacf":
            frame = digi.build_frame(job["raw"], "lacf", job["tnc2"], call, tuple_for(len(frame)))
        if not frame:
            log.info("not repeated (frame too long or not relayable): %s", job["tnc2"].decode("utf-8", "replace"))
            return
        extra = {k: job[k] for k in ("sf", "freq_mhz") if job.get(k)}    # only when it differs from the settings
        on_air = self.radio.transmit(frame, **extra)
        if self.events:
            self._feed("tx", self.events.tx(frame, **extra))
        with self.lock:
            self.counts["repeated"] += 1
        self._remember({"dir": "tx", "kind": "repeat", "format": job["format"], "bytes": len(frame),
                        "text": job["tnc2"].decode("utf-8", "replace"), "error": None, "source": job["source"],
                        "airtime_ms": round(on_air * 1000), "sf": rd["sf"],
                        **({"freq_mhz": job["freq_mhz"], "channel": job["channel"]} if job.get("freq_mhz") else {})})
        log.info("REPEAT %s SF%d%s %d bytes: %s", job["format"], rd["sf"],
                 f" on {job['freq_mhz']:.4f} MHz (channel {job['channel']})" if job.get("freq_mhz") else "",
                 len(frame), job["tnc2"].decode("utf-8", "replace"))

    def _position_to_aprsis(self):
        """The station's own position, sent straight to APRS-IS (no radio time used)."""
        with self.lock:
            bc, call = dict(self.cfg["beacon"]), self.cfg["station"]["callsign"]
            self.is_position_due = time.time() + max(10, bc["interval_min"]) * 60
        pos = self._our_position()
        if self.aprsis and pos:
            info = aprs.position_info(pos[0], pos[1], bc["symbol"], bc["comment"], pos[2])
            self.aprsis.send(f"{call}>{aprs.TOCALL},TCPIP*:{info}")

    def _status_to_aprsis(self):
        """The status text on APRS-IS only, right after a login (the radio keeps its own schedule).
        Sent when the station would send a status over the air too."""
        with self.lock:
            bc, call = dict(self.cfg["beacon"]), self.cfg["station"]["callsign"]
        if self.aprsis and bc["status_text"] and bc["enabled"] and call != "N0CALL":
            self.aprsis.send(f"{call}>{aprs.TOCALL},TCPIP*:>{bc['status_text']}")

    def _motion(self):
        """(speed in mph, course in degrees) from a fresh GPS fix, or (None, None)."""
        gps = self.gps
        if self.cfg["beacon"]["use_gps"] and gps:
            f = gps.fix()
            if f["fresh"] and f.get("speed_kn") is not None:
                return f["speed_kn"] * smartbeacon.MPH_PER_KNOT, f.get("course")
        return None, None

    def _smart_active(self, bc):
        return bc["enabled"] and bc["smart_beaconing"] and bc["use_gps"] and self.gps is not None

    def _beacon_wanted(self):
        now = time.time()
        if now < self.beacon_due:            # the interval, or for SmartBeaconing the minimum gap / a retry wait
            return False
        bc = self.cfg["beacon"]
        if self._smart_active(bc):
            speed, course = self._motion()
            return self.smart.due(bc, now, speed, course)
        return True

    def _our_position(self):
        bc = self.cfg["beacon"]
        gps = self.gps                                 # the web thread may replace it at any moment
        if bc["use_gps"] and gps:
            f = gps.fix()
            if f["fresh"]:
                alt = round(f["alt_m"] * 3.28084) if f["alt_m"] is not None else None
                return f["lat"], f["lon"], alt
        if bc["latitude"] is not None and bc["longitude"] is not None:
            return bc["latitude"], bc["longitude"], bc["altitude_ft"]
        return None

    def _add_distance(self, entry):
        here = self._our_position()
        if here and entry.get("lat") is not None:
            entry["distance_km"] = round(aprs.distance_km(here[0], here[1], entry["lat"], entry["lon"]), 1)
            entry["bearing"] = round(aprs.bearing_deg(here[0], here[1], entry["lat"], entry["lon"]))

    def _remember(self, entry):
        entry["time"] = time.time()
        with self.lock:
            entry["id"] = self.next_id
            self.next_id += 1
            self.heard.appendleft(entry)

    # ---- beaconing ----

    def beacon_now(self):
        self.beacon_now_flag.set()
        self.is_position_due = min(self.is_position_due, time.time() + APRSIS_SOON_S)   # and on APRS-IS

    def _beacon(self, manual):
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
            interval = cfg["beacon"]["interval_min"] * 60
            smart = self._smart_active(cfg["beacon"])
            # with SmartBeaconing the next one is decided by speed and turns; this is only the minimum gap
            self.beacon_due = time.time() + (cfg["beacon"]["sb_turn_time_s"] if smart else interval)
        bc, call = cfg["beacon"], cfg["station"]["callsign"]
        if not (bc["enabled"] or manual):
            self.beacon_note = "Beacon is turned off"
            return
        if call == "N0CALL":
            self.beacon_note = "Set your callsign before transmitting"
            return
        pos = self._our_position()
        if pos is None:
            self.beacon_note = "No position yet (waiting for GPS)" if bc["use_gps"] else "Set a position first"
            if bc["use_gps"]:
                self.beacon_due = time.time() + 30   # try again soon
            return

        fmt = bc["format"]
        if fmt == "alternate":
            fmt = "lacf" if self.beacon_number % 2 else "standard"
        self.beacon_number += 1
        # the comment rides on every Nth beacon only, so most beacons stay short
        with_comment = (self.beacon_number - 1) % max(1, bc["comment_every"]) == 0
        comment = bc["comment"] if with_comment else ""
        speed_mph, course = self._motion()
        speed_kn = speed_mph / smartbeacon.MPH_PER_KNOT if speed_mph is not None else None
        tnc2 = aprs.build(call, bc["path"], aprs.position_info(pos[0], pos[1], bc["symbol"], comment, pos[2],
                                                               course if speed_kn is not None else None, speed_kn))
        try:
            frame, used = frames.encode(tnc2, fmt)
        except ValueError as exc:
            self.beacon_note = f"Beacon not sent: {exc}"
            return
        info = tnc2.decode().partition(":")[2]
        chip = None
        level = None
        if bc["auto_reduce_power"]:
            prof, _ = config.radio_settings(cfg)
            self.auto_power.set_max(cfg["radio"]["power_dbm"])
            level = self.auto_power.next_level(hardware.antenna_power(hardware.CHIP_MIN_DBM, prof),
                                               hardware.power_levels(prof))
            chip = hardware.chip_power(level, prof)
        on_air = self.radio.transmit(frame, chip)
        if self.events:
            self._feed("tx", self.events.tx(frame))
        if bc["auto_reduce_power"]:
            self.auto_power.sent(info, used, bc["path"])
        self.last_beacon = {"time": time.time(), "format": used, "bytes": len(frame),
                            "airtime_ms": round(on_air * 1000), "text": tnc2.decode(),
                            "power_dbm": level}
        self.beacon_note = None
        self.smart.sent(time.time(), course)
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": used, "bytes": len(frame), "text": tnc2.decode(),
                        "error": None, "source": call, "airtime_ms": round(on_air * 1000),
                        "type": "position", "lat": round(pos[0], 5), "lon": round(pos[1], 5),
                        "power_dbm": level})
        log.info("TX %s beacon, %d bytes, %d ms: %s", used, len(frame), on_air * 1000, tnc2.decode())

    def _messages_tick(self):
        """Send the next message or ack that is due (one per pass). Messages stay plain
        standard-format text: nothing here is encoded in LACF or hidden in any way."""
        m = self.messenger
        now = time.time()
        item = m.next_tx(now)
        if item is None:
            m.flush()
            return
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        call = cfg["station"]["callsign"]
        if call == "N0CALL" or self.radio is None:
            m.tx_failed(item, now, hold=60)
            return
        tnc2 = aprs.build(call, cfg["beacon"]["path"], item["info"])
        try:
            frame, used = frames.encode(tnc2, "standard")
        except ValueError as exc:
            log.warning("message not sent: %s", exc)
            m.tx_failed(item, now, hold=300)
            return
        extra = self._radio_for(item["to"])           # acks, messages and retries alike
        on_air = self.radio.transmit(frame, None, **extra)
        if self.events:
            self._feed("tx", self.events.tx(frame, **extra))
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": used, "bytes": len(frame), "text": tnc2.decode(), "error": None, "source": call,
                        "airtime_ms": round(on_air * 1000), "type": "message", "comment": item["info"][11:], "addressee": item["to"]})
        m.tx_done(item, time.time())
        log.info("TX %s %s, %d bytes, %d ms: %s", item["kind"], used, len(frame), on_air * 1000, tnc2.decode())

    def _radio_for(self, call):
        """On a multi-SF receiver we send to a station on the SF (and channel) it was last heard on, as a
        repeat does: it is listening there, not necessarily on our main SF. {} when it was not heard
        that way (a group or bulletin address, a station never heard, or another board type)."""
        call = call.upper()
        with self.lock:
            for e in self.heard:
                if e.get("dir") == "rx" and (e.get("source") or "").upper() == call:
                    if e.get("sf") and e.get("bw_khz") == 125:
                        out = {"sf": e["sf"]}
                        if e.get("channel") and e["channel"] != 1 and e.get("freq_mhz"):
                            out["freq_mhz"] = e["freq_mhz"]
                        return out
                    return {}
        return {}

    def estimate_message(self, to, text):
        """Bytes and air time of one message and of its ack at the current radio settings (for the Messages page)."""
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        call = cfg["station"]["callsign"]
        rd = cfg["radio"]
        path = cfg["beacon"]["path"]

        def air(info):
            frame = frames.PLAIN + aprs.build(call, path, info)
            return len(frame), airtime_s(len(frame), rd["sf"], rd["bw_khz"], rd["cr"], config.PREAMBLE)
        n, t = air(messages.build_info(to or "N0CALL", text or "", "12345"))
        an, at = air(messages.build_info(to or "N0CALL", "ack12345"))
        return {"bytes": n, "air_s": round(t, 2), "ack_bytes": an, "ack_air_s": round(at, 2), "sf": rd["sf"], "bw_khz": rd["bw_khz"]}

    def _status(self):
        """The status message: over the air (and to APRS-IS when the iGate is on), after
        start-up and then every few hours. Nothing when there is no text or no beacon."""
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        bc, call = cfg["beacon"], cfg["station"]["callsign"]
        self.aprs_status_due = time.time() + bc["status_every_h"] * 3600
        if not bc["status_text"] or not bc["enabled"] or call == "N0CALL" or not self.radio:
            return
        info = ">" + bc["status_text"]
        tnc2 = aprs.build(call, bc["path"], info)
        fmt = "lacf" if bc["format"] == "lacf" else "standard"
        try:
            frame, used = frames.encode(tnc2, fmt)
        except ValueError as exc:
            log.warning("status not sent: %s", exc)
            return
        chip = None
        if bc["auto_reduce_power"]:                  # no louder than the beacons are now
            prof, _ = config.radio_settings(cfg)
            chip = hardware.chip_power(min(self.auto_power.level, cfg["radio"]["power_dbm"]), prof)
        on_air = self.radio.transmit(frame, chip)
        if self.events:
            self._feed("tx", self.events.tx(frame))
        if self.aprsis:
            self.aprsis.send(f"{call}>{aprs.TOCALL},TCPIP*:{info}")
        self.last_status = {"time": time.time(), "text": bc["status_text"]}
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": used, "bytes": len(frame), "text": tnc2.decode(),
                        "error": None, "source": call, "airtime_ms": round(on_air * 1000), "type": "status"})
        log.info("TX %s status, %d bytes: %s", used, len(frame), tnc2.decode())

    # ---- settings ----

    def settings(self):
        with self.lock:
            return config.public(self.cfg)

    def password(self):
        with self.lock:
            return self.cfg["web"]["password"]

    def change_settings(self, changes):
        """Check, save and apply settings from the web page. Returns {} or the problems."""
        changes = copy.deepcopy(changes)
        web = changes.get("web", {})
        if web.pop("clear_password", False):
            web["password"] = ""
        elif not web.get("password"):
            web.pop("password", None)
        wifi = changes.get("wifi", {})
        if not wifi.get("hotspot_password"):
            wifi.pop("hotspot_password", None)
        mq = changes.get("mqtt", {})
        if not mq.get("password"):
            mq.pop("password", None)                 # empty box: keep the saved password

        with self.lock:
            old = self.cfg
            new, errs = config.update(old, changes)
            if new["radio"]["profile"] != old["radio"]["profile"] and not self.simulate:
                wrong = hardware.wrong_pi(hardware.PROFILES.get(new["radio"]["profile"], {}))
                if wrong:
                    errs["radio.profile"] = wrong
            if errs:
                return errs
            config.save(self.cfg_path, new)
            self.cfg = new
            if new["radio"] != old["radio"]:
                self.radio_dirty = True
            if (new["beacon"]["status_text"], new["beacon"]["status_every_h"]) != \
                    (old["beacon"]["status_text"], old["beacon"]["status_every_h"]):
                self.aprs_status_due = min(self.aprs_status_due, time.time() + STATUS_AFTER_BEACON_S)
            if new["beacon"]["interval_min"] != old["beacon"]["interval_min"]:
                self.beacon_due = min(self.beacon_due, time.time() + new["beacon"]["interval_min"] * 60)
        if new["gps"] != old["gps"]:
            self._start_gps()
        if new["igate"] != old["igate"] or new["station"] != old["station"]:
            self._start_igate()
        if new["mqtt"] != old["mqtt"] or new["station"] != old["station"]:
            self._start_mqtt()
        elif new["radio"] != old["radio"] and self.events:
            self.events.radio = dict(new["radio"])      # the same connection, with the new radio details
        if new["wifi"] != old["wifi"] and self.on_wifi_settings:
            # in the background: restarting the hotspot would otherwise cut off this reply
            threading.Timer(2.0, self.on_wifi_settings, args=(dict(new["wifi"]),)).start()
        return {}

    # ---- for the web page ----

    def heard_since(self, since_id=0):
        with self.lock:
            return [e for e in self.heard if e["id"] > since_id]

    def _next_beacon_in(self):
        bc = self.cfg["beacon"]
        gap = max(0, round(self.beacon_due - time.time()))
        if self._smart_active(bc):
            speed, _ = self._motion()
            return max(gap, self.smart.next_in_s(bc, time.time(), speed))
        return gap

    def _smart_status(self, bc):
        if not bc["smart_beaconing"]:
            return None
        if not self._smart_active(bc):
            return {"on": False, "note": "needs the beacon on and the GPS position in use"}
        speed, course = self._motion()
        return {"on": True, "speed_mph": None if speed is None else round(speed, 1),
                "course": None if course is None else round(course),
                "every_s": round(smartbeacon.rate_s(bc, speed)), "last_reason": self.smart.reason}

    def _noise_summary(self):
        samples = list(self.noise)
        if not samples:
            return None
        avg = 10 * math.log10(sum(10 ** (s / 10) for s in samples) / len(samples))
        return {"avg_dbm": round(avg, 1), "min_dbm": min(samples), "max_dbm": max(samples), "samples": len(samples)}

    def status(self):
        # the messenger's lock is taken before ours here, never inside it: its overview() asks us about heard stations while holding its own
        msg_counts = {"unread": sum(self.messenger.unread()), "pending": self.messenger.pending()}
        with self.lock:
            cfg = self.cfg
            prof, rs = config.radio_settings(cfg)
            auto_level, auto_max = self.auto_power.level, cfg["radio"]["power_dbm"]
            if hardware.power_levels(prof):         # show what the board really sends
                auto_level, auto_max = (hardware.antenna_power(hardware.chip_power(x, prof), prof)
                                        for x in (auto_level, auto_max))
            gps, reader = None, self.gps
            if reader:
                gps = reader.fix()
                gps["error"] = reader.error
                gps["device"] = reader.device
            return {
                "version": VERSION,
                "simulate": self.simulate,
                "uptime_s": round(time.time() - self.started),
                "callsign": cfg["station"]["callsign"],
                "radio": {
                    "state": self.radio_state, "error": self.radio_error,
                    "board": prof["label"], "freq_mhz": rs["freq_mhz"], "sf": rs["sf"],
                    "bw_khz": rs["bw_khz"], "cr": rs["cr"], "chip_dbm": rs["chip_dbm"],
                    "antenna_dbm": hardware.antenna_power(rs["chip_dbm"], prof),
                    "max_antenna_dbm": hardware.antenna_power(prof["max_chip_dbm"], prof),
                    "noise": self._noise_summary(),
                },
                "lacf": {"available": lacf.available(), "error": lacf.load_error()},
                "gps": gps,
                "beacon": {
                    "enabled": cfg["beacon"]["enabled"], "format": cfg["beacon"]["format"],
                    "next_in_s": self._next_beacon_in() if cfg["beacon"]["enabled"] else None,
                    "smart": self._smart_status(cfg["beacon"]),
                    "last": self.last_beacon, "note": self.beacon_note,
                    "status": {"text": cfg["beacon"]["status_text"], "last": self.last_status,
                               "next_in_s": max(0, round(self.aprs_status_due - time.time()))
                               if cfg["beacon"]["status_text"] and cfg["beacon"]["enabled"] else None},
                    "auto_power": {"on": cfg["beacon"]["auto_reduce_power"], "level_dbm": auto_level,
                                   "max_dbm": auto_max, "note": self.auto_power.note},
                },
                "counts": dict(self.counts),
                "messages": msg_counts,
                "digi": {"mode": cfg["digi"]["mode"], "waiting": len(self.digi_jobs)},
                "igate": dict(self.aprsis.status(), enabled=True) if self.aprsis else {
                    "enabled": cfg["igate"]["enabled"],
                    "state": "off" if not cfg["igate"]["enabled"] else "needs a callsign"},
                "mqtt": dict(self.mqtt.status(), enabled=True) if self.mqtt else {
                    "enabled": cfg["mqtt"]["enabled"],
                    "state": "off" if not cfg["mqtt"]["enabled"] else "needs a callsign"},
            }
