#!/bin/bash
# Installs (or updates) LoRa APRS Pi on Raspberry Pi OS Bookworm or newer.
#   sudo ./install.sh
#   sudo CONCENTRATOR=1 ./install.sh    also builds the RAK2287 / SX1302 concentrator support
#                                        and frees the Pi's serial port for the HAT's GPS
# Once installed, the concentrator program is rebuilt on every run, with or without CONCENTRATOR=1.
# Your settings in /etc/lora-aprs-pi are kept when you run it again.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run with sudo:  sudo ./install.sh"
  exit 1
fi

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST=/opt/lora-aprs-pi
CONF=/etc/lora-aprs-pi
REBOOT=no

step() { echo; echo "==> $*"; }

step "Installing the packages it needs"
apt-get update -qq
apt-get install -y -qq python3 python3-spidev python3-lgpio python3-dbus python3-gi bluez gcc make iw dnsmasq-base codec2 sox >/dev/null

step "Turning on SPI for the LoRa HAT"
if command -v raspi-config >/dev/null; then
  raspi-config nonint do_spi 0
else
  BOOTCFG=/boot/firmware/config.txt
  [ -f "$BOOTCFG" ] || BOOTCFG=/boot/config.txt
  grep -q '^dtparam=spi=on' "$BOOTCFG" || echo 'dtparam=spi=on' >> "$BOOTCFG"
fi
[ -e /dev/spidev0.0 ] || REBOOT=yes

if [ "${CONCENTRATOR:-0}" = 1 ]; then
  step "Concentrator (RAK2287 / SX1302) support"
  apt-get install -y -qq git patch >/dev/null
  if command -v raspi-config >/dev/null; then
    # The RAK Pi HAT's GPS is on the Pi's serial pins: no login console there, port on.
    raspi-config nonint do_serial_cons 1
    raspi-config nonint do_serial_hw 0
  fi
  BOOTCFG=/boot/firmware/config.txt
  [ -f "$BOOTCFG" ] || BOOTCFG=/boot/config.txt
  # Bluetooth stays on for the BLE TNC. On a Pi 3 or 4 it keeps the good UART and the GPS
  # uses the mini UART (/dev/serial0 still points at the GPS, and 9600 baud is easy for it).
  # Earlier installs turned Bluetooth off: undo that.
  if grep -q '^dtoverlay=disable-bt' "$BOOTCFG"; then
    sed -i '/^dtoverlay=disable-bt/d' "$BOOTCFG"
    systemctl enable hciuart >/dev/null 2>&1 || true
    REBOOT=yes
  fi
  rfkill unblock bluetooth 2>/dev/null || true
fi

step "Copying the program to $DEST"
mkdir -p "$DEST"
rm -rf "$DEST/lora_aprs_pi" "$DEST/lacf"
cp -r "$SRC/lora_aprs_pi" "$SRC/lacf" "$SRC/Makefile" "$SRC/README.md" "$SRC/LICENSE" "$DEST/"
find "$DEST" -name '__pycache__' -prune -exec rm -rf {} +

step "Building the LACF codec (experimental)"
rm -f "$DEST/lacf/liblacf.so"
make -s -C "$DEST" all
(cd "$DEST" && python3 -c "from lora_aprs_pi import lacf3; assert lacf3.available(), lacf3.load_error()")

# An installed concentrator program is rebuilt too, so an update never leaves the old one behind.
if [ "${CONCENTRATOR:-0}" = 1 ] || [ -d "$DEST/concentrator" ]; then
  step "Building the concentrator program (the first time fetches Semtech's sx1302_hal; a few minutes on a Pi 3)"
  mkdir -p "$DEST/concentrator"
  cp "$SRC/concentrator/lora_conc.c" "$SRC/concentrator/Makefile" "$SRC/concentrator/sx1302_hal-rak2287.patch" \
     "$DEST/concentrator/"
  rm -f "$DEST/concentrator/lora_conc"        # a failed build must not leave an old program in use
  if ! make -s -C "$DEST/concentrator" > "$DEST/concentrator/build.log" 2>&1; then
    tail -n 40 "$DEST/concentrator/build.log"
    echo
    echo "The concentrator program did not build (full output: $DEST/concentrator/build.log)."
    echo "Fix the problem and run the installer again. If this Pi no longer uses a"
    echo "concentrator, remove it first:  sudo rm -rf $DEST/concentrator"
    exit 1
  fi
  echo "On the setup page choose your HAT as the board, then your module. A RAK2287's GPS is /dev/serial0."
fi

step "Settings folder"
mkdir -p "$CONF"
chmod 700 "$CONF"
[ -f "$CONF/config.json" ] && echo "Keeping your settings in $CONF/config.json"

if command -v nmcli >/dev/null; then
  # Raspberry Pi OS keeps WiFi switched off until a WiFi country is set.
  if command -v raspi-config >/dev/null && [ -z "$(raspi-config nonint get_wifi_country 2>/dev/null)" ]; then
    COUNTRY=${WIFI_COUNTRY:-US}
    step "Setting the WiFi country to $COUNTRY (run with WIFI_COUNTRY=xx to choose another)"
    raspi-config nonint do_wifi_country "$COUNTRY"
  fi
  nmcli radio wifi on || true

  step "Hotspot sign-in page"
  # While the Pi runs its hotspot, every web address leads to the setup page,
  # so a phone that joins the hotspot pops the page up by itself.
  mkdir -p /etc/NetworkManager/dnsmasq-shared.d
  echo 'address=/#/192.168.4.1' > /etc/NetworkManager/dnsmasq-shared.d/lora-aprs-pi.conf
else
  echo
  echo "NetworkManager isn't running, so the WiFi page and hotspot fallback are off."
  echo "Raspberry Pi OS Bookworm and newer use NetworkManager by default."
fi

step "Starting the service"
cp "$SRC/systemd/lora-aprs-pi.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable lora-aprs-pi >/dev/null
systemctl restart lora-aprs-pi

HOST=$(hostname)
IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "Done."
[ -n "$IP" ] || IP="<this Pi's address>"
echo "Open  http://$HOST.local  or  http://$IP  on a phone or computer"
echo "on the same network, set your callsign, and save."
echo "If the Pi has no Ethernet and can't join WiFi it starts the hotspot \"LoRa-APRS-Pi\" (password loraaprs);"
echo "join it and the setup page opens."
if [ "$REBOOT" = yes ]; then
  echo
  echo "SPI was just turned on: reboot once (sudo reboot) before the radio will work."
fi
