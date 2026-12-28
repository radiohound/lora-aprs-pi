"""Station settings: defaults, checking, and saving to a JSON file."""

import copy
import json
import math
import os
import re

from . import hardware, voicecall
from .sx126x import RadioError
from .sx1302 import MIN_SPACING_HZ, channel_plan, extra_range_mhz

MAX_EXTRA = 7

DEFAULT_PATH = "/etc/lora-aprs-pi/config.json"

DEFAULTS = {
    "station": {
        "callsign": "N0CALL",
    },
    "beacon": {
        "enabled": False,
        "interval_min": 30,
        "latitude": None,
        "longitude": None,
        "altitude_ft": None,
        "use_gps": False,
        "symbol": "/-",
        "comment": "LoRa APRS Pi",
        "comment_every": 1,           # the comment goes with every Nth beacon (1 = every one)
        "status_text": "",            # a status message (">text"), empty = none
        "status_every_h": 6,          # sent after start-up, then this many hours apart
        "path": "WIDE1-1",
        "format": "standard",         # standard | lacf3 (the experimental LACF 3 draft) for our own packets
        "smart_beaconing": False,     # for a moving tracker: rate from GPS speed, extra beacon on turns
        "auto_reduce_power": False,   # lower beacon power while a LACF 3 digipeater reports a strong signal
        "sb_slow_min": 30,            # stopped or slow: one beacon this many minutes apart
        "sb_fast_s": 60,              # at the high speed or faster: this many seconds apart
        "sb_low_mph": 3,
        "sb_high_mph": 60,
        "sb_turn_min_deg": 25,        # a turn of at least this many degrees ...
        "sb_turn_slope": 255,         # ... plus this / speed in mph (looser when slow)
        "sb_turn_time_s": 15,         # never two beacons closer than this
        "sb_heard_retry": False,      # Smart Beaconing: one more beacon soon when no digipeater repeated the last one
        "sb_airtime_limits": False,   # Smart Beaconing: hold the fast rate and the gap to multiples of the packet's air time
    },
    "radio": {
        "listen_first": False,        # listen before talk (SX126x boards only; a concentrator cannot)
        "profile": hardware.DEFAULT_PROFILE,
        "freq_mhz": 433.775,
        "sf": 12,
        "bw_khz": 125,
        "cr": 5,
        "power_dbm": 20,              # at the antenna, approximate
        "rx_extra_mhz": [],           # old way: always on; moved into rx_channels when settings are checked
        # concentrator only: channels 2 to 8, each a frequency and an on/off switch (SF5-SF12 each)
        # Channels 2 and 3 are suggestions, 200 kHz either side of 433.775, and start unticked.
        "rx_channels": [{"mhz": 433.575, "on": False}, {"mhz": 433.375, "on": False}]
                       + [{"mhz": None, "on": False} for _ in range(5)],
        "custom": {k: hardware.PROFILES["custom"][k] for k in hardware.CUSTOM_KEYS},
    },
    "digi": {
        "mode": "off",                # off | fill-in | wide
        "timing": "standard",         # standard: repeat after 0.5 to 2 s | late | early: scaled to air time (see README)
    },
    "igate": {
        "enabled": False,
        "server": "rotate.aprs2.net",
        "port": 14580,
        "passcode": "",               # empty = worked out from the callsign
    },
    "mqtt": {
        "enabled": False,             # pre-filled for the LoRa APRS collector map; off until ticked
        "server": "mqtt.lora-aprs.org",
        "port": 1884,
        "username": "igate",          # the collector's shared, public login
        "password": "lora-aprs",
        "topic": "lora-aprs",
    },
    "voice": {                        # LoRa Voice (a headset on the Pi), set on the page's Voice tab
        "play": False,
        "parrot": False,              # answer by itself, record, and send each transmission back
        "record": False,              # keep a record of our own tests (the end away from the parrot)
        "parrot_calls": "",           # who it answers, without SSIDs; empty = our own callsign
        "parrot_delay_s": 4,
        "freq_mhz": 433.200,          # the voice channel; the concentrator listens there while voice is on
        "device": "auto",             # the first USB sound card, or an ALSA name such as plughw:CARD=III
        "mode": "2400ec",             # what we send: 3200 | 2400 | 2400ec | 1600 | neural | neural-ec (both Pi to Pi)
        "sf": 7,                      # 5 to 8
        "mic_gain": "normal",         # low | normal | high
        "volume": 100,                # headset, percent
        "ring": True,                 # beeps in the headset when called
        "auto_answer": False,         # answer by itself, only calls from our own callsign
        "power_dbm": 10,              # from the radio chip, never above the station's own power
    },
    "ble": {
        "enabled": False,             # Bluetooth LE TNC for a phone APRS app (needs the Pi's Bluetooth or a USB adapter)
        "tx": "messages",             # what the phone may have sent on the air: off | messages | any (from our call sign)
    },
    "gps": {
        "device": "",                 # e.g. /dev/ttyACM0 or /dev/serial0; empty = no GPS
        "baud": 9600,
    },
    "web": {
        "password": "",               # empty = anyone on the network can change settings
    },
    "wifi": {
        "hotspot_ssid": "LoRa-APRS-Pi",
        "hotspot_password": "loraaprs",
    },
}

