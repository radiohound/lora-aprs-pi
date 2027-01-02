// LoRa APRS Pi web page. Plain JavaScript, no libraries, works with no internet.
"use strict";

const $ = (sel) => document.querySelector(sel);
const START_HASH = location.hash;     // before show() rewrites it: messages.js reads a link like #messages/thread/N0TEST-7 from here
let password = "";            // asked for once if the station has a settings password
let options = null;           // boards and symbols, from /api/settings
let lastHeardId = 0;
let unseen = 0;
let lastStatus = null;

// ---------- talking to the station ----------

async function api(path, body) {
  const opts = { headers: {} };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  if (password) opts.headers["X-Station-Password"] = password;
  let res = await fetch(path, opts);
  if (res.status === 401) {
    const typed = prompt("Settings password");
    if (typed === null) throw new Error("A password is needed to change settings.");
    password = typed;
    opts.headers["X-Station-Password"] = password;
    res = await fetch(path, opts);
    if (res.status === 401) { password = ""; throw new Error("That password is not right."); }
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok && !data.errors) throw new Error(data.error || `The station answered ${res.status}.`);
  return data;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;   // never innerHTML: packets come off the air
  return e;
}

function ago(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min ago`;
}

function inMinutes(s) {
  if (s < 90) return `${s} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return m ? `${h} h ${m} min` : `${h} h`;
}

// ---------- places and pages ----------

// Each page: the place in the menu it belongs to, and the section that shows it. The settings
// pages are parts of one form, so that one Save covers them all.
const PAGES = {
  status:   { place: "status",   section: "status",   hash: "status" },
  around:   { place: "stations", section: "around",   hash: "stations" },
  hears:    { place: "stations", section: "hears",    hash: "stations/hears-you" },
  one:      { place: "stations", section: "one",      hash: "stations/call", menu: "around" },      // one station
  compare:  { place: "stations", section: "compare",  hash: "stations/compare" },
  channel:  { place: "stations", section: "channel",  hash: "stations/channel" },
  heard:    { place: "stations", section: "heard",    hash: "stations/heard" },
  messages: { place: "messages", section: "messages", hash: "messages" },
  map:      { place: "map",      section: "map",      hash: "map" },
  coverage: { place: "map",      section: "map",      hash: "map/heard" },
  offline:  { place: "map",      section: "offline",  hash: "map/offline" },
  calls:    { place: "calls",    section: "voice",    hash: "calls", own: true },      // what the place itself opens
  recordings: { place: "calls",  section: "recordings", hash: "calls/recordings" },
  station:  { place: "settings", section: "settings", hash: "settings/station", title: "Station",
              lede: "Who this station is, and where it is." },
  radio:    { place: "settings", section: "settings", hash: "settings/radio", title: "Radio",
              lede: "The radio hardware, and how it talks." },
  beacon:   { place: "settings", section: "settings", hash: "settings/beacon", title: "Beacon",
              lede: "When and how this station announces itself. Who it is and where it is are under Station." },
  relay:    { place: "settings", section: "settings", hash: "settings/relay", title: "Relay and internet",
              lede: "What this station passes on for others." },
  phone:    { place: "settings", section: "settings", hash: "settings/phone", title: "Phone",
              lede: "A phone app connected to this station over Bluetooth." },
  voice:    { place: "settings", section: "settings", hash: "settings/voice", title: "Voice",
              lede: "Talk with a pager or T-Deck through a USB headset on the Pi. Not encrypted." },
  network:  { place: "settings", section: "settings", hash: "settings/network", title: "Network",
              lede: "How you reach this page." },
};
const SECTIONS = ["status", "around", "hears", "one", "compare", "channel", "heard", "map", "offline", "messages", "voice", "recordings", "settings"];
const STATION_TABS = ["summary", "numbers", "who", "way"];
let page = null;
let openCall = "";            // the station the page "one" shows
let openTab = "summary";      // and which of its tabs

