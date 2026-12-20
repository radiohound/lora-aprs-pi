#!/bin/bash
# Builds the neural voice libraries on the Pi and installs them for the station.
#   ./build.sh [folder for the sources]          then:  sudo ./build.sh --install [same folder]
# Needs gcc, make, git, wget, autoconf, automake and libtool (or sources already prepared with autogen.sh).
set -e
here=$(cd "$(dirname "$0")" && pwd)
dest=/usr/local/lib/lora-aprs-neural
if [ "$1" = "--install" ]; then
    home=$HOME                                  # under sudo that is /root: use the caller's
    [ -n "$SUDO_USER" ] && home=$(getent passwd "$SUDO_USER" | cut -d: -f6)
    src=${2:-$home/neural-voice}
    install -d "$dest"
    install -m 644 "$src/lib/liblvn.so" "$src/lib/librnnoise.so" "$here/tables.bin" "$dest/"
    echo "Installed in $dest"
    exit 0
fi
src=${1:-$HOME/neural-voice}
mkdir -p "$src/lib"
cd "$src"
[ -d opus ] || git clone --depth 1 https://github.com/xiph/opus.git
[ -d rnnoise ] || git clone --depth 1 https://github.com/xiph/rnnoise.git
(cd opus && { [ -f configure ] || ./autogen.sh; } && { [ -f Makefile ] || ./configure --enable-deep-plc; } && nice make -j3 libopus.la)
(cd rnnoise && { [ -f configure ] || ./autogen.sh; } && { [ -f Makefile ] || ./configure; } && nice make -j3)
printf '{ global: lvn_*; local: *; };\n' > lib/lvn.map
# shellcheck disable=SC2046
gcc -O3 -shared -fPIC -fvisibility=hidden -Wl,-Bsymbolic -Wl,--version-script=lib/lvn.map -DHAVE_CONFIG_H \
    -Iopus -Iopus/include -Iopus/celt -Iopus/dnn -Iopus/silk "$here/lvn.c" \
    $(find opus/src/.libs opus/celt opus/silk opus/dnn -path '*.libs/*.o') -lm -Wl,--no-undefined -o lib/liblvn.so
cp rnnoise/.libs/librnnoise.so lib/librnnoise.so
echo "Built $src/lib"