STATUS_MAX = 62                   # the APRS limit for a status message without a timestamp

# Fixed for LoRa APRS; not offered in the web page.
SYNC_WORD = 0x12
PREAMBLE = 8

SYMBOLS = {
    "/-": "House", "/>": "Car", "/[": "Person / hiker", "/O": "Balloon",
    "/#": "Digipeater", "L#": "Digipeater (LoRa)", "L&": "iGate (LoRa)", "/y": "Yagi antenna at house",
    "/b": "Bicycle", "/k": "Truck", "/;": "Campground", "/r": "Antenna", "/_": "Weather station",
}

CALL_RE = re.compile(r"^[A-Z0-9]{3,6}(-[1-9][0-9]?)?$")
PATH_RE = re.compile(r"^$|^[A-Z0-9]{1,6}(-[0-9]{1,2})?(,[A-Z0-9]{1,6}(-[0-9]{1,2})?){0,7}$")


def _wide_ok(path):
    """WIDEn-N must have 1 <= N <= n <= 7 (the APRS rule)."""
    for hop in filter(None, path.split(",")):
        m = re.match(r"^WIDE(\d)-(\d+)$", hop)
        if m and not 1 <= int(m.group(2)) <= int(m.group(1)) <= 7:
            return False
    return True


def _merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        elif key in base:
            base[key] = value
    return base


def load(path):
    cfg = copy.deepcopy(DEFAULTS)
    try:
        with open(path) as f:
            saved = json.load(f)
        _merge(cfg, saved)
        _from_test_build(cfg, saved)
    except FileNotFoundError:
        pass
    if cfg["beacon"]["format"] not in ("standard", "lacf3"):
        cfg["beacon"]["format"] = "standard"      # a setting from an earlier test version: never sends LACF unasked
    return cfg


def _from_test_build(cfg, saved):
    """A file from the 2026-11 test build (it has digi.timing late or early but not the switches added since) keeps what that
    build always did: listen before talk, and the air-time limits of Smart Beaconing."""
    part = lambda name: saved.get(name) if isinstance(saved.get(name), dict) else {}
    if part("digi").get("timing") not in ("early", "late"):
        return
    if "listen_first" not in part("radio"):
        cfg["radio"]["listen_first"] = True
    if "sb_airtime_limits" not in part("beacon"):
        cfg["beacon"]["sb_airtime_limits"] = True


