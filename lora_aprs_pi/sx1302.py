"""SX1302 concentrator driver (RAK2287 and similar) for the station.

The SX1302 is not driven from Python: Semtech's HAL does the work in a small
C program, concentrator/lora_conc, which this driver starts and talks to over
its stdin/stdout (the protocol is described at the top of lora_conc.c).

What the station gets is the same as from the SX126x driver - begin, start_rx,
poll, transmit, close - with one difference: every 125 kHz channel of the
SX1302 demodulates SF5 to SF12 at the same time, so poll() also says which SF
(and channel) each packet came in on. The station's SF setting is then only
the SF it transmits on.

Channel plan: radio 0 is tuned IF_OFFSET_HZ above the LoRa APRS frequency, so
the main channel sits off the radio's centre (away from its DC point). Extra
channels (radio.rx_extra_mhz) must be within about 0.7 MHz of that centre.
With a bandwidth other than 125 kHz the multi-SF channels can't be used, and
the single-SF "LoRa service" channel listens on the set SF and bandwidth only.
"""

import logging
import os
import queue
import subprocess
import threading
import time

from .sx126x import Gpio, RadioError, airtime_s

log = logging.getLogger("sx1302")

IF_OFFSET_HZ = 200_000
MAX_IF_HZ = 800_000 - 62_500          # radio bandwidth / 2 minus half a 125 kHz channel
READY_TIMEOUT_S = 20
HELPER_NAMES = ("lora_conc",)


