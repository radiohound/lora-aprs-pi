"""Carries out a LoRa Voice call for the station: voicecall.py decides, this sends the messages,
says hello and goodbye on the voice channel, rings the headset and reports what was heard.

The web page's threads only change the call and read it; everything that touches the radio
happens in tick() and voice_rx(), on the station's radio loop.
"""

import array
import logging
import math
import random
import threading
import time

from . import aprs, voice, voicecall, voicefec, voicelink

log = logging.getLogger("call")

SILENCE_S = 1.5
HELLO_ANSWERS = 2           # per call: two Pis must not answer each other for ever


def ring_tone():
    """One second: two short beeps."""
    pcm = array.array("h", bytes(16000))
    for start in (0, 2400):
        for i in range(1600):
            pcm[start + i] = int(9000 * math.sin(2 * math.pi * 880 * i / 8000))
    return pcm.tobytes()


class Ringer:
    def __init__(self, device, speaker=voice.Speaker):
        self.device, self.speaker, self.stop_flag = device, speaker, threading.Event()
        threading.Thread(target=self._run, name="ring", daemon=True).start()

    def _run(self):
        try:
            while not self.stop_flag.is_set():
                out = self.speaker(self.device)
                out.write(ring_tone())
                out.close()
                self.stop_flag.wait(1.0)
        except Exception:
            log.exception("could not ring")

    def stop(self):
        self.stop_flag.set()