def save(path, cfg):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())      # the data is on the card before the rename: a power cut then leaves the old or the new file, never an empty one
    os.chmod(tmp, 0o600)          # it holds the WiFi and settings passwords
    os.replace(tmp, path)
    try:
        dirfd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dirfd)       # and the rename itself
        finally:
            os.close(dirfd)
    except OSError:
        pass


def update(cfg, changes):
    """A copy of cfg with the web page's changes merged in, and a dict of problems."""
    new = _merge(copy.deepcopy(cfg), changes)
    return new, check(new)


def _check_extra_channels(rd, errs):
    """radio.rx_channels: channels 2 to 8, each {"mhz", "on"}. Only a concentrator uses them, so
    with another board a bad row never stops a save. radio.rx_extra_mhz, the old always-on list
    (also "433.9, 434.1" typed by hand), is moved into the rows when they are all empty."""
    prof = hardware.PROFILES.get(str(rd["profile"]), {})
    used = hardware.is_concentrator(prof)
    rows = rd.get("rx_channels")
    rows = list(rows) if isinstance(rows, list) else []
    rows = (rows + [{}] * MAX_EXTRA)[:MAX_EXTRA]
    old = rd.get("rx_extra_mhz") or []
    if isinstance(old, str):
        old = [x for x in old.replace(";", ",").split(",") if x.strip()]
    rd["rx_extra_mhz"] = []
    bad = False
    if not isinstance(old, list) or len(old) > MAX_EXTRA:
        old, bad = [], True
        if used:
            errs["radio.rx_extra_mhz"] = f"radio.rx_extra_mhz: up to {MAX_EXTRA} frequencies in MHz"
    if old and not any(isinstance(r, dict) and r.get("on") for r in rows):
        rows = [{"mhz": x, "on": True} for x in old] + [{}] * (MAX_EXTRA - len(old))
    out, on = [], {}
    for i, row in enumerate(rows):
        key = f"radio.rx_channels.{i}"
        row = row if isinstance(row, dict) else {}
        enabled, raw = row.get("on") in (True, "true", "on", 1), row.get("mhz")
        mhz = None
        if raw not in (None, ""):
            try:
                mhz = round(float(raw), 4)
                if not math.isfinite(mhz):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                mhz = None
                if used:
                    errs[key] = f"Channel {i + 2}: not a frequency in MHz"
                enabled = False
        elif enabled:
            if used:
                errs[key] = f"Channel {i + 2}: enter a frequency, or turn it off"
            enabled = False
        out.append({"mhz": mhz, "on": enabled})
        if enabled:
            on[i] = mhz
    rd["rx_channels"] = out
    if not used or bad or any(k in errs for k in ("radio.freq_mhz", "radio.sf", "radio.bw_khz")):
        return
    main = round(float(rd["freq_mhz"]), 4)
    low, high = extra_range_mhz(main, prof)
    if float(rd["bw_khz"]) == 125:
        for i, f in on.items():
            key = f"radio.rx_channels.{i}"
            if not low <= f <= high:
                errs[key] = f"Channel {i + 2}: {f:g} MHz is out of reach; with channel 1 at {main:g} MHz, use {low:.4f} to {high:.4f}"
                continue
            earlier = [(1, main)] + [(j + 2, g) for j, g in on.items() if j < i]
            for num, g in earlier:
                gap = abs(g - f) * 1e6
                if gap < 1:
                    errs[key] = f"Channel {i + 2}: the same frequency as channel {num}"
                elif gap < MIN_SPACING_HZ - 1:
                    errs[key] = (f"Channel {i + 2}: only {gap / 1000:g} kHz from channel {num}; "
                                 f"channels are {MIN_SPACING_HZ // 1000} kHz wide and would overlap")
                else:
                    continue
                break
    if not any(k.startswith("radio.rx_channels") for k in errs):
        try:
            channel_plan(dict(rd, rx_extra_mhz=list(on.values())), prof)   # the driver's own rule
        except RadioError as exc:
            errs["radio.rx_channels"] = f"radio.rx_channels: {exc}"