def helper_path():
    """Where the lora_conc program is: next to the package (a checkout or /opt/lora-aprs-pi)."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in HELPER_NAMES:
        path = os.path.join(base, "concentrator", name)
        if os.access(path, os.X_OK):
            return path
    return None


RADIO_HALF_HZ = 800_000                # an SX1250 receives 1.6 MHz around its centre


def parse_single(text):
    """'433.175,11,250,2b' -> (Hz, SF, bandwidth kHz, sync word). The sync word is optional (0x12)."""
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    if not 3 <= len(parts) <= 4:
        raise ValueError("want MHz,SF,BW[,SYNC]")
    hz = int(round(float(parts[0]) * 1e6))
    sf, bw = int(parts[1]), int(float(parts[2]))
    sync = int(parts[3], 16) if len(parts) == 4 else 0x12
    if not 5 <= sf <= 12 or bw not in (125, 250, 500) or not 0 <= sync <= 0xFF:
        raise ValueError("SF 5 to 12, bandwidth 125/250/500, sync word one byte in hex")
    return hz, sf, bw, sync


def channel_plan(settings, prof):
    """The radio centre and channels: (center_hz, [multi-SF channel Hz], std or None).

    std is (Hz, SF, bandwidth kHz, sync word) for the single-SF channel: the radio.rx_single setting
    (for example MeshCom, '433.175,11,250,2b'), or the main channel when its bandwidth isn't 125 kHz.
    The centre is placed so every channel fits in the radio's 1.6 MHz, preferring IF_OFFSET_HZ above
    the main frequency. Raises RadioError when the channels cannot all fit."""
    main = int(round(float(settings["freq_mhz"]) * 1e6))
    bw = float(settings["bw_khz"])
    extra = [int(round(float(f) * 1e6)) for f in settings.get("rx_extra_mhz") or []]
    chans, std = [], None
    if bw == 125:
        chans.append(main)
    else:
        std = (main, int(settings["sf"]), int(bw), 0x12)
    single = settings.get("rx_single")
    if single:
        if std:
            raise RadioError("the single-SF channel is already used by the main channel (its bandwidth "
                             "is not 125 kHz); clear radio.rx_single or set the bandwidth to 125 kHz")
        try:
            std = parse_single(single)
        except ValueError as exc:
            raise RadioError(f"radio.rx_single: {exc}") from None
    for f in extra:
        if f not in chans:
            chans.append(f)
    if len(chans) > 8:
        raise RadioError("the concentrator has 8 multi-SF channels; too many extra channels")

    # every channel limits the centre to f +/- (radio half-width - channel half-width)
    limits = [(f, RADIO_HALF_HZ - 62_500) for f in chans]
    if std:
        limits.append((std[0], RADIO_HALF_HZ - std[2] * 500))
    low = max(f - lim for f, lim in limits)
    high = min(f + lim for f, lim in limits)
    if low > high:
        span = max(f for f, _ in limits) - min(f for f, _ in limits)
        raise RadioError(f"the channels span {span / 1e6:.3f} MHz, more than one radio can hear "
                         "(about 1.475 MHz for 125 kHz channels, less with a 250 or 500 kHz one)")
    center = main + int(prof.get("if_offset_hz", IF_OFFSET_HZ))
    center = min(max(center, low), high)
    return center, chans, std


def lut_arg(prof):
    return ",".join(":".join(str(v) for v in row) for row in prof["tx_lut"])


class SX1302:
    def __init__(self, prof, gpio=None):
        self.p = prof
        self.gpio = gpio
        self.proc = None
        self.settings = None
        self.rx = queue.Queue(maxsize=200)
        self.replies = queue.Queue()
        self.last_err = None
        self.stderr_tail = []
        self.eui = None
        self._threads = []

    # ---- set-up ----

    def reset(self):
        """Pulse the concentrator's reset line (RAK Pi HAT: GPIO 17, active high)."""
        if self.gpio is None:
            self.gpio = Gpio()
        g, rst, pwr = self.gpio, self.p.get("reset", -1), self.p.get("power_en", -1)
        if pwr >= 0:
            g.output(pwr, 1)
            time.sleep(0.1)
        if rst >= 0:
            g.output(rst, 0)
            time.sleep(0.1)
            g.write(rst, 1)
            time.sleep(0.1)
            g.write(rst, 0)
            time.sleep(0.1)

    def _args(self, s):
        center, chans, std = channel_plan(s, self.p)
        args = ["--spi", f"/dev/spidev{self.p.get('spi_bus', 0)}.{self.p.get('spi_dev', 0)}",
                "--radio", self.p.get("radio", "sx1250"),
                "--single-input", "1" if self.p.get("single_input", True) else "0",
                "--center", str(center), "--rssi-offset", str(self.p.get("rssi_offset", -207.0)),
                "--sf-min", str(self.p.get("sf_min", 5)), "--sf-max", str(self.p.get("sf_max", 12)),
                "--lut", lut_arg(self.p),
                "--tx-min", str(self.p["tx_min_hz"]), "--tx-max", str(self.p["tx_max_hz"])]
        for c in chans:
            args += ["--chan", str(c)]
        if std:
            args += ["--std", "%d,%d,%d,%x" % std]
        return args, center, chans, std

    def begin(self, settings):
        exe = self.p.get("helper") or helper_path()
        if not exe:
            raise RadioError("the concentrator program isn't built: run  make -C concentrator  "
                             "(or reinstall with  sudo CONCENTRATOR=1 ./install.sh)")
        self.settings = dict(settings)
        main = int(round(float(settings["freq_mhz"]) * 1e6))
        if not self.p["tx_min_hz"] <= main <= self.p["tx_max_hz"]:
            raise RadioError(f"this board works from {self.p['tx_min_hz'] / 1e6:.3f} to "
                             f"{self.p['tx_max_hz'] / 1e6:.3f} MHz")
        args, center, chans, std = self._args(settings)
        self.rx, self.replies, self.last_err, self.stderr_tail = queue.Queue(maxsize=200), queue.Queue(), None, []
        self.reset()
        log.info("starting %s %s", exe, " ".join(args))
        self.proc = subprocess.Popen([exe] + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1)
        self._threads = [threading.Thread(target=self._read_out, daemon=True, name="conc-out"),
                         threading.Thread(target=self._read_err, daemon=True, name="conc-err")]
        for t in self._threads:
            t.start()
        try:
            kind, rest = self.replies.get(timeout=READY_TIMEOUT_S)
        except queue.Empty:
            self.close()
            raise RadioError("the concentrator did not start in time" + self._why())
        if kind != "READY":
            self.close()
            raise RadioError(f"the concentrator did not start: {rest}" + self._why())
        self.eui = rest.strip()
        what = ", ".join(f"{c / 1e6:.4f}" for c in chans)
        if chans:
            log.info("concentrator %s ready: SF%d-SF%d on %s MHz (radio centre %.4f MHz)", self.eui,
                     self.p.get("sf_min", 5), self.p.get("sf_max", 12), what, center / 1e6)
        if std:
            log.info("single-SF channel: %.4f MHz SF%d %d kHz, sync word 0x%02X",
                     std[0] / 1e6, std[1], std[2], std[3])

    def configure(self, settings):
        """New settings: the concentrator is restarted with the new channel plan."""
        self.close()
        self.begin(settings)

    def start_rx(self):
        pass                                     # the concentrator always listens, except while sending

    # ---- the helper's output ----

    def _read_out(self):
        proc = self.proc
        for line in proc.stdout:
            kind, _, rest = line.strip().partition(" ")
            if kind == "RX":
                got = self._parse_rx(rest)
                if got:
                    try:
                        self.rx.put_nowait(got)
                    except queue.Full:
                        log.warning("receive queue full; a packet was dropped")
            elif kind in ("READY", "TXDONE", "TXERR"):
                self.replies.put((kind, rest))
            elif kind == "ERR":
                self.last_err = rest
                self.replies.put((kind, rest))
                log.error("concentrator: %s", rest)

    def _read_err(self):
        for line in self.proc.stderr:
            line = line.rstrip()
            if line:
                self.stderr_tail = (self.stderr_tail + [line])[-8:]
                log.debug("hal: %s", line)

    def _why(self):
        tail = [t for t in self.stderr_tail if "ERROR" in t] or self.stderr_tail[-2:]
        return (" (" + "; ".join(tail) + ")") if tail else ""

    @staticmethod
    def _parse_rx(rest):
        f = rest.split()
        if len(f) != 12:
            return None
        freq, ifc, sf, bw, cr, crc, rssic, rssis, snr, fo, count, hexdata = f
        meta = {"freq_mhz": int(freq) / 1e6, "if_chain": int(ifc), "sf": int(sf), "bw_khz": int(bw),
                "cr": int(cr), "rssi_signal": float(rssis), "count_us": int(count)}
        payload = None if crc == "bad" or hexdata == "-" else bytes.fromhex(hexdata)
        return (payload, float(rssic), float(snr), int(fo), meta)

    # ---- the station's calls ----

    def poll(self):
        """None, or (payload or None on CRC error, RSSI, SNR, frequency offset Hz, details).
        details: {'sf', 'bw_khz', 'cr', 'freq_mhz', 'if_chain', 'rssi_signal', 'count_us'}."""
        try:
            return self.rx.get_nowait()
        except queue.Empty:
            pass
        if self.proc is None or self.proc.poll() is not None:
            raise RadioError("the concentrator program stopped" +
                             (f": {self.last_err}" if self.last_err else self._why()))
        return None

    def rssi_now(self):
        return None                              # the SX1302 has no idle-channel reading

    def transmit(self, payload, chip_dbm=None, sf=None):
        """Send one packet on the main frequency; returns seconds on air. sf: send on this SF
        instead of the setting (the digipeater repeats on the SF a packet was heard on).
        The concentrator doesn't listen while it sends, as with any half-duplex radio."""
        if not 0 < len(payload) <= 255:
            raise RadioError("packet must be 1 to 255 bytes")
        s = self.settings
        power = s["chip_dbm"] if chip_dbm is None else min(chip_dbm, s["chip_dbm"])
        freq = int(round(float(s["freq_mhz"]) * 1e6))
        sf = int(sf or s["sf"])
        expect = airtime_s(len(payload), sf, float(s["bw_khz"]), int(s["cr"]), int(s["preamble"]))
        while not self.replies.empty():          # a late reply from a timed-out send
            self.replies.get_nowait()
        line = "TX %d %d %d %d %d %d %s\n" % (freq, sf, int(float(s["bw_khz"])), int(s["cr"]),
                                             int(power), int(s["preamble"]), bytes(payload).hex().upper())
        try:
            self.proc.stdin.write(line)
            self.proc.stdin.flush()
        except (OSError, AttributeError) as exc:
            raise RadioError(f"the concentrator program isn't running ({exc})") from exc
        try:
            kind, rest = self.replies.get(timeout=expect * 1.5 + 5)
        except queue.Empty:
            raise RadioError("transmit did not finish; the concentrator didn't answer") from None
        if kind != "TXDONE":
            raise RadioError(f"transmit failed: {rest}")
        ms = rest.split()[0] if rest else None
        return int(ms) / 1000.0 if ms and ms.isdigit() else expect

    def close(self):
        proc, self.proc = self.proc, None
        if proc:
            try:
                if proc.poll() is None:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
        if self.gpio:
            self.gpio.close()
            self.gpio = None
