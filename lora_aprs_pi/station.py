"""The station: owns the radio, keeps the list of heard packets, sends beacons."""

import collections
import copy
import logging
import math
import os
import queue
import random
import re
import threading
import time

from . import aprs, ax25kiss, ble_tnc, capability, config, digi, frames, hardware, igate, lacf3, mapfeed, maps, messages, mqtt, neighbours, neural, parrot, phonelink, power
from . import smartbeacon, stationlog, talk, voice, voicecall
from . import channel as channellog
from . import callctl
from .sx126x import airtime_s
from .gps import Gps
from .sx126x import RadioError

log = logging.getLogger("station")

VERSION = "0.5.4-lacf3-dev2"   # a test branch for the LACF 3.0.0-dev.2 draft, not the stable station
# Listen before talk, as the iGate firmware does it: the channel must be found free twice in a row (DIFS), a busy channel means a random
# backoff of 1 to CAD_BACKOFF_MAX slots (one slot is one channel check), and after CAD_MAX_WAIT_S without a free channel the frame is given up.
CAD_DIFS_SLOTS = 2
CAD_BACKOFF_MAX = 4
CAD_MAX_WAIT_S = 10
DIGI_DELAY_S = None            # (low, high) seconds to force a fixed wait (tests); normally the wait comes from DIGI_WINDOWS
# The wait before repeating, in air times of the packet: an early digipeater (a high site that many stations hear) goes first, a late one
# (an ordinary station) waits for it and cancels when it hears the repeat; the random part keeps digipeaters of one kind from keying up
# together. In seconds: SF7 about 0 to 27 ms early / 190 to 320 ms late, SF12 about 0 to 0.6 s / 4.4 to 7.5 s (60 bytes, 125 kHz, CR 4/5).
STANDARD_DELAY_S = (0.5, 2.0)  # digi.timing "standard": a random wait, so digipeaters don't all key up at once
DIGI_WINDOWS = {"early": (0.0, 0.2), "late": (1.4, 2.4)}
# Smart beaconing, "was I heard?": after a beacon we listen for a digipeater repeating it, 4 air times + 2 s; none heard means one more beacon
# 15 to 30 s later, and after two beacons in a row that nobody repeated no more retries until one is heard (we are probably out of range).
HEARD_WINDOW_AIRTIMES = 4
HEARD_WINDOW_EXTRA_S = 2.0
RETRY_DELAY_S = (15, 30)
FAST_AIRTIMES = 30             # the smart-beaconing fast rate is never faster than this many air times (about 60 to 90 s at SF12, nothing at SF7)
DUTY_AIRTIMES = 8              # never two of our beacons closer than this many air times (about 11% of the channel)
FIRST_BEACON_DELAY_S = 60
RADIO_RETRY_S = 15
STATUS_AFTER_BEACON_S = 15     # the first status message follows the first beacon by this much
ASK_ANSWER_S = 180               # an answer to our ?APRSSR this soon after it is kept out of Messages
ASK_AGAIN_S = 60                 # the same station is not asked again sooner than this
MAP_PERIODS = {"1h": 3600, "24h": 86400, "7d": 7 * 86400}
ASK_GAP_S = 15                   # between two questions, so that the first answer is not talked over
LAMP_S = 3                       # the front panel's TX and RX lamps stay lit this long (the page asks every 2 s)
APRSIS_SOON_S = 20             # after a login or "Send beacon now": the position on APRS-IS this soon
LISTEN_S = 3.0                # the talk screen counts as open this long after it last said so


def _shown(latin1_text):
    """A packet the digipeater holds as Latin-1, as the screen and logs show packets (UTF-8)."""
    return latin1_text.encode("latin-1").decode("utf-8", "replace")