def channel_number(rd, freq_mhz):
    """Which listening channel (1 = the main frequency, 2 to 8 = the extra rows) a packet
    heard on freq_mhz came in on; None when it matches none."""
    f = round(float(freq_mhz), 4)
    if abs(f - round(float(rd["freq_mhz"]), 4)) < 1e-6:
        return 1
    if float(rd["bw_khz"]) != 125:                   # only the main channel is used
        return None
    for i, row in enumerate(rd.get("rx_channels") or []):
        if row.get("on") and row.get("mhz") is not None and abs(row["mhz"] - f) < 1e-6:
            return i + 2
    return None


def check(cfg):
    """Problems with the settings, as {field: message}. Empty when all is well."""
    errs = {}
    st, bc, rd, gp, wf = cfg["station"], cfg["beacon"], cfg["radio"], cfg["gps"], cfg["wifi"]

    st["callsign"] = str(st["callsign"]).strip().upper()
    if not CALL_RE.match(st["callsign"]):
        errs["station.callsign"] = "Callsign like K6ATV or K6ATV-12"

    try:
        bc["interval_min"] = int(bc["interval_min"])
        if not 1 <= bc["interval_min"] <= 1440:
            raise ValueError
    except (TypeError, ValueError):
        errs["beacon.interval_min"] = "Minutes between beacons, 1 to 1440"

    for key, limit in (("latitude", 90), ("longitude", 180)):
        val = bc[key]
        if val in ("", None):
            bc[key] = None
            continue
        try:
            bc[key] = round(float(val), 6)
            if not -limit <= bc[key] <= limit:
                raise ValueError
        except (TypeError, ValueError):
            errs["beacon." + key] = f"Decimal degrees, -{limit} to {limit}"

    if bc["altitude_ft"] in ("", None):
        bc["altitude_ft"] = None
    else:
        try:
            bc["altitude_ft"] = int(float(bc["altitude_ft"]))
        except (TypeError, ValueError):
            errs["beacon.altitude_ft"] = "Feet, or leave empty"

    bc["path"] = str(bc["path"]).strip().upper().replace(" ", "")
    if not PATH_RE.match(bc["path"]) or not _wide_ok(bc["path"]):
        errs["beacon.path"] = "Like WIDE1-1 or WIDE1-1,WIDE2-1, or empty"
    bc["smart_beaconing"] = bool(bc["smart_beaconing"])
    bc["auto_reduce_power"] = bool(bc["auto_reduce_power"])
    bc["sb_heard_retry"] = bool(bc["sb_heard_retry"])
    bc["sb_airtime_limits"] = bool(bc["sb_airtime_limits"])
    cfg["radio"]["listen_first"] = bool(cfg["radio"]["listen_first"])
    if bc["format"] not in ("standard", "lacf3"):
        bc["format"] = "standard"                 # a file from an earlier test version: never an error, never sends LACF unasked
    for key, lo, hi, msg in (("sb_slow_min", 1, 120, "Minutes, 1 to 120"), ("sb_fast_s", 10, 600, "Seconds, 10 to 600"),
                             ("sb_low_mph", 1, 30, "mph, 1 to 30"), ("sb_high_mph", 5, 200, "mph, 5 to 200"),
                             ("sb_turn_min_deg", 5, 90, "Degrees, 5 to 90"), ("sb_turn_slope", 0, 1000, "0 to 1000"),
                             ("sb_turn_time_s", 5, 300, "Seconds, 5 to 300")):
        try:
            bc[key] = int(float(bc[key]))
            if not lo <= bc[key] <= hi:
                raise ValueError
        except (TypeError, ValueError):
            errs["beacon." + key] = msg
    if "beacon.sb_low_mph" not in errs and "beacon.sb_high_mph" not in errs and bc["sb_high_mph"] <= bc["sb_low_mph"]:
        errs["beacon.sb_high_mph"] = "Higher than the low speed"
    if bc["smart_beaconing"] and not bc["use_gps"]:
        errs["beacon.smart_beaconing"] = "Needs the GPS position (tick Use the GPS position)"
    if len(str(bc["symbol"])) != 2:
        errs["beacon.symbol"] = "Two characters: table and symbol"
    bc["comment"] = str(bc["comment"])[:80]
    try:
        bc["comment_every"] = int(bc["comment_every"])
        if not 1 <= bc["comment_every"] <= 50:
            raise ValueError
    except (TypeError, ValueError):
        errs["beacon.comment_every"] = "A number from 1 (every beacon) to 50"
    # APRS status text: at most 62 characters, and | and ~ are not allowed in it
    bc["status_text"] = " ".join(str(bc["status_text"]).split())
    if len(bc["status_text"]) > STATUS_MAX or any(c in bc["status_text"] for c in "|~") \
            or not bc["status_text"].isascii() or not bc["status_text"].isprintable():
        errs["beacon.status_text"] = f"Up to {STATUS_MAX} plain characters, without | or ~"
    try:
        bc["status_every_h"] = int(bc["status_every_h"])
        if not 1 <= bc["status_every_h"] <= 24:
            raise ValueError
    except (TypeError, ValueError):
        errs["beacon.status_every_h"] = "Hours, 1 to 24"
    if bc["enabled"] and not bc["use_gps"] and (bc["latitude"] is None or bc["longitude"] is None):
        errs["beacon.latitude"] = "Enter a position, or use GPS"

    if rd["profile"] not in hardware.PROFILES:
        errs["radio.profile"] = "Choose your board"
    try:
        rd["freq_mhz"] = round(float(rd["freq_mhz"]), 4)
        if not (410 <= rd["freq_mhz"] <= 510 or 850 <= rd["freq_mhz"] <= 930):
            raise ValueError
    except (TypeError, ValueError):
        errs["radio.freq_mhz"] = "MHz, 410 to 510 or 850 to 930"
    concentrator = hardware.is_concentrator(hardware.PROFILES.get(str(rd["profile"]), {}))
    for key, allowed in (("sf", range(5 if concentrator else 7, 13)), ("cr", range(5, 9))):
        try:
            rd[key] = int(rd[key])
            if rd[key] not in allowed:
                raise ValueError
        except (TypeError, ValueError):
            errs["radio." + key] = ("SF5 and SF6 need the concentrator board" if key == "sf" and rd[key] in (5, 6)
                                    else "Choose a value")
    try:
        rd["bw_khz"] = float(rd["bw_khz"])
        if rd["bw_khz"] not in (62.5, 125.0, 250.0, 500.0):
            raise ValueError
        if rd["bw_khz"].is_integer():
            rd["bw_khz"] = int(rd["bw_khz"])
        elif hardware.is_concentrator(hardware.PROFILES.get(str(rd["profile"]), {})):
            errs["radio.bw_khz"] = "This board can't do 62.5 kHz: choose 125, 250 or 500"
    except (TypeError, ValueError):
        errs["radio.bw_khz"] = "Choose a bandwidth"
    _check_extra_channels(rd, errs)
    try:
        rd["power_dbm"] = int(float(rd["power_dbm"]))
    except (TypeError, ValueError):
        errs["radio.power_dbm"] = "dBm at the antenna"
    limits = {"pa_gain_db": (0, 40, "Amplifier gain, 0 to 40 dB"),
              "max_chip_dbm": (-9, 22, "Chip limit, -9 to 22 dBm"),
              "tcxo_volts": (0, 3.3, "TCXO volts, 0 (none) to 3.3"),
              "spi_bus": (0, 6, "SPI bus number"), "spi_dev": (0, 2, "SPI device number")}
    for key, val in rd["custom"].items():
        lo, hi, msg = limits.get(key, (-1, 27, "BCM GPIO 0 to 27, or -1 if not connected"))
        try:
            num = float(val) if key in ("pa_gain_db", "tcxo_volts") else int(float(val))
            if not lo <= num <= hi:
                raise ValueError
            rd["custom"][key] = num
        except (TypeError, ValueError):
            errs["radio.custom." + key] = msg

    if cfg["digi"]["mode"] not in ("off", "fill-in", "wide"):
        errs["digi.mode"] = "Choose a digipeater mode"
    if cfg["digi"]["timing"] not in ("standard", "early", "late"):
        errs["digi.timing"] = "Choose standard, early or late"
    if cfg["digi"]["mode"] != "off" and st["callsign"] == "N0CALL":
        errs["station.callsign"] = "Enter your callsign to use the digipeater"

    ig = cfg["igate"]
    ig["enabled"] = bool(ig["enabled"])
    ig["server"] = str(ig["server"]).strip()
    if not re.match(r"^[A-Za-z0-9.-]{1,253}$", ig["server"]):
        errs["igate.server"] = "A server name such as rotate.aprs2.net"
    try:
        ig["port"] = int(ig["port"])
        if not 1 <= ig["port"] <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        errs["igate.port"] = "A port number such as 14580"
    if str(ig["passcode"]).strip() == "":
        ig["passcode"] = ""
    else:
        try:
            ig["passcode"] = int(ig["passcode"])
            if not -1 <= ig["passcode"] <= 32767:
                raise ValueError
        except (TypeError, ValueError):
            errs["igate.passcode"] = "Leave empty, or a number from -1 to 32767"
    if ig["enabled"] and st["callsign"] == "N0CALL":
        errs["station.callsign"] = "Enter your callsign to use the iGate"

    mq = cfg["mqtt"]
    mq["enabled"] = bool(mq["enabled"])
    mq["server"] = str(mq["server"]).strip()
    if not re.match(r"^[A-Za-z0-9.-]{1,253}$", mq["server"]):
        errs["mqtt.server"] = "A server name such as mqtt.lora-aprs.org"
    try:
        mq["port"] = int(mq["port"])
        if not 1 <= mq["port"] <= 65535:
            raise ValueError
    except (TypeError, ValueError):
        errs["mqtt.port"] = "A port number such as 1884"
    mq["username"] = str(mq["username"]).strip()
    mq["password"] = str(mq["password"])
    mq["topic"] = str(mq["topic"]).strip().strip("/")
    if not re.match(r"^[A-Za-z0-9_-]{1,40}(/[A-Za-z0-9_-]{1,40}){0,3}$", mq["topic"]):
        errs["mqtt.topic"] = "Letters, digits, - and _, such as lora-aprs"
    if mq["enabled"] and st["callsign"] == "N0CALL":
        errs["station.callsign"] = "Enter your callsign to use MQTT"

    bl = cfg["ble"]
    bl["enabled"] = bool(bl["enabled"])
    if bl["tx"] not in ("off", "messages", "any"):
        errs["ble.tx"] = "Choose what the phone may send"
    if bl["enabled"] and st["callsign"] == "N0CALL":
        errs["station.callsign"] = "Enter your callsign to use the Bluetooth TNC"

    gp["device"] = str(gp["device"]).strip()
    if gp["device"] and not gp["device"].startswith("/dev/"):
        errs["gps.device"] = "A device such as /dev/ttyACM0, or empty"
    try:
        gp["baud"] = int(gp["baud"])
    except (TypeError, ValueError):
        errs["gps.baud"] = "Baud rate such as 9600"

    pw = str(cfg["web"]["password"])
    if pw and not (4 <= len(pw) <= 64 and pw.isascii() and pw.isprintable()):
        errs["web.password"] = "4 to 64 plain characters (letters, digits, punctuation)"
    if not 1 <= len(str(wf["hotspot_ssid"])) <= 32:
        errs["wifi.hotspot_ssid"] = "1 to 32 characters"
    if not 8 <= len(str(wf["hotspot_password"])) <= 63:
        errs["wifi.hotspot_password"] = "8 to 63 characters"
    _check_voice(cfg["voice"], errs)
    return errs