// What the address after # asks for. Links made before the menu still work.
function pageFor(hash) {
  const [a, b, ...rest] = hash.replace(/^#/, "").split("/");
  if (a === "settings") return PAGES[b] && PAGES[b].section === "settings" ? b : "station";
  if (a === "stations") {
    if (b === "call" && rest.length) {
      try { openCall = decodeURIComponent(rest[0]).toUpperCase(); } catch (e) { return "around"; }
      openTab = STATION_TABS.includes(rest[1]) ? rest[1] : "summary";
      return "one";
    }
    return b === "heard" ? "heard" : b === "hears-you" ? "hears" : b === "compare" ? "compare" : b === "channel" ? "channel" : "around";
  }
  if (a === "calls" || a === "voice") return b === "recordings" ? "recordings" : "calls";      // "voice": links made before
  if (a === "map") return b === "heard" ? "coverage" : b === "offline" ? "offline" : "map";
  if (a === "wifi") return "network";
  return PAGES[a] ? a : "status";
}

function show(name) {
  const from = page;
  page = PAGES[name] ? name : "status";
  document.body.dataset.page = page;
  const p = PAGES[page];
  for (const s of SECTIONS) $(`#tab-${s}`).hidden = s !== p.section;
  mark();
  if (page === "heard") { unseen = 0; badge(); }
  if (p.section === "settings") showSettingsPage(page, from);
  if (page === "messages" && typeof messagesShown === "function") messagesShown();   // (messages.js loads after this file)
  // messages.js keeps its own address for a conversation, so leave that one as it is
  const hash = page === "one" ? `${p.hash}/${encodeURIComponent(openCall)}${openTab === "summary" ? "" : `/${openTab}`}` : p.hash;
  if (page !== "messages" || !location.hash.startsWith("#messages")) history.replaceState(null, "", `#${hash}`);
  if (from && (from !== page || page === "one")) window.scrollTo(0, 0);
  if (p.place === "stations" && typeof stationsShown === "function") stationsShown(page);   // (stations.js and voice.js load later)
  if (p.place === "calls" && typeof callsShown === "function") callsShown();
  if (p.place === "map" && typeof mapShown === "function") mapShown(page);      // (map.js loads later too)
  if (page === "status" && typeof panelShown === "function") panelShown();      // (panel.js loads later too)
}
window.addEventListener("hashchange", () => show(pageFor(location.hash)));

// The pages of a place that can be opened now (Calls only once voice is chosen).
function pagesOf(place) {
  return [...document.querySelectorAll(`.menu .pages[data-of="${place}"] a`)].filter((a) => !a.hidden);
}

// Shows where you are in the menu: the place you are in opens, if it has more than one page.
function mark() {
  subnav();
  const p = PAGES[page], one = pagesOf(p.place).length < 2;
  for (const g of document.querySelectorAll(".menu .pages")) g.hidden = g.dataset.of !== p.place || one;
  for (const a of document.querySelectorAll(".menu .place")) {
    const here = a.dataset.place === p.place;
    a.classList.toggle("here", here);
    if (here && (one || p.own)) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  for (const a of document.querySelectorAll("a[data-page]")) {
    if (a.dataset.page === (p.menu || page)) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

// On a narrow screen the pages of the place you are in are a row of buttons above the page.
function subnav() {
  const links = pagesOf(PAGES[page].place);
  $("#subnav").hidden = links.length < 2;
  $("#subnav").replaceChildren(...links.map((a) => { const c = a.cloneNode(true); c.removeAttribute("id"); return c; }));
}

function badge() {
  for (const b of document.querySelectorAll(".heard-n")) {
    b.hidden = unseen === 0;
    b.textContent = unseen > 99 ? "99+" : String(unseen);
  }
}

// A dot in the menu on a page that still needs something before the station can do its job.
function needs() {
  const s = lastStatus, wants = new Set();
  if (s && s.callsign === "N0CALL") wants.add("station");
  if (s && s.radio.state === "error") wants.add("radio");
  for (const a of document.querySelectorAll("a[data-page]")) a.classList.toggle("needs", wants.has(a.dataset.page));
  $("#t-settings").classList.toggle("needs", wants.size > 0);
}

// ---------- status ----------

// ---------- the pairing window ----------

// While a phone is asking to pair, the number it needs comes up over whatever page is open.
const PAIR = { number: null, hidden: null };     // the number on show, and one put away with Hide

function pairWindow(bl) {
  const box = $("#pair");
  if (bl.passkey) {
    if (bl.passkey === PAIR.hidden) return;
    PAIR.number = bl.passkey;
    $("#pair-number").textContent = `${bl.passkey.slice(0, 3)} ${bl.passkey.slice(3)}`;
    $("#pair-name").textContent = bl.name;
    $("#pair-left i").style.width = `${Math.round(bl.passkey_left * 100)}%`;
    $("#pair-close").textContent = "Hide";
    box.classList.remove("done");
    if (!box.open) box.showModal();
  } else if (PAIR.number) {
    // the number has gone: the phone has paired, or the attempt is over
    PAIR.number = null;
    if (typeof bl.paired_s_ago === "number" && bl.paired_s_ago < 15) {
      $("#pair-close").textContent = "Close";
      box.classList.add("done");
    } else box.close();
  }
}

$("#pair-close").addEventListener("click", () => $("#pair").close());
$("#pair").addEventListener("close", () => {          // the button or Esc, while a number was up
  if (PAIR.number) PAIR.hidden = PAIR.number;
  PAIR.number = null;
});

function renderStatus(s) {
  pairWindow(s.ble);
  renderLacf(s.lacf, s.neighbours);
  lastStatus = s;
  if (typeof messagesStatus === "function") messagesStatus(s.messages);
  $("#callsign").textContent = s.callsign === "N0CALL" ? "LoRa APRS Pi" : s.callsign;
  $("#sim").hidden = !s.simulate;
  if ($("#t-voice").hidden === !!s.voice) {          // no sign of voice until it is chosen in Settings
    $("#t-voice").hidden = !s.voice;
    mark();
  }
  if (!s.voice && PAGES[page].place === "calls") show("status");
  const r = s.radio;
  const lamp = $("#lamp");
  const radioText = `${r.freq_mhz.toFixed(3)} MHz, SF${r.sf}, ${r.bw_khz} kHz, CR 4/${r.cr}`;
  const justSent = s.beacon.last && Date.now() / 1000 - s.beacon.last.time < 6;
  if (r.state === "error") {
    lamp.dataset.state = "error";
    $("#lamp-text").textContent = `Radio problem: ${r.error}`;
  } else if (r.state !== "ok") {
    lamp.dataset.state = "starting";
    $("#lamp-text").textContent = "Starting the radio…";
  } else if (justSent) {
    lamp.dataset.state = "tx";
    $("#lamp-text").textContent = `Sent a beacon (${s.beacon.last.airtime_ms} ms on air)`;
  } else {
    lamp.dataset.state = "ok";
    $("#lamp-text").textContent = `Listening on ${r.freq_mhz.toFixed(3)} MHz`;
  }

  showBoardResult();

  $("#s-radio").textContent = r.state === "error" ? r.error : radioText;
  $("#s-radio").className = r.state === "error" ? "bad" : "";
  $("#s-noise-row").hidden = r.measures_noise === false;
  // What the receiver hears between packets. A MeshAdv E22 board on a quiet site reads about -100 dBm
  // (the hill station does); much higher means something near the antenna is drowning out weak stations.
  const nf = r.noise;
  if (r.measures_noise === false) {              // the SX1302 concentrator has no idle-channel reading
    $("#s-noise").textContent = "Not available on this board";
    $("#s-noise").className = "";
  } else if (!nf) $("#s-noise").textContent = "Measuring…";
  else {
    const loud = nf.avg_dbm > -85, noisy = nf.avg_dbm > -97;
    $("#s-noise").textContent = `${nf.avg_dbm} dBm over the last ${nf.samples} s (${nf.min_dbm} to ${nf.max_dbm}). `
      + (loud ? "Much too high: something near the antenna is drowning out weak stations."
         : noisy ? "A little high: the weakest stations may be missed." : "Quiet.");
    $("#s-noise").className = loud ? "bad" : "";
  }
  $("#s-board").textContent = r.board;
  const apNow = s.beacon.auto_power;
  if (apNow.on && apNow.level_dbm < apNow.max_dbm) {
    $("#s-power").textContent =
      `Beacons now about ${apNow.level_dbm} dBm at the antenna (auto reduced). Set maximum ${r.antenna_dbm} dBm, used for repeats.`;
  } else {
    $("#s-power").textContent = `About ${r.antenna_dbm} dBm at the antenna (chip set to ${r.chip_dbm} dBm)`;
  }
  // Next to the power box in Settings: the box is the maximum; say what beacons actually use.
  const pn = $("#power-now");
  pn.hidden = !apNow.on;
  if (apNow.on) pn.textContent = apNow.level_dbm < apNow.max_dbm
    ? `Auto reduced power is on: beacons are going out at about ${apNow.level_dbm} dBm right now. This box is the maximum.`
    : `Auto reduced power is on: beacons are at the maximum right now. This box is the maximum.`;
  const ap = s.beacon.auto_power;
  $("#s-autopower-row").hidden = !ap.on;
  if (ap.on) $("#s-autopower").textContent =
    `Auto reduced: about ${ap.level_dbm} dBm at the antenna (set maximum ${ap.max_dbm} dBm). ${ap.note}.`;


  const g = s.gps;
  renderGps(g);

  const c = s.counts;
  $("#s-counts").textContent =
    `${c.rx_ok} received, ${c.rx_dropped} dropped` + (c.crc ? ` (${c.crc} damaged: failed the CRC)` : "") + `, ${c.tx} sent, ${c.repeated} repeated, ${c.gated} gated`
    + (c.channel_busy || c.cancelled ? `; channel busy ${c.channel_busy} times, gave up ${c.gave_up}, ${c.cancelled} repeats cancelled` : "");
  const dg = s.digi;
  $("#s-digi").textContent = { off: "Off", "fill-in": "Fill-in (WIDE1-1)", wide: "Wide area (WIDE1-1 and WIDE2-N)" }[dg.mode]
    + (dg.mode !== "off" && dg.timing !== "standard" ? `, ${dg.timing}` : "")
    + (dg.waiting ? `, ${dg.waiting} waiting to go out` : "");

  const ig = s.igate;
  const igText = { off: "iGate is off", "needs a callsign": "Set your callsign to start the iGate", offline: "Not connected in simulate mode",
                   connecting: "Connecting…", error: `Can't reach the server: ${ig.error}` };
  if (ig.state === "connected") {
    $("#s-igate").textContent = ig.verified
      ? `Logged in to ${ig.server}, ${ig.sent} lines sent`
      : `Logged in to ${ig.server} but NOT verified: packets won't be gated. Check the callsign or passcode.`;
    $("#s-igate").className = ig.verified ? "good" : "bad";
  } else {
    $("#s-igate").textContent = igText[ig.state] || ig.state;
    $("#s-igate").className = ig.state === "error" ? "bad" : (ig.state === "off" || ig.state === "needs a callsign") ? "warn" : "";
  }
  const mq = s.mqtt;
  const mqText = { off: "Off", "needs a callsign": "Set your callsign to start MQTT", offline: "Not connected in simulate mode",
                   connecting: "Connecting…", error: `Can't reach the server: ${mq.error}` };
  $("#s-mqtt").textContent = mq.state === "connected"
    ? `Connected to ${mq.server}, ${mq.sent} messages sent` : (mqText[mq.state] || mq.state);
  $("#s-mqtt").className = mq.state === "connected" ? "good" : mq.state === "error" ? "bad" : "";
  const bl = s.ble;
  const blText = { off: "Off", "needs a callsign": "Set your callsign to start Bluetooth", starting: "Starting…",
                   advertising: "Waiting for a phone", connected: "Phone connected", listening: "Phone connected and listening",
                   unavailable: `Not available: ${bl.error}` };
  let blLine = blText[bl.state] || bl.state;
  if (bl.passkey) blLine = `Type this passkey on the phone: ${bl.passkey}`;
  else if (bl.enabled && bl.name && ["advertising", "connected", "listening"].includes(bl.state)) blLine += ` (${bl.name}; ${bl.sent} sent, ${bl.refused} refused)`;
  if (bl.unpaired) blLine = bl.passkey
    ? `Not paired yet. Type this passkey on the phone: ${bl.passkey}`
    : "Phone connected but not paired: it can receive, but nothing it sends gets through. Disconnect in the app, connect again and type the passkey shown here.";
  $("#s-ble").textContent = blLine;
  $("#s-ble").className = bl.unpaired && !bl.passkey ? "bad" : bl.passkey || bl.state === "listening" ? "good" : bl.state === "unavailable" ? "bad" : "";
  if (!s.network) {
    $("#s-net").textContent = s.simulate ? "Not managed in simulate mode" : "Not managed by this program";
  } else {
    const n = s.network;
    $("#s-net").textContent = n.mode === "hotspot" ? `Hotspot "${n.ssid}" at ${n.ip}`
      : n.mode === "client" ? `${n.ssid}, ${n.ip || "no address yet"}`
      : n.ethernet ? "not connected" : (n.note || "Not connected");
    if (n.ethernet) $("#s-net").textContent = `Ethernet, ${n.ethernet}. WiFi: ${$("#s-net").textContent}`;
  }

  const b = s.beacon;
  const st = b.status || {};
  const sb = b.smart;
  const sbText = !sb ? "" : !sb.on ? ` Smart Beaconing is ticked but ${sb.note}.`
    : sb.speed_mph == null ? ` Smart Beaconing: no moving GPS fix, so one every ${inMinutes(sb.every_s)}.`
    : ` Smart Beaconing: ${sb.speed_mph} mph` + (sb.course != null ? ` heading ${sb.course}°` : "")
      + `, one about every ${inMinutes(sb.every_s)}` + (sb.last_reason === "turn" ? ", the last one for a turn." : ".")
      + (sb.fast_limited ? ` The fast rate is held to ${inMinutes(sb.fast_s)} because of the radio's slow speed (30 air times).` : "")
      + (sb.last_reason && sb.last_reason.startsWith("retry") ? " The last one was a retry: no digipeater had repeated the one before." : "")
      + (sb.heard && sb.heard.retry_on && sb.heard.unheard_in_a_row >= 2 ? " Nobody has repeated the last two beacons, so no retries until one is heard." : "");
  $("#s-beacon").textContent = (b.enabled
    ? `Next beacon in ${inMinutes(b.next_in_s)}.` : "Automatic beacons are off.")
    + sbText + (st.next_in_s != null ? ` Next status message in ${inMinutes(st.next_in_s)}.` : "");
  $("#s-beacon-note").hidden = !b.note;
  $("#s-beacon-note").textContent = b.note || "";
  $("#s-beacon-last").hidden = !b.last;
  if (b.last) $("#s-beacon-last").textContent =
    `Last sent ${ago(b.last.time)}, ${b.last.bytes} bytes\n${b.last.text}`;
  $("#s-version").textContent = `LoRa APRS Pi ${s.version}, running ${inMinutes(s.uptime_s)}`;
  if (typeof panelStatus === "function") panelStatus(s);
  needs();
}

$("#beacon-now").addEventListener("click", async () => {
  const btn = $("#beacon-now");
  btn.disabled = true;
  try { await api("/api/beacon", {}); } catch (e) { alert(e.message); }
  setTimeout(poll, 300);                                   // soon enough to catch the TX lamp lighting
  setTimeout(() => { btn.disabled = false; poll(); }, 1500);
});

// ---------- heard list ----------

// LACF 3: whether the codec is there, and the stations heard using it.
function renderLacf(lacf, rows) {
  const box = $("#s-lacf");
  box.textContent = lacf.available ? "Experimental 3.0.0-dev.2: receiving" : lacf.error;
  box.className = lacf.available ? "" : "bad";
  $("#s-neighbours-box").hidden = !rows.length;
  $("#s-neighbours").replaceChildren(...rows.map(n => {
    const c = n.capabilities;
    const can = !c ? "has not said" : [c.role, `SF${c.sf}`, `${c.bw_khz} kHz`, c.cr, c.power_dbm === null ? null : `${c.power_dbm} dBm`,
      c.plain_only ? "plain content only" : null].filter(Boolean).join(", ");
    return el("li", "", `${n.call}, ${ago(n.last)}, ${n.direct ? "heard directly" : "through a relay"}: ${can}`);
  }));
}

// The GPS row: three steps, each done, not yet, or failed, so it's plain which one is missing.
function renderGps(g) {
  const box = $("#s-gps");
  if (!g) { box.textContent = "No GPS set up (Settings, Station)"; return; }
  const view = g.in_view ? `${g.in_view} satellites in view` : "no satellites in view yet";
  const at = () => `${g.lat.toFixed(5)}, ${g.lon.toFixed(5)}`
    + (g.alt_m !== null ? `, ${Math.round(g.alt_m * 3.28084)} ft` : "")
    + `, ${g.sats} satellites used` + (g.hdop !== null ? `, HDOP ${g.hdop}` : "");
  const st = g.state;
  const connected = st === "not connected"
    ? ["bad", `Not connected: ${g.error || g.device}`] : ["good", `Connected on ${g.device}`];
  const receiving = st === "not connected" ? ["wait", "Receiving data"]
    : st === "no data" ? ["bad", "Connected, but no data is arriving"]
    : st === "garbled" ? ["bad", "Data arrives but is garbled: check the baud rate"]
    : ["good", "Receiving data"];
  const position = ["not connected", "no data", "garbled"].includes(st) ? ["wait", "Position"]
    : st === "no fix" ? ["wait", `No position yet: ${view}. Give it a view of the sky.`]
    : st === "rough fix" ? ["wait", `Rough position (${g.fix_type === 2 ? "2D fix" : "weak geometry"}): ${at()}`]
    : ["good", `Good position: ${at()}`];
  box.replaceChildren(...[connected, receiving, position].map(([kind, text]) => {
    const row = el("div", "step " + kind);
    row.append(el("span", "mark", { good: "✓", bad: "✗", wait: "…" }[kind]), el("span", "", text));
    return row;
  }));
}

function signalBars(rssi, snr) {
  // SNR says more than RSSI about whether the next packet will get through
  const level = snr >= 5 ? 4 : snr >= -2 ? 3 : snr >= -8 ? 2 : snr >= -14 ? 1 : 0;
  const s = el("span", "signal");
  s.setAttribute("aria-label", `Signal ${level} of 4`);
  for (let i = 1; i <= 4; i++) s.append(el("i", i <= level ? "on" : ""));
  return s;
}

function heardItem(e) {
  const li = el("li", e.dir === "tx" ? "sent" : e.text ? "" : "dropped");
  const l1 = el("div", "line1");
  l1.append(el("span", "who", e.source || (e.text ? "?" : "Unreadable packet")));
  if (e.dir === "tx") l1.append(el("span", "tag sent", e.kind === "repeat" ? "Repeated" : e.type === "status" ? "Sent status" : "Sent"));
  if (e.repeating) l1.append(el("span", "tag sent", "Repeated"));
  if (e.own_repeat) {
    const mine = e.type === "message" ? "Your message" : "Your beacon";
    l1.append(el("span", "tag gated", e.repeated_by ? `${mine}, via ${e.repeated_by}` : mine));
  }
  if (e.gated) l1.append(el("span", "tag gated", "Gated"));
  if (e.format === "lacf3") l1.append(el("span", "tag", "LACF 3"));
  l1.append(el("span", "when", ago(e.time)));
  li.append(l1);

  const what = [];
  if (e.dir === "rx") what.push(`${Math.round(e.rssi)} dBm, SNR ${e.snr.toFixed(1)} dB`);
  if (e.dir === "rx" && e.sf) {
    what.push(`SF${e.sf}` + (e.freq_mhz ? ` on ${e.freq_mhz.toFixed(3)} MHz` : "")
      + (e.channel ? ` (channel ${e.channel})` : ""));
  }
  if (e.dir === "tx" && e.channel) what.push(`SF${e.sf} on ${e.freq_mhz.toFixed(3)} MHz (channel ${e.channel})`);
  if (e.dir === "tx" && e.airtime_ms) what.push(`${e.airtime_ms} ms on air`);
  if (e.dir === "tx" && e.power_dbm !== undefined && e.power_dbm !== null) what.push(`about ${e.power_dbm} dBm`);
  if (e.type && e.text) what.push(e.type);
  if (e.type === "message" && e.addressee) what.push(`to ${e.addressee}`);
  if (e.distance_km !== undefined) what.push(`${e.distance_km} km at ${e.bearing}°`);
  if (e.altitude_ft !== undefined) what.push(`${e.altitude_ft} ft`);
  if (e.path) what.push(`via ${e.path}`);
  if (e.not_gated) what.push(`not gated: ${e.not_gated}`);
  if (e.not_repeated) what.push(`not repeated: ${e.not_repeated}`);
  const w = el("div", "what");
  if (e.dir === "rx") { w.append(signalBars(e.rssi, e.snr), " "); }
  w.append(what.join(", "));
  li.append(w);

  if (e.power_next) li.append(el("div", "comment good",
    e.power_next.to < e.power_next.from
      ? `Auto reduced power: next beacon about ${e.power_next.to} dBm (this one went out at ${e.power_next.from} dBm).`
      : e.power_next.to > e.power_next.from
        ? `Auto reduced power: next beacon back up to about ${e.power_next.to} dBm (this one went out at ${e.power_next.from} dBm).`
        : `Auto reduced power: next beacon stays at about ${e.power_next.to} dBm.`));
  if (e.error) li.append(el("div", "comment bad", e.error));
  else if (e.comment) li.append(el("div", "comment", e.comment));
  if (e.text) {
    const d = el("details");
    d.append(el("summary", "", "Packet"), el("pre", "raw", e.text));
    li.append(d);
  }
  li.dataset.time = e.time;
  return li;
}

function renderHeard(items) {
  const list = $("#heard-list");
  for (const e of items.slice().reverse()) {      // oldest first, so the newest ends up on top
    list.prepend(heardItem(e));
    lastHeardId = Math.max(lastHeardId, e.id);
    if ($("#tab-heard").hidden && e.dir === "rx") unseen++;
  }
  while (list.children.length > 200) list.lastChild.remove();
  $("#heard-empty").hidden = list.children.length > 0;
  badge();
  for (const li of list.children) li.querySelector(".when").textContent = ago(+li.dataset.time);
}

// ---------- settings ----------

function getPath(obj, path) { return path.split(".").reduce((o, k) => (o == null ? o : o[k]), obj); }
function setPath(obj, path, val) {
  const keys = path.split(".");
  let o = obj;
  for (const k of keys.slice(0, -1)) o = o[k] = o[k] || {};
  o[keys.at(-1)] = val;
}

// ---------- the settings pages ----------

function showSettingsPage(name, from) {
  for (const e of document.querySelectorAll(".setpage")) e.classList.toggle("current", e.dataset.page === name);
  $("#set-title").textContent = PAGES[name].title;
  $("#set-lede").textContent = PAGES[name].lede;
  // read the station's settings when coming in, but never over changes that are not saved yet
  if ((!from || PAGES[from].section !== "settings") && !changed()) loadSettings().catch((e) => saveNote(e.message, "bad"));
  if (name === "network") loadWifi();
  if (name === "voice" && typeof voiceLabels === "function") voiceLabels();
}

// Every box and tick of the form as text, so changes can be counted whichever page they are on.
let saved = null;                 // as the station has them
function formValues() {
  const out = {};
  for (const input of $("#settings-form").querySelectorAll("[name]")) {
    out[input.name] = input.type === "checkbox" ? String(input.checked) : input.value.trim();
  }
  channelRows().forEach((r, i) => { out[`radio.rx_channels.${i}`] = `${r.on.checked} ${r.mhz.value.trim()}`; });
  return out;
}

function changed() {
  if (!saved) return 0;
  const now = formValues();
  return Object.keys(now).filter((k) => k in saved && now[k] !== saved[k]).length;
}

// The bar that holds Save: there while something is not saved, and to say how a save went.
function saveBar() {
  const n = changed();
  $("#dirty").textContent = n ? `${n} change${n === 1 ? "" : "s"} not saved` : "";
  $("#undo-btn").hidden = $("#save-btn").hidden = !n;
  $("#savebar").hidden = !n && !$("#save-msg").textContent;
}

let noteTimer = null;
function saveNote(text, kind = "") {
  clearTimeout(noteTimer);
  $("#save-msg").className = kind ? `save-msg ${kind}` : "save-msg";
  $("#save-msg").textContent = text;
  saveBar();
  if (text && !kind && !text.endsWith("…")) noteTimer = setTimeout(() => saveNote(""), 8000);
}

async function loadSettings() {
  const data = await api("/api/settings");
  options = data.options;
  const list = (id, entries) => $(id).replaceChildren(...entries.map(([k, label]) => { const o = el("option", "", label); o.value = k; return o; }));
  const profiles = Object.entries(options.profiles);
  list("#profiles", profiles.map(([k, p]) => [k, p.label]));       // what is saved; the lists below set it
  const boards = { "One spreading factor at a time": [], "Gateway HATs: hear SF5 to SF12 at once": [] };
  const [single, gateway] = Object.values(boards);
  for (const [k, p] of profiles) {                                 // each board once, whatever its module
    const to = p.channels ? gateway : single, name = p.hat || k;
    if (!to.some(([n]) => n === name)) to.push([name, p.hat ? options.hats[p.hat].label : p.label]);
  }
  $("#board").replaceChildren(...Object.entries(boards).map(([label, entries]) => {
    const g = el("optgroup");
    g.label = label;
    g.append(...entries.map(([k, text]) => { const o = el("option", "", text); o.value = k; return o; }));
    return g;
  }));
  const sym = $("#symbols");
  sym.replaceChildren(...Object.entries(options.symbols).map(([k, label]) => { const o = el("option", "", `${label} (${k})`); o.value = k; return o; }));
  fillForm($("#settings-form"), data.settings);
  buildChannels(data.settings.radio.rx_channels || []);
  showSymbol();
  $("#pw-state").textContent = data.settings.web.password_set
    ? "A password is set. Enter a new one to change it." : "No password: anyone on this network can change settings.";
  $("#clear-pw").hidden = !data.settings.web.password_set;
  const mq = data.settings.mqtt, mqPw = $("[name='mqtt.password']");
  mqPw.type = mq.password_public ? "text" : "password";
  mqPw.placeholder = mq.password_set && !mq.password_public ? "Saved" : "";
  $("#mqtt-pw-hint").textContent = mq.password_public
    ? "This is the shared public login for the map, so it isn't a secret."
    : mq.password_set ? "Your password is saved and not shown. Leave the box empty to keep it." : "";
  showSerialPorts(options.serial_ports || []);
  savedCallsign = data.settings.station.callsign;
  showPasscode(savedCallsign);
  showBoard();
  boardChanged();
  saved = formValues();
  saveBar();
}

// The saved board is one name ("radio.profile"). The page shows it as two: the board, and the radio
// module on it. A board whose pins are typed in has no module list.
function showBoard() {
  const p = options.profiles[$("#profiles").value];
  if (!p) return;
  $("#board").value = p.hat || $("#profiles").value;
  listModules(p);
  for (const o of $("#board").options) {             // a HAT that can't be on this Pi can't be picked
    const hat = options.hats[o.value];
    o.disabled = !!hat && !!hat.wrong_pi && o.value !== p.hat;
  }
}

function pairsOf(hat) { return Object.entries(options.profiles).filter(([, p]) => p.hat === hat); }

function listModules(p) {
  if (!p.hat) return;
  $("#module").replaceChildren(...pairsOf(p.hat).map(([, q]) => {
    const o = el("option", "", options.modules[q.module].label);
    o.value = q.module;
    return o;
  }));
  $("#module").value = p.module;
}

function boardPicked() {
  if (!options) return;
  saveNote("");                                        // it was about the board saved before
  const pairs = pairsOf($("#board").value);
  // a newly picked HAT starts with the module it has been tried with, or else the first one
  $("#profiles").value = pairs.length ? (pairs.find(([, p]) => p.tried) || pairs[0])[0] : $("#board").value;
  listModules(options.profiles[$("#profiles").value]);
  clearError($("#profiles"));
  if ($("#profiles").value === "custom") $("#custom-pins").open = true;    // its pins have to be typed in
  boardChanged();
}

function modulePicked() {
  if (!options) return;
  saveNote("");
  $("#profiles").value = pairsOf($("#board").value).find(([, p]) => p.module === $("#module").value)[0];
  clearError($("#profiles"));
  boardChanged();
}

// Beside the Board list: whether the saved board's radio answers. Also tells the save message, as
// the list is often scrolled away when Save is pressed.
let radioSaved = false;

function showBoardResult() {
  const out = $("#board-result"), r = lastStatus && lastStatus.radio;
  out.hidden = !r || !options;
  if (out.hidden) return;
  const say = (cls, text) => {
    if (out.textContent !== text) out.textContent = text;          // unchanged text isn't read out again
    out.className = `board-result ${cls}`;
  };
  $("#board-hint").hidden = false;
  if ($("#profiles").value !== r.profile) { say("muted", "Save to try this board."); return; }
  if (r.state === "error") say("bad", r.error);
  else if (r.state !== "ok") say("muted", "Trying the radio…");
  else if (lastStatus.simulate) say("muted", "Simulated radio: no board is in use.");
  else say("good", "Radio found and working.");
  $("#board-hint").hidden = $("#board-hint").textContent === `${out.textContent}.`;      // never the same words twice
  if (radioSaved && (r.state === "error" || r.state === "ok")) {
    radioSaved = false;
    saveNote(r.state === "error" ? `Saved, but: ${r.error}` : "Saved. The radio is working.", r.state === "error" ? "bad" : "");
  }
}

function showBoardHints(p) {
  const hat = options.hats[p.hat];
  $("#board-hint").textContent = (hat ? (hat.wrong_pi ? `${hat.wrong_pi}.` : hat.about) : p.about) || "";
  $("#module-box").hidden = !hat;
  $("#gateway-hint").hidden = !p.channels;
  if (!hat) return;
  const tried = !p.channels || hat.wrong_pi ? "" : p.tried ? "Tried with this board, and works."
    : "Not tried with this board yet. The pins are from the maker's documents; please tell us whether it works.";
  $("#module-hint").textContent = [options.modules[p.module].about, tried].filter(Boolean).join(" ");
}

// The serial devices found on this Pi, as buttons that fill in the GPS box.
function showSerialPorts(ports) {
  const box = $("[name='gps.device']");
  $("#gps-hint").textContent = ports.length
    ? "Found on this Pi (tap one to use it). A USB GPS is usually /dev/ttyACM0 or /dev/ttyUSB0; one on a HAT is /dev/serial0"
      + (ports.includes("/dev/ttyS0") ? "; the one inside a Nebra miner is /dev/ttyS0." : ".")
    : "No serial device found: plug in the GPS and reload this page. A USB GPS is usually /dev/ttyACM0 or /dev/ttyUSB0; one wired to the Pi's pins is /dev/serial0.";
  $("#gps-ports").replaceChildren(...ports.map((p) => {
    const b = el("button", "quiet", p);
    b.type = "button";
    b.addEventListener("click", () => { box.value = p; box.focus(); box.dispatchEvent(new Event("input", { bubbles: true })); });
    return b;
  }));
}

// An APRS symbol drawn from the aprs.fi sprite sheets (16 x 6 cells of 48 px each).
// Table "/" is the primary sheet; "\\" the alternate; any other table character is an
// overlay: the alternate symbol with that character drawn on top.
function symbolIcon(code) {
  const box = el("span", "sym");
  if (!code || code.length !== 2) return box;
  const cell = (sheet, ch) => {
    const i = ch.charCodeAt(0) - 33;
    if (i < 0 || i > 93) return null;
    const c = el("span", "sym-cell");
    c.style.backgroundImage = `url(/symbols/symbols-${sheet}.png)`;
    c.style.backgroundPosition = `${-(i % 16) * 48}px ${-Math.floor(i / 16) * 48}px`;
    return c;
  };
  const table = code[0];
  const base = cell(table === "/" ? 0 : 1, code[1]);
  if (base) box.append(base);
  if (table !== "/" && table !== "\\") {
    const over = cell(2, table);
    if (over) box.append(over);
  }
  return box;
}

function showSymbol() {
  const code = $("#symbols").value;
  $("#symbol-preview").replaceChildren(symbolIcon(code));
}

function fillForm(form, settings) {
  for (const input of form.querySelectorAll("[name]")) {
    if (input.name.startsWith("radio.rx_channels")) continue;     // built by buildChannels
    const v = getPath(settings, input.name);
    if (input.type === "checkbox") input.checked = !!v;
    else {
      // a voice value set by hand in the file is shown as it is, not as a blank that Save would refuse
      if (input.tagName === "SELECT" && input.name.startsWith("voice.") && v !== undefined
          && ![...input.options].some((o) => o.value === String(v))) input.add(new Option(String(v), String(v)));
      input.value = v === null || v === undefined ? "" : v;
    }
    clearError(input);
  }
}

function readForm(form) {
  const out = {};
  if (form.id === "settings-form") {
    out.radio = { rx_channels: channelRows().map((r) => ({ mhz: r.mhz.value.trim(), on: r.on.checked })) };
  }
  for (const input of form.querySelectorAll("[name]")) {
    if (input.name.startsWith("radio.custom") && $("#custom-pins").hidden) continue;   // only for a board of your own
    if (input.name.startsWith("radio.rx_channels")) continue;     // read above, as rows
    setPath(out, input.name, input.type === "checkbox" ? input.checked : input.value.trim());
  }
  return out;
}

function clearError(input) {
  input.removeAttribute("aria-invalid");
  const next = input.parentElement.querySelector(".err");
  if (next) next.remove();
}

// Opens whatever page and fold a box is on, then puts the cursor in it.
function reveal(input) {
  const part = input.closest(".setpage");
  if (part && page !== part.dataset.page) show(part.dataset.page);
  for (let d = input.closest("details"); d; d = d.parentElement.closest("details")) d.open = true;
  input.focus();
}

function showErrors(form, errors) {
  let first = null;
  for (const [name, msg] of Object.entries(errors)) {
    const input = form.querySelector(`[name="${name}"]`);
    if (!input) continue;
    input.setAttribute("aria-invalid", "true");
    input.parentElement.append(el("span", "err", msg));
    first = first || input;
  }
  if (first) reveal(first);
  return first;
}

// The names of the pages that have a marked box.
function markedPages(form) {
  const parts = [...form.querySelectorAll("[aria-invalid]")].map((i) => i.closest(".setpage"));
  return [...new Set(parts.filter(Boolean).map((p) => PAGES[p.dataset.page].title))];
}

// The passcode worked out from the saved callsign is shown as a plain line, not as a greyed
// placeholder that looks like a setting. Whether it is in use depends on the iGate tick box,
// and the section says plainly when the iGate is off.
function showPasscode(savedCall) {
  const on = $("[name='igate.enabled']").checked;
  const typed = $("[name='igate.passcode']").value.trim();
  const typedCall = $("[name='station.callsign']").value.trim().toUpperCase();
  const auto = options && options.auto_passcode;
  $("#igate-off").hidden = on;
  $("#igate-fields").classList.toggle("dim", !on);
  const line = $("#passcode-line");
  if (typed !== "") {
    line.textContent = on ? `Passcode in use: ${typed} (the one typed below).` : `Passcode ${typed} (typed below), used once the iGate is on.`;
  } else if (auto !== null && auto !== undefined && typedCall === savedCall) {
    line.textContent = on ? `Passcode in use: ${auto}, worked out from ${savedCall}.`
                          : `Passcode ${auto}, worked out from ${savedCall}, used once the iGate is on.`;
  } else {
    line.textContent = "The passcode is worked out from your callsign once you save it.";
  }
  line.className = on ? "" : "hint";
  $("#passcode-hint").textContent = "Leave the box empty to use the worked-out passcode. Type a number only to use a different one, or -1 to listen only.";
}
let savedCallsign = "";
$("[name='station.callsign']").addEventListener("input", () => showPasscode(savedCallsign));
$("[name='igate.enabled']").addEventListener("change", () => showPasscode(savedCallsign));
$("[name='igate.passcode']").addEventListener("input", () => showPasscode(savedCallsign));

// Channels 2 to 8: a tick box and a frequency each (a concentrator board only).
const CHANNEL_ROWS = 7;
function channelRows() {
  return [...document.querySelectorAll("#channel-rows .chan:not(.chan-one)")].map((row) => ({
    on: row.querySelector("input[type=checkbox]"), mhz: row.querySelector("input[type=text]"), row }));
}

function buildChannels(saved) {
  const box = $("#channel-rows");
  const rows = [];
  for (let i = 0; i < CHANNEL_ROWS; i++) {
    const row = el("div", "chan");
    const on = document.createElement("input");
    on.type = "checkbox";
    on.checked = !!(saved[i] && saved[i].on);
    on.setAttribute("aria-label", `Listen on channel ${i + 2}`);
    const mhz = document.createElement("input");
    mhz.type = "text";
    mhz.inputMode = "decimal";
    mhz.name = `radio.rx_channels.${i}`;      // so a saved-settings error can mark this box
    mhz.value = saved[i] && saved[i].mhz !== null && saved[i].mhz !== undefined ? saved[i].mhz : "";
    mhz.setAttribute("aria-label", `Channel ${i + 2} frequency in MHz`);
    const suggested = (options.default_channels || [])[i];       // grey while the box is empty
    if (suggested !== null && suggested !== undefined) mhz.placeholder = String(suggested);
    for (const x of [on, mhz]) x.addEventListener("input", channelsChanged);
    row.append(el("span", "chan-no", `${i + 2}`), on, mhz, el("span", "chan-unit", "MHz"));
    rows.push(row);
  }
  const first = el("div", "chan chan-one");
  first.append(el("span", "chan-no", "1"), el("span", "chan-main", "Main frequency, always on (set above)"));
  box.replaceChildren(first, ...rows);
}

// Warnings while typing: the server refuses what can't work, this says why before saving.
function channelsChanged() {
  const p = options && options.profiles[$("#profiles").value];
  const info = p && p.channels;
  $("#channels").hidden = !info;
  if (!info) return;
  const main = Number($("[name='radio.freq_mhz']").value);
  const low = main + info.reach[0], high = main + info.reach[1];
  $("#channel-hint").textContent = Number.isFinite(main) && main > 0
    ? `With channel 1 at ${main} MHz, the extra channels can be from ${low.toFixed(4)} to ${high.toFixed(4)} MHz, `
      + `and at least ${info.min_khz} kHz apart.` : "";
  const wide = Number($("[name='radio.bw_khz']").value) !== 125;
  const used = [[1, main]];
  const warn = [];
  for (const [i, r] of channelRows().entries()) {
    const f = Number(r.mhz.value);
    r.row.classList.remove("bad");
    if (!r.on.checked || !r.mhz.value.trim()) continue;
    const num = i + 2;
    let why = "";
    if (!Number.isFinite(f)) why = "is not a frequency";
    else if (f < low || f > high) why = `is out of reach (${low.toFixed(4)} to ${high.toFixed(4)})`;
    else {
      for (const [n, g] of used) {
        const gap = Math.abs(g - f) * 1000;
        if (gap < 0.5) { why = `is the same frequency as channel ${n}`; break; }
        if (gap < info.min_khz - 0.5) { why = `is only ${gap.toFixed(0)} kHz from channel ${n}; they would overlap`; break; }
        if (gap < 200) warn.push(`Channel ${num} is only ${gap.toFixed(0)} kHz from channel ${n}. That works, but they are closer than the usual 200 kHz.`);
      }
      if (!why) used.push([num, f]);
    }
    if (why) { r.row.classList.add("bad"); warn.push(`Channel ${num} ${why}.`); }
  }
  if (wide && channelRows().some((r) => r.on.checked)) {
    warn.push("The bandwidth is not 125 kHz, so only channel 1 is used and the others are ignored.");
  }
  const note = $("#channel-warn");
  note.hidden = !warn.length;
  note.textContent = warn.join(" ");
}
$("[name='radio.freq_mhz']").addEventListener("input", channelsChanged);
$("[name='radio.bw_khz']").addEventListener("change", channelsChanged);

function boardChanged() {
  if (!options) return;
  channelsChanged();
  const p = options.profiles[$("#profiles").value];
  showBoardHints(p);
  showBoardResult();
  for (const id of ["sf5", "sf6"]) {                 // only the concentrator board can use SF5 and SF6
    const o = $("#" + id);
    o.hidden = o.disabled = !p.channels;
    if (!p.channels && o.selected) $("[name='radio.sf']").value = "7";
  }
  $("#custom-pins").hidden = $("#profiles").value !== "custom";
  const want = Number($("[name='radio.power_dbm']").value);
  const gain = $("#profiles").value === "custom" ? Number($("[name='radio.custom.pa_gain_db']").value) : p.pa_gain_db;
  const maxChip = $("#profiles").value === "custom" ? Number($("[name='radio.custom.max_chip_dbm']").value) : p.max_chip_dbm;
  let chip = Math.max(-9, Math.min(maxChip, Math.round(want - gain)));
  const by = $("#profiles").value !== "custom" && p.antenna_by_chip;       // a measured curve, not a flat gain
  if (by) {
    const ok = Object.keys(by).map(Number).filter((c) => by[c] <= want + 0.5);
    chip = ok.length ? Math.max(...ok) : -9;
  }
  if (p.power_levels) {
    const below = p.power_levels.filter((x) => x <= Math.trunc(want));
    const sent = below.length ? Math.max(...below) : Math.min(...p.power_levels);
    $("#power-hint").textContent = `This board has fixed power levels (${p.power_levels.join(", ")} dBm). `
      + `It will send at about ${sent} dBm.`;
    return;
  }
  $("#power-hint").textContent =
    `The chip will be set to ${chip} dBm, about ${by ? by[chip] : chip + gain} dBm at the antenna. This board goes up to about ${by ? by[maxChip] : maxChip + gain} dBm.`;
}
$("#board").addEventListener("change", boardPicked);
$("#module").addEventListener("change", modulePicked);
$("[name='radio.power_dbm']").addEventListener("input", boardChanged);
$("#custom-pins").addEventListener("input", boardChanged);

async function save(form, changes) {
  for (const i of form.querySelectorAll("[aria-invalid]")) clearError(i);
  saveNote("Saving…");
  try {
    const res = await api("/api/settings", changes);
    if (res.errors && Object.keys(res.errors).length) {
      showErrors(form, res.errors);
      // a setting with no box on this form can't be marked, so its message is shown here
      const unmarked = Object.entries(res.errors)
        .filter(([name]) => !form.querySelector(`[name="${name}"]`)).map(([, msg]) => msg);
      const pages = markedPages(form);
      saveNote([pages.length ? `Not saved. Fix what is marked under ${pages.join(" and ")}.` : "Not saved.", ...unmarked].join(" "), "bad");
      return false;
    }
    saveNote("Saved. The radio picks up changes right away.");
    return true;
  } catch (e) {
    saveNote(e.message, "bad");
    return false;
  }
}

$("#symbols").addEventListener("change", showSymbol);

// Any box or tick changed: recount, and drop a note that is now out of date.
function edited() {
  if (!$("#save-msg").classList.contains("bad")) saveNote("");
  saveBar();
}
$("#settings-form").addEventListener("input", edited);
$("#settings-form").addEventListener("change", edited);
$("#undo-btn").addEventListener("click", () => {
  saved = null;
  saveNote("");
  loadSettings().catch((e) => saveNote(e.message, "bad"));
});

$("#settings-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const changes = readForm($("#settings-form"));
  const newPw = changes.web.password;
  if (await save($("#settings-form"), changes)) {
    if (newPw) password = newPw;
    $("[name='web.password']").value = "";
    saved = formValues();
    saveBar();
    loadSettings();
    const st = await api("/api/status").catch(() => null);
    if (st && st.radio.state === "starting") {         // the radio settings changed: say how it went
      radioSaved = true;
      saveNote("Saved. Trying the radio…");
    }
    if (st) renderStatus(st);
  }
});

$("#clear-pw").addEventListener("click", async () => {
  if (await save($("#settings-form"), { web: { clear_password: true } })) loadSettings();
});

// ---------- WiFi ----------

async function loadWifi() {
  try {
    const w = await api("/api/wifi");
    renderWifi(w);
  } catch (e) { $("#w-state").textContent = e.message; }
}

function renderWifi(w) {
  const help = $("#w-help");
  help.hidden = true;
  if (!w.available) {
    $("#w-state").textContent = "WiFi control needs NetworkManager (Raspberry Pi OS Bookworm or newer).";
    return;
  }
  if (w.mode === "hotspot") {
    $("#w-state").textContent = `The Pi is running its hotspot "${w.ssid}". Join a network below to put it on your WiFi.`;
  } else if (w.mode === "client") {
    $("#w-state").textContent = `Connected to ${w.ssid}` + (w.ip ? ` at ${w.ip}` : "") + ".";
    if (w.hostname) { help.hidden = false; help.textContent = `On this network the page is at http://${w.hostname}.local or http://${w.ip}`; }
  } else {
    $("#w-state").textContent = w.adapter === false ? "No WiFi adapter found." : "Not connected to WiFi.";
  }
  if (w.ethernet) $("#w-state").textContent += ` Ethernet is connected: this page is also at http://${w.ethernet}.`;
  const no = w.can_hotspot === false;
  $("#w-no-hotspot").hidden = !no || w.adapter === false;
  $("#w-hotspot").hidden = $("#w-hotspot-hint").hidden = no;
}

$("#w-scan").addEventListener("click", async () => {
  const list = $("#w-list");
  list.replaceChildren(el("li", "hint", "Looking…"));
  try {
    const nets = (await api("/api/wifi/scan")).networks;
    list.replaceChildren();
    if (!nets.length) list.append(el("li", "hint", "No networks found. While the Pi is its own hotspot it can't always scan; use Type a network name."));
    for (const n of nets) {
      const b = el("button");
      b.type = "button";
      b.append(el("span", "ssid", n.ssid), signalBars(0, (n.signal - 50) / 4), el("span", "lock", n.secure ? "Password" : "Open"));
      b.addEventListener("click", () => pickNetwork(n));
      const li = el("li"); li.append(b); list.append(li);
    }
  } catch (e) { list.replaceChildren(el("li", "bad", e.message)); }
});

$("#w-other").addEventListener("click", () => {
  const ssid = prompt("Network name (SSID)");
  if (ssid) pickNetwork({ ssid: ssid.trim(), secure: true });
});

let picked = null;
function pickNetwork(n) {
  picked = n;
  $("#w-join").hidden = false;
  $("#w-join-name").textContent = `Join ${n.ssid}`;
  const pw = $("#w-join [name=password]");
  pw.closest("label").hidden = !n.secure;
  pw.value = "";
  if (n.secure) pw.focus();
}

$("#w-join").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    const r = await api("/api/wifi/connect", { ssid: picked.ssid, password: $("#w-join [name=password]").value });
    $("#w-join").hidden = true;
    const help = $("#w-help");
    help.hidden = false;
    help.textContent = r.message;
  } catch (e) { alert(e.message); }
});

$("#w-hotspot-now").addEventListener("click", async () => {
  if (!confirm("Switch the Pi to its own hotspot? It will leave the current WiFi network.")) return;
  try { $("#w-msg").textContent = (await api("/api/wifi/hotspot", {})).message; }
  catch (e) { $("#w-msg").textContent = e.message; }
});

// ---------- polling ----------

async function poll() {
  try {
    const [status, heard] = await Promise.all([api("/api/status"), api(`/api/heard?since=${lastHeardId}`)]);
    renderStatus(status);
    renderHeard(heard.heard);
  } catch (e) {
    $("#lamp").dataset.state = "error";
    $("#lamp-text").textContent = "Can't reach the station. Is the Pi on, and is this phone on the same network?";
  }
}

show(pageFor(location.hash));
poll();
setInterval(poll, 2000);