class Station:
    def __init__(self, cfg_path, simulate=False):
        self.cfg_path = cfg_path
        self.simulate = simulate
        self.offline = False                 # True: no APRS-IS or map, whatever is ticked (a pretend radio run by hand)
        self.cfg = config.load(cfg_path)
        self.lock = threading.RLock()
        self.heard = collections.deque(maxlen=200)
        self.next_id = 1
        self.counts = {"rx_ok": 0, "rx_dropped": 0, "crc": 0, "tx": 0, "gated": 0, "repeated": 0,
                       "channel_busy": 0, "gave_up": 0, "cancelled": 0}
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
        self.cap_schedule = capability.Schedule()     # LACF 3: which of our frames carry the capability bytes
        self.neighbours = neighbours.Neighbours()
        self.aprs_status_due = time.time() + FIRST_BEACON_DELAY_S + STATUS_AFTER_BEACON_S
        self.last_status = None
        self.last_beacon = None
        self.beacon_note = None
        self.smart_retry_reset()
        self._active_jobs = []               # repeats taken off the queue and being worked through (they can still be cancelled)

        self.aprsis = None                   # APRS-IS connection when the iGate is on
        self._announced_logins = 0           # the connection's login count we last announced ourselves for
        self.digi_seen = igate.Dedupe()     # packets already repeated (or queued) in the last 30 s
        self.digi_jobs = []                  # repeats waiting for their moment
        state_dir = os.path.dirname(os.path.abspath(cfg_path))
        self.auto_power = power.AutoPower(self.cfg["radio"]["power_dbm"], os.path.join(state_dir, "power-state.json"))
        self.messenger = messages.Messenger(os.path.join(state_dir, "messages.json"), self._my_call, self._heard_info)
        self.stationlog = stationlog.StationLog(os.path.join(state_dir, "stations.json"), self._my_call,
                                                radio_fn=lambda: self.cfg["radio"])
        self.channel = channellog.ChannelLog(os.path.join(state_dir, "channel.json"))
        self._listened_from = None           # since when the radio has been listening, for the channel's figures
        self.mapfeed = mapfeed.MapFeed(fetch=self._map_data)          # the last day; also "Who it hears", "Way there"
        self.mapfeeds = {"1h": mapfeed.MapFeed(fetch=lambda: self._map_data("1h")), "24h": self.mapfeed,
                         "7d": mapfeed.MapFeed(fetch=lambda: self._map_data("7d"))}
        # the week's reports of who heard us, for "Who hears you" and Compare both ways: history, so not often
        self.weekfeed = mapfeed.MapFeed(fetch=lambda: self._map_data("7d"), every=600)
        self.maps = maps.Maps(os.path.join(state_dir, "maps"))         # the map files kept on this Pi
        self.ask_queue = collections.deque(maxlen=4)   # stations the page asked "how do you hear me?"
        self.asked_at = None                 # when the last of them was asked
        self.calls = callctl.CallControl(self)
        self.calls.choose = self.speech_mode
        self.recordings = parrot.Store(os.path.join(state_dir, "recordings"))
        self.calls.store = self.recordings
        self.phone_answers = False
        self.messenger.control_hook = self._call_word
        self.radio_channels = []             # what the radio was last told to listen on
        self.listen_until = 0.0              # the page is on the talk screen (one-radio boards)
        self.is_position_due = time.time() + FIRST_BEACON_DELAY_S
        self.mqtt = None                     # MQTT connection to the collector, when ticked
        self.events = None                   # the event lines and counts it sends
        self.status_due = 0
        self.noise_due = 0

        self.voice = None                    # plays LoRa Voice when config voice.play is set
        self.talker = None                   # the transmission the talk button is holding open
        self._talk_number = 0
        self.on_air = False                  # a transmission is going out now
        self.tx_at = self.rx_at = None       # when the last one ended, and when something last came in (the lamps)
        self.ble = None                      # Bluetooth LE TNC for a phone app, when ticked
        self.phone_voice = phonelink.PhoneVoice()
        self.ble_limit = ax25kiss.SendLimiter()
        self.ble_refused = 0
        self.ble_sent = 0
        self.ble_last_refusal = None
        self.ble_refused_at = None
        self._ble_pending = None             # a packet from the phone waiting for the send limit: [text]

        self.on_wifi_settings = None       # set by the program to apply hotspot changes
        self._stop = threading.Event()
        self._thread = None

    # ---- running ----

    def start(self):
        self._start_gps()
        self._start_igate()
        self._start_mqtt()
        self._start_ble()
        if self.cfg["voice"]["play"]:
            voice.Speaker.volume = self.cfg["voice"]["volume"] / 100
            self.voice = voice.Player(self.cfg["voice"]["device"])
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
        if self.ble:
            self.ble.stop()
        self.calls.stop()
        if self.voice:
            self.voice.stop()
        self._close_radio()
        self.maps.cancel()
        self.messenger.flush(force=True)
        self.stationlog.flush(force=True)
        self.channel.flush(force=True)

    def stopping(self):
        return self._stop.is_set()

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
        if ig["enabled"] and call != "N0CALL" and not self.offline:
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
        if mq["enabled"] and call != "N0CALL" and not self.offline:
            self.events = mqtt.Events(call, rd)
            # the broker lets a station write only under its client id, so the client id is the callsign
            self.mqtt = mqtt.Mqtt(mq["server"], mq["port"], call, mq["username"], mq["password"], mq["topic"])
            self.status_due = time.monotonic() + 10

    @staticmethod
    def _ble_wanted(cfg):
        return cfg["ble"]["enabled"] and cfg["station"]["callsign"] != "N0CALL"

    def _start_ble(self):
        old = self.ble
        with self.lock:
            bl, call = dict(self.cfg["ble"]), self.cfg["station"]["callsign"]
        self.ble = None
        self._ble_pending = None
        self.phone_voice.stop()
        if old:
            old.stop()
        if self._ble_wanted({"ble": bl, "station": {"callsign": call}}):
            self.ble = ble_tnc.BleTnc(ble_tnc.adapter_name(self._ble_suffix()))
            self.ble.start()

    @staticmethod
    def _ble_suffix():
        """The last four hex digits of this Pi's WiFi/Bluetooth address, so two stations are told apart in the phone's list."""
        try:
            for dev in sorted(os.listdir("/sys/class/net")):
                if dev != "lo":
                    with open("/sys/class/net/%s/address" % dev) as f:
                        return f.read().strip().replace(":", "")[-4:].upper()
        except OSError:
            pass
        return "0000"

    def _to_phone(self, tnc2):
        """A packet we heard or sent, for the phone's app (bytes, TNC2)."""
        ble = self.ble
        if ble and tnc2:
            try:
                ble.forward(tnc2)
            except Exception:
                log.exception("could not hand a packet to the Bluetooth TNC")

    # ---- what the LAPRS app asks beside packets (phonelink.py) ----

    def _phone_commands(self):
        ble, pv = self.ble, self.phone_voice
        if not ble:
            return
        for _ in range(40):
            body = ble.take_command()
            if body is None:
                break
            what, rest = body[:1], body[1:]
            with self.lock:
                cfg = copy.deepcopy(self.cfg)
            call = cfg["station"]["callsign"]
            if what == b"H" and rest:
                self.phone_answers = rest[0] != 0          # the app answers voice calls itself
            elif what == b"Q":
                ble.reply(phonelink.answer("Q", phonelink.version_text(VERSION)))
            elif what == b"V" and len(rest) >= 2:
                why = phonelink.OK
                if self.radio is None or self.calls.state() != voicecall.IDLE or (not self.one_radio() and not cfg["voice"]["play"]):
                    why = phonelink.NO_RADIO         # the gateway board only listens on the voice channel while voice is on
                elif call == "N0CALL":
                    why = phonelink.NO_CALL
                elif cfg["ble"]["tx"] == "off":
                    why = phonelink.TX_OFF
                if rest[0] and why == phonelink.OK:
                    pv.start(8 if len(rest) >= 3 and rest[2] == 8 else 7, time.monotonic())
                else:
                    pv.stop()
                ble.reply(phonelink.answer("S", bytes([pv.on, why]) + call.encode("ascii", "replace")[:9]))
            elif what == b"T":
                pv.send(rest, call, time.monotonic())
            elif what == b"G":
                ble.reply(phonelink.answer("C", phonelink.settings_text(cfg)))
            elif what == b"P":
                ble.reply(phonelink.answer("E", b"Change the Pi's settings on its web page"))
            elif what == b"B":
                if cfg["ble"]["tx"] == "off":
                    said = "Not sent: phones may not transmit (the Pi's settings)"
                elif call == "N0CALL":
                    said = "Not sent: the Pi has no call sign"
                elif pv.on:
                    said = "Not sent: voice is on"
                else:
                    self.beacon_now_flag.set()
                    said = "Beacon asked for: the Pi sends it"
                ble.reply(phonelink.answer("M", said.encode("ascii")))
        if ble.state not in ("listening", "connected"):
            self.phone_answers = False
        if pv.on and (pv.expired(time.monotonic()) or ble.state not in ("listening", "connected")):
            pv.stop()

    def _phone_voice_send(self):
        """One of the phone's voice packets per pass, without listening first: push-to-talk."""
        pv = self.phone_voice
        if not pv.on or not pv.queue or self.radio is None:
            return
        with self.lock:
            vc = dict(self.cfg["voice"])
            _, settings = config.radio_settings(self.cfg)
        self.radio.transmit(pv.queue.popleft(), min(vc["power_dbm"], settings["chip_dbm"]), sf=pv.sf, freq_mhz=vc["freq_mhz"])

    def _ble_tick(self):
        """One packet the phone wrote goes on the air, when the rules and the limit allow it. Plain text (type 01) frame."""
        ble = self.ble
        if not ble or self.radio is None:
            return
        pending = self._ble_pending
        if pending is None:
            text = ble.take()
            if text is None:
                return
            with self.lock:
                mode, call = self.cfg["ble"]["tx"], self.cfg["station"]["callsign"]
            why = ax25kiss.phone_may_transmit(mode, call, text)
            if why:
                self.ble_refused += 1
                self.ble_last_refusal = ax25kiss.REFUSALS[why]
                self.ble_refused_at = time.monotonic()
                log.info("phone packet refused (%s): %s", self.ble_last_refusal, _shown(text.decode("latin-1")))
                return
            pending = self._ble_pending = [text]
        if not self.ble_limit.allow():
            return
        if not self._channel_free():
            return                       # kept, and tried again on the next pass
        text = pending[0]
        self._ble_pending = None
        info = text.partition(b":")[2]
        to = info[1:10].decode("latin-1").strip() if info.startswith(b":") and info[10:11] == b":" else ""
        extra = self._radio_for(to) if to else {}     # a message goes out on the SF its addressee was last heard on
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        try:
            frame, used, cap = self._encode_own(text, cfg)
        except ValueError as exc:
            log.warning("phone packet not sent: %s", exc)
            return
        on_air = self.radio.transmit(frame, None, **extra)
        self._cap_sent(cap)
        self.ble_limit.note()
        self.ble_sent += 1
        if self.events:
            self._feed("tx", self.events.tx(frame, **extra))
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "kind": "phone", "format": used, "bytes": len(frame), "text": _shown(text.decode("latin-1")),
                        "error": None, "source": text.split(b">")[0].decode("latin-1"), "airtime_ms": round(on_air * 1000)})
        log.info("TX for the phone, %d bytes: %s", len(frame), _shown(text.decode("latin-1")))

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
                if getattr(self.radio, "parked", None):
                    self.calls.noise(dbm)
                if events:
                    events.noise(dbm)
        if events and now >= self.status_due:
            self.status_due = now + mqtt.STATUS_EVERY_S
            self._feed("status", events.status())

    def _watch_transmit(self, radio):
        """Every transmission goes through radio.transmit: note when, for the front panel's TX lamp, and for how long, for
        the channel's figures."""
        send = radio.transmit

        def transmit(payload, chip_dbm=None, sf=None, freq_mhz=None):
            extra = {k: v for k, v in (("sf", sf), ("freq_mhz", freq_mhz)) if v is not None}
            self.on_air = True
            try:
                seconds = send(payload, chip_dbm, **extra)
            finally:
                self.on_air, self.tx_at = False, time.monotonic()
            self._count_sent(radio, seconds, sf, freq_mhz)
            return seconds
        radio.transmit = transmit

    def _on_our_channel(self, mhz):
        return abs(mhz - self.cfg["radio"]["freq_mhz"]) < 0.01

    def _count_sent(self, radio, seconds, sf, freq_mhz):
        try:
            if getattr(radio, "parked", None):           # a one-channel radio, away on a voice channel
                return
            freq = freq_mhz or self.cfg["radio"]["freq_mhz"]
            self.channel.packet(seconds, int(sf or self.cfg["radio"]["sf"]), None if self._on_our_channel(freq) else freq, who="")
        except Exception:                        # a figure on a page must never stop a transmission being handled
            log.exception("could not count a transmission")

    def _count_heard(self, data, heard, rssi, snr, who=None, kind=None):
        """The air time of a packet that came in, damaged ones included. who: the station that transmitted it."""
        if not data or getattr(self.radio, "parked", None):      # parked: away on a voice channel, see _channel_tick
            return
        try:
            rd = self.cfg["radio"]
            freq = heard["freq_mhz"] if heard else rd["freq_mhz"]
            sf = int(heard["sf"] if heard else rd["sf"])
            bw = float(heard["bw_khz"] if heard else rd["bw_khz"])
            seconds = airtime_s(len(data), sf, bw, int(heard["cr"] if heard and heard.get("cr") else rd["cr"]),
                                max(config.PREAMBLE, 12) if sf < 7 else config.PREAMBLE)
            margin7 = power.margin_db(rssi, snr, 7, bw) if who else None
            self.channel.packet(seconds, sf, None if self._on_our_channel(freq) else freq, who, kind, margin7)
        except Exception:
            log.exception("could not count a received packet")

    def _channel_tick(self):
        """Once a second: that much more time the radio was listening (the channel's figures are shares of it). A one-channel
        radio parked on a voice channel is not listening to ours."""
        now = time.monotonic()
        if self.radio is None or self.radio_state != "ok" or getattr(self.radio, "parked", None):
            self._listened_from = None
        elif self._listened_from is None:
            self._listened_from = now
        elif now - self._listened_from >= 1:
            self.channel.listened(min(now - self._listened_from, 10.0))      # more would be a machine that slept
            self._listened_from = now
            self.channel.flush()

    def channel_view(self, period):
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        prof, settings = config.radio_settings(cfg)
        concentrator = hardware.is_concentrator(prof)
        out = self.channel.view(period, int(settings["sf"]), concentrator and float(settings["bw_khz"]) == 125,
                                settings["rx_extra_mhz"] if concentrator else [])
        beacon = cfg["beacon"]
        what = ("what this station sends" if not beacon["enabled"] else
                "beacons as you move" if beacon["smart_beaconing"] else f"a beacon every {beacon['interval_min']} min")
        out["you"]["what"] = what + (", and repeating" if cfg["digi"]["mode"] != "off" else "")
        out["freq_mhz"] = settings["freq_mhz"]
        return out

    @staticmethod
    def _lit(at):
        return at is not None and time.monotonic() - at < LAMP_S

    def _open_radio(self):
        with self.lock:
            prof, settings = config.radio_settings(self.cfg)
        wrong = None if self.simulate else hardware.wrong_pi(prof)
        if wrong:                                    # before any pin is touched; a new install starts as a MeshAdv
            raise RadioError(wrong)
        if self.simulate:
            from .sim_radio import SimRadio
            radio = SimRadio(prof)
        elif hardware.is_concentrator(prof):
            from .sx1302 import SX1302
            radio = SX1302(prof)
        else:
            from .sx126x import SX126x
            radio = SX126x(prof)
        self._watch_transmit(radio)
        call = self.calls.params()
        if call:
            config.listen_also(settings, call.mhz)
        try:
            radio.begin(settings)
            radio.start_rx()
        except Exception:
            radio.close()
            raise
        self.radio, self.radio_channels = radio, sorted(settings["rx_extra_mhz"])
        # settings saved while this one was starting: the result to show is the next one's
        self.radio_state = "starting" if self.radio_dirty else "ok"
        self.radio_error = None
        log.info("radio ready: %s, %.3f MHz SF%d", prof["label"], settings["freq_mhz"], settings["sf"])

    def _close_radio(self):
        if self.radio:
            try:
                self.radio.close()
            except Exception:
                pass
        self.radio = None

    # ---- talking (the web page's button) ----

    def chip_dbm(self):
        with self.lock:
            return config.radio_settings(self.cfg)[1]["chip_dbm"]

    def voice_antenna_dbm(self):
        """What speech goes out at, for the reports a call brings back."""
        with self.lock:
            wanted, prof = self.cfg["voice"]["power_dbm"], config.radio_settings(self.cfg)[0]
        return hardware.antenna_power(min(wanted, self.chip_dbm()), prof)

    def voice_channel_changed(self):
        """A call began or ended: restart the radio if it has to listen somewhere else."""
        with self.lock:
            prof, settings = config.radio_settings(self.cfg)
        if not hardware.is_concentrator(prof):
            return                                  # one channel at a time: it is tuned per packet
        call = self.calls.params()
        if call:
            config.listen_also(settings, call.mhz)
        if sorted(settings["rx_extra_mhz"]) != self.radio_channels:
            self.radio_dirty = True

    def voice_listen(self):
        """The talk screen is open. A one-radio board listens on the voice channel meanwhile."""
        if self.cfg["voice"]["play"]:
            self.listen_until = time.monotonic() + LISTEN_S

    def one_radio(self):
        with self.lock:
            profile = self.cfg["radio"]["profile"]
        return not hardware.is_concentrator(hardware.PROFILES.get(str(profile), {}))

    def voice_park(self):
        """(MHz, SF) a one-radio board should be listening on for voice, or None for APRS. A
        concentrator hears both at once and is never moved."""
        with self.lock:
            vc = self.cfg["voice"]
        if self.phone_voice.on and self.one_radio():
            return vc["freq_mhz"], self.phone_voice.sf
        if not vc["play"] or not self.one_radio():
            return None
        if self.calls.state() == voicecall.IN_CALL:
            call = self.calls.call.params
            return call.mhz, call.sf
        if self.calls.state() == voicecall.IDLE and time.monotonic() < self.listen_until:
            return vc["freq_mhz"], vc["sf"]
        return None

    def _call_word(self, sender, text):
        """A message that may be a voice call's. While a connected app answers calls itself, and we have no call of our own, the words
        are acknowledged and not shown, and this station neither rings nor answers."""
        if (self.phone_answers and self.ble and self.ble.state in ("listening", "connected") and self.calls.state() == voicecall.IDLE
                and voicecall.parse(text)):
            return True
        return self.calls.on_control(sender, text)

    def speech_mode(self, mode):
        """The speech setting to send with: what voice.mode says, or for "auto" the best that everyone heard lately can play."""
        if mode != "auto":
            return mode
        able = self.simulate or neural.folder()
        return "neural-ec" if able and self.voice and self.voice.auto.neural(time.monotonic()) else "2400ec"

    def call_speech(self, setting, asked, sf):
        """What is sent in a call: the codec the call asked for, or on "auto" neural once the other station can play it."""
        return self.speech_mode("auto") if setting == "auto" and asked == "2400ec" and sf == 7 else asked

    def talk_start(self):
        """(id, None) when a transmission began, else (None, why not)."""
        state, call_params = self.calls.state(), self.calls.params()
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
            call, vc = cfg["station"]["callsign"], cfg["voice"]
            prof, settings = config.radio_settings(cfg)
            if not vc["play"]:
                return None, "Voice is off on this station."
            if call == "N0CALL":
                return None, "Set your callsign first."
            if self.radio is None:
                return None, "The radio isn't working."
            if state not in (voicecall.IDLE, voicecall.IN_CALL):
                return None, "Wait for the call to be answered."
            chosen = self.speech_mode(vc["mode"])
            if chosen not in talk.MODE_NUMBERS:
                return None, "voice.mode in the settings file isn't auto, 3200, 2400, 2400ec, 1600, neural or neural-ec."
            if chosen.startswith("neural") and not (self.simulate or neural.folder()):
                return None, "Neural voice isn't installed on this Pi."
            if not (self.simulate or voice.find_device(vc["device"], "c")):
                return None, "No microphone found: plug a USB headset into the Pi."
            if self.talker:
                return None, "Already talking."
            if self.phone_voice.on:
                return None, "A phone is using voice."
            if self.voice and self.voice.hearing():
                return None, "Someone else is talking."
            self._talk_number += 1
            sf, freq, mode, extra = vc["sf"], vc["freq_mhz"], chosen, {}
            if state == voicecall.IN_CALL:
                sf, freq, mode = call_params.sf, call_params.mhz, call_params.mode
                mode = self.call_speech(vc["mode"], mode, sf)
                here = self._our_position()
                if vc["record"] and self.gps_now()[1] is None:
                    here = None                      # testing: never send a position we aren't at
                extra = {"peer": self.calls.call.peer, "position": here and here[:2], "heard": self.calls.heard_them}
            self.talker = talk.Talker(call, mode, vc["device"], self._talk_number, sf=sf, freq_mhz=freq,
                                      gain=vc["mic_gain"], **extra)
            return self.talker.ident, None

    def talk_keep(self, ident):
        t = self.talker
        if not t or t.ident != ident or t.done or not t.held:
            return None
        t.keep()
        return t.left_s()

    def talk_stop(self, ident):
        t = self.talker
        if t and t.ident == ident:
            t.release()

    def voice_status(self):
        with self.lock:
            vc = dict(self.cfg["voice"])
            mine = self.cfg["station"]["callsign"]
        here, radio = self._station_context()
        # who can be called: heard here without a relay, as a call has to be
        stations = [s for s in self.stationlog.heard_direct(here, radio) if s["call"] != mine and callctl.voice_call_sign(s["call"])][:6]
        del vc["device"]
        with self.lock:
            prof = config.radio_settings(self.cfg)[0]
            chip = config.radio_settings(self.cfg)[1]["chip_dbm"]
        out = {"power": {"gain": prof["pa_gain_db"], "max_chip": chip, "antenna_by_chip": hardware.antenna_by_chip(prof)},     # to show antenna power
               "enabled": vc["play"], "one_radio": self.one_radio(), "freq_mhz": vc["freq_mhz"], "sf": vc["sf"], "mode": vc["mode"], "sends": self.speech_mode(vc["mode"]), "settings": vc,
               "stations": stations, "call": self.calls.status(here[:2] if here else None)}
        if out["call"].get("state") == voicecall.IN_CALL and out["call"].get("mode"):
            out["call"]["mode"] = self.call_speech(vc["mode"], out["call"]["mode"], out["call"].get("sf"))
        t, v = self.talker, self.voice
        if not out["enabled"]:
            out["state"] = "off"
        elif t:
            out.update(state="talking", left_s=t.left_s())
        elif v and v.hearing():
            out.update(state="hearing", who=v.who)
        else:
            out.update(state="ready", who=v.who if v else None)
        return out

    def _talk(self, talker):
        """Send what the talker queues. Nothing else is sent meanwhile: the packets have to leave
        as fast as the speech arrives, and the radio can't listen while it sends anyway."""
        with self.lock:
            vc = dict(self.cfg["voice"])
            _, settings = config.radio_settings(self.cfg)
        power = min(vc["power_dbm"], settings["chip_dbm"])
        log.info("talking on %.3f MHz", talker.freq_mhz)
        talker.start()
        sent = []
        try:
            while not self._stop.is_set():
                try:
                    packet = talker.queue.get(timeout=5)
                except queue.Empty:
                    break
                if packet is None:
                    break
                self.radio.transmit(packet, power, sf=talker.sf, freq_mhz=talker.freq_mhz)
                sent.append(packet)
        finally:
            talker.release()
            self.talker = None
            self.calls.talked()
            self.calls.sent_voice(sent, hardware.antenna_power(power, hardware.resolve(self.cfg["radio"])))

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

                self.calls.tick()
                if self.radio_dirty:
                    continue
                self._phone_commands()
                park = self.voice_park()
                if park != getattr(self.radio, "parked", None) and hasattr(self.radio, "park"):
                    self.radio.park(park)

                if self.talker:
                    self._talk(self.talker)

                self._phone_voice_send()

                got = self.radio.poll()
                if got:
                    try:
                        self._received(*got)
                    except Exception:                 # a strange packet must never take the radio down
                        log.exception("could not process a received packet")

                quiet = self.calls.state() != voicecall.IDLE or park is not None or self.phone_voice.on     # voice: our own packets wait
                if quiet:
                    pass
                elif self.beacon_now_flag.is_set():
                    self.beacon_now_flag.clear()
                    self._beacon(manual=True)
                elif self._beacon_wanted():
                    self._beacon(manual=False)
                if not quiet:
                    if time.time() >= self.aprs_status_due:
                        self._status()
                    self._run_digi_jobs()
                    self._heard_tick()
                if not quiet:
                    self._ask_tick()
                self._messages_tick()
                self.stationlog.flush()
                self._channel_tick()
                if not self.phone_voice.on:
                    self._ble_tick()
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

                self._stop.wait(0.002 if self.phone_voice.on else 0.02)
            except (RadioError, OSError) as exc:
                self._radio_failed(str(exc))
            except Exception as exc:              # keep the station alive whatever happens
                log.exception("radio loop error")
                self._radio_failed(f"unexpected error: {exc}")

    def _service_radio(self):
        """Hand a received packet to the station (the loop does this once per pass; a wait for the channel must not stop listening)."""
        got = self.radio.poll()
        if got:
            try:
                self._received(*got)
            except Exception:
                log.exception("could not process a received packet")

    def _channel_free(self, abort=None):
        """Listen before talk (see CAD_* above): True when the channel was found free and we may transmit, False after CAD_MAX_WAIT_S
        of finding it busy. While waiting the radio keeps receiving and what it hears is handled as usual."""
        radio = self.radio
        with self.lock:
            rd = dict(self.cfg["radio"])
        if not rd["listen_first"] or not hasattr(radio, "channel_busy"):
            return True
        slot = 4 * (1 << int(rd["sf"])) / (float(rd["bw_khz"]) * 1000.0)       # one channel check lasts about 4 symbols
        deadline = time.monotonic() + CAD_MAX_WAIT_S
        free = 0
        while time.monotonic() < deadline and not self._stop.is_set():
            if abort and abort():                  # cancelled while waiting (someone else repeated it)
                return False
            if radio.channel_busy():
                free = 0
                with self.lock:
                    self.counts["channel_busy"] += 1
                end = time.monotonic() + slot * random.randint(1, CAD_BACKOFF_MAX)
                while time.monotonic() < end and not self._stop.is_set():
                    self._service_radio()
                    if abort and abort():
                        return False
                    self._stop.wait(0.02)
            else:
                free += 1
                if free >= CAD_DIFS_SLOTS:
                    return True
        with self.lock:
            self.counts["gave_up"] += 1
        return False

    def _radio_failed(self, msg):
        log.error("radio: %s", msg)
        if self.radio_dirty:                         # about the settings before the ones just saved
            self.radio_state, self.radio_error = "starting", None
        else:
            self.radio_state, self.radio_error = "error", msg
        self._close_radio()
        self.radio_retry_at = time.time() + RADIO_RETRY_S

    # ---- receiving ----

    def _received(self, raw, rssi, snr, freq_offset=None, heard=None):
        """heard: what a multi-SF receiver (the SX1302) reports about how the packet came in -
        its SF, bandwidth, coding rate and channel - when that can differ from the settings."""
        self.rx_at = time.monotonic()
        on_air = raw if raw is not None else (heard.get("damaged") if heard else getattr(self.radio, "damaged", None))
        speech = raw
        if raw is None:                             # a damaged 2400 EC packet can be repaired
            speech = heard.get("damaged") if heard else getattr(self.radio, "damaged", None)
        if self.phone_voice.on and speech and not speech.startswith(b"<\xff"):
            on = heard["freq_mhz"] if heard else (getattr(self.radio, "parked", None) or [self.cfg["radio"]["freq_mhz"]])[0]
            if abs(on - self.cfg["voice"]["freq_mhz"]) < 0.02:
                self._count_heard(on_air, heard, rssi, snr, kind="voice")
                if self.ble:
                    self.ble.reply(phonelink.heard(speech, rssi, snr, raw is None))
                return                              # the phone plays it
        if self.voice and speech and not speech.startswith(b"<\xff"):
            on = heard["freq_mhz"] if heard else self.cfg["radio"]["freq_mhz"]
            call = self.calls.params()
            freq = call.mhz if call else self.cfg["voice"]["freq_mhz"]
            parked = getattr(self.radio, "parked", None)
            if parked and not heard:
                on = parked[0]
            if abs(on - freq) < 0.02 and self.voice.packet(speech, raw is not None):
                self.calls.voice_rx(speech, rssi, snr, raw is not None)
                who = getattr(self.voice, "who", None)      # the call sign in the transmission, once it has said
                if raw is not None and who:
                    sf = heard["sf"] if heard else parked[1] if parked else self.cfg["voice"]["sf"]
                    self.stationlog.voice(who, rssi, snr, sf)
                self._count_heard(on_air, heard, rssi, snr, who=(who or "").upper() or None, kind="voice")
                return                              # speech, not APRS: not listed, gated or repeated
        if raw is None:
            parked = getattr(self.radio, "parked", None)
            call = self.calls.params()
            if call and (parked or (heard and abs(heard["freq_mhz"] - call.mhz) < 0.02)):
                self.calls.broken(rssi, snr)
        received_at = time.monotonic()
        entry = {"dir": "rx", "rssi": rssi, "snr": snr}
        if freq_offset is not None:
            entry["freq_err_hz"] = freq_offset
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
            if got.get("lacf"):
                entry["lacf"] = got["lacf"]
            link = (rssi, snr, freq_offset, received_at)      # for the report a LACF relay adds
            if got.get("front"):                              # a model we do not hold: relay it, never show or use it
                self._cancel_overheard(entry, got["front"], got["content"])
                self._maybe_repeat(entry, raw, got["front"], heard, link, unread=got["content"])
            if got["text"]:
                pkt = aprs.parse(got["text"])
                if pkt:
                    entry.update(pkt)
                    self._add_distance(entry)
                    self._own_repeat(entry)
                    if not self._note_station(entry):
                        self.messenger.on_rx(pkt, rssi, snr)
                self._to_phone(got["text"])
                self._gate(entry, got["text"])
                self._cancel_overheard(entry, got["text"])
                self._maybe_repeat(entry, raw, got["text"], heard, link)
                if got["format"] == "lacf3":
                    self._note_neighbour(got, rssi, snr)
        self._count_heard(on_air, heard, rssi, snr, *stationlog.transmitter(entry))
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

    def _note_neighbour(self, got, rssi, snr):
        """Keep the neighbour table from a decoded LACF 3 frame: who was heard, whether directly (no path element
        used yet), and the capability bytes if the frame carried them. They are the sender's, also after a relay."""
        head = got["text"].partition(b":")[0].decode("latin-1")
        source = head.partition(">")[0]
        if source and source.upper() != self.cfg["station"]["callsign"]:
            self.neighbours.heard(source, "*" not in head, rssi, snr, (got["lacf"] or {}).get("capabilities"))

    def _own_repeat(self, entry):
        """Our own packet coming back from a digipeater: note who repeated it."""
        call = self.cfg["station"]["callsign"]
        if entry.get("source", "").upper() != call:
            return
        hops = [h for h in entry.get("path", "").split(",") if h]
        used = [h.rstrip("*") for h in hops if h.endswith("*")]
        entry["own_repeat"] = True
        if self._hb:
            self._hb["heard"] = True
        entry["repeated_by"] = used[-1] if used else None
        rxt = (entry.get("lacf") or {}).get("rxt") or []
        if rxt:
            first = min(rxt, key=lambda t: t["index"])        # the first relay heard us directly
            if first["index"] < len(hops):
                signal = digi.rxt_signal(first["bytes"])
                digi_call = hops[first["index"]].rstrip("*")
                if signal:                        # a digipeater that did not measure (93) or sent an unknown value has no report
                    rssi, snr = signal
                    entry["digi_report"] = {"digi": digi_call, "rssi": rssi, "snr": snr}
                    with self.lock:
                        rd, auto = dict(self.cfg["radio"]), self.cfg["beacon"]["auto_reduce_power"]
                    if auto:
                        before = self.auto_power.base
                        level = self.auto_power.report(entry.get("info"), digi_call, rssi, snr,
                                                       entry.get("sf") or rd["sf"], rd["bw_khz"])
                        if level is not None:
                            entry["power_next"] = {"from": before, "to": level}

    def _note_station(self, entry):
        """Keep what this packet shows for the Stations pages. True when it answers our own ?APRSSR button.
        A fault here must never stop the packet being gated or repeated."""
        try:
            self.stationlog.packet(entry)
            return self._note_reply(entry)
        except Exception:
            log.exception("could not keep the station record")
            return False

    def _note_reply(self, entry):
        """A message to us that shows a station heard us: an ack, or an answer to ?APRSSR.
        True when it answers our own button, and so should not turn up under Messages."""
        got = messages.parse_info(entry.get("info") or "") if entry.get("type") == "message" else None
        if not got or got["addressee"] != self.cfg["station"]["callsign"]:
            return False
        source = entry["source"]
        if got["kind"] in ("ack", "rej") or got["aa"]:
            self.stationlog.acked(source, not stationlog.used_hops(entry.get("path")), got["kind"] != "message")
        signal = stationlog.signal_answer(got["text"]) if got["kind"] == "message" else None
        if not signal:
            return False
        ours = self.stationlog.asked_recently(source, ASK_ANSWER_S)
        with self.lock:
            rd = self.cfg["radio"]
        self.stationlog.report(source, signal[0], signal[1], entry.get("sf") or rd["sf"], entry.get("bw_khz") or rd["bw_khz"],
                               "answer", self._antenna_dbm(), freq_err_hz=stationlog.answer_offset_hz(got["text"]))
        return ours and got["number"] is None

    def _antenna_dbm(self):
        with self.lock:
            prof, rs = config.radio_settings(self.cfg)
        return hardware.antenna_power(rs["chip_dbm"], prof)

    def _gate(self, entry, tnc2):
        """Pass a received packet to APRS-IS when the iGate is on, and note why if not.

        tnc2 is the packet in bytes, exactly as received;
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

    def _maybe_repeat(self, entry, raw, tnc2, heard=None, link=None, unread=None):
        """Queue a repeat when the digipeater serves this packet's path.
        On a multi-SF receiver the repeat goes out on the SF the packet was heard on.
        unread: the content bytes of a LACF 3 frame we cannot decode; tnc2 is then only "SRC>DST,PATH:"."""
        mode = self.cfg["digi"]["mode"]
        if mode == "off" or entry.get("format") not in ("standard", "lacf3"):
            return
        call = self.cfg["station"]["callsign"]
        if call == "N0CALL":
            return
        if self.calls.state() != voicecall.IDLE:
            entry["not_repeated"] = "in a voice call"
            return
        if unread is not None:                 # held to what a plain digipeater would repeat
            reason = digi.unread_refused(tnc2.decode("latin-1"))
            if reason:
                entry["not_repeated"] = reason
                return
        new_tnc2, reason = digi.decide(tnc2, call, mode)
        if new_tnc2 is None:
            if reason not in ("digipeater off", "no hops left"):
                entry["not_repeated"] = reason
            return
        # on a concentrator the repeat goes out on the channel it was heard on, never another one
        channel = entry.get("channel")
        freq = round(heard["freq_mhz"], 4) if heard and channel and channel != 1 else None
        key = tnc2 if unread is None else tnc2[:-1] + b":" + unread
        if not self.digi_seen.is_new(key, scope=entry.get("channel")):
            entry["not_repeated"] = "already repeated in the last 30 s"
            return
        with self.lock:
            late = self.cfg["digi"]["timing"] == "late"      # only a late digipeater drops its repeat for another's
        self.digi_jobs.append({
            "due": time.monotonic() + self._digi_delay(len(raw), heard),
            "key": self._cancel_key(tnc2, unread, channel), "used": self._used_hops(tnc2), "cancelled": False,
            "never_cancel": not late,
            "tnc2": new_tnc2, "source": entry.get("source") or tnc2.partition(b">")[0].decode("latin-1"),
            "format": "lacf3-pass" if unread is not None else entry["format"], "raw": raw, "link": link,
            "sf": heard["sf"] if heard else None, "freq_mhz": freq, "channel": entry.get("channel")})
        entry["repeating"] = True

    def _digi_delay(self, nbytes, heard=None):
        """Seconds to wait before repeating a frame of about this many bytes (the repeat is a little longer: path and RXT tuple)."""
        if DIGI_DELAY_S is not None:
            return random.uniform(*DIGI_DELAY_S)
        with self.lock:
            rd, timing = self.cfg["radio"], self.cfg["digi"]["timing"]
            if timing not in DIGI_WINDOWS:
                return random.uniform(*STANDARD_DELAY_S)
            sf = heard["sf"] if heard else rd["sf"]
            air = airtime_s(nbytes + 13, sf, rd["bw_khz"], rd["cr"], config.PREAMBLE)
        low, high = DIGI_WINDOWS[timing]
        return random.uniform(low * air, high * air)

    @staticmethod
    def _cancel_key(tnc2, unread, channel):
        """What makes two copies the same packet: source, destination, content (the unread bytes when we cannot read it) and channel."""
        head, _, info = tnc2.partition(b":")
        return (head.split(b",")[0].upper(), info if unread is None else unread, channel)

    @staticmethod
    def _used_hops(tnc2):
        """How many digipeaters have already used the path of this packet (elements marked with *)."""
        route = tnc2.partition(b":")[0].partition(b">")[2]
        return sum(1 for h in route.split(b",")[1:] if h.endswith(b"*"))

    def _cancel_overheard(self, entry, tnc2, unread=None):
        """Cancel-on-hear: a packet we are about to repeat (or are waiting for the channel to repeat) was just heard repeated by another
        digipeater, so ours would only be a copy of a copy on top of theirs. Same packet, more digipeaters in the path than when we heard it."""
        key, used = self._cancel_key(tnc2, unread, entry.get("channel")), self._used_hops(tnc2)
        for job in list(self.digi_jobs) + list(self._active_jobs):
            if job["cancelled"] or job["never_cancel"] or job["key"] != key or used <= job["used"]:
                continue
            job["cancelled"] = True
            entry["cancelled_repeat"] = True
            with self.lock:
                self.counts["cancelled"] += 1
            log.info("repeat cancelled, %s was heard repeated by another station first", job["source"])

    def _run_digi_jobs(self):
        now = time.monotonic()
        due = [j for j in self.digi_jobs if j["due"] <= now]
        if not due:
            return
        self.digi_jobs = [j for j in self.digi_jobs if j["due"] > now]
        self._active_jobs = due
        try:
            for job in due:
                if not job["cancelled"]:
                    self._repeat(job)
        finally:
            self._active_jobs = []

    def _repeat(self, job):
        """Send one repeat."""
        with self.lock:
            rd = dict(self.cfg["radio"])
        if job.get("sf"):
            rd["sf"] = job["sf"]                     # repeat on the SF it was heard on

        # before the frame is built: the time to hop of a LACF 3 report then includes the wait
        if not self._channel_free(lambda: job["cancelled"]):
            if not job["cancelled"]:
                log.info("not repeated (channel busy for %d s): %s", CAD_MAX_WAIT_S, job["tnc2"].decode("utf-8", "replace"))
            return
        if job["cancelled"]:
            return
        fmt = job["format"]
        if fmt == "standard":
            frame = frames.PLAIN + job["tnc2"]
            frame = frame if len(frame) <= 255 else None
        else:
            frame = self._relay_lacf(job, rd)
        if not frame:
            log.info("not repeated (too long, or must not be relayed): %s", job["tnc2"].decode("utf-8", "replace"))
            return
        extra = {k: job[k] for k in ("sf", "freq_mhz") if job.get(k)}    # only when it differs from the settings
        on_air = self.radio.transmit(frame, **extra)
        if self.events:
            self._feed("tx", self.events.tx(frame, **extra))
        with self.lock:
            self.counts["repeated"] += 1
        self._remember({"dir": "tx", "kind": "repeat", "format": fmt.replace("-pass", ""), "bytes": len(frame),
                        "without_model": fmt.endswith("-pass"),
                        "text": job["tnc2"].decode("utf-8", "replace"), "error": None, "source": job["source"],
                        "airtime_ms": round(on_air * 1000), "sf": rd["sf"],
                        **({"freq_mhz": job["freq_mhz"], "channel": job["channel"]} if job.get("freq_mhz") else {})})
        log.info("REPEAT SF%d%s %d bytes: %s", rd["sf"],
                 f" on {job['freq_mhz']:.4f} MHz (channel {job['channel']})" if job.get("freq_mhz") else "",
                 len(frame), job["tnc2"].decode("utf-8", "replace"))

    def _relay_lacf(self, job, rd):
        """The relayed LACF 3 frame with our report in it. Its time to hop runs from the end of reception to the
        end of this transmission, so it is built twice: the second time with the length known."""
        rssi, snr, freq_offset, received_at = job["link"]
        with self.lock:
            call = self.cfg["station"]["callsign"]

        def build(length):
            on_air = airtime_s(length, rd["sf"], rd["bw_khz"], rd["cr"], config.PREAMBLE)
            tth_ms = (time.monotonic() - received_at + on_air) * 1000
            report = digi.rxt_tuple(rssi, snr, freq_offset, tth_ms, rd["sf"], rd["bw_khz"])
            return digi.build_frame(job["raw"], job["format"], job["tnc2"], call, report)

        frame = build(min(255, len(job["raw"]) + 13))
        return build(len(frame)) if frame else None

    def _encode_own(self, tnc2, cfg):
        """One of our own packets as a frame, in the format chosen under Beacon: (frame, format, capability note).
        A LACF 3 frame carries the capability bytes when the schedule says so; give the note to _cap_sent
        once the frame has gone out."""
        fmt = cfg["beacon"]["format"]
        if fmt != "lacf3" or not lacf3.available():
            return frames.encode(tnc2), "standard", None
        cap = lacf3.cap_pack(*capability.fields(cfg))
        now = time.monotonic()
        with_caps = self.cap_schedule.due(cap, now)
        frame, used = frames.encode_as(tnc2, fmt, cap if with_caps else None)
        return frame, used, (with_caps, cap, now) if used == "lacf3" else None

    def _cap_sent(self, note):
        if note:
            self.cap_schedule.sent(*note)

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

    def gps_now(self):
        """(position from GPS?, (lat, lon) or None, GPS date and time, mph) for a test record.
        With "Use the GPS position" ticked and no fix there is no position: the fixed one in the
        settings is somewhere else."""
        with self.lock:
            bc, gps = self.cfg["beacon"], self.gps
            if not bc["use_gps"]:
                here = self._our_position()
                return False, here[:2] if here else None, None, None
            f = gps.fix() if gps else None
            if not f or not f["fresh"]:
                return True, None, None, None
            speed = self._motion()[0]
            return True, (f["lat"], f["lon"]), f.get("utc"), None if speed is None else round(speed, 1)

    def position_of(self, call):
        """The last position heard from that call sign, or None."""
        with self.lock:
            for e in self.heard:
                if e.get("dir") == "rx" and (e.get("source") or "").upper() == call and e.get("lat") is not None:
                    return e["lat"], e["lon"]
        return None

    def _fast_floor_s(self):
        """The fastest the smart-beaconing rate may be on this radio: FAST_AIRTIMES air times of one of our beacons."""
        with self.lock:
            if not self.cfg["beacon"]["sb_airtime_limits"]:
                return 0
            rd = self.cfg["radio"]
            length = self.last_beacon["bytes"] if self.last_beacon else 40
            return FAST_AIRTIMES * airtime_s(length, rd["sf"], rd["bw_khz"], rd["cr"], config.PREAMBLE)

    def smart_retry_reset(self):
        self._hb = None                      # the last beacon we are waiting to hear repeated: {sent, window, heard, retry}
        self._retry_at = None                # wall time of a pending "not heard" retry
        self._retry_beacon = False           # the beacon being sent now is such a retry
        self.unheard_run = 0                 # beacons in a row that no digipeater repeated

    def _smart_active(self, bc):
        return bc["enabled"] and bc["smart_beaconing"] and bc["use_gps"] and self.gps is not None

    def _beacon_wanted(self):
        now = time.time()
        if now < self.beacon_due:            # the interval, or for SmartBeaconing the minimum gap / a retry wait
            return False
        bc = self.cfg["beacon"]
        if self._smart_active(bc):
            if self._retry_at is not None and now >= self._retry_at:
                self._retry_at, self._retry_beacon = None, True
                return True
            speed, course = self._motion()
            return self.smart.due(bc, now, speed, course, self._fast_floor_s())
        return True

    def _track_heard(self, bc, on_air, retry):
        """After one of our beacons: start listening for its repeat (a regular beacon also drops a retry that was still waiting)."""
        if not retry:
            self._retry_at = None
        if self._smart_active(bc) and bc["sb_heard_retry"] and bc["path"]:
            self._hb = {"sent": time.monotonic(), "window": HEARD_WINDOW_AIRTIMES * on_air + HEARD_WINDOW_EXTRA_S,
                        "heard": False, "retry": retry}
        else:
            self._hb = None

    def _heard_tick(self):
        """The listening window of the last beacon is over: heard means all is well; not heard means one retry, unless the last
        beacon was not heard either (then we are probably out of range and stay quiet until something is heard)."""
        hb = self._hb
        if not hb or time.monotonic() < hb["sent"] + hb["window"]:
            return
        self._hb = None
        if hb["heard"]:
            self.unheard_run = 0
            return
        if hb["retry"]:
            return
        self.unheard_run += 1
        if self.unheard_run <= 1:
            self._retry_at = time.time() + random.uniform(*RETRY_DELAY_S)
            log.info("beacon not repeated by any digipeater: one more soon")
        else:
            log.info("beacon not repeated twice in a row: no retry until a digipeater is heard")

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
            retry, self._retry_beacon = self._retry_beacon, False
            # with SmartBeaconing the next one is decided by speed and turns; this is only the minimum gap, never less than
            # DUTY_AIRTIMES air times of the last beacon
            gap = cfg["beacon"]["sb_turn_time_s"]
            if smart and cfg["beacon"]["sb_airtime_limits"]:
                rd = cfg["radio"]
                length = self.last_beacon["bytes"] if self.last_beacon else 40
                gap = max(gap, DUTY_AIRTIMES * airtime_s(length, rd["sf"], rd["bw_khz"], rd["cr"], config.PREAMBLE))
            self.beacon_due = time.time() + (gap if smart else interval)
        bc, call = cfg["beacon"], cfg["station"]["callsign"]
        if not (bc["enabled"] or manual):
            self.beacon_note = None           # off on purpose, which the page already says: nothing to report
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

        self.beacon_number += 1
        # the comment rides on every Nth beacon only, so most beacons stay short
        with_comment = (self.beacon_number - 1) % max(1, bc["comment_every"]) == 0
        comment = bc["comment"] if with_comment else ""
        speed_mph, course = self._motion()
        speed_kn = speed_mph / smartbeacon.MPH_PER_KNOT if speed_mph is not None else None
        tnc2 = aprs.build(call, bc["path"], aprs.position_info(pos[0], pos[1], bc["symbol"], comment, pos[2],
                                                               course if speed_kn is not None else None, speed_kn))
        try:
            frame, used, cap = self._encode_own(tnc2, cfg)
        except ValueError as exc:
            self.beacon_note = f"Beacon not sent: {exc}"
            return
        if not self._channel_free():
            self.beacon_note = "Channel busy: the beacon will be tried again in 30 seconds"
            self.beacon_due = time.time() + 30
            log.info("beacon not sent: channel busy for %d s", CAD_MAX_WAIT_S)
            return
        chip = level = None
        if bc["auto_reduce_power"]:
            prof, _ = config.radio_settings(cfg)
            self.auto_power.set_max(cfg["radio"]["power_dbm"])
            level = self.auto_power.next_level(hardware.antenna_power(hardware.CHIP_MIN_DBM, prof))
            chip = hardware.chip_power(level, prof)
        on_air = self.radio.transmit(frame, chip)
        self._cap_sent(cap)
        if self.events:
            self._feed("tx", self.events.tx(frame))
        if bc["auto_reduce_power"]:
            self.auto_power.sent(tnc2.decode().partition(":")[2], used, bc["path"])
        self.last_beacon = {"time": time.time(), "bytes": len(frame), "format": used,
                            "airtime_ms": round(on_air * 1000), "text": tnc2.decode(), "power_dbm": level}
        self.beacon_note = None
        self._to_phone(tnc2)
        self.stationlog.beacon_sent(tnc2.decode().partition(":")[2], level if level is not None else self._antenna_dbm(),
                                    position=(pos[0], pos[1]))
        self.smart.sent(time.time(), course)
        if retry:
            self.smart.reason = "retry (not heard)"
        if smart and bc["sb_airtime_limits"]:
            self.beacon_due = max(self.beacon_due, time.time() + DUTY_AIRTIMES * on_air)     # now with the real air time
        self._track_heard(bc, on_air, retry)
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": used, "bytes": len(frame), "text": tnc2.decode(),
                        "error": None, "source": call, "airtime_ms": round(on_air * 1000), "power_dbm": level,
                        "type": "position", "lat": round(pos[0], 5), "lon": round(pos[1], 5)})
        log.info("TX beacon, %d bytes, %d ms: %s", len(frame), on_air * 1000, tnc2.decode())

    def _messages_tick(self):
        """Send the next message or ack that is due (one per pass). Messages are
        plain text: nothing here is hidden in any way."""
        m = self.messenger
        now = time.time()
        item = m.next_tx(now, control_only=self.calls.state() == voicecall.IN_CALL or self.voice_park() is not None)
        if item is None:
            m.flush()
            return
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        call = cfg["station"]["callsign"]
        if call == "N0CALL" or self.radio is None:
            m.tx_failed(item, now, hold=60)
            return
        tnc2 = aprs.build(call, "" if item.get("direct") else cfg["beacon"]["path"], item["info"])     # call messages go direct
        try:
            frame, used, cap = self._encode_own(tnc2, cfg)
        except ValueError as exc:
            log.warning("message not sent: %s", exc)
            m.tx_failed(item, now, hold=300)
            return
        extra = self._radio_for(item["to"])           # acks, messages and retries alike
        if "freq_mhz" not in extra and self.calls.state() == voicecall.IDLE and not self._channel_free():
            log.info("message not sent: channel busy for %d s", CAD_MAX_WAIT_S)
            m.tx_failed(item, time.time())
            return
        on_air = self.radio.transmit(frame, **extra)
        self._cap_sent(cap)
        if self.events:
            self._feed("tx", self.events.tx(frame, **extra))
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": used, "bytes": len(frame), "text": tnc2.decode(), "error": None, "source": call,
                        "airtime_ms": round(on_air * 1000), "type": "message", "comment": item["info"][11:], "addressee": item["to"]})
        m.tx_done(item, time.time())
        if item["kind"] == "ack":
            self.calls.ack_sent(item["to"])
        log.info("TX %s, %d bytes, %d ms: %s", item["kind"], len(frame), on_air * 1000, tnc2.decode())

    def _ask_tick(self):
        """Send a "how do you hear me?" the page asked for: one packet, straight to that station (no digipeater
        path), as plain APRS, which is all Ricardo's iGates read. No retries."""
        if not self.ask_queue or self.radio is None:
            return
        if self.asked_at is not None and time.monotonic() - self.asked_at < ASK_GAP_S:
            return
        to = self.ask_queue.popleft()
        with self.lock:
            call = self.cfg["station"]["callsign"]
        if call == "N0CALL":
            return
        tnc2 = aprs.build(call, "", messages.build_info(to, "?APRSSR"))
        frame = frames.encode(tnc2)
        extra = self._radio_for(to)
        if "freq_mhz" not in extra and not self._channel_free():
            log.info("question not sent: channel busy for %d s", CAD_MAX_WAIT_S)
            return
        on_air = self.radio.transmit(frame, **extra)
        self.asked_at = time.monotonic()
        self.stationlog.asked(to)
        if self.events:
            self._feed("tx", self.events.tx(frame, **extra))
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": "standard", "bytes": len(frame), "text": tnc2.decode(), "error": None,
                        "source": call, "airtime_ms": round(on_air * 1000), "type": "message", "comment": "?APRSSR", "addressee": to})
        log.info("TX question to %s, %d ms", to, on_air * 1000)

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
        try:
            frame, used, cap = self._encode_own(tnc2, cfg)
        except ValueError as exc:
            log.warning("status not sent: %s", exc)
            return
        if not self._channel_free():
            self.aprs_status_due = time.time() + 60
            log.info("status not sent: channel busy for %d s", CAD_MAX_WAIT_S)
            return
        chip = None
        if bc["auto_reduce_power"]:                  # no louder than the beacons are now
            prof, _ = config.radio_settings(cfg)
            chip = hardware.chip_power(min(self.auto_power.level, cfg["radio"]["power_dbm"]), prof)
        on_air = self.radio.transmit(frame, chip)
        self._cap_sent(cap)
        if self.events:
            self._feed("tx", self.events.tx(frame))
        if self.aprsis:
            self.aprsis.send(f"{call}>{aprs.TOCALL},TCPIP*:{info}")
        self.last_status = {"time": time.time(), "text": bc["status_text"]}
        with self.lock:
            self.counts["tx"] += 1
        self._remember({"dir": "tx", "format": used, "bytes": len(frame), "text": tnc2.decode(),
                        "error": None, "source": call, "airtime_ms": round(on_air * 1000), "type": "status"})
        log.info("TX status, %d bytes: %s", len(frame), tnc2.decode())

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

        if isinstance(changes.get("voice"), dict):
            changes["voice"].pop("device", None)     # a device name is for the settings file only
        with self.lock:
            old = self.cfg
            new, errs = config.update(old, changes)
            board_changed = any(new["radio"][k] != old["radio"][k] for k in ("profile", "custom"))
            if board_changed and not self.simulate:
                wrong = hardware.wrong_pi(hardware.resolve(new["radio"]))
                if wrong:
                    errs["radio.profile"] = wrong
            if errs:
                return errs
            config.save(self.cfg_path, new)
            self.cfg = new
            if new["radio"] != old["radio"]:
                self.radio_dirty = True
                self.radio_state, self.radio_error = "starting", None    # until the new settings have been tried
            if (new["beacon"]["status_text"], new["beacon"]["status_every_h"]) != \
                    (old["beacon"]["status_text"], old["beacon"]["status_every_h"]):
                self.aprs_status_due = min(self.aprs_status_due, time.time() + STATUS_AFTER_BEACON_S)
            if new["beacon"]["interval_min"] != old["beacon"]["interval_min"]:
                self.beacon_due = min(self.beacon_due, time.time() + new["beacon"]["interval_min"] * 60)
        if new["voice"] != old["voice"]:
            voice.Speaker.volume = new["voice"]["volume"] / 100
            if new["voice"]["play"] and not self.voice:
                self.voice = voice.Player(new["voice"]["device"])
            elif self.voice and not new["voice"]["play"]:
                self.calls.end()
                player, self.voice = self.voice, None
                player.stop()
            self.voice_channel_changed()
        if new["gps"] != old["gps"]:
            self._start_gps()
        if new["igate"] != old["igate"] or new["station"] != old["station"]:
            self._start_igate()
        if new["mqtt"] != old["mqtt"] or new["station"] != old["station"]:
            self._start_mqtt()
        elif new["radio"] != old["radio"] and self.events:
            self.events.radio = dict(new["radio"])      # the same connection, with the new radio details
        # only when Bluetooth comes on or goes off: a restart strands a connected phone, and "what the phone may send" needs none
        if self._ble_wanted(new) != self._ble_wanted(old):
            self._start_ble()
        if new["wifi"] != old["wifi"] and self.on_wifi_settings:
            # in the background: restarting the hotspot would otherwise cut off this reply
            threading.Timer(2.0, self.on_wifi_settings, args=(dict(new["wifi"]),)).start()
        return {}

    # ---- for the web page ----

    def _station_context(self):
        with self.lock:
            rd = self.cfg["radio"]
            radio = {"sf": rd["sf"], "bw_khz": rd["bw_khz"], "cr": rd["cr"]}
            here = self._our_position()
        return here, radio

    def stations_view(self, period):
        now = time.time()
        if period == "today":
            t = time.localtime(now)
            since = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))
        else:
            period = "all" if period == "all" else "hour"
            since = 0 if period == "all" else now - 3600
        here, radio = self._station_context()
        return {"now": now, "period": period, "stations": self.stationlog.view(since, here, radio)}

    def station_view(self, call):
        here, radio = self._station_context()
        return self.stationlog.detail(call, here, radio)

    def station_numbers(self, call):
        with self.lock:
            prof = config.radio_settings(self.cfg)[0]
        return self.stationlog.numbers(call, self._station_context()[1], hardware.antenna_power(hardware.CHIP_MIN_DBM, prof))

    def station_hears(self, call):
        return self.stationlog.who_it_hears(call, self._station_context()[1], self.mapfeed.links())

    def station_way(self, call):
        here, radio = self._station_context()
        return self.stationlog.way(call, here, radio, self.mapfeed.links())

    def _not_asked(self, calls):
        return [c for c in calls if c not in self.ask_queue and not self.stationlog.asked_recently(c, ASK_AGAIN_S)]

    def compare_view(self):
        week = self.weekfeed.read()
        out = self.stationlog.compare(public=week and week["links"], our_dbm=round(self._antenna_dbm()))
        out["askable"] = self._not_asked(out["askable"])
        out["map"] = week is not None
        return out

    def set_station_power(self, call, dbm):
        """The user's word for what a station sends with (dBm at its antenna), for Compare both ways; None forgets
        it. Returns why not, or None."""
        call = str(call or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9-]{1,12}", call):
            return "Choose a station"
        if dbm is not None and (type(dbm) is not int or not 0 <= dbm <= 40):
            return "Power must be a whole number from 0 to 40 dBm"
        self.stationlog.set_power(call, dbm)
        return None

    def ask_all(self):
        """Ask every station that can answer, as many as the queue holds. (how many, why none)"""
        asked, why = 0, None
        for call in self._not_asked(self.stationlog.compare()["askable"])[:self.ask_queue.maxlen - len(self.ask_queue)]:
            why = self.ask_signal(call)
            if why is None:
                asked += 1
        return asked, None if asked else why or "No station can be asked just now."

    def _map_data(self, period="24h"):
        """The public map's data file, for the Map pages, "Who it hears" and "Way there": a made-up one with the
        pretend radio, and nothing when this station keeps off the internet."""
        if self.simulate:
            from .sim_radio import pretend_map
            return pretend_map()
        return None if self.offline else mapfeed.download(period)

    # ---- the Map pages ----

    def map_view(self, period, with_links):
        period = period if period in MAP_PERIODS else "24h"
        now = time.time()
        here, radio = self._station_context()
        feed = self.mapfeeds[period].read() if with_links else None
        out = self.stationlog.map_view(now - MAP_PERIODS[period], here, radio, feed, with_links, now)
        out.update(period=period, feed="off" if not with_links else "offline" if feed is None else "ok")
        return out

    def coverage_view(self, period):
        period = period if period in MAP_PERIODS else "24h"
        now = time.time()
        here = self._station_context()[0]
        out = self.stationlog.coverage(now - MAP_PERIODS[period], here, self.mapfeeds[period].read(), now)
        out["period"] = period
        return out

    def maps_view(self):
        with self.lock:
            here = self._our_position()
        return self.maps.status(here)

    def hears_us_view(self, with_map=False):
        """with_map: also the public map's reports (the front panel asks often and needs none of them)."""
        here, radio = self._station_context()
        week = self.weekfeed.read() if with_map else None
        out = self.stationlog.hears_us(here, radio, public=week and week["links"],
                                       positions=week and week["positions"])
        with self.lock:
            auto = self.cfg["beacon"]["auto_reduce_power"]
            enabled = self.cfg["beacon"]["enabled"]
            wanted = self.cfg["radio"]["power_dbm"]
            digi_on = self.cfg["digi"]["mode"] != "off"
            prof = config.radio_settings(self.cfg)[0]
        lowest = max(power.FLOOR_DBM, hardware.antenna_power(hardware.CHIP_MIN_DBM, prof))
        out["advice"] = self.stationlog.advice(radio, wanted, lowest, radio["cr"])
        if auto or digi_on:                        # auto reduced power does this itself; a digipeater's reach should not shrink
            out["advice"]["power"] = None
        out.update(now=time.time(), auto_power=auto, beacon_on=enabled)
        return out

    def ask_signal(self, call):
        """Queue one ?APRSSR to a station. None, or why not."""
        call = (call or "").strip().upper()
        view = self.station_view(call)
        if not view or not view["askable"]:
            return "That station can't be asked: only Ricardo's iGates and digipeaters answer, and only ones heard directly."
        if self.cfg["station"]["callsign"] == "N0CALL":
            return "Set your callsign first."
        if self.radio_state != "ok":
            return "The radio is not running."
        if self.calls.state() != voicecall.IDLE:
            return "Not during a voice call."
        if call in self.ask_queue or self.stationlog.asked_recently(call, ASK_AGAIN_S):
            return "Asked a moment ago: give it a minute."
        self.ask_queue.append(call)
        return None

    def heard_since(self, since_id=0):
        with self.lock:
            return [e for e in self.heard if e["id"] > since_id]

    def _next_beacon_in(self):
        bc = self.cfg["beacon"]
        gap = max(0, round(self.beacon_due - time.time()))
        if self._smart_active(bc):
            speed, _ = self._motion()
            return max(gap, self.smart.next_in_s(bc, time.time(), speed, self._fast_floor_s()))
        return gap

    def _smart_status(self, bc):
        if not bc["smart_beaconing"]:
            return None
        if not self._smart_active(bc):
            return {"on": False, "note": "needs the beacon on and the GPS position in use"}
        speed, course = self._motion()
        return {"on": True, "speed_mph": None if speed is None else round(speed, 1),
                "course": None if course is None else round(course),
                "every_s": round(smartbeacon.rate_s(bc, speed, self._fast_floor_s())), "last_reason": self.smart.reason,
                "fast_s": round(max(bc["sb_fast_s"], self._fast_floor_s())), "fast_limited": self._fast_floor_s() > bc["sb_fast_s"],
                "heard": {"retry_on": bc["sb_heard_retry"], "unheard_in_a_row": self.unheard_run,
                          "retry_pending": self._retry_at is not None}}

    def _noise_summary(self):
        samples = list(self.noise)
        if not samples:
            return None
        avg = 10 * math.log10(sum(10 ** (s / 10) for s in samples) / len(samples))
        return {"avg_dbm": round(avg, 1), "min_dbm": min(samples), "max_dbm": max(samples), "samples": len(samples)}

    def _ble_status(self, cfg):
        ble = self.ble
        if not ble:
            return {"enabled": cfg["ble"]["enabled"], "state": "off" if not cfg["ble"]["enabled"] else "needs a callsign"}
        return dict(ble.status(), enabled=True, tx=cfg["ble"]["tx"], sent=self.ble_sent, refused=self.ble_refused,
                    last_refusal=self.ble_last_refusal,
                    refused_s_ago=None if self.ble_refused_at is None else int(time.monotonic() - self.ble_refused_at))

    def status(self):
        # the messenger's lock is taken before ours here, never inside it: its overview() asks us about heard stations while holding its own
        msg_counts = {"unread": sum(self.messenger.unread()), "pending": self.messenger.pending()}
        with self.lock:
            cfg = self.cfg
            prof, rs = config.radio_settings(cfg)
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
                    "tx": self.on_air or self._lit(self.tx_at), "rx": self._lit(self.rx_at),
                    "board": prof["label"], "profile": cfg["radio"]["profile"], "freq_mhz": rs["freq_mhz"], "sf": rs["sf"],
                    "bw_khz": rs["bw_khz"], "cr": rs["cr"], "chip_dbm": rs["chip_dbm"],
                    "antenna_dbm": hardware.antenna_power(rs["chip_dbm"], prof),
                    "max_antenna_dbm": hardware.antenna_power(prof["max_chip_dbm"], prof),
                    # for the front panel's power and speed choices
                    "set_dbm": cfg["radio"]["power_dbm"], "min_antenna_dbm": hardware.antenna_power(hardware.CHIP_MIN_DBM, prof),
                    "power_levels": hardware.power_levels(prof), "multi_sf": hardware.is_concentrator(prof),
                    "noise": self._noise_summary(),
                    "measures_noise": getattr(self.radio, "measures_noise", True),
                },
                "gps": gps,
                "beacon": {
                    "enabled": cfg["beacon"]["enabled"], "interval_min": cfg["beacon"]["interval_min"],
                    "next_in_s": self._next_beacon_in() if cfg["beacon"]["enabled"] else None,
                    "smart": self._smart_status(cfg["beacon"]),
                    "last": self.last_beacon, "note": self.beacon_note,
                    "status": {"text": cfg["beacon"]["status_text"], "last": self.last_status,
                               "next_in_s": max(0, round(self.aprs_status_due - time.time()))
                               if cfg["beacon"]["status_text"] and cfg["beacon"]["enabled"] else None},
                    "auto_power": {"on": cfg["beacon"]["auto_reduce_power"], "level_dbm": self.auto_power.level,
                                   "max_dbm": cfg["radio"]["power_dbm"], "note": self.auto_power.note},
                },
                "counts": dict(self.counts),
                "messages": msg_counts,
                "digi": {"mode": cfg["digi"]["mode"], "timing": cfg["digi"]["timing"], "waiting": len(self.digi_jobs)},
                "igate": dict(self.aprsis.status(), enabled=True) if self.aprsis else {
                    "enabled": cfg["igate"]["enabled"],
                    "state": "off" if not cfg["igate"]["enabled"] else "offline" if self.offline else "needs a callsign"},
                "voice": cfg["voice"]["play"],
                "lacf": {"available": lacf3.available(), "error": lacf3.load_error()},
                "neighbours": self.neighbours.table(),
                "ble": self._ble_status(cfg),
                "mqtt": dict(self.mqtt.status(), enabled=True) if self.mqtt else {
                    "enabled": cfg["mqtt"]["enabled"],
                    "state": "off" if not cfg["mqtt"]["enabled"] else "offline" if self.offline else "needs a callsign"},
            }