def _check_voice(vc, errs):
    for key in ("play", "ring", "auto_answer", "parrot", "record"):
        vc[key] = bool(vc[key])
    vc["parrot_calls"] = " ".join(str(vc["parrot_calls"] or "").upper().replace(",", " ").split())
    if any(not (3 <= len(c.split("-")[0]) <= 6 and c.split("-")[0].isalnum()) for c in vc["parrot_calls"].split()):
        errs["voice.parrot_calls"] = "Call signs, separated by spaces, or empty for your own"
    try:
        vc["freq_mhz"] = round(float(vc["freq_mhz"]), 3)
        if not 420.0 <= vc["freq_mhz"] <= 450.0:
            raise ValueError
    except (TypeError, ValueError):
        errs["voice.freq_mhz"] = "Choose a voice channel"
    for key, lo, hi in (("sf", 5, 8), ("power_dbm", -9, 22), ("volume", 0, 100), ("parrot_delay_s", 2, 20)):
        try:
            vc[key] = int(vc[key])
            if not lo <= vc[key] <= hi:
                raise ValueError
        except (TypeError, ValueError):
            errs["voice." + key] = f"{lo} to {hi}"
    if vc["mic_gain"] not in ("low", "normal", "high"):
        errs["voice.mic_gain"] = "low, normal or high"
    modes = ("2400ec", "neural-ec") if vc["mode"] == "auto" else (vc["mode"],)
    if "voice.sf" not in errs and not all(voicecall.keeps_up(vc["sf"], m) for m in modes):
        errs["voice.sf"] = (f"SF{vc['sf']} is too slow for this speech setting: "
                            "2400 EC, 2400 and 3200 go up to SF7, 1600 up to SF8")


