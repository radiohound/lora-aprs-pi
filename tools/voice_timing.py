#!/usr/bin/env python3
"""Can this Pi's radio send voice packets on time? THIS TRANSMITS.

Sends short runs of test packets paced like LoRa Voice (SF7, 125 kHz) and reports how late
each one started. Stop the station first, start it again afterwards:

    sudo systemctl stop lora-aprs-pi
    sudo python3 tools/voice_timing.py
    sudo systemctl start lora-aprs-pi

Each packet is a plain LoRa APRS status message with your call sign, so it identifies itself.
"""

import argparse
import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, "/opt/lora-aprs-pi" if os.path.isdir("/opt/lora-aprs-pi/lora_aprs_pi") else os.path.dirname(here))

from lora_aprs_pi import config, hardware                       # noqa: E402
from lora_aprs_pi.sx126x import airtime_s                       # noqa: E402

# (name, bytes per packet, seconds of speech per packet)
RUNS = (("2400 EC", 53, 0.120), ("3200", 67, 0.160))


def test_packet(call, n, length):
    text = ("%s>APLPIK:>voice timing test %d " % (call, n)).encode()
    return (b"<\xff\x01" + text).ljust(length, b".")[:length]


def run(radio, call, settings, freq, length, period, count, clock=time.monotonic, sleep=time.sleep):
    """(seconds late at each start, seconds each send took)."""
    late, took = [], []
    start = clock() + 0.2
    for n in range(count):
        due = start + n * period
        wait = due - clock()
        if wait > 0:
            sleep(wait)
        began = clock()
        radio.transmit(test_packet(call, n, length), None, sf=7, freq_mhz=freq)
        late.append(began - due)
        took.append(clock() - began)
    return late, took


def report(name, length, period, late, took, cr):
    air = airtime_s(length, 7, 125, cr, config.PREAMBLE)
    extra = sorted(t - air for t in took)
    print("\n%s: %d packets of %d bytes, one every %d ms" % (name, len(took), length, period * 1000))
    print("  on the air %.0f ms, so %.0f ms to spare" % (air * 1000, (period - air) * 1000))
    print("  extra time per send: typical %.0f ms, worst %.0f ms" % (extra[len(extra) // 2] * 1000, extra[-1] * 1000))
    print("  started late by: worst %.0f ms, at the last packet %.0f ms" % (max(late) * 1000, late[-1] * 1000))
    ok = late[-1] < 0.020 and max(late) < period
    print("  KEEPS UP" if ok else "  FALLS BEHIND")
    return ok


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default="/etc/lora-aprs-pi/config.json")
    ap.add_argument("--freq", type=float, default=433.200, help="MHz (default 433.200)")
    ap.add_argument("--power", type=int, default=10, help="dBm from the radio chip (default 10)")
    ap.add_argument("--count", type=int, default=50, help="packets per run (default 50)")
    ap.add_argument("--simulate", action="store_true", help="no radio: check the script itself")
    args = ap.parse_args(argv)

    cfg = config.load(args.config)
    call = cfg["station"]["callsign"]
    if call == "N0CALL" and not args.simulate:
        sys.exit("No call sign in %s (run this with sudo). Nothing was sent." % args.config)
    if not args.simulate and os.system("systemctl is-active --quiet lora-aprs-pi") == 0:
        sys.exit("The station is running and has the radio. First:  sudo systemctl stop lora-aprs-pi")
    prof, settings = config.radio_settings(cfg)
    settings["chip_dbm"] = min(args.power, settings["chip_dbm"])
    if args.simulate:
        from lora_aprs_pi.sim_radio import SimRadio
        radio = SimRadio(prof)
    else:
        from lora_aprs_pi.sx1302 import SX1302
        if not hardware.is_concentrator(prof):
            sys.exit("This test is for a concentrator board.")
        radio = SX1302(prof)
    print("%s: transmitting on %.3f MHz, SF7, %d dBm from the chip" % (call, args.freq, settings["chip_dbm"]))
    try:
        radio.begin(settings)
        for name, length, period in RUNS:
            late, took = run(radio, call, settings, args.freq, length, period, args.count)
            report(name, length, period, late, took, settings["cr"])
            time.sleep(1)
    finally:
        radio.close()
    print("\nNow start the station again:  sudo systemctl start lora-aprs-pi")


if __name__ == "__main__":
    main()