class CallControl:
    def __init__(self, station, clock=time.monotonic):
        self.st, self.clock = station, clock
        self.lock = threading.RLock()
        self.call = voicecall.Call(clock=clock)
        self.sent = []                  # (tag, the messenger's item)
        self.ringer = None
        self.rx = None                  # the transmission coming from the other station
        self.byes = 0
        self.hello_due = False
        self.next_hello = self.next_bye = self.report_at = 0.0
        self.report_due = None
        self._clear()

    def _clear(self):
        self.rx, self.report, self.report_due = None, None, None
        self.heard_them = None          # (rssi, snr) of their last packet
        self.answered = 0
        self.said_hello = 0.0
        self.peer_position = self.heard_us = None

    # ---- the web page ----
    def configure(self):
        with self.st.lock:
            cfg = self.st.cfg
            me, vc = cfg["station"]["callsign"], dict(cfg["voice"])
        with self.lock:
            self.call.me = me
            self.call.enabled = vc["play"] and me != "N0CALL"
            self.call.auto_accept = vc["auto_answer"]
        return vc

    def start(self, to):
        """None, or why the call can't be made."""
        vc = self.configure()
        to = (to or "").strip().upper()
        if not vc["play"]:
            return "Turn Voice over LoRa on in Settings first."
        if self.call.me == "N0CALL":
            return "Set your callsign first."
        if not voice_call_sign(to):
            return "That isn't a callsign."
        if to == self.call.me:
            return "That is this station."
        params = voicecall.Params(vc["freq_mhz"], vc["sf"], voicecall.MODE_RATE.get(vc["mode"], 0))
        if not params.valid():
            return "These voice settings can't keep up: check the voice settings."
        with self.lock:
            if not self.call.user_call(to, params):
                return "Already in a call."
            self._clear()
        return None

    def answer(self):
        with self.lock:
            self._clear()
            self.call.user_accept()

    def decline(self):
        with self.lock:
            self.call.user_decline()

    def end(self):
        talker = self.st.talker
        if talker:
            talker.release()
        with self.lock:
            self.call.user_end()

    # ---- the messenger ----
    def on_control(self, sender, text):
        if not voicecall.parse(text):
            return False
        self.configure()
        with self.lock:
            return self.call.message(sender, text)

    def ack_sent(self, to):
        with self.lock:
            if to.upper() == self.call.peer:
                self.call.ack_sent()

    # ---- what the station asks ----
    def state(self):
        return self.call.state

    def params(self):
        """The call's radio settings, or None when there is no call."""
        with self.lock:
            return None if self.call.state == voicecall.IDLE else self.call.params

    def talked(self):
        with self.lock:
            self.call.talked()

    # ---- the radio loop ----
    def _transmit(self, payload, power=None):
        with self.st.lock:
            vc = self.st.cfg["voice"]
            chip = min(vc["power_dbm"] if power is None else power, self.st.chip_dbm())
        p = self.call.params
        self.st.radio.transmit(payload, chip, sf=p.sf, freq_mhz=p.mhz)

    def voice_rx(self, raw, rssi, snr, crc_good):
        """A packet on the voice channel while we are in a call."""
        with self.lock:
            c = self.call
            if c.state != voicecall.IN_CALL:
                return
            ec = voicefec.unpack(raw)
            if ec is None and (not crc_good or len(raw) < 3):
                return
            kind = voicelink.K_VOICE if ec else raw[0] >> 4
            if kind in (voicelink.K_HELLO, voicelink.K_BYE):
                who = raw[3:].decode("ascii", "replace").upper()
                if who == c.peer:
                    c.voice_heard()
                    if kind == voicelink.K_BYE:
                        c.bye(who)
                    elif kind == voicelink.K_HELLO and self.clock() - self.said_hello > 1.0 and self.answered < HELLO_ANSWERS:
                        self.answered += 1
                        self.hello_due = True
            elif kind == voicelink.K_RESULT:
                got = voicelink.unpack_result(raw)
                if got and got["call"].upper() == c.peer:
                    c.voice_heard()
                    got["margin"] = round(voicelink.margin(got, c.params.sf))
                    self.report = got
            elif kind == voicelink.K_CFG and len(raw) >= 6:
                if raw[6:].decode("ascii", "replace").upper() == c.peer:
                    c.voice_heard()
                    self.rx = self._new_rx(raw[5], raw[4])
                    self.report = None
            elif kind == voicelink.K_VOICE and crc_good:
                self._speech(raw, ec, rssi, snr)
            elif kind == voicelink.K_END and self.rx and len(raw) >= 5:
                self._finish_rx(raw[3] | raw[4] << 8)

    def _new_rx(self, mode, flags=0x40):
        return {"mode": mode, "slow": bool(flags & 0x40), "backup": bool(flags & 0x80), "seqs": {},
                "data": voicelink.SlowData(), "last": self.clock()}

    def _speech(self, raw, ec, rssi, snr):
        mode = 4 if ec else raw[0] & 15
        if mode != 4 and mode not in voice.MODES:
            return
        if not self.rx:                                     # its first packet was lost
            self.rx = self._new_rx(mode)
        rx = self.rx
        seq = ec["seq"] if ec else raw[1] | raw[2] << 8
        rx["last"] = self.clock()
        if rx["slow"]:
            if ec:
                rx["data"].put(seq, ec["slow"])
            else:
                size, count, _ = voice.MODES[mode]
                at = 3 + size * count + (14 if rx["backup"] else 0)
                if len(raw) >= at + 2:
                    rx["data"].put(seq, raw[at:at + 2])
        data = rx["data"]
        if data.talker and data.talker != self.call.peer:
            return                                          # somebody else on the channel
        rx["seqs"][seq] = (rssi, snr)
        self.heard_them = (rssi, snr)
        self.peer_position = data.position or self.peer_position
        self.heard_us = data.heard_us or self.heard_us
        self.call.voice_heard()

    def _finish_rx(self, total):
        rx, self.rx = self.rx, None
        seqs = rx["seqs"]
        if not seqs:
            return
        total = max(total, max(seqs) + 1)
        rssi = [v[0] for v in seqs.values()]
        snr = [v[1] for v in seqs.values()]
        self.report_due = voicelink.pack_result(rx["mode"], seqs, total, sum(rssi) / len(rssi), min(rssi),
                                                sum(snr) / len(snr), self.call.me)
        self.report_at = self.clock() + 0.08

    def tick(self):
        now = self.clock()
        self.configure()
        with self.lock:
            self.call.tick()
            actions = self.call.take()
        for name, peer, text, tag in actions:
            self._do(name, peer, text, tag)
        for tag, item in list(self.sent):
            if item["state"] in ("acked", "rejected", "failed"):
                self.sent.remove((tag, item))
                with self.lock:
                    (self.call.acked if item["state"] == "acked" else self.call.send_failed)(tag)
        if self.st.radio is None or self.st.radio_dirty:
            return
        if self.byes and now >= self.next_bye:
            self.byes -= 1
            self.next_bye = now + 0.3
            self._transmit(voicelink.bye(self.call.me))
        with self.lock:
            in_call = self.call.state == voicecall.IN_CALL
            if self.rx and now - self.rx["last"] > SILENCE_S:
                self._finish_rx(0)
            report = self.report_due if in_call and now >= self.report_at else None
            if report:
                self.report_due = None
        if report:
            self._transmit(report, power=10)
        elif in_call and not self.rx and (self.hello_due or (not self.call.peer_heard and now >= self.next_hello)):
            # say hello until they are heard, and answer theirs: they may not have heard ours
            self.hello_due = False
            self.next_hello = now + 1.5 + random.random()
            self.said_hello = self.clock()
            self._transmit(voicelink.hello(self.call.me))

    def _do(self, name, peer, text, tag):
        messenger = self.st.messenger
        if name == "message":
            if tag in ("cancel", "decline"):                # stop retrying what it replaces
                for old in [x for x in self.sent if x[1]["to"] == peer and x[0] in ("request", "accept")]:
                    messenger.drop_control(old[1])
                    self.sent.remove(old)
            self.sent.append((tag, messenger.send_control(peer, text)))
        elif name == "ring" and self.st.cfg["voice"]["ring"]:
            self._stop_ring()
            self.ringer = Ringer(self.st.cfg["voice"]["device"])
        elif name == "stop_ring":
            self._stop_ring()
        elif name == "voice_on":
            self.next_hello = 0.0
            self.st.voice_channel_changed()
        elif name == "voice_off":
            talker = self.st.talker
            if talker:
                talker.release()
            with self.lock:
                self.rx, self.report_due = None, None
            self.st.voice_channel_changed()
        elif name == "bye":
            self.byes, self.next_bye = 3, 0.0

    def _stop_ring(self):
        if self.ringer:
            self.ringer.stop()
            self.ringer = None

    def stop(self):
        self._stop_ring()

    # ---- for the page ----
    def status(self, here):
        with self.lock:
            c = self.call
            out = {"state": c.state, "peer": c.peer, "reason": c.reason, "left_s": c.seconds_left(),
                   "freq_mhz": c.params.mhz, "sf": c.params.sf, "mode": c.params.mode, "peer_heard": c.peer_heard,
                   "report": self.report, "receiving": bool(self.rx)}
            if here and self.peer_position:
                out["distance_km"] = round(aprs.distance_km(here[0], here[1], *self.peer_position), 1)
                out["bearing"] = round(aprs.bearing_deg(here[0], here[1], *self.peer_position))
            if self.heard_us:
                out["heard_us_rssi"] = self.heard_us[0]
        return out


def voice_call_sign(call):
    base, _, ssid = call.partition("-")
    return 3 <= len(base) <= 6 and base.isalnum() and any(c.isdigit() for c in base) and (not ssid or ssid.isdigit()) and len(call) <= 9
