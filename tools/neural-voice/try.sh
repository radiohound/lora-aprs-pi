#!/bin/bash
# Hear yourself through the neural voice, no radio: records from the headset, runs it through, plays it back.
#   ./try.sh [seconds]        needs the libraries (LVN_DIR, or installed)
set -e
here=$(cd "$(dirname "$0")" && pwd)
dev() { python3 -c "import sys; sys.path.insert(0, '$here/../..'); from lora_aprs_pi import voice; print(voice.find_device('auto', '$1') or 'default')"; }
secs=${1:-8}
echo "Talk now, for $secs seconds..."
sox -q -t alsa -r 48000 -c 1 "$(dev c)" -b 16 -r 16000 /tmp/neural-in.wav trim 0 "$secs" vol 1.2
echo "Working..."
python3 "$here/check.py" /tmp/neural-in.wav /tmp/neural-out.wav
echo "Playing what the other end would hear..."
sox -q /tmp/neural-out.wav -t alsa -r 48000 "$(dev p)"
