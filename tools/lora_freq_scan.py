#!/usr/bin/env python3
"""Which LoRa APRS stations in North America advertise a frequency, and which one?

Reads the APRS-IS full feed for a while, keeps LoRa stations (by tocall or a
"LoRa" mention), pulls any frequency / SF written in their comment or status,
and prints a table, odd frequencies first. Also writes lora_freqs.csv.

    python3 lora_freq_scan.py                 # 30 minutes, rotate.aprs2.net:10152
    python3 lora_freq_scan.py --minutes 120 --server noam.aprs2.net
    python3 lora_freq_scan.py --files ~/devstats/raw/*.txt.gz      # saved feed samples instead

Standard library only. Read-only login (passcode -1), so it never transmits.
"""

import argparse
import csv
import gzip
import re
import socket
import time

# tocalls of LoRa APRS firmware (CA2RXU iGate/tracker, lora-aprs.info, LoRa APRS Pi, etc.)
LORA_TOCALLS = ("APLRG", "APLRT", "APLRW", "APLRF", "APLC", "APLO", "APLS", "APLT", "APLG", "APLAB",
                "APLP", "APLDG", "APLHI", "APLHM", "APLIG", "APLM")
FREQ_RE = re.compile(r"(?<![\d.])((?:4[2-5]\d|9[0-2]\d|8[6-9]\d)\.\d{2,5})(?:\s*MHz)?", re.I)
SF_RE = re.compile(r"\bSF\s?(\d{1,2})\b", re.I)
STD = 433.775
NA_BOX = (14.0, 72.0, -170.0, -50.0)          # lat min/max, lon min/max: North America


def b91(s):
    v = 0
    for ch in s:
        v = v * 91 + ord(ch) - 33
    return v


def position(info):
    """(lat, lon) from an uncompressed or compressed APRS position, or None."""
    i = 0
    if info[:1] in "/@":
        i = 8                                  # skip the timestamp
    elif info[:1] not in "!=":
        return None
    body = info[i + 1:]
    m = re.match(r"(\d{2})(\d{2}\.\d+)([NS]).(\d{3})(\d{2}\.\d+)([EW])", body)
    if m:
        lat = int(m.group(1)) + float(m.group(2)) / 60
        lon = int(m.group(4)) + float(m.group(5)) / 60
        return (-lat if m.group(3) == "S" else lat, -lon if m.group(6) == "W" else lon)
    if len(body) >= 9 and not body[0].isdigit():       # compressed: /YYYYXXXX
        try:
            return 90 - b91(body[1:5]) / 380926.0, -180 + b91(body[5:9]) / 190463.0
        except Exception:
            return None
    return None


PACKET_RE = re.compile(r"([A-Za-z0-9/-]{1,9}>[A-Za-z0-9-]{1,9}[^:]*:.*)")


def feed_lines(args):
    """Lines from saved files (plain or .gz; any timestamp before the packet is skipped) or the live feed."""
    if args.files:
        for name in args.files:
            opener = gzip.open if name.endswith(".gz") else open
            with opener(name, "rt", encoding="latin-1", errors="replace") as f:
                for line in f:
                    m = PACKET_RE.search(line)
                    if m:
                        yield m.group(1)
        return
    sock = socket.create_connection((args.server, args.port), timeout=60)
    sock.sendall(b"user N0CALL pass -1 vers lora-freq-scan 0.1\r\n")
    f = sock.makefile("r", encoding="latin-1", errors="replace")
    end = time.time() + args.minutes * 60
    while time.time() < end:
        line = f.readline()
        if not line:
            break
        yield line


def in_na(pos):
    return pos and NA_BOX[0] <= pos[0] <= NA_BOX[1] and NA_BOX[2] <= pos[1] <= NA_BOX[3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="rotate.aprs2.net")
    ap.add_argument("--port", type=int, default=10152, help="10152 = full feed")
    ap.add_argument("--minutes", type=float, default=30)
    ap.add_argument("--files", nargs="*", help="read saved feed files (.txt or .txt.gz) instead of connecting")
    args = ap.parse_args()

    seen = {}                                   # call -> details
    positions = {}                              # call -> last (lat, lon)
    lines = 0
    for line in feed_lines(args):
        lines += 1
        if line.startswith("#") or ">" not in line or ":" not in line:
            continue
        head, _, info = line.rstrip("\r\n").partition(":")
        src, _, rest = head.partition(">")
        dst = rest.split(",")[0].upper()
        pos = position(info)
        if pos:
            positions[src] = pos
        lora = dst.startswith(LORA_TOCALLS) or "lora" in info.lower()
        if not lora:
            continue
        freqs = FREQ_RE.findall(info)
        sfs = SF_RE.findall(info)
        d = seen.setdefault(src, {"call": src, "tocall": dst, "freqs": set(), "sfs": set(),
                                  "text": "", "packets": 0})
        d["packets"] += 1
        d["freqs"].update(round(float(x), 4) for x in freqs)
        d["sfs"].update(int(x) for x in sfs)
        if freqs or sfs or not d["text"]:
            d["text"] = info[:110]

    rows = []
    for call, d in seen.items():
        pos = positions.get(call)
        if not in_na(pos):
            continue
        d["lat"], d["lon"] = round(pos[0], 3), round(pos[1], 3)
        rows.append(d)
    odd = [r for r in rows if r["freqs"] and any(abs(x - STD) > 0.0005 for x in r["freqs"])]
    std = [r for r in rows if r["freqs"] and r not in odd]
    none = [r for r in rows if not r["freqs"]]

    print(f"\n{lines} lines read; {len(rows)} LoRa stations in North America")
    print(f"  advertising a frequency other than {STD}: {len(odd)}")
    print(f"  advertising {STD} only: {len(std)}")
    print(f"  no frequency in comment/status: {len(none)}\n")
    for title, group in (("OTHER FREQUENCIES", odd), (f"{STD} ONLY", std)):
        print(f"== {title} ==")
        for r in sorted(group, key=lambda r: (sorted(r["freqs"]), r["call"])):
            fq = ",".join(f"{x:.4f}" for x in sorted(r["freqs"]))
            sf = ",".join(f"SF{x}" for x in sorted(r["sfs"])) or "-"
            print(f"{r['call']:<10} {fq:<22} {sf:<10} {r['lat']:>8} {r['lon']:>9}  {r['text']}")
        print()

    with open("lora_freqs.csv", "w", newline="") as out:
        w = csv.writer(out)
        w.writerow(["call", "tocall", "freqs_mhz", "sfs", "lat", "lon", "packets", "sample_text"])
        for r in odd + std + none:
            w.writerow([r["call"], r["tocall"], " ".join(map(str, sorted(r["freqs"]))),
                        " ".join(map(str, sorted(r["sfs"]))), r["lat"], r["lon"], r["packets"], r["text"]])
    print("wrote lora_freqs.csv")


if __name__ == "__main__":
    main()
