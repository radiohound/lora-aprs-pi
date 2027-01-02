# LoRa APRS Pi

> **Test branch `lacf3-dev2`: not the stable station.** It adds the LACF 3.0.0-dev.2 frame format, a draft that is
> not adopted and still under review ([proposal](https://github.com/moricef/aprs-compression-proposal/blob/proposal-3.0.0-dev.2/spec/12-lacf-3.0-dev.2.md);
> co-developed with Fabrice Morel, F4MLV). For testing only; it has not been tested on the air.
> Use the [main branch](https://github.com/radiohound/lora-aprs-pi) for normal use.
>
> - LACF 3 packets are received, listed, gated to APRS-IS and repeated (as LACF 3, with a signal report) always.
> - Sending this station's own packets as LACF 3 is **off**: choose it under Settings, Beacon, Format.
>   Stations without this draft cannot read them.
>
> It also carries features from an earlier test build ([below](#switches-on-this-branch)), all **off** unless chosen.
>
> Install: `git clone -b lacf3-dev2 https://github.com/radiohound/lora-aprs-pi.git`, then `sudo ./install.sh`.

A LoRa APRS station for a Raspberry Pi with a LoRa HAT, set up from your phone.

<p>
<img src="phone.png" alt="The front panel: frequency, signal meter, switches and the stations last heard" width="24%">
<img src="docs/images/stations.png" alt="Around you: who you hear, and who hears you" width="24%">
<img src="docs/images/who-hears-you.png" alt="Who hears you: the stations that repeated you and how strongly they hear you" width="24%">
<img src="docs/images/map.png" alt="The map of who hears whom, with RF links" width="24%">
</p>

*The front panel, Around you, Who hears you and the map, on a phone, from a working station.*

- Receives LoRa APRS packets and lists everything it hears with signal strength,
  distance and bearing.
- Sends a position beacon.
- Works as an iGate: passes what it hears to APRS-IS, so the stations show up on aprs.fi.
- Can share what it hears with the [LoRa APRS map](https://tiles.aivu.com/lora) over MQTT
  (filled in, off until you tick it).
- Works as a digipeater: fill-in (WIDE1-1) or wide area (WIDE1-1 and WIDE2-N).
- Shows when a digipeater repeats your beacon.
- Sends and receives APRS messages over the air, with acknowledgements and retries
  ([Messages](#messages)).
- Can be a Bluetooth LE TNC for a phone APRS app ([details](#bluetooth-le-tnc-phone-aprs-app)).
- **Voice over LoRa (experimental):** push-to-talk voice with Codec2 through a USB headset,
  calls with a LoRa APRS pager or T-Deck, and a parrot mode for testing range alone. Between
  two Pis it has carried voice **29.75 km (18.5 miles)**, line of sight, with 85 to 99% of
  packets arriving at power from 0.16 W to 1 W ([Voice over LoRa](#voice-over-lora-experimental),
  [range test](#range-test-2975-km-185-miles)).
- With a RAK2287 or E106 concentrator, hears SF5 to SF12 at once
  ([concentrator](#rak2287-concentrator-sf5-to-sf12-at-once)).
- Everything is set from a web page that works on a phone, with no internet needed.
- If the Pi has no Ethernet and can't join WiFi, it starts its own hotspot. Join it
  from your phone and the setup page opens by itself.

This version is a beacon station, receiver, receive-only iGate, digipeater, APRS messenger
and voice station. Gating messages from APRS-IS back to RF is planned next.

**Handheld companion:** [lora-aprs-pager](https://github.com/radiohound/lora-aprs-pager) runs
LoRa APRS and LoRa Voice on the LilyGO T-LoRa Pager and T-Deck Plus, with the same digipeater
rules as this station.

## What you need

- A Raspberry Pi with WiFi: Zero 2 W, 3, 4 or 5
- Raspberry Pi OS Bookworm or newer (Lite is fine)
- One of these radios:
  - A [MeshAdv-Pi HAT](https://github.com/chrismyers2000/MeshAdv-Pi-Hat) with an Ebyte
    E22-400M30S / E22-900M30S (1 W) or E22-400M33S / E22-900M33S (2 W) module
  - A gateway HAT (RAK, Seeed, Elecrow or Nebra Pi HAT) with a RAK2287L (433 MHz, SPI) or
    E106-433G27P2 module
  - A Nebra Outdoor Gen 1 miner with one of those two gateway modules
  - Another SX1262 / SX1268 board whose pins you can enter

  See [Choosing your board and module](#choosing-your-board-and-module).
- An antenna on the HAT **before** you transmit
- An amateur radio licence: the station won't transmit until you enter your callsign

## Set up the Pi

If you can already type commands on your Pi, skip to [Install](#install).

1. In **Raspberry Pi Imager**, choose Raspberry Pi OS (Lite is fine). In its
   settings, set a **hostname** (for example `lora-aprs-pi`), a username and
   password, and your WiFi name, password and country, and **turn on SSH**. Then
   write the card.
2. Put the card in the Pi, power it up and wait a few minutes.
3. On a computer on the same network, open Terminal (Mac or Linux) or PowerShell
   (Windows) and type `ssh <username>@lora-aprs-pi.local`, using your username and
   hostname.
4. If that name isn't found, open your router's list of connected devices, find
   the Pi and use its IP address instead, for example `ssh <username>@192.168.1.50`.

After installing, use the same name or address in a web browser:
`http://lora-aprs-pi.local`.

## Install

On the Pi:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/radiohound/lora-aprs-pi.git
cd lora-aprs-pi
sudo ./install.sh
```

The installer adds the few packages it needs (all from Raspberry Pi OS, no pip),
turns on SPI, and starts the station as a service. If it
says SPI was just turned on, reboot once.

To update later: `git pull` then `sudo ./install.sh` again. Your settings are
kept, and the station restarts on the new version.

Tip: give the Pi its own name (`sudo raspi-config` → System Options → Hostname),
for example `lora-aprs-pi`, so it's easy to find at `http://lora-aprs-pi.local`
when you have several Pis.

## First setup from a phone

1. If the Pi is already on your WiFi, open `http://<pi-name>.local` on the phone
   (the installer prints the exact address).
2. If not, wait two minutes after power-up, then join the WiFi network
   **LoRa-APRS-Pi** (password `loraaprs`). The setup page should pop up; if it
   doesn't, open `http://192.168.4.1`.
3. Under **Settings**: on **Station** enter your callsign and set your position, on
   **Radio** choose your [board and module](#choosing-your-board-and-module), and save.
4. On **Settings → Network**: pick your home network to put the Pi on it, and change the
   hotspot password.
5. Set a **settings password** (same page) if others share your network.

### Choosing your board and module

On **Settings**, under **Radio**, pick the **board** first: the HAT on your Pi.

<img src="docs/images/setup-boards.png" alt="The open Board list: MeshAdv-Pi HAT and Other board under One spreading factor at a time; RAK, Seeed, Elecrow and Nebra Pi HATs and the Nebra Outdoor Gen 1 miner under Gateway HATs" width="420">

Then pick the **module**: the radio on the HAT. Read the model number on its label. The list
shows only the modules for the board you picked. The first picture is a MeshAdv-Pi HAT, the
second a gateway HAT.

<img src="docs/images/setup-modules-meshadv.png" alt="The open Module list for a MeshAdv-Pi HAT: E22-400M33S / E22-900M33S and E22-400M30S / E22-900M30S" width="380"> <img src="docs/images/setup-modules-gateway.png" alt="The open Module list for a RAK Pi HAT: RAK2287 and E106-433G27P2" width="380">

| Board | Modules |
|---|---|
| MeshAdv-Pi HAT | E22-400M33S / E22-900M33S, or E22-400M30S / E22-900M30S |
| RAK, Seeed, Elecrow or Nebra Pi HAT | RAK2287L (433 MHz, SPI) or E106-433G27P2 |
| Nebra Outdoor Gen 1 miner | RAK2287L (433 MHz, SPI) or E106-433G27P2 |
| Other board | None: you enter the pins of your SX1262 or SX1268 board |

- **Choose the right E22.** The two E22 choices now differ only in their measured power tables, and both
  allow the chip's full 22 dBm. If you can't read the label, leave it on M33S.
- **Gateway HATs need one more install step:** run `sudo CONCENTRATOR=1 ./install.sh`. See
  [RAK2287 concentrator](#rak2287-concentrator-sf5-to-sf12-at-once).
- **Boards that can't work on your Pi are grayed out,** because their pins are used for something
  else there. On an ordinary Pi that's the Nebra miner, as in the first picture. On a Nebra miner
  it's all the other HATs:

  <img src="docs/images/setup-boards-nebra.png" alt="The Board list on a Nebra miner: the MeshAdv, RAK, Seeed, Elecrow and Nebra Pi HATs are grayed out; Other board and Nebra Outdoor Gen 1 miner can be picked" width="420">

- After you save, the line under **Board** says whether the radio was found. It can't tell which module
  you have, so check the label.
- The page says when a board and module haven't been tried together yet. If yours is one of those,
  please report whether it worked.

## The page

On a computer a menu runs down the left, and the place you are in opens to show its pages.
In a phone's browser the places are tabs along the bottom and their pages a row of buttons
above the page.

| Place | What it shows |
|---|---|
| Front panel | The station drawn as a radio (**Panel** on a phone's tabs; see [The front panel](#the-front-panel)): the frequency, a signal meter, switches for the things you turn on and off, the last stations heard, and calls. |
| Stations | **Around you**, **Who hears you**, **Compare both ways**, **Channel** and a page for each station (see [Stations](#stations)). **Packets heard**: every packet, newest first, with signal, distance and bearing, and the raw packet. Tags show **Gated** (sent to APRS-IS), **Repeated** (digipeated), **Sent** (your own transmissions), and **Your beacon, via …** (your beacon repeated by a digipeater). A packet that wasn't gated or repeated says why. |
| Map | **Who hears whom**, **Where you were heard** and **Offline maps** (see [Map](#map)). |
| Messages | Your APRS messages, one conversation per callsign (see [Messages](#messages)). A badge on Messages counts what you haven't read. |
| Calls | Shown once voice is turned on: call a station heard directly, or talk on the voice channel. Under it, **Recordings**: what the range tests kept (see [Voice over LoRa](#voice-over-lora-experimental)). |
| Settings | Seven pages. **Station**: callsign, symbol (with its picture), comment, status message, position and GPS (the serial devices found on the Pi are offered as buttons). **Radio**: board, module, frequency, speed and power. **Beacon**: how often, path, format, auto reduced power and Smart Beaconing. **Relay and internet**: digipeater, iGate and MQTT. **Phone**: Bluetooth TNC. **Voice**: Voice over LoRa, its channel and headset, incoming calls and range testing. **Network**: join a WiFi network, the hotspot and the settings password. |

Settings are saved with the **Save** button that appears at the bottom once something has
changed, together with a count of the changes and **Undo**. It covers all the Settings pages.

### The front panel

- **Display:** the frequency, speed and power; lamps for receiving (green while listening, orange
  when something comes in), transmitting (red) and GPS; a signal
  meter for the last packet heard straight from its sender (the radio is not read between
  packets); whether you are getting out; when the next beacon goes. A line appears for anything
  that needs you: a radio problem, an APRS-IS or MQTT failure, a Bluetooth passkey, a high noise
  floor, a GPS that has stopped, a phone's packet that was turned down (for a minute, with why).
- **Switches:** Beacons, APRS-IS, MQTT, Digipeater and Phone, and, from the figures on the display,
  speed (SF7 or SF12) and power. A tap only shows the choices; a second tap makes the change,
  the same as saving it under Settings.
- **Keys:** **Beacon** sends one straight away, and the station's position to APRS-IS. **Talk**
  (**Message** while voice is off), **Who hears** and **Around** open those pages.
- **Calls:** a call coming in, or one you are making, shows as a card of its own, so the radio
  stays as it was; **Answer** or **Decline** there. Once connected, the display shows the call
  and the keys become **Hold to talk** and **End**.
- **Details:** noise floor, board, power, beacon and status message, GPS step by step, APRS-IS,
  MQTT, Bluetooth, digipeater, packet counts (damaged ones included), network, and the last
  beacon sent.

On the other pages the bar under your callsign is the station's lamp: green while listening,
amber just after transmitting, red when the radio has a problem (with the reason).

**Noise floor** (under Details) is what the receiver hears between packets (seconds when a packet is
arriving are left out), averaged over the last minute. On a MeshAdv E22 board a quiet
site reads about −100 dBm: below −97 shows as quiet, −97 to −85 as a little high, above
−85 as much too high (something near the antenna is drowning out weak stations; see
Troubleshooting).

**GPS** (under Details) shows three steps, each ticked, waiting or failed: connected (the serial device
opened), receiving (good NMEA sentences arriving, or "garbled: check the baud rate"),
and position (no fix yet with the satellites in view, a rough 2D fix, or a good fix with
the satellites used and HDOP).

## Stations

The station keeps what it has learned about each other station, in `stations.json` beside the
settings, so a restart does not forget it (written at most once a minute; a station not heard of
for 30 days is dropped, and at most 500 are kept).

- **Around you**: grouped into those you hear and that hear you, those that hear you only, those
  you hear (whether they hear you is not known) and those heard only through a digipeater. Last
  hour, today or all. Signal is **Strong** with 12 dB or more above what the receiver needs,
  **Good** from 3 to 12, **Weak** under 3.
- **Who hears you**: who repeated or answered you, how strongly where a station has said, and in
  how many of your last 12 beacons. "At least" because a station that did not repeat a beacon may
  still have heard it. A strength a station has not told you itself is taken from the public map,
  and under **From the public map** are the other stations that it says heard you in the last week.
  From the strengths stations told you, a tip on whether less power would do (not shown on a
  digipeater, or with auto reduced power on) and on the coding rate.
- **One station** (click it), in four tabs. **TX** is how they hear you, **RX** how you hear them.
  - **Summary**: both directions, what it can do, and how each thing is known: **heard** (seen doing
    it) or **says** (it announced it). Anything else is "not known", never "no".
  - **Numbers**: the latest signal each way (strength, SNR, dB to spare, frequency error and the
    least power that would still keep 10 dB to spare), today's readings as a chart, and what the
    station has done since you first heard it. The chart fills from the day this is installed.
  - **Who it hears**: the stations it picked up in the last 24 hours, from the packets it passed on
    to you and, when it shares its log, from the public map. A station missing from the list is not
    one it cannot hear.
  - **Way there**: how its latest packet reached you, hop by hop, how strong each hop was and how
    that is known, the other ways seen this week, and what is left if the far relay were off.
- **Compare both ways**: every station known to hear you, beside how you hear it: what it told you
  in the last day, or else what the public map holds from the last week (the card says which, and
  from when). The path is the same both ways, so the two strengths should differ only by the two
  transmit powers: **Check** when they don't, **Noise** when one end hears much closer to its noise,
  **Normal**, or **Can't tell** when a power is not known. LACF 3 stations announce theirs; a plain
  LoRa APRS packet does not say it, so pick it under **Its power** for the stations you know.
  Against a map reading your own power is taken to be what it is now. With a signal below the noise,
  radios differ in what "strength" they report, so a verdict on it needs the difference to hold
  either way, or rests on the SNR. Stations that hear you which you have not heard are listed under
  the rest.
  **Ask** sends `?APRSSR` to those that can answer, up to four, 15 seconds apart. An antenna that is
  poor both ways does not show up here.
- **Channel**: how much of the time the frequency has been busy, over 10 minutes, the last hour or
  today, and hour by hour for the last day; and who used the air. It adds up the air time of every
  packet this radio heard (damaged ones included) or sent, as a share of the time it was listening:
  under 5% is **Quiet**, then **Normal** to 12, **Busy** to 25 and **Crowded** above. Signals too
  weak to hear are not counted, so the real figure is higher. A radio that hears every SF (a
  concentrator) also shows each SF on its own, the other frequencies it listens on, and who would do
  better on SF7 or SF12: SF7 for a station heard with 10 dB to spare on it even at its weakest in
  the last day, SF12 for one on SF7 with less than 7. Only those two are ever suggested. A
  one-channel radio counts nothing while it is away on a voice channel. The figures are kept in
  `channel.json` for two days, written every few minutes.

dB to spare is reckoned as for the power tip: from the SNR up to +5 dB, and above that, where SNR
stops growing, from the signal strength over the receiver's sensitivity. On strong links it reads
much higher than the margin on the web map, which uses SNR alone.

**Who hears you**, **Compare both ways**, **Who it hears**, **Way there** and the [Map](#map) pages
read the public map's data files from `lora-data.aivu.com` while one of them is open, at most once a
minute (the first two: the week's file, about 50 KB, every ten minutes). It is a download; nothing
about your station is sent with it. Without internet they show only what your own radio picked up.
The map holds strengths from stations that share their logs over MQTT, from iGates on lora.link9.net
(California and Arizona) and from N7UV's feed (Arizona).

What counts as a station hearing you: it repeated your packet as the first digipeater, it
acknowledged your message with no digipeater in between, a LACF 3 digipeater reported your
beacon's strength, the other end of a voice call said how it hears you, or it answered
`?APRSSR`. That question is sent only when you press **Ask how it hears you** (offered for
stations running Ricardo's iGate firmware): one short packet, no retries. The answer does not
show under Messages.

## Map

Three pages, drawn over a map kept on the Pi.

- **Who hears whom:** you and the stations with a known position, heard in the last hour, day or
  week. **RF links** (off to start with) adds a link for each pair known to have heard each other:
  Strong (12 dB or more to spare), Good (3 or more) or Weak, thicker for more packets. Tap a
  station for its figures and for arrows that point to who heard. The links come from your own
  radio and from the public map, which is not read while RF links are off. The map opens on the
  stations within 100 km (60 miles) of you; zoom out for the rest, and ◎ brings you back.
- **Where you were heard** (**Coverage** on a phone): a dot for each place your beacons were sent
  from in the last hour, day or week, coloured by the best report of it: Strong, Good, Weak, Heard
  (no figures) or No report. Tap one for who heard it. With a GPS on a moving station it fills in
  as you go.
- **Offline maps:** add a US state or a European country. The Pi works out the size, then downloads
  the map to street level from `tiles.aivu.com` (California is about 520 MB, Germany 2.5 GB) and
  always leaves 500 MB of its card free. After that the browser reads the map from the Pi, with no
  internet. Without a saved map the stations and links are drawn on a plain background.

## Messages

The **Messages** tab is a small messaging area: a list of conversations (one per callsign, with an unread badge), a
thread with chat bubbles, and a box to type in. It follows the APRS message rules (APRS 1.2 draft c, chapter 14).

- **Receiving.** A message addressed to this station's callsign (with its SSID) is kept and, when it has a number,
  **acknowledged automatically over the air**. A repeated copy is acknowledged again (at least 30 s apart) but shown only
  once. Messages without a number, messages to other stations (other SSIDs of your callsign are other stations), queries and
  bulletins are never acknowledged, and only messages to this station are kept.
- **Sending.** Type to a callsign (suggestions come from the stations heard and your conversations). Text is plain ASCII, up to
  67 characters (no `{ | ~`). The page shows a delivery state per message: *Waiting to send*, *Sent, try 2 of 6, next try in 1 min*,
  *Delivered* (acked), *Rejected*, *No ack after 6 tries*. Retries start slow because LoRa is slow: 30 s, then 1, 2, 4, 8
  and 16 minutes (about 31 minutes in all), and the page tells you the airtime of the message and its ack at your
  spreading factor. A message still waiting for its ack never holds up a newer one (each keeps its own retries), and two of your
  messages are never closer than 3 seconds (like a beacon, a message is sent without first checking the channel). Click a message for *Stop retrying*, *Send again*, *Reply* or *Delete*.
- **Group text.** *Groups and quick replies* saves lists of callsigns. A group text is sent to every member as their own
  acked message and shown as one ("Delivered 3 of 5"), with each person's state and *Send again to those who missed it*.
  Every person costs a message and an ack on the air, so big groups are slow (the page warns above 8, 12 is the limit).
- **Delete** one message, a selection, a whole conversation, or everything; each asks first where it is big, and **Undo**
  stays for 10 seconds.
- **Bulletins** (`BLN1`, `BLN4WX`, announcements `BLNQ`, `CQ`/`ALL`/`QST`) heard on the air are kept on their own page. A new
  line with the same ID from the same station replaces the old one and is marked *Updated*.
- **Emoticons** such as `:)`, `<3` or `(y)` are sent as plain text and drawn as icons on this page.
- **Quick replies** above the message box are editable.

Everything on the air is plain readable text: nothing here is encrypted or hidden. Messages are stored on the Pi in
`/etc/lora-aprs-pi/messages.json` (read-only to others, up to 2000 messages). Anyone who can change settings on this page
can send messages from this station: set a settings password if others can reach the page. Not built yet (ideas):
reply-ack when sending, compact quotes, meeting-spot objects, sending bulletins, radiograms, "deliver on hearing".

## Comment and status message

- **Send the comment with every … beacons** (Settings → Beacon): 1 puts the comment in
  every beacon. 5 or 10 sends it only on every 5th or 10th, so most beacons are just the
  position: less air time at SF12, and the maps keep showing the last comment.
- **Status message**: an optional short line about the station (up to 62 characters,
  no `|` or `~`), for example `Hill digi + iGate, 433.775 SF12`. It is
  sent as an APRS status packet (`>text`) about 15 seconds after the first beacon, then
  every few hours (6 by default), over the air and, with the iGate on, straight to APRS-IS.
  aprs.fi shows it as the station's status.

## Smart Beaconing (moving trackers)

Settings → Beacon → **Smart Beaconing for moving trackers** sets the beacon rate from the GPS
speed instead of a fixed interval, as most trackers do. It uses the methods of
**SmartBeaconing**, the algorithm devised by Tony Arnerich, KD7TA, and Steve Bragg, KA9MVA,
for the HamHUD: the same rules and the same standard settings, written fresh for this
program (no code was copied from another implementation).

- below the **low speed** (3 mph): one beacon every **slow rate** (30 min)
- at the **high speed** (60 mph) or faster: one every **fast rate** (60 s)
- in between, the gap shrinks with speed (fast rate × high speed ÷ speed: every 2 min at
  30 mph), so beacons come about every same distance
- a **turn** sends one at once when the heading changes by more than turn angle + turn
  slope ÷ speed (25° + 255 ÷ 30 = 33° at 30 mph), but never sooner than the **minimum gap**
  (15 s)

It needs a GPS and "Use the GPS position"; while on, "Every (minutes)" is not used. Beacons
from a GPS fix also carry course and speed (`!DDMM.mmN/DDDMM.mmW>090/026…`), so maps show the
direction of travel. Front panel → Details → Beacon shows the speed, heading and current rate.

## iGate (APRS-IS)

Turn on **Send what this station hears to APRS-IS** under Settings → Relay and internet.
Gating to APRS-IS is for licensed amateurs.

- **Passcode:** leave it empty and the station works it out from its own
  callsign, the same way other APRS software does. Enter one only if you want a
  different one, or -1 for a listen-only login. The front panel says when the
  server has not accepted the login (verified), and Details says how it went.
- **What gets gated:** every packet heard, except those with NOGATE, RFONLY,
  TCPIP or TCPXX in the path, general queries (`?APRS?`) and the station's own
  packets. Every copy is gated, duplicates and digipeated copies included: the
  APRS-IS servers drop duplicates themselves and use the copies to see who heard
  whom (aprsc's [IGATE-HINTS](https://github.com/hessu/aprsc/blob/main/doc/IGATE-HINTS.md)).
  Third-party packets are unwrapped and the same rules applied to the packet
  inside. **Packets heard** marks each packet **Gated**, or says why it wasn't.
- **Byte for byte:** a packet goes to APRS-IS exactly as heard, up to its first
  CR or LF, never decoded and re-encoded, so other iGates' copies match ours.
- **Nothing is held back:** a packet heard while APRS-IS is down is not sent
  later; a late copy would make a moving station jump backwards on the maps.
- **Uploads are tagged `qAO`** (a receive-only iGate), since this version doesn't
  send APRS-IS traffic back over the radio.
- **Its own position** also goes to APRS-IS directly at the beacon interval
  (at least every 10 minutes apart), without using any air time, whether or not
  the radio beacon is on.

## Bluetooth LE TNC (phone APRS app)

Settings → **Phone**. The station then acts as a **KISS over Bluetooth LE** TNC (the standard in
[hessu/aprs-specs, BLE-KISS-API.md](https://github.com/hessu/aprs-specs)), the same as the
[LoRa APRS pager](https://github.com/radiohound/lora-aprs-pager) does. A phone app that speaks it (aprs.fi, PocketPacket, RadioMail) sees every packet
this station hears or beacons, and can have its own messages sent through it. The Pi is the modem; the phone does the map, the messages and the APRS-IS link.
It is Bluetooth **LE**, not classic Bluetooth: choose "Bluetooth LE" or "BLE TNC" in the app, and the device **LoRa APRS Pi XXXX** (the last four digits of the Pi's address).

- **Hardware:** the Pi's own Bluetooth (Pi 3, 4, 5, Zero W and Zero 2 W have it; a Pi 2 or a Compute Module 3, such as the Nebra Gen 1, does not) or any USB Bluetooth 4.0+ adapter. BlueZ runs it; `install.sh` installs `bluez`, `python3-dbus` and `python3-gi`.
- **Pairing:** the first time, the phone asks for a 6 digit **passkey**; a window with it comes up over whatever page of the station is open (it is also on the front panel and in the journal) for a minute. A phone that has not paired with the passkey cannot write anything (BlueZ enforces this on the characteristic).
- **LAPRS (iPhone, under development):** the [LAPRS app](https://github.com/radiohound/lora-aprs-pager#the-iphone-app-under-development) also uses the Pi for voice, with the phone's microphone and speaker: push to talk on the voice channel, and calls to one station, made and answered in the app. The Pi stays quiet while the app is answering calls.
- **What the phone may send** (setting): messages from your callsign (the default), any packet from your callsign, or nothing. Whatever the setting, a packet goes on the air only if it has **your callsign** (any SSID) as its source, is not a third-party packet, has no internet path (`TCPIP`, `qA…`, `IGATE`), and fits one LoRa frame. This version does not check that the channel is free first. At most 8 a minute. A refused packet is counted under Details on the front panel, which also says why for a minute: the app itself cannot be told. It goes out as a standard (type 01) frame; it is not repeated by this station's digipeater or gated by its iGate.
- **Whose callsign:** a message written in the app goes out under the **app's** callsign, not the station's. Giving the app its own SSID keeps replies for the phone apart from replies for the station.
- **aprs.fi on iPhone:** sending messages in that app is a paid in-app feature; receiving needs nothing. Its "Transmit using" switch must be on TNC, and the app must be open to transmit. Its position beacons (tocall APFII0, path WIDE1-1,WIDE2-1) are refused with the default setting.
- **Status:** tried on a Raspberry Pi 4 with a RAK2287 and aprs.fi on an iPhone: pairing, heard packets to the phone, messages both ways and reconnecting after a reboot worked. The not-paired notice on the page has not yet been run on a Pi. Other Pis, apps and Android are untested.

**iPhone app testers:** the app isn't open to outside testers yet. If you'd like to try it when it is, contact me (K6ATV, via
[QRZ.com](https://www.qrz.com/db/K6ATV)).

## Voice over LoRa (experimental)

Push-to-talk voice with a
[LoRa APRS Pager or T-Deck](https://github.com/radiohound/lora-aprs-pager)
running its LoRa Voice. It is off, with nothing about it on the page, until you
tick **Settings → Voice → Voice over LoRa (experimental)**. **Calls** then
appears in the menu, from which you can:

- **Call a station** and be called, as between a pager and a T-Deck: it rings,
  you answer, you hold the button to talk and let go to listen. Turn **Voice
  calls** on at the radio. The two must hear each other directly on the APRS
  channel, where the call is set up.
- **Talk on the channel without a call**: anyone using **Monitor voice channel**
  hears you.
- Under **Settings → Voice**, choose the voice channel, spreading factor, speech rate, power,
  microphone gain, headset volume, ringing, and answering by itself (your own callsign only).

**You need** a USB headset, or a USB microphone and speaker, plugged into the Pi;
it is found by itself. You talk and listen there, not through the phone showing
the page. `install.sh` installs the two programs used (`codec2` and `sox`).

**Boards.** A RAK2287 concentrator hears APRS and voice at once. A single-radio
SX1262 HAT moves to the voice channel during a call or while the talk screen is
open, and neither hears nor sends APRS meanwhile. Voice has been tried on the
RAK2287 and on a MeshAdv HAT; other HATs are untried.

**Before you use it:** it needs an amateur licence where that frequency is an
amateur band, your callsign is sent with every transmission, and it is not
encrypted. **Set a settings password**: without one, anyone who can open the page
can transmit. A transmission stops when you let go, when the page loses the Pi,
or after 30 seconds. During a call the station holds its own beacons and
digipeating.

Speech is coded with [Codec2](https://github.com/drowe67/codec2) (David Rowe and
contributors, LGPL 2.1), used as installed by the system.

### Parrot mode: testing range alone

Leave one station at home with **Parrot mode** ticked (Settings → Voice; Voice over LoRa must be
ticked too) and take a second one, or a pager or T-Deck, out with you.

- **It answers by itself,** only your own callsign (any number) unless you list others.
- **Each time you talk and release,** it records the transmission, sends its report, then after
  a few seconds **sends the same packets back**, so you hear how you arrived. Lost packets stay
  lost.
- **Damaged 2400 EC packets** (bad CRC) are repaired where possible, as the pager does, and the
  record counts them. A callsign or position is never taken from one.
- **Recordings** are on the home station's Recordings page (under Calls): audio, your position and distance (when
  your radio sends a position), lost and damaged packets, RSSI, SNR and the noise floor (not on
  concentrator boards). Each has a packet log with the raw bytes, and all of them download as a
  spreadsheet. They are kept in `/etc/lora-aprs-pi/recordings` until you delete them; recording
  stops when less than 200 MB is free.
- **No headset is needed** on the home station.
- **The echo's power** is the *Voice power* setting, and can't be more than *Maximum power at the
  antenna* under Radio, so raise that too if you want a strong echo.

On the station you take with you, tick **Record my range tests** (leave Parrot mode off), and
**Use the GPS position** under Station. Its Recordings page then keeps, for each transmission: what you
sent, what the parrot heard, the echo (audio, lost packets, how many came back identical), RSSI,
SNR, noise floor, your position, speed, distance and the GPS time. A call that gets no answer is
recorded too, with where you were.

This is a loopback test with one operator, not a contact.

### Neural voice (Pi to Pi only)

Two more choices under **Speech**, **Neural** and **Neural EC**, send the same 2400 bit/s as
Codec2 but rebuild the voice with a neural network, and remove background noise from the
microphone first. They are very experimental: tried on two Raspberry Pi 4s, not on a Pi 3 or
smaller. A pager or T-Deck can't play them, and both Pis need the same version of this software.

- **Neural** sends a packet every 160 ms and has no error correction.
- **Neural EC** repairs damaged packets and fills in lost ones, like 2400 EC. It is on the air
  more: about 86% of the time against 64%. Lost and damaged packets have so far been tried only
  in simulation.

They need libraries that `install.sh` doesn't build. On each Pi, from this folder:

```
sudo apt install git wget autoconf automake libtool
tools/neural-voice/build.sh
sudo tools/neural-voice/build.sh --install
sudo ./install.sh
```

The build downloads [Opus](https://github.com/xiph/opus) and
[RNNoise](https://github.com/xiph/rnnoise) with their trained models into `~/neural-voice`, and
takes a while. It was tried with Opus `02ba31e` and RNNoise `70f1d25`, from sources copied to the
Pi; downloading them fresh with this script has not been tried yet.
`tools/neural-voice/try.sh` then lets you hear yourself through it, with no radio.

The voice is made by FARGAN (part of Opus, Xiph.Org) and the noise removal is RNNoise, both BSD
licensed. The lookup tables in `tools/neural-voice/tables.bin` were trained for this project on
[LibriSpeech](https://www.openslr.org/12) (CC BY 4.0).

### Range test: 29.75 km (18.5 miles)

**19 December 2026.** Voice over LoRa between two Raspberry Pi 4s with MeshAdv HATs (E22-400M30S).
The base, on a hill near Gilroy, California, ran in parrot mode: it recorded each transmission and
sent it straight back. The car was parked 29.75 km away, with its position from GPS. 433.2 MHz,
SF7, 125 kHz, Codec2 2400 with error correction.

**Path:** line of sight. The car was on a peak with a clear path to the hill where the base was,
about the best case for this distance. Don't expect it from ordinary ground.

**Antennas:** base, a Comet GP-3 fiberglass vertical, 25 feet (7.6 m) above the ground; car, a
TX400-BLG-55 fiberglass antenna (6 dBi) on the roof, 4.5 feet (1.4 m) above the ground. The powers
below are what went to the antenna, before antenna gain and not counting any cable loss.

| Car power | Base power | Transmissions | Car to base: base station received | Base to car: car got back |
|---|---|---|---|---|
| 1 W | 1 W | 4 | 351 of 378 (93%) | 338 of 351 (96%) |
| 0.32 W | 1 W | 2 | 158 of 170 (93%) | 152 of 158 (96%) |
| 0.16 W | 1 W | 3 | 233 of 274 (85%) | 148 of 150 (99%), two transmissions; the third didn't come back |

The figures are packets. The base can only send back what it received, so the last column is
counted out of that. Both ends kept their own records and
audio. Signal at the base was about -92 to -95 dBm, with average SNR between -1 and -5 dB. Lost
speech was partly filled in by the receiver: at the base, 1.8% of speech was silent overall, and
3.9% at 0.16 W. Repair of damaged packets on this radio was added to the Pi software after the
test, so it played no part in these figures.

## MQTT (the LoRa APRS map)

Settings → **Relay and internet** → Share with the map sends what this station hears to the
[tiles.aivu.com/lora](https://tiles.aivu.com/lora) map, and lets the developers see how
the network is doing and where problems are: signal strength
and quality (RSSI, SNR, frequency offset), the noise floor and damaged frames. Every station that reports makes the picture of real
conditions better.

The details are already filled in (server `mqtt.lora-aprs.org`, port `1884`, user `igate`,
password `lora-aprs`, topic `lora-aprs`); tick the box and save. It needs your callsign,
and an internet connection, so it stays quiet while the Pi is on its own hotspot.

- **What it sends**, under `lora-aprs/<your callsign>/`: each packet heard except messages (the
  same content that is on the air and on APRS-IS) with its signal figures; the size and type of each
  frame sent; and a status line each minute (uptime, noise floor, counts). The lines are laid
  out as the ESP32 iGate's are, so the map treats both alike.
- **What it never sends**: messages (acks, remote commands and bulletins included), though
  they are counted in the status line; your settings, passwords or WiFi details; packets with
  RFONLY or NOGATE anywhere in the path; and the bytes of damaged frames.
- **Please note**: the connection is not encrypted, and the login is shared and public.
  Untick the box to stop at any time. The MQTT switch and Details show whether it is connected and how
  many messages have gone.

## Digipeater

Choose under Settings → Relay and internet:

| Mode | Repeats |
|---|---|
| Off | nothing |
| Fill-in | `WIDE1-1`, and packets addressed to this station's callsign |
| Wide area | also `WIDE2-1` and `WIDE2-2` |

- The first hop not yet used decides:
  `WIDE1-1` and `WIDE2-1` become `MYCALL*`, `WIDE2-2` becomes `MYCALL*,WIDE2-1`.
- Never repeated: our own packets, a packet already repeated in the last 30
  seconds, one this station has already repeated (seen in its path), and any
  path that breaks the WIDEn-N rule. Bigger floods (`WIDE3`+) are not served.
- `NOGATE` and `RFONLY` packets **are** repeated: those words mean "keep it on
  RF", not "don't repeat".
- With Timing on **Standard** (the default) a repeat waits a random 0.5 to 2 seconds, so digipeaters that
  heard the same packet don't all transmit at once.

## Switches on this branch

All off by default, so a station upgraded from the main program transmits as before. A settings file from the
2026-11 test build keeps what it had. None of them has been tested on the air in this branch.

| Setting | What it does |
| --- | --- |
| Radio → **Listen before talk** | Beacons, status messages, repeats, messages and phone packets wait for a free channel (two free channel checks in a row); after 10 seconds busy a repeat is dropped and the others are tried again later. Voice does not wait. HAT and module boards only: **a concentrator (gateway) board cannot check the channel**, so the box does nothing there. |
| Digipeater → Timing **Late** | Repeats after about 1.4 to 2.4 packet air times, and drops its repeat if another digipeater is heard repeating the packet first. |
| Digipeater → Timing **Early** | For a high site: repeats within 0.2 air times and never drops its repeat. |
| Beacon → Smart Beaconing → **Send one more beacon when nobody repeated the last one** | One retry 15 to 30 seconds later; none after two unrepeated beacons in a row. |
| Beacon → Smart Beaconing → **Slow down on a slow radio** | The fast rate is never faster than 30 air times, and beacons are at least 8 air times apart. |
| Beacon → **Auto reduced power** | Lowers beacon power while a LACF 3 digipeater reports a strong signal; needs LACF 3 beacons. |

With MQTT on, voice packets are never recorded; other frames the station cannot read, and CRC errors (a damaged
voice packet among them), are still reported. A decoded LACF 3 packet is reported with its bytes as received, so
what compression saved can be measured (not for RFONLY or NOGATE paths).

## Hearing your beacon repeated

When a digipeater repeats this station's beacon and the station hears the
repeat, **Packets heard** marks it **Your beacon, via** the digipeater, with how
well you heard the repeat. **Stations → Who hears you** gathers this per station.

## Transmit power

The page asks for the **maximum power at the antenna**. E22 modules have an
amplifier after the radio chip, so the station sets the chip from a measured table of what each module
puts out, never above the chip limit:

| Board | Amplifier | Chip limit | About at the antenna |
|---|---|---|---|
| MeshAdv-Pi HAT, E22-400M33S / E22-900M33S | measured, see below | 22 dBm | about 30 dBm (1 W) |
| MeshAdv-Pi HAT, E22-400M30S / E22-900M30S | measured, see below | 22 dBm | about 29 dBm (0.8 W) |

The default is the 33S. The figures are from one module of each kind; measure your output if it matters.

**The 33S curve was measured, and it falls well short of 33 dBm.** Ebyte gives no power table for
the E22-400M33S, and the old rule (chip plus 25 dB) claimed 33 dBm at the chip limit of 8. One
module, measured at 433.775 MHz on a power bank (20 December 2026), gave:

| Chip setting (dBm) | 0 | 2 | 4 | 6 | 8 | 10 | 12 | 14 | 16 | 18 | 19 | 20 | 21 | 22 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| At the antenna (dBm) | 14.1 | 15.9 | 17.6 | 19.3 | 21.1 | 23.0 | 24.3 | 25.8 | 27.2 | 28.6 | 29.0 | 29.5 | 30.0 | 30.3 |

So the full chip drive of 22 gives about 30 dBm, not 33. The chip limit is 22, the chip's own maximum.
Ebyte gives no official safe drive level; the module measured here ran many beacons at 22 with no sign of
trouble, but harmonics at that setting have not been measured on this hat. The output rose
more slowly above chip 18 and was only 0.3 dB higher from 21 to 22. The same result came on a
power bank and on a plug-in supply (4.93 V at the Pi's pins during transmit), so the module looks
to be the limit. Other modules may differ.

One **M30S** module, measured the same way, gave 17.6 dBm at chip 4, 22.5 at chip 10, 27.7 at chip 18 and 29.1 at
chip 22: below Ebyte's manual at higher power, and no rise from chip 18 to 22 on the second pass.
At the same chip setting the two modules matched at low drive; the M33S was about 1 dB stronger near the top.

## Radio settings

The defaults are the LoRa APRS standard used in North America and Europe:
433.775 MHz, SF12, 125 kHz, coding rate 4/5, sync word 0x12, CRC on. Every
station you want to hear must use the same frequency, SF, bandwidth and coding
rate.

## RAK2287 concentrator: SF5 to SF12 at once

A RAK2287 (SX1302 concentrator, 433 MHz version, on RAK's Pi HAT) can be used
instead of an SX1262 HAT. It decodes **all spreading factors, SF5 to SF12, at the
same time** (so far tried with SF7 and SF12), and the digipeater repeats each
packet on the SF it was heard on. It transmits one packet at a time.

Install with the concentrator part turned on (this also sets up the serial port for
the HAT's GPS; Bluetooth stays on). On the Pi:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/radiohound/lora-aprs-pi.git
cd lora-aprs-pi
sudo CONCENTRATOR=1 ./install.sh
sudo reboot
```

**[The concentrator page](docs/concentrator.md)** covers setup, power levels,
what has been tested, extra receive frequencies, troubleshooting and ideas for
later.

The setup page also lists a few other SX1302 HATs, the Ebyte E106-433G27P2 module, and
the Nebra Outdoor Gen 1 miner: see
[HATs and modules](docs/concentrator.md#hats-and-modules).

## Reaching it from elsewhere

- **On the same network**: `http://<pi-name>.local`, or its address (`hostname -I` on the
  Pi shows it).
- **From anywhere**: [Tailscale](https://tailscale.com) gives your own devices a private
  link. On the Pi run `curl -fsSL https://tailscale.com/install.sh | sh`, then
  `sudo tailscale up` and approve it; install the Tailscale app on your phone or computer
  with the same account; then open `http://` and the Pi's 100.x address (`tailscale ip -4`).
  Use the address or the plain hostname: the page refuses other names (such as the long
  `….ts.net` one) on purpose, to protect against DNS rebinding. Set a settings password.
- **A terminal only**: Raspberry Pi Connect (`sudo apt install rpi-connect-lite`, then
  `rpi-connect on`, `rpi-connect signin` and `loginctl enable-linger`) gives a shell on the
  Pi from connect.raspberrypi.com.

## Settings from a terminal

The settings are one file, `/etc/lora-aprs-pi/config.json` (readable by root, as it holds
passwords).

- Read them: `sudo cat /etc/lora-aprs-pi/config.json`, or without passwords
  `curl -s http://localhost/api/settings | python3 -m json.tool`.
- Change one, checked and applied at once, as the page does (add
  `-H 'X-Station-Password: …'` if a settings password is set):
  ```
  curl -s -X POST http://localhost/api/settings -H 'Content-Type: application/json' \
    -H 'Origin: http://localhost' -d '{"digi":{"mode":"wide"}}'
  ```
  It answers `{"errors": {}}`, or names the field that needs fixing.
- Or edit the file (`sudo nano /etc/lora-aprs-pi/config.json`), then restart the station
  with `sudo systemctl restart lora-aprs-pi`. It reads the file only when it starts, and
  saving on the page rewrites it.
- Status: `curl -s http://localhost/api/status | python3 -m json.tool`. Send a beacon now:
  `curl -s -X POST http://localhost/api/beacon -H 'Content-Type: application/json' -H 'Origin: http://localhost' -d '{}'`.
- Log: `journalctl -u lora-aprs-pi -f`.

## Trying it without a Pi

On any computer with Python 3 and make:

```bash
make test       # runs all the tests
make run        # a pretend radio at http://localhost:8080
```

With the pretend radio a few made-up stations are heard now and then, a pretend digipeater
repeats your beacon, and a pretend iGate (N0DEMO-10) answers **Ask how it hears you**.
Run this way it never connects to APRS-IS or the map, so nothing made up gets out.

## Files

| Path | What it is |
|---|---|
| `lora_aprs_pi/sx126x.py` | SX1262 / SX1268 radio driver (spidev + lgpio) |
| `lora_aprs_pi/sx1302.py` | RAK2287 / SX1302 concentrator driver (runs `concentrator/lora_conc`) |
| `concentrator/` | `lora_conc` (C, on Semtech's sx1302_hal), its Makefile and the RAK2287 HAL patch |
| `docs/concentrator.md` | The RAK2287 concentrator: setup, limits, test results and ideas |
| `lora_aprs_pi/hardware.py` | Board pin profiles and the power limits |
| `lora_aprs_pi/frames.py` | LoRa APRS frames |
| `lora_aprs_pi/voice.py`, `talk.py`, `voicefec.py` | Voice over LoRa: playing what is heard, sending from the microphone, 2400 EC |
| `lora_aprs_pi/voicecall.py`, `callctl.py`, `voicelink.py` | Voice calls: the rules, carrying them out, and the other voice packets |
| `tools/voice_timing.py` | Can this Pi's concentrator send voice packets on time? (it transmits) |
| `lora_aprs_pi/ble_tnc.py`, `ax25kiss.py` | Bluetooth LE TNC for a phone app: the BlueZ GATT service and pairing, and the AX.25 / KISS conversion with the rules for what a phone may send |
| `lora_aprs_pi/aprs.py` | Building beacons, reading received packets |
| `lora_aprs_pi/messages.py` | APRS messages: conversations, acks, retries, group text, bulletins, delete and undo |
| `lora_aprs_pi/emoticons.py` | ASCII emoticons the page draws as icons |
| `lora_aprs_pi/station.py` | The station: radio loop, heard list, beacons |
| `lora_aprs_pi/stationlog.py` | What is known about each other station, and the Stations pages' data |
| `lora_aprs_pi/mapfeed.py` | Who hears whom from the public map, for the Map and Stations pages |
| `lora_aprs_pi/maps.py`, `pmtiles.py`, `regions.json` | The downloaded maps: cutting a state or country out of the large map files, and the outlines |
| `lora_aprs_pi/igate.py` | APRS-IS connection, passcode, gating rules |
| `lora_aprs_pi/static/symbols/` | The APRS symbol pictures shown in Settings: the [aprs.fi set by OH7LZB](https://github.com/hessu/aprs-symbols), under its own terms (see the README there) |
| `lora_aprs_pi/channel.py` | How busy the channel has been: air time by minute and hour |
| `lora_aprs_pi/mqtt.py` | The map feed: event lines and a small MQTT client |
| `lora_aprs_pi/digi.py` | Digipeater path rules |
| `lora_aprs_pi/smartbeacon.py` | Smart Beaconing: beacon rate from speed, extra beacons on turns |
| `lora_aprs_pi/sim_radio.py` | The pretend radio used by `make run` and the tests |
| `lora_aprs_pi/web.py`, `static/` | The web page and its API |
| `lora_aprs_pi/wifi.py` | WiFi and the hotspot, through NetworkManager |
| `lora_aprs_pi/gps.py` | Optional NMEA GPS on a serial port |
| `/etc/lora-aprs-pi/config.json` | Your settings, on the Pi |
| `/etc/lora-aprs-pi/messages.json` | Your messages, groups and quick replies |
| `/etc/lora-aprs-pi/stations.json` | The stations heard, for the Stations pages |
| `/etc/lora-aprs-pi/channel.json` | The air time counted for the Channel page |
| `/etc/lora-aprs-pi/maps/` | The downloaded maps |

Logs: `journalctl -u lora-aprs-pi -f`

## Troubleshooting

- **"No answer from the radio"** or **"No answer from the gateway module"**: the HAT or
  module isn't seated, or the wrong board is selected. The log has the details.
- **"SPI isn't on yet"**: restart the Pi after installing.
- **"GPIO nn is in use by another program"**: something else is using the HAT,
  such as meshtasticd or Dire Wolf with LoRa. Stop it first.
- **No hotspot appears**: there is none while an Ethernet cable is connected; use the
  Pi's Ethernet address. WiFi needs a country set
  (`sudo raspi-config` → Localisation → WLAN country), and NetworkManager, which
  Raspberry Pi OS Bookworm uses by default. Some USB WiFi adapters can't be a hotspot,
  the one in a Nebra miner included; the Network page says so.
- **Nothing heard**: check the antenna, and that the frequency, SF, bandwidth and
  coding rate match the stations around you.
- **aprs.fi credits another iGate for a packet this station gated**: APRS-IS keeps
  only the first copy of a packet and drops copies arriving in the next 30 seconds
  or so. Whichever iGate is fastest gets the credit; **Packets heard** still says
  Gated.
- **Your digipeating doesn't show on aprs.fi**: same reason. When an iGate hears the
  original directly, the repeated copy arrives later and is dropped as a
  duplicate. Check a nearby station's own log for `MYCALL*` in the path instead.
- **Noise floor high**: first find whether it comes in through the antenna. With the
  beacon and digipeater off (never transmit without an antenna), unscrew the antenna: the
  reading then is the board's own floor (about −97 dBm on a MeshAdv E22). If it drops a
  lot, something near the antenna or its cable is the source. Common ones: an Ethernet
  cable plugged into the Pi (the biggest one in testing: use WiFi, or a ferrite and
  shielded cable), a nearby power supply, and other 433 MHz radios close by. An SDR shows
  what is on the air: busy 433.92 MHz household sensors 150 kHz away can raise the reading
  without filling the LoRa channel itself.
- **Many packets fail the CRC**: usually weak stations at the edge of what SF12 can hear,
  or a high noise floor (above). Strong packets decoding with a positive SNR means the
  channel itself is fine.
- **GPS step fails**: "not connected" is the device name (try the buttons under the box, or
  unplug and plug in again); "no data" or "garbled" is the baud rate (USB `ttyACM` GPSes
  ignore it; `ttyUSB` and `serial0` ones usually want 9600). The GPS inside the first Nebra miners
  [needs its port turned on](docs/concentrator.md#the-gps-on-the-first-nebra-miners). With no GPS at the site, leave
  the device box empty.

## Licence

MIT.

Included with it, under their own licences:

- [MapLibre GL JS](https://github.com/maplibre/maplibre-gl-js) 5.24.2 (BSD 3-clause) and
  [PMTiles](https://github.com/protomaps/PMTiles) 4.5.0 (BSD 3-clause, with fflate, MIT), in
  `lora_aprs_pi/static/vendor/`
- Noto Sans, for the map's labels (SIL Open Font License), in `lora_aprs_pi/static/fonts/`
- the APRS symbol pictures (see the README beside them)

The state and country outlines are from the US Census Bureau and Natural Earth (public domain).
Downloaded maps are © [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors (ODbL),
on the [Protomaps](https://protomaps.com) base map.
