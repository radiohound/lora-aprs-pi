#!/usr/bin/env python3
"""Stands in for concentrator/lora_conc in the tests: same line protocol, no hardware.

It writes its arguments to $FAKE_CONC_ARGS, says READY, sends two received packets
(SF12 and SF7) and a CRC error, then answers TX commands until QUIT."""
import os
import sys

if os.environ.get("FAKE_CONC_ARGS"):
    with open(os.environ["FAKE_CONC_ARGS"], "w") as f:
        f.write(" ".join(sys.argv[1:]))
if os.environ.get("FAKE_CONC_CRASH"):                    # ends without an ERR line
    print("ERROR: something broke in the HAL", file=sys.stderr, flush=True)
    sys.exit(3)
if os.environ.get("FAKE_CONC_FAIL"):
    print("ERR could not start the concentrator", flush=True)
    sys.exit(1)
print("INFO hal chatter goes to stderr", file=sys.stderr, flush=True)
print("READY 0016C001FF10ABCD", flush=True)
if os.environ.get("FAKE_CONC_BADLINES"):                 # before the good packets
    sys.stdout.buffer.write(b"RX x 0 12 125 5 ok -1 -1 1 0 1 AA\nRX too short\nRX \xff\xfe\n")
    sys.stdout.flush()
    for n in range(5):
        print(f"ERROR: SPI read failed ({n})", file=sys.stderr, flush=True)
a = b"<\xff\x01N0TEST-11>APLRT1,WIDE1-1:!3704.20N/12133.80WO Balloon".hex().upper()
b = b"<\xff\x01N0TEST-7>APLRT1:!3711.55N/12129.43W>Car".hex().upper()
print(f"RX 433775000 0 12 125 5 ok -118.5 -121.0 -14.25 -312 1000 {a}", flush=True)
print(f"RX 433775000 0 7 125 5 ok -90.0 -90.5 8.50 120 2000 {b}", flush=True)
print("RX 433775000 0 9 125 5 bad -125.0 -126.0 -15.00 0 3000 -", flush=True)
for line in sys.stdin:
    if line.startswith("QUIT"):
        break
    if line.startswith("TX "):
        f = line.split()
        if int(f[1]) > 434900000:
            print("TXERR outside the transmit range", flush=True)
        else:
            print(f"TXDONE 1234 {f[5]}", flush=True)
