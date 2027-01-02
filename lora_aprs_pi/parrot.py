"""Parrot mode: a station left at home that answers its owner's calls, records each
transmission and sends it back. For testing range alone.

This module keeps the recordings; callctl.py hears the packets and sends the echo. Each
transmission is a .json file (the figures, and every packet as it arrived, so the audio can
be decoded again later) and a .wav file, in "recordings" next to the settings file.
"""

import csv
import io
import json
import logging
import os
import re
import shutil
import threading
import time
import wave

from . import neural, voice, voicefec

log = logging.getLogger("parrot")

NAME = re.compile(r"\d{8}-\d{6}-\d{3}_[A-Z0-9-]{3,9}\.(json|wav)")
MIN_FREE = 200 * 1024 * 1024        # nothing is ever deleted to make room: recording just stops
LISTED = 200
COLUMNS = ("kind", "time_utc", "gps_utc", "call", "failed", "speed_mph", "sent_dbm", "identical",
           "base_got", "base_rssi_avg", "base_snr", "distance_km", "bearing", "latitude", "longitude", "position_from", "freq_mhz", "sf", "mode",
           "total", "received", "lost", "broken", "repaired", "rssi_avg", "rssi_min", "snr_avg", "snr_min", "noise_dbm",
           "echo_sent", "name")


def base_calls(text, me):
    """The call signs, without their numbers, the parrot answers. Empty text: our own."""
    calls = [c.split("-")[0] for c in re.split(r"[\s,]+", (text or "").upper()) if c]
    return set(calls or [me.split("-")[0].upper()])


def period_s(mode):
    """How often the packets of a transmission leave."""
    return 0.120 if mode in (4, 6) else voice.PACKET_S


def decode(mode, packets, total, codec=voice.Codec2, table=voice.ge_table):
    """8 kHz speech for a transmission as it was heard: packets is {number: bytes}."""
    ec = mode in (voicefec.EC_MODE, voicefec.NEURAL_EC_MODE)
    clean = mode in (voice.NEURAL, voicefec.NEURAL_EC_MODE)
    c2 = voice.open_codec(voice.NEURAL if clean else 1 if ec else mode, codec)[0]
    out = []
    try:
        silent = bytes(c2.samples * 2)
        if ec:
            rx = neural.Receiver(c2) if clean else voicefec.Receiver(table())
            for seq in sorted(packets):
                u = voicefec.unpack_any(packets[seq])
                if u:
                    rx.store(u)
            rx.total = total
            for f in range(voicefec.FRAMES * max(0, total - 1)):
                frame, fade = rx.play(f)
                pcm = c2.decode(frame) if frame else silent
                out.append(voice.faded(pcm, fade) if fade else pcm)
        else:
            size, count, _ = voice.MODES[mode]
            for seq in range(total):
                raw = packets.get(seq)
                if raw is None or len(raw) < 3 + size * count:
                    out.append(silent * count)
                else:
                    out.extend(c2.decode(raw[3 + i * size:3 + (i + 1) * size]) for i in range(count))
    finally:
        c2.close()
    return b"".join(out)


def figures(heard):
    """The signal figures for [(number or None, time, rssi, snr, good CRC, bytes)]."""
    rssi = [h[2] for h in heard if h[0] is not None]
    snr = [h[3] for h in heard if h[0] is not None]
    if not rssi:
        return {"rssi_avg": None, "rssi_min": None, "snr_avg": None, "snr_min": None}
    return {"rssi_avg": round(sum(rssi) / len(rssi), 1), "rssi_min": round(min(rssi), 1),
            "snr_avg": round(sum(snr) / len(snr), 1), "snr_min": round(min(snr), 1)}


class Store:
    def __init__(self, folder, codec=voice.Codec2):
        self.folder, self.codec = folder, codec
        self.lock = threading.Lock()

    def new_name(self, call, when):
        return time.strftime("%Y%m%d-%H%M%S", time.gmtime(when)) + f"-{int(when * 1000) % 1000:03d}_{call}"

    def save(self, rec):
        """Write the figures and packets. False when the disk is too full or can't be written."""
        try:
            with self.lock:
                os.makedirs(self.folder, exist_ok=True)
                if shutil.disk_usage(self.folder).free < MIN_FREE:
                    log.warning("not recording: less than %d MB free", MIN_FREE // 1048576)
                    return False
                path = os.path.join(self.folder, rec["name"] + ".json")
                with open(path + ".tmp", "w") as f:
                    json.dump(rec, f)
                os.replace(path + ".tmp", path)
            return True
        except OSError as exc:
            log.warning("could not save the recording: %s", exc)
            return False

    def save_audio(self, name, mode, packets, total):
        """Decode to a .wav on a thread of its own, so the radio never waits."""
        t = threading.Thread(target=self._audio, args=(name, mode, packets, total), name="parrot-wav", daemon=True)
        t.start()
        return t

    def _audio(self, name, mode, packets, total):
        try:
            pcm = decode(mode, packets, total, codec=self.codec)
            path = os.path.join(self.folder, name + ".wav")
            with wave.open(path + ".tmp", "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000 if mode in (voice.NEURAL, voicefec.NEURAL_EC_MODE) else 8000)
                w.writeframes(pcm)
            os.replace(path + ".tmp", path)
        except Exception:                       # the packets are in the .json all the same
            log.exception("could not decode the recording")

    def path(self, filename):
        """The file of that name, or None."""
        if not NAME.fullmatch(filename or ""):
            return None
        path = os.path.join(self.folder, filename)
        return path if os.path.isfile(path) else None

    def _names(self):
        """The records' files, newest first."""
        try:
            return sorted((n for n in os.listdir(self.folder) if n.endswith(".json") and NAME.fullmatch(n)), reverse=True)
        except OSError:
            return []

    def count(self):
        return len(self._names())

    def list(self, limit=LISTED):
        """Newest first, without the packets."""
        out = []
        for n in self._names()[:limit]:
            try:
                with open(os.path.join(self.folder, n)) as f:
                    rec = json.load(f)
                rec.pop("packets", None)
                rec.pop("sent", None)
                rec["audio"] = os.path.isfile(os.path.join(self.folder, n[:-5] + ".wav"))
                out.append(rec)
            except (OSError, ValueError):
                log.warning("unreadable recording %s", n)
        return out

    def csv(self):
        buf = io.StringIO()
        w = csv.DictWriter(buf, COLUMNS, extrasaction="ignore")
        w.writeheader()
        for rec in reversed(self.list(limit=None)):
            row = dict(rec)
            row["lost"] = None if rec.get("received") is None else len(rec.get("lost_numbers", []))
            home = rec.get("base_heard") or {}
            row.update(base_got=home.get("got"), base_rssi_avg=home.get("rssi_avg"), base_snr=home.get("snr"))
            w.writerow(row)
        return buf.getvalue()
