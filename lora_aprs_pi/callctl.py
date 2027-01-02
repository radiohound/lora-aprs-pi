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

from . import aprs, parrot, voice, voicecall, voicefec, voicelink

log = logging.getLogger("call")

SILENCE_S = 1.5
FAILURES = ("No answer", "Call failed")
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
        self.sleep = time.sleep
        self.was = voicecall.IDLE       # the call's state at the last tick
        self.crc_good = True
        self.store = None               # parrot.Store, set by the station
        self.parrot = self.mine = False      # mine: we are the one being tested (voice.record)
        self.parrot_delay = 4
        self._clear()

    def _clear(self):
        self.rx, self.report, self.report_due = None, None, None
        self.heard_them = None          # (rssi, snr) of their last packet
        self.answered = 0
        self.said_hello = 0.0
        self.peer_position = self.heard_us = None
        self.echo = None                # parrot: the transmission waiting to be sent back
        self.noise_dbm = []             # parrot: idle readings on the voice channel during this call
        self.bad = []                   # damaged packets before we knew of a transmission
        self.test = None                # voice.record: our last transmission, waiting for the echo
        self.base_position = None       # as the parrot told us

    # ---- the web page ----
    def configure(self):
        with self.st.lock:
            cfg = self.st.cfg
            me, vc = cfg["station"]["callsign"], dict(cfg["voice"])
        with self.lock:
            self.call.me = me
            self.call.enabled = vc["play"] and me != "N0CALL"
            self.call.auto_accept = vc["auto_answer"]
            self.parrot, self.parrot_delay = vc["parrot"] and vc["play"], vc["parrot_delay_s"]
            self.call.parrot = parrot.base_calls(vc["parrot_calls"], me) if self.parrot else None
            self.mine = vc["record"] and vc["play"] and not self.parrot
        if self.st.voice:
            self.st.voice.muted = self.parrot          # nobody is listening there
        return vc

    @staticmethod
    def choose(mode):                       # the station replaces it, to settle "auto"
        return "2400ec" if mode == "auto" else mode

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
        params = voicecall.Params(vc["freq_mhz"], vc["sf"], voicecall.MODE_RATE.get(self.choose(vc["mode"]), 0))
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

    def broken(self, rssi, snr):
        """A packet on the voice channel too damaged to use."""
        with self.lock:
            if not (self.parrot or self.mine) or self.call.state != voicecall.IN_CALL:
                return
            item = (None, time.time(), rssi, snr, False, b"")
            if self.rx:
                self.rx["heard"].append(item)
            else:
                self.bad.append((self.clock(), item))

    def noise(self, dbm):
        with self.lock:
            if (self.parrot or self.mine) and self.call.state == voicecall.IN_CALL:
                self.noise_dbm = (self.noise_dbm + [dbm])[-300:]

    def voice_rx(self, raw, rssi, snr, crc_good):
        """A packet on the voice channel while we are in a call."""
        with self.lock:
            self.crc_good = crc_good
            c = self.call
            if c.state != voicecall.IN_CALL:
                return
            ec = voicefec.unpack_any(raw)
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
                    self._note_report(got["rssi_avg"], got["snr"])
                    if self.test:
                        self.test["base_heard"] = {k: got[k] for k in ("got", "total", "rssi_avg", "rssi_min", "snr")}
                        self.store.save(self.test)
            elif kind == voicelink.K_POS and len(raw) >= 9:
                if raw[9:].decode("ascii", "replace").upper() == c.peer:
                    c.voice_heard()
                    self.base_position = voicelink.unpack_position(raw[3:9])
                    if self.test:
                        self._place(self.test)
                        self.store.save(self.test)
            elif kind == voicelink.K_CFG and len(raw) >= 6:
                if raw[6:].decode("ascii", "replace").upper() == c.peer:
                    c.voice_heard()
                    if not (self.rx and not self.rx["seqs"]):
                        self.rx = self._new_rx(raw[5], raw[4])
                    self.report, self.echo = None, None
            elif kind == voicelink.K_VOICE and (crc_good or ((self.parrot or self.mine) and self._believable(ec))):
                self._speech(raw, ec, rssi, snr)                # testing: keeps a damaged packet 2400 EC can repair
            elif kind == voicelink.K_VOICE and (self.parrot or self.mine):
                self.broken(rssi, snr)
            elif kind == voicelink.K_END and self.rx and len(raw) >= 5:
                self._finish_rx(raw[3] | raw[4] << 8)

    def _believable(self, ec):
        """Is a damaged packet worth keeping? The pager's test (its voicesession.h)."""
        if not ec or ec["avg_dist"] > 2.0 or ec["header_fixed"] > 2:
            return False
        seqs = self.rx["seqs"] if self.rx else None
        return ec["seq"] <= (max(seqs) + 4 if seqs else 6)      # a number far ahead is a damaged one

    def _new_rx(self, mode, flags=0x40):
        now = self.clock()
        bad, self.bad = [b for t, b in self.bad if now - t < SILENCE_S], []
        return {"mode": mode, "slow": bool(flags & 0x40), "backup": bool(flags & 0x80), "seqs": {},
                "data": voicelink.SlowData(), "last": now, "began": time.time(),
                "packets": {}, "heard": bad}             # heard: parrot.figures()'s list

    def _speech(self, raw, ec, rssi, snr):
        mode = ec["mode"] if ec else raw[0] & 15
        if not ec and mode not in voice.MODES:
            return
        if not self.rx:                                     # its first packet was lost
            self.rx = self._new_rx(mode)
        rx = self.rx
        seq = ec["seq"] if ec else raw[1] | raw[2] << 8
        rx["last"] = self.clock()
        if rx["slow"] and self.crc_good:                    # a callsign or position is never taken from a damaged packet
            if ec:
                rx["data"].put(seq, ec["slow"])
            else:
                size, count, _ = voice.MODES[mode]
                at = 3 + size * count + (14 if rx["backup"] else 0)
                if len(raw) >= at + 2:
                    rx["data"].put(seq, raw[at:at + 2])
        data = rx["data"]
        ours = self.mine and data.talker == self.call.me        # our echo, when both its CFG packets were lost
        if data.talker and data.talker != self.call.peer and not ours:
            return                                          # somebody else on the channel
        rx["seqs"][seq] = (rssi, snr)
        if self.parrot or self.mine:
            good = self.crc_good
            rx["heard"].append((seq, time.time(), rssi, snr, good, bytes(raw)))
            if good or seq not in rx["packets"]:
                rx["packets"][seq] = bytes(raw)
        self.heard_them = (rssi, snr)
        if not ours:
            self.peer_position = data.position or self.peer_position
        self.heard_us = data.heard_us or self.heard_us
        if data.heard_us and not ours:
            self._note_report(*data.heard_us)
        self.call.voice_heard()

    def _note_report(self, rssi, snr):
        """The other station said how it hears us: keep it for the Stations pages."""
        if self.call.peer:
            self.st.stationlog.report(self.call.peer, rssi, snr, self.call.params.sf, 125, "call", self.st.voice_antenna_dbm())

    def _finish_rx(self, total):
        rx, self.rx = self.rx, None
        seqs = rx["seqs"]
        total = max(total, max(seqs) + 1 if seqs else 0)
        if self.parrot and total:
            self._record(rx, total)
        elif self.mine and (total or self.test):
            self._record_mine(rx, total)
        if not seqs:
            return
        rssi = [v[0] for v in seqs.values()]
        snr = [v[1] for v in seqs.values()]
        self.report_due = voicelink.pack_result(rx["mode"], seqs, total, sum(rssi) / len(rssi), min(rssi),
                                                sum(snr) / len(snr), self.call.me)
        self.report_at = self.clock() + 0.08

    # ---- recording (parrot mode, and voice.record at the other end) ----
    def _begin(self, when):
        """What every record holds."""
        p = self.call.params
        return {"name": self.store.new_name(self.call.peer, when), "time": when,
                "time_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(when)), "call": self.call.peer,
                "station": self.call.me, "freq_mhz": p.mhz, "sf": p.sf, "mode": p.mode}

    def _heard_figures(self, rec, rx, total):
        packets, noise = rx["packets"], sorted(self.noise_dbm)
        repaired = {h[0] for h in rx["heard"] if h[0] is not None and not h[4]}
        rec.update(mode={0: "3200", 1: "2400", 3: "1600", 4: "2400ec", 5: "neural", 6: "neural-ec"}.get(rx["mode"], str(rx["mode"])),
                   total=total, received=len(packets), lost_numbers=[i for i in range(total) if i not in packets],
                   broken=sum(1 for h in rx["heard"] if not h[4]), repaired=len(repaired),
                   noise_dbm=noise[len(noise) // 2] if noise else None, **parrot.figures(rx["heard"]))
        rec["packets"] = [{"seq": h[0], "time": round(h[1], 3), "rssi": h[2], "snr": h[3], "crc_good": h[4], "hex": h[5].hex()}
                          for h in rx["heard"]]

    @staticmethod
    def _distance(rec, here, there):
        rec["distance_km"] = round(aprs.distance_km(here[0], here[1], *there), 2)
        rec["bearing"] = round(aprs.bearing_deg(here[0], here[1], *there))

    def _record(self, rx, total):
        """Parrot mode: what arrived, and from where."""
        with self.st.lock:
            here = self.st._our_position()
        rec = self._begin(rx["began"])
        pos, source = rx["data"].position, "this transmission"
        if pos is None:
            pos, source = self.peer_position, "earlier in the call"
        self._heard_figures(rec, rx, total)
        rec.update(kind="parrot", base_position=list(here[:2]) if here else None, echo_sent=None)
        if pos:
            rec.update(latitude=round(pos[0], 5), longitude=round(pos[1], 5), position_from=source)
            if here:
                self._distance(rec, here, pos)
        saved = self.store.save(rec)
        packets = rx["packets"]
        if saved and packets:
            self.store.save_audio(rec["name"], rx["mode"], dict(packets), total)
        log.info("recorded %s: %d of %d packets", self.call.peer, len(packets), total)
        if packets:
            self.echo = {"at": self.clock() + self.parrot_delay, "mode": rx["mode"], "backup": rx["backup"],
                         "packets": packets, "total": total, "rec": rec if saved else None}

    def _mine(self, when):
        """A record made at the end that is being tested: where we are now."""
        rec = self._begin(when)
        gps_on, position, gps_utc, speed = self.st.gps_now()
        rec.update(kind="mine", gps_utc=gps_utc, speed_mph=speed, base_heard=None, received=None, total=None,
                   lost_numbers=[], position_from=("GPS" if gps_on else "the fixed position") if position else "no GPS fix")
        if position:
            rec.update(latitude=round(position[0], 5), longitude=round(position[1], 5))
        return rec

    def _place(self, rec):
        """The distance, from what the parrot said or else its last beacon."""
        there = self.base_position or self.st.position_of(rec["call"])
        if there and rec.get("latitude") is not None:
            rec["base_position"] = list(there)
            self._distance(rec, there, (rec["latitude"], rec["longitude"]))
            rec["bearing"] = round(aprs.bearing_deg(rec["latitude"], rec["longitude"], *there))     # towards home

    def sent_voice(self, packets, antenna_dbm):
        """The station has just sent these (a talk button's whole transmission)."""
        with self.lock:
            if not self.mine or self.call.state != voicecall.IN_CALL:
                return
            sent, speech = {}, None
            for raw in packets:
                ec = voicefec.unpack_any(raw)
                if ec:
                    sent[ec["seq"]], speech = raw.hex(), ec["mode"]
                elif len(raw) > 3 and raw[0] >> 4 == voicelink.K_VOICE:
                    sent[raw[1] | raw[2] << 8], speech = raw.hex(), raw[0] & 15
            if not sent:
                return
            rec = self._mine(time.time())
            rec.update(total=len(sent), sent=sent, sent_dbm=antenna_dbm,      # and the speech really sent, not the one the call asked for
                       mode={0: "3200", 1: "2400", 3: "1600", 4: "2400ec", 5: "neural", 6: "neural-ec"}.get(speech, rec["mode"]))
            self._place(rec)
            self.test = rec if self.store.save(rec) else None

    def _record_mine(self, rx, total):
        """What we heard back (or heard, when nothing of ours is waiting)."""
        rec, self.test = self.test, None
        if rec is None:
            rec = self._mine(rx["began"])
        total = rec["total"] or total
        self._heard_figures(rec, rx, total)
        if rec.get("sent"):
            rec["identical"] = sum(1 for seq, raw in rx["packets"].items() if rec["sent"].get(seq) == raw.hex())
        self._place(rec)
        if self.store.save(rec) and rx["packets"]:
            self.store.save_audio(rec["name"], rx["mode"], dict(rx["packets"]), total)
        log.info("recorded the echo: %d of %d packets", len(rx["packets"]), total)

    def _record_failure(self, reason):
        """A call that didn't get through says where the link stops."""
        rec = self._mine(time.time())
        rec["failed"] = reason
        self._place(rec)
        self.store.save(rec)

    def _send_echo(self):
        """The packets as they were heard, at the pace they came, lost ones left as gaps. The CFG
        packet (sent twice: without it the echo is taken for somebody else's) doesn't announce
        slow data, whose bytes still name the caller."""
        e, self.echo = self.echo, None
        me = self.call.me.encode("ascii", "replace")[:9]
        mode, period, total = e["mode"], parrot.period_s(e["mode"]), e["total"]
        cfg = bytes([voicelink.K_CFG << 4 | mode, 0, 0, self.call.params.sf, 0x80 if e["backup"] else 0, mode]) + me
        with self.st.lock:
            here = self.st._our_position()
        if here:
            self._transmit(bytes([voicelink.K_POS << 4, 0, 0]) + voicelink.pack_position(here[:2]) + me)
        for _ in range(2):
            self._transmit(cfg)
        start, sent = self.clock(), 0
        for seq in range(total):
            if self.call.state != voicecall.IN_CALL or self.st.stopping() or self.st.radio_dirty:
                return
            wait = start + seq * period - self.clock()
            if wait > 0:
                self.sleep(min(wait, period))
            if seq in e["packets"]:
                self._transmit(e["packets"][seq])
                sent += 1
        self._transmit(bytes([voice.K_END << 4 | mode, 0, 0, total & 255, total >> 8]) + me)
        with self.lock:
            self.call.talked()
        if e["rec"]:
            e["rec"]["echo_sent"] = sent
            self.store.save(e["rec"])
        log.info("sent back %d of %d packets", sent, total)

    def tick(self):
        now = self.clock()
        self.configure()
        with self.lock:
            before = self.call.state
            self.call.tick()
            actions = self.call.take()
            state, reason = self.call.state, self.call.reason
        if self.mine and state == voicecall.IDLE and (before != voicecall.IDLE or self.was != voicecall.IDLE) and reason in FAILURES:
            self._record_failure(reason)
        self.was = state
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
            if not in_call:
                self.echo = None
        if report:
            # the pager sends it at 10; a parrot is at the far end of a range test, so at full voice power
            self._transmit(report, power=None if self.parrot else 10)
        elif self.echo and in_call and not self.rx and now >= self.echo["at"]:
            self._send_echo()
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
            self.noise_dbm = []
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
