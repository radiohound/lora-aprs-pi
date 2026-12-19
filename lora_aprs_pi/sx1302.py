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
the main channel sits off the radio's centre (away from its DC point); it is
tuned below instead when an extra channel needs that. Extra channels
(radio.rx_extra_mhz) reach from 0.9375 MHz below to 0.9375 MHz above the main
frequency, and all channels must be within 1.475 MHz of each other.
With a bandwidth other than 125 kHz the multi-SF channels can't be used, and
the single-SF "LoRa service" channel listens on the set SF and bandwidth only;
extra channels are then left out, so every packet heard has the set bandwidth
and the digipeater never repeats one with a different bandwidth.
"""

import logging
import os
import queue
import re
import subprocess
import threading
import time

from . import hardware
from .sx126x import Gpio, RadioError, airtime_s, spi_missing

log = logging.getLogger("sx1302")

IF_OFFSET_HZ = 200_000
MAX_IF_HZ = 800_000 - 62_500          # radio bandwidth / 2 minus half a 125 kHz channel
SHORT_SF_PREAMBLE = 12                # SF5 and SF6 need at least 12 preamble symbols
MIN_SPACING_HZ = 125_000              # two channels closer than their width overlap
READY_TIMEOUT_S = 20
HAL_REPEAT_S = 60                     # the same HAL error or warning is logged this often at most
HELPER_NAMES = ("lora_conc",)


def helper_path():
    """Where the lora_conc program is: next to the package (a checkout or /opt/lora-aprs-pi)."""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for name in HELPER_NAMES:
        path = os.path.join(base, "concentrator", name)
        if os.access(path, os.X_OK):
            return path
    return None


def extra_range_mhz(freq_mhz, prof):
    """The lowest and highest extra channel that fits with this main frequency (not both at
    once: all the channels of one setup have to fit around one radio centre)."""
    main = int(round(float(freq_mhz) * 1e6))
    off = int(prof.get("if_offset_hz", IF_OFFSET_HZ))
    return (main - off - MAX_IF_HZ) / 1e6, (main + off + MAX_IF_HZ) / 1e6


def radio_center(main, freqs, prof):
    """Where to tune the radio (Hz) so every channel in freqs fits: above the main frequency
    as usual, below it only when a channel needs that. Among the places that fit, one with no
    channel on the centre (its DC point) is preferred. The usual place when nothing fits."""
    off = int(prof.get("if_offset_hz", IF_OFFSET_HZ))
    fits = [c for c in (main + off, main - off, main - off * 3 // 2)
            if all(abs(f - c) <= MAX_IF_HZ for f in freqs)]
    clear = [c for c in fits if all(abs(f - c) >= MIN_SPACING_HZ // 2 for f in freqs)]
    return (clear or fits or [main + off])[0]


def channel_plan(settings, prof):
    """The radio centre and channels for these settings: (center_hz, [multi-SF channel Hz], std or None).

    std is (Hz, SF, bandwidth kHz) for the single-SF channel, used when the bandwidth isn't 125 kHz.
    Raises RadioError when a channel can't be placed."""
    main = int(round(float(settings["freq_mhz"]) * 1e6))
    bw = float(settings["bw_khz"])
    if bw not in (125, 250, 500):
        raise RadioError(f"the concentrator can't do {bw:g} kHz bandwidth; choose 125, 250 or 500")
    extra = [int(round(float(f) * 1e6)) for f in settings.get("rx_extra_mhz") or []]
    chans, std = [], None
    if bw == 125:
        for f in [main] + extra:
            if f not in chans:
                chans.append(f)
    else:
        std = (main, int(settings["sf"]), int(bw))
    ordered = sorted(chans)
    center = radio_center(main, chans or [main], prof)
    for a, b in zip(ordered, ordered[1:]):
        if b - a < MIN_SPACING_HZ:
            raise RadioError(f"{a / 1e6:.4f} and {b / 1e6:.4f} MHz are less than "
                             f"{MIN_SPACING_HZ // 1000} kHz apart and would overlap")
    if len(chans) > 8:
        raise RadioError("the concentrator has 8 multi-SF channels; too many extra channels")
    for f in chans + ([std[0]] if std else []):
        if abs(f - center) > MAX_IF_HZ:
            low, high = extra_range_mhz(settings["freq_mhz"], prof)
            raise RadioError(f"{f / 1e6:.4f} MHz doesn't fit: with the main frequency at {main / 1e6:.4f} MHz, "
                             f"extra channels must be from {low:.4f} to {high:.4f} MHz, "
                             f"and all channels within {2 * MAX_IF_HZ / 1e6:g} MHz of each other")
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
        self._hal_logged = {}
        self.eui = None
        self._threads = []

    # ---- set-up ----

    def reset(self):
        """Pulse the concentrator's reset line (active high; which GPIO depends on the HAT)."""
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
            args += ["--std", "%d,%d,%d" % std]
        return args, center, chans, std

    def begin(self, settings):
        wrong = hardware.wrong_pi(self.p)        # before any pin is touched
        if wrong:
            raise RadioError(wrong)
        exe = self.p.get("helper") or helper_path()
        if not exe:
            raise RadioError("Gateway HATs need one more install step. On the Pi, in the lora-aprs-pi folder, run:  "
                             "sudo CONCENTRATOR=1 ./install.sh")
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
                                     stderr=subprocess.PIPE, text=True, errors="replace", bufsize=1)
        # each reader gets this run's pipe and queues, so an old one can't post into a new run's
        self._threads = [threading.Thread(target=self._read_out, daemon=True, name="conc-out",
                                          args=(self.proc, self.rx, self.replies)),
                         threading.Thread(target=self._read_err, daemon=True, name="conc-err",
                                          args=(self.proc, self.stderr_tail))]
        for t in self._threads:
            t.start()
        try:
            kind, rest = self.replies.get(timeout=READY_TIMEOUT_S)
        except queue.Empty:
            self.close()
            raise RadioError(self._no_start("it did not start in time"))
        if kind == "EOF":                        # it ended without saying why
            try:
                code = self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                code = None
            self._threads[1].join(timeout=1)     # let its last messages arrive
            self.close()
            how = "closed its output" if code is None else f"exited with code {code}"
            raise RadioError(self._no_start(f"the program {how}"))
        if kind != "READY":
            self.close()
            if rest.startswith("could not start"):       # the chip didn't answer
                raise RadioError(self._no_start(rest))
            raise RadioError(f"the concentrator did not start: {rest}" + self._why())
        self.eui = rest.strip()
        if std and settings.get("rx_extra_mhz"):
            log.warning("extra channels are not used: they need 125 kHz bandwidth")
        what = ", ".join(f"{c / 1e6:.4f}" for c in chans)
        if chans:
            log.info("concentrator %s ready: SF%d-SF%d on %s MHz (radio centre %.4f MHz)", self.eui,
                     self.p.get("sf_min", 5), self.p.get("sf_max", 12), what, center / 1e6)
        if std:
            log.info("single-SF channel: %.4f MHz SF%d %d kHz (multi-SF needs 125 kHz)",
                     std[0] / 1e6, std[1], std[2])

    def configure(self, settings):
        """New settings: the concentrator is restarted with the new channel plan."""
        self.close()
        self.begin(settings)

    def start_rx(self):
        pass                                     # the concentrator always listens, except while sending

    # ---- the helper's output ----

    def _read_out(self, proc, rx, replies):
        try:
            for line in proc.stdout:
                try:
                    self._out_line(line, rx, replies)
                except Exception:                # one bad line must not end reception
                    log.warning("unreadable line from the concentrator program: %r", line[:200], exc_info=True)
        finally:
            replies.put(("EOF", "the concentrator program stopped"))

    def _out_line(self, line, rx, replies):
        kind, _, rest = line.strip().partition(" ")
        if kind == "RX":
            got = self._parse_rx(rest)
            if got is None:
                raise ValueError("wrong number of fields")
            try:
                rx.put_nowait(got)
            except queue.Full:
                log.warning("receive queue full; a packet was dropped")
        elif kind in ("READY", "TXDONE", "TXERR"):
            replies.put((kind, rest))
        elif kind == "ERR":
            self.last_err = rest
            replies.put((kind, rest))
            log.error("concentrator: %s", rest)

    def _read_err(self, proc, tail):
        for line in proc.stderr:
            line = line.rstrip()
            if line:
                tail.append(line)
                del tail[:-8]
                self._log_hal(line)

    def _log_hal(self, line):
        """The HAL's own messages: errors and warnings go to the log, the same one not more
        than once a minute; the rest only when debugging."""
        if "ERROR" not in line and "WARNING" not in line:
            log.debug("hal: %s", line)
            return
        key, now = re.sub(r"[0-9]+", "#", line), time.monotonic()
        last, skipped = self._hal_logged.get(key, (None, 0))
        if last is not None and now - last < HAL_REPEAT_S:
            self._hal_logged[key] = (last, skipped + 1)
            return
        if len(self._hal_logged) > 200:
            self._hal_logged.clear()
        self._hal_logged[key] = (now, 0)
        log.warning("hal: %s%s", line, f" ({skipped} more like it since the last one shown)" if skipped else "")

    def _no_start(self, detail):
        """What to tell the user when the concentrator doesn't start; the details go to the log."""
        log.warning("the concentrator did not start: %s%s", detail, self._why())
        bus, dev = self.p["spi_bus"], self.p["spi_dev"]
        if not os.path.exists(f"/dev/spidev{bus}.{dev}"):
            return spi_missing(bus, dev)
        seated = "in its slot" if self.p.get("only_model") else "in its slot and the HAT is pushed all the way onto the pins"
        return (f"No answer from the gateway module. Check that the module is firmly {seated}, that you picked the "
                "right board, and that no other gateway program is running.")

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
        if crc == "bad" and hexdata != "-":
            meta["damaged"] = bytes.fromhex(hexdata)            # for the voice listener, which may repair it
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
        if not self._threads[0].is_alive():      # running, but nothing it hears would reach us
            raise RadioError("lost the output of the concentrator program" + self._why())
        return None

    measures_noise = False                       # the page then says so instead of "Measuring"

    def rssi_now(self):
        return None                              # the SX1302 has no idle-channel reading

    def transmit(self, payload, chip_dbm=None, sf=None, freq_mhz=None):
        """Send one packet on the main frequency; returns seconds on air. sf: send on this SF
        instead of the setting (the digipeater repeats on the SF a packet was heard on).
        freq_mhz: send on this frequency instead (on the channel the packet was heard on).
        The concentrator doesn't listen while it sends, as with any half-duplex radio."""
        if not 0 < len(payload) <= 255:
            raise RadioError("packet must be 1 to 255 bytes")
        s = self.settings
        power = s["chip_dbm"] if chip_dbm is None else min(chip_dbm, s["chip_dbm"])
        freq = int(round(float(freq_mhz or s["freq_mhz"]) * 1e6))
        if not self.p["tx_min_hz"] <= freq <= self.p["tx_max_hz"]:
            raise RadioError(f"{freq / 1e6:.4f} MHz is outside what this board can send on "
                             f"({self.p['tx_min_hz'] / 1e6:.3f} to {self.p['tx_max_hz'] / 1e6:.3f} MHz)")
        sf = int(sf or s["sf"])
        preamble = int(s["preamble"])
        if sf < 7:
            preamble = max(preamble, SHORT_SF_PREAMBLE)     # the chip's rule for SF5 and SF6
        expect = airtime_s(len(payload), sf, float(s["bw_khz"]), int(s["cr"]), preamble)
        while not self.replies.empty():          # a late reply from a timed-out send
            self.replies.get_nowait()
        line = "TX %d %d %d %d %d %d %s\n" % (freq, sf, int(float(s["bw_khz"])), int(s["cr"]),
                                             int(power), preamble, bytes(payload).hex().upper())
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
