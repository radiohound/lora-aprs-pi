# RAK2287 concentrator

A RAK2287 (an SX1302 LoRaWAN concentrator, 433 MHz version, on RAK's Pi HAT)
can be used instead of an SX1262 HAT. Each of its 125 kHz channels decodes
**all spreading factors, SF5 to SF12, at the same time**, so one station on
433.775 MHz can hear stations using different spreading factors without being
switched between them. It still transmits one packet at a time.

This page separates what has been [tried on real hardware](#tested-on-hardware)
from what is [only in the code](#in-the-code-not-tried-on-hardware) and what is
[not built](#ideas-for-the-future-not-built).

- [Parts](#parts)
- [Install](#install)
- [Set up](#set-up)
- [HATs and modules](#hats-and-modules)
- [Ebyte E106 in a Nebra Outdoor Gen 1 miner](#ebyte-e106-in-a-nebra-outdoor-gen-1-miner)
- [How it behaves](#how-it-behaves)
- [Tested on hardware](#tested-on-hardware)
- [Extra channels](#extra-channels)
- [Known limits](#known-limits)
- [Troubleshooting](#troubleshooting)
- [How it works](#how-it-works)
- [Ideas for the future (not built)](#ideas-for-the-future-not-built)

## Parts

- A Raspberry Pi with Raspberry Pi OS Bookworm or newer
- A RAK2287, **433 MHz version, SPI**, on RAK's Pi HAT
- A 433 MHz antenna. Connect it before powering up.
- A GPS antenna, if you want to use the GPS. It has its own connector.
- A good power supply

Fit or unplug boards and antenna connectors with the power off.

## Install

The Pi needs an internet connection: the installer fetches Semtech's
[sx1302_hal](https://github.com/Lora-net/sx1302_hal) (V2.1.0), patches it and
builds it, which takes a few minutes on a Pi 3. If you still need to set up the
Pi itself, see [Set up the Pi](../README.md#set-up-the-pi). Then, on the Pi:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/radiohound/lora-aprs-pi.git
cd lora-aprs-pi
sudo CONCENTRATOR=1 ./install.sh
sudo reboot
```

If you already have the `lora-aprs-pi` folder from an earlier `git clone`, run
`git pull` inside it instead of cloning again, then the last two lines.

For the HAT's GPS, the installer also turns off the serial login console and turns
the serial port on. Bluetooth stays on (the BLE TNC needs it), so on a Pi 3 or 4 the
GPS uses the Pi's mini UART; an earlier `dtoverlay=disable-bt` line is removed.
`uninstall.sh` does not undo these changes.

**Updates:** a plain `sudo ./install.sh` also rebuilds the concentrator program.
If the build fails, the installer stops and shows why; the full output is in
`/opt/lora-aprs-pi/concentrator/build.log`. The old program has been removed by
then, so fix the problem and run the installer again. If the Pi no longer uses a
concentrator, `sudo rm -rf /opt/lora-aprs-pi/concentrator` stops the installer
building it.

A plain update does not rebuild Semtech's library. After a change to the library
version or to `concentrator/sx1302_hal-rak2287.patch`, remove it and install
again:

    sudo rm -rf /opt/lora-aprs-pi/concentrator
    sudo CONCENTRATOR=1 ./install.sh

## Set up

On the setup page:

1. **Board:** choose your HAT, then the **module** on it (for this page's
   parts, the RAK Pi HAT and the RAK2287). The default
   is a different board, and until this is changed the page reports no answer from
   the radio. See [HATs and modules](#hats-and-modules).
2. **Callsign:** your own.
3. **GPS device:** `/dev/serial0`, at 9600 baud.
4. For a first test, leave the beacon and digipeater off, so you can check
   reception before the station transmits. The iGate and MQTT work as with other
   boards.
5. Save.

Nothing else may use the concentrator: stop any LoRaWAN packet forwarder
(`lora_pkt_fwd`, ChirpStack's concentratord) first.

## HATs and modules

The module plugs into a HAT. The HAT decides which pins are used, the module the
frequency and power, so the setup page asks for each.

| Board on the setup page | Sold as | SPI | Reset | Tried |
|---|---|---|---|---|
| RAK Pi HAT | RAK2287 / RAK5146 Pi HAT | 0.0 | GPIO 17 | yes, with a RAK2287 |
| Seeed Pi HAT | WM1302 Pi HAT | 0.0 | GPIO 17 | not yet |
| Elecrow Pi HAT | LR1302 LoRaWAN HAT | 0.0 | GPIO 17 | not yet |
| Nebra Pi HAT | Helium Hotspot HAT | 0.0 | GPIO 22 | not yet |
| Nebra Outdoor Gen 1 miner | the same | 1.2 | GPIO 38 | yes, with an E106 |

The pins of the HATs not tried yet come from the makers' documents or code. **If you use
one, please report whether it worked.**

Modules: **RAK2287L** (the 433 MHz, SPI version, sold by RAK as "RAK2287L SPI + GPS EU433") and **E106-433G27P2** (made by Ebyte). The modules Seeed and
Elecrow sell with their HATs are for 868 or 915 MHz and are not supported.

- **Pick the HAT you really have.** The reset pin of one HAT can be wired to something else
  on another. The software only ever drives the reset pin of the HAT you chose.
- **No "power enable" pin is used.** Many scripts switch on GPIO 18 for that, but on the
  Seeed and Elecrow HATs it is an output of another chip.
- **The Nebra miner choice works only on a Compute Module 3.** On ordinary Pis GPIO 38
  belongs to the WiFi, so the software refuses before touching it.
- **On the Nebra miner only that choice works.** The other HATs' pins are its concentrator's SPI
  port, so the software refuses them there.
- **Not supported:** boards with the older SX1301 chip (RAK2245, RAK2247, RAK831, RAK833,
  iC880A, and the Nebra's own 915 MHz module, the GL5712), and USB modules.
- **Waveshare and Dragino PG1302 HATs** are left out because their pins are not confirmed.

## Ebyte E106 in a Nebra Outdoor Gen 1 miner

A Nebra Outdoor Gen 1 miner has a Compute Module 3 and a mini PCIe slot wired for an
SX1302 module. An Ebyte E106-433G27P2 works there. Put it in the **LoRa concentrator
slot**, not the one next to the SIM holder, which has USB only.

The slot is on a different SPI port from the RAK HAT. Turn that on once, then reboot:

    echo 'dtoverlay=spi1-3cs' | sudo tee -a /boot/firmware/config.txt
    sudo reboot

Install with `CONCENTRATOR=1` as above. On the setup page choose the **Nebra Outdoor
Gen 1 miner** as the board and the **E106** as the module. The module is on `/dev/spidev1.2`, with its reset on GPIO 38.

- **Power goes to about 24 dBm (250 mW).** Ebyte's manual gives no table of power settings,
  and RAK's reads about 6 dB high on this module. The figures from 15 to 24 dBm were measured
  on one module at 433.775 MHz, with a spectrum analyzer and attenuator; those below are
  estimates. The module is listed at 27 dBm, but its output stopped rising much above 24.
  No harmonics showed above the analyzer's noise at 867.55 or 1301.33 MHz. Other modules may
  differ. Heat over long use in a closed box has not been checked.
- **Signal strengths are approximate:** they use RAK's correction.
- **Tried in December 2026**, on one Nebra at 433.775 MHz: receiving SF12 (the weakest
  packet at an SNR of -9.25 dB) and SF5, beacons, messages in both directions, and the
  station starting by itself after a reboot.
- **Ran overnight**, about 9 hours and 270 packets, without the radio restarting.
- **Not tried yet:** the digipeater on this board, SF6 to SF11, extra channels, a position from
  the Nebra's GPS. The overnight run was at the old 14 dBm limit, not at the higher power.

### The GPS on the first Nebra miners

The first batch of Outdoor miners has a GPS soldered to the mainboard: a silver u-blox NEO-6M
about 16 x 12 mm, next to the word **GPS**. Nebra's own software never used it, and later miners
don't have it. It is on a serial port of its own, GPIO 32 and 33. Turn that on once, then reboot:

    echo 'dtoverlay=uart1,txd1_pin=32,rxd1_pin=33' | sudo tee -a /boot/firmware/config.txt
    sudo reboot

On the setup page, under GPS, choose **/dev/ttyS0** at **9600** baud. (`/dev/serial0` is the
40-pin header, so nothing arrives there.)

To see whether the GPS is sending, with or without an antenna:

    sudo stty -F /dev/ttyS0 9600 raw -echo; sudo timeout 4 cat /dev/ttyS0

Lines starting with `$GP` mean it works. Without an antenna they hold no position.

For a position it needs an active GPS antenna on the small U.FL connector beside it (X4), with a
view of the sky; inside the metal case it hears little. Connect it with the power off.

*Tried in December 2026 on one miner: the GPS sends at 9600 baud. No antenna was connected, so a
position has not been tried.*

## How it behaves

### Receiving

- With a 125 kHz bandwidth, reception is SF5 to SF12 whatever the SF setting is.
- The heard list shows the SF and frequency of each received packet, and the
  MQTT feed reports them per packet.
- Receiving uses private sync word 0x12, as LoRa APRS does, so this is not a
  LoRaWAN gateway.

### Transmitting

- **The SF setting is the SF for beacons and status messages.**
- **The digipeater repeats each packet on the SF it was heard on.** An SF7
  packet goes out again on SF7, and an SF12 packet on SF12.
- **A repeat goes out on the channel the packet was heard on.** A packet heard on
  channel 2 is repeated on channel 2, and one heard on channel 1 on channel 1.
  It is never moved to another channel. (Repeating from one channel to another
  is not built.) A channel can only be repeated on if it is ticked.
- **Only the SF and the channel are copied.** The bandwidth and coding rate of a
  repeat are the ones in your settings. A packet received with another coding
  rate is repeated with yours.
- The same packet heard again within 30 seconds on the same channel is not
  repeated again, even on another SF. The same packet heard on two different
  channels is repeated once on each.
- **SF5 and SF6** can be chosen for beacons on this board (they are not offered
  for other boards). Sends at those SFs use a 12-symbol preamble, which the chip
  needs; this has not been tried on air.
- The station hears nothing while it transmits. A long SF12 packet takes a few
  seconds, so a busy digipeater spends more time unable to listen.

### Power

Transmitting is limited to main frequencies from 433.05 to 434.9 MHz. (The check
is on the centre frequency; a wide signal close to an edge reaches past it.)

The RAK2287L has fixed power levels, which are about 18 dB lower than RAK's own table
(labels up to 27 dBm) says. They were measured at the antenna connector, on one module in a
RAK Pi HAT at 433.775 MHz, with a spectrum analyzer and a 40 dB attenuator: -1, 0, 1, 2, 3, 4,
5, 6, 7, 8 and 9 dBm (the top is about 8 mW, 8.7 dBm measured). Power indices 5 to 15 were
measured (2.5, 3.8, 4.9, 5.0, 5.4, 6.4, 7.4 and 8.7 dBm); index 14 and the levels below 2 are
interpolated. A setting in between is sent at the level below, and the page shows that level.
A setting above 9 is sent at 9.

**The levels are measured on one module, to about 1 dB.** The software cannot measure
output power. To check it, use a power meter with a suitable attenuator or load,
rated for at least 0.5 W.

### Bandwidth

The choices are 125, 250 and 500 kHz (not 62.5). Receiving every SF at once needs
125 kHz. At 250 or 500 kHz the station listens on a single channel, at the set SF
and bandwidth only, and extra channels are not used.

## Tested on hardware

Tried on one Pi with a RAK2287, on 433.775 MHz at 125 kHz, in November and
December 2026:

| What | Result |
|---|---|
| Install and build on the Pi | Worked |
| Receiving SF7 and SF12 with unchanged settings | Worked. The two were sent at different times. |
| Digipeater (fill-in), SF7 and SF12 | Each repeated on the SF it was heard on |
| Beacons | Heard and passed on by other stations |
| iGate, MQTT | Connected and working |
| GPS on the HAT | Worked |
| Weaker signals | SF12 packets decoded at about -105 dBm, SNR about -9 dB. This is not the sensitivity limit. |
| Overnight run, about 7 hours, mostly at the top setting (the table then went to 27, which was about 9 dBm) | No program restart and no logged errors; 140 packets received, 95 repeated |
| Service restart and settings changes | No false errors |

The overnight run was made before the later changes to power levels, error
reporting, MQTT and the service file. With those changes installed, a run of
more than 6 hours (142 packets received, 101 repeated) had no program restart
and no logged errors or warnings, with SF7 and SF12 packets received and
repeated. The radio restarted only when settings were saved.

| Receiving on an extra channel (channel 2, 433.575 MHz) | A beacon from the hill station at SF7 arrived at -73 dBm, SNR 13 dB, and was listed as channel 2 |
| Receiving on channel 3 (433.375 MHz), digipeater on | A hill beacon at SF12 arrived at -71 dBm and was listed as channel 3 |
| Repeating on the channel heard | That packet was repeated 4 seconds later on 433.375 MHz (channel 3), SF12, not on the main frequency. The iGate passed it on. |

**Not tried:** SF5, SF6, SF8 to SF11; packets on different SFs arriving at the
same moment; the wide-area digipeater mode; 250 and 500 kHz; channels 4 to 8;
repeating on channel 2 (channel 3 was tried; the earlier channel 2 test was made
before repeats followed the channel); two channels receiving at the same moment;
SF5 and SF6 on air; measured output power or sensitivity; runs longer than a night.

### SX126x boards with the same software

Concentrator support also changed code that SX126x boards use. In December 2026
the same radio and station code, including the later fixes, was tried on a
MeshAdv-Pi HAT with an E22-400M30S module (433.775 MHz, SF12):

| What | Result |
|---|---|
| Radio start-up | Worked |
| Receiving | Worked |
| Beacon | Heard by another station |
| Saving a changed power setting, and changing it back | Worked |
| Digipeater repeat | Worked |

It was run from a separate folder with a copy of the station's settings, so
**`install.sh` has not been tried on an SX126x station.** Other SX126x boards and
modules have not been tried with this version.

## Extra channels

The setup page has 8 numbered channels (shown for this board only). **Channel 1**
is the main frequency: the station sends on it and repeats on it, and it is always
on. **Channels 2 to 8** are extra frequencies to listen on, each set up for SF5 to
SF12, with a tick box and a frequency. They start **unticked**, with channel 2 at
433.575 MHz and channel 3 at 433.375 MHz (200 kHz and 400 kHz below the main
frequency) as suggestions; change them as you like. If you erase a box, the suggested frequency shows in grey
again (it is only a hint; an empty box is not listened to). Unticked channels keep their
frequency but are not listened to. The heard list shows the channel number of each
packet, for example "SF9 on 433.900 MHz (channel 2)".

The page refuses channels closer than 125 kHz to each other, which would overlap,
and warns below 200 kHz. Automated tests and a browser check cover the page and how
the channels are checked and set up. On a radio, **reception on channels 2 and 3**
and **repeating on channel 3** have been tried (see the table under "Tested on
hardware"). Channels 4 to 8 and repeating on channel 2 have not.

The radio is tuned 200 kHz above the main frequency, or below it when a channel
needs that, and every channel has to fit around that one point. So extra channels
can be up to **0.9375 MHz below or above** the main frequency (432.8375 to
434.7125 MHz with the main on 433.775), but all of them have to be within
1.475 MHz of each other. How the antenna and the board's filters perform across that
range has not been checked, and neither have channels spaced closely enough to
overlap.

**Before you tick a channel:** with the digipeater on, the station **sends** on that
channel when it repeats a packet heard there, so it needs a frequency you may
transmit on. The board can send from 433.05 to 434.9 MHz. The iGate also passes on
packets from every channel. Check that your licence and local band plan allow what
the station will do. Cross-channel repeating is not built; when it is, the page must
say plainly which channel a packet goes in on and which it comes out on.

The settings file keeps them as `"rx_channels"` in the `"radio"` section (7 entries,
for channels 2 to 8). An older `"rx_extra_mhz": [433.9]` list is moved into the
channels, ticked, the first time settings are checked. After ticking a channel, look
at the log:

    sudo journalctl -u lora-aprs-pi -n 30 --no-pager

The `ready` line should list every channel, such as
`SF5-SF12 on 433.7750, 433.5750 MHz`. A frequency that doesn't fit is reported
there, and the radio retries every 15 seconds without receiving or transmitting
until it is fixed.

Other boards ignore the extra channels.

For a first test, **leave the digipeater off.**

## Known limits

- One transmission at a time, and no reception while sending.
- No noise floor: the SX1302 has no idle-channel RSSI reading. The page shows
  "Not available on this board".
- The MQTT status reports boosted receive gain, a setting that belongs to the
  SX126x boards.
- SF5 and SF6 sends use a 12-symbol preamble; whether other radios receive them
  has not been checked.
- The installer fetches Semtech's library by its version tag, not by a fixed
  commit, and builds it as root.

## Troubleshooting

To see radio problems, restarts and messages from Semtech's library:

    sudo journalctl -u lora-aprs-pi --since "12 hours ago" --no-pager | grep -E "Started|Stopping|hal:|ERROR|WARNING|radio ready"

- `radio ready` appears when the service starts and after a radio setting is
  saved. One that you can't explain means the radio restarted.
- `hal:` lines are errors and warnings from Semtech's library. The same kind is
  shown at most once a minute. One line does not necessarily mean a fault.
- **No answer from the radio**, with a different HAT on the Status page: the board has
  not been changed on the setup page.
- **No answer from the gateway module:** check that the board is seated, that SPI is
  on (reboot once after installing) and that no packet forwarder is running.
- **The status says OK but nothing is heard:** OK does not prove the radio is
  receiving. Send a test packet, from a few metres away or more.
- **GPS "no fix":** give the GPS antenna a view of the sky and allow several
  minutes.

## How it works

The SX1302 is run by `concentrator/lora_conc`, a small C program built on
Semtech's library (libloragw). The station resets the concentrator (GPIO 17),
starts the program and exchanges lines of text with it over a pipe; the protocol
is described at the top of `concentrator/lora_conc.c`. The driver on the station
side is `lora_aprs_pi/sx1302.py`. The library is patched
(`concentrator/sx1302_hal-rak2287.patch`) so that it starts without the
temperature sensor that Semtech's reference board has and the RAK2287 does not.

Changing a radio setting restarts the program with the new channel plan.

The automated tests use a stand-in for `lora_conc`. They do not build or test the
C program.

## Ideas for the future (not built)

None of these exists yet, and none is promised.

- **Rules for each channel:** each channel now repeats on its own frequency with the
  same digipeater mode. Next could be settings that differ per channel (digipeater
  mode, SF, receive only), and last repeating from one channel to another. That
  needs a very plain choice on the page, such as "heard on channel 2, repeated on
  channel 5", so nobody turns it on without seeing what it does.
- **Wider coverage with the second radio.** The module has two radio chips, and
  the code uses one. Using both could place channels farther apart. What the
  433 MHz board and its filtering support would need checking first.
- **Watching airtime:** more channels can bring more packets to repeat, and so
  more time unable to listen.

## LoRa Voice (headset on the Pi)

With a USB headset on the Pi (any one: it is found by itself; a separate USB
microphone and speaker work too) and **Settings → Phone and voice → Voice over LoRa
(experimental)** ticked, the station plays voice heard on `voice.freq_mhz` (433.200), and the
web page's **Voice** tab has a hold-to-talk button that uses the headset's
microphone. It needs `sox` and Codec2 (`libcodec2`). `voice.mode` is what the
button sends (`2400ec`, or `3200`, `2400`, `1600`); `voice.power_dbm` is the
radio chip's power while talking (10).

- Listen on a pager or T-Deck with **Menu → LoRa Voice → Monitor voice
  channel**. Nothing rings them and no call is set up.
- A transmission ends when the button is let go, 1.5 s after the page stops
  reaching the Pi, or after 30 s.
- While talking the station sends and hears nothing else.
- With no settings password, anyone who can open the page can transmit.

### Single-radio HATs (SX1262)

Voice works on these too, as on the pager: the radio moves to the voice channel
during a call, or while the talk screen is open, and APRS is neither heard nor
sent until it moves back.

### Calls

**Calls** (under Messages) calls a station the way the pager and T-Deck do, and can be
called by them: **Voice calls** on at both ends, and the two hearing each other
directly on the APRS channel (the call is set up with short messages that don't
show in Messages). Voice settings are on the same page. During a call the station still
hears and gates APRS, but holds its own beacons, status, digipeating and
ordinary messages until the call ends. The pager's "backup copy of speech" is
not offered.