def radio_settings(cfg):
    """What the radio driver needs, with the chip power worked out for the board."""
    rd = cfg["radio"]
    prof = hardware.resolve(rd)
    settings = {
        "freq_mhz": rd["freq_mhz"], "sf": rd["sf"], "bw_khz": rd["bw_khz"], "cr": rd["cr"],
        "preamble": PREAMBLE, "sync_word": SYNC_WORD,
        "chip_dbm": hardware.chip_power(rd["power_dbm"], prof),
        "rx_extra_mhz": [r["mhz"] for r in rd.get("rx_channels") or []
                         if isinstance(r, dict) and r.get("on") and r.get("mhz") is not None],
    }
    vc = cfg.get("voice") or {}
    if vc.get("play") and hardware.is_concentrator(prof):
        listen_also(settings, vc["freq_mhz"])
    return prof, settings


def listen_also(settings, mhz):
    """One more channel for the concentrator, unless it is there already."""
    have = [settings["freq_mhz"]] + settings["rx_extra_mhz"]
    if not any(abs(float(f) - mhz) < 0.001 for f in have):
        settings["rx_extra_mhz"].append(mhz)


def public(cfg):
    """Settings as shown to the web page: passwords are never sent back."""
    out = copy.deepcopy(cfg)
    out["web"]["password"] = ""
    out["web"]["password_set"] = bool(cfg["web"]["password"])
    out["wifi"]["hotspot_password"] = ""
    # The map's shared login is public on purpose (printed in the docs, pre-filled in the ESP32
    # iGate), so it is shown; any other MQTT password is kept back like the others.
    mq = cfg["mqtt"]
    public_login = (mq["username"], mq["password"]) == (DEFAULTS["mqtt"]["username"], DEFAULTS["mqtt"]["password"])
    out["mqtt"]["password_public"] = public_login
    out["mqtt"]["password_set"] = bool(mq["password"])
    if not public_login:
        out["mqtt"]["password"] = ""
    return out
