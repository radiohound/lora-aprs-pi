// The front panel: the display, lamps, signal meter, switches, keys and last heard, and a voice
// call when there is one. app.js hands it every /api/status and voice.js every /api/voice; it
// reads /api/stations and /api/hears-you itself. Call signs come off the air, so text is only ever
// set as text. Uses age(), callLink(), put(), whereText() and verdict() from stations.js.
"use strict";

const PANEL = { status: null, voice: null, choosing: "", busy: false, error: "", callError: "" };
const METER_FLOOR = -130, METER_STEP = 4;          // the meter's 20 segments run from -130 to -50 dBm
const DIGI_NAMES = { off: "Off", "fill-in": "Fill-in", wide: "Wide" };
const SPEECH = { "2400ec": "2400 EC", neural: "neural 2400", "neural-ec": "neural EC" };

// The voice call going on, if any: asked for, or connected.
function panelCall() {
  const c = PANEL.voice && PANEL.status && PANEL.status.voice && PANEL.voice.call;
  return c && c.state !== "idle" ? c : null;
}

// Only a connected call takes the radio over; a request leaves the panel as it was.
function panelTalking() {
  const c = panelCall();
  return c && c.state === "incall" ? c : null;
}

// ---------- the display and its lamps ----------

// A lamp is lit (on), amber (warn), red (bad) or dark. The words are for those who can't see it.
function panelLamp(id, state, words) {
  const e = $(id);
  e.className = state ? `plamp ${state}` : "plamp";
  e.title = words;
  e.setAttribute("aria-label", words);
}

function panelLamps() {
  const s = PANEL.status, r = s.radio, g = s.gps, talking = !!panelTalking() && PANEL.voice.state === "talking";
  const sending = talking || r.tx;                          // green while listening, orange when something comes in, red on TX
  panelLamp("#pl-rx", r.state === "error" ? "bad" : r.state !== "ok" ? "warn" : talking ? "" : r.rx ? "got" : "on",
    r.state === "error" ? "Receiver: radio problem" : r.state !== "ok" ? "Receiver: starting" : r.rx ? "Receiver: just heard something" : "Receiver: listening");
  panelLamp("#pl-tx", sending ? "sending" : "", sending ? "Transmitting" : "Not transmitting");
  panelLamp("#pl-gps", !g ? "" : g.state === "good fix" ? "on" : g.state === "no fix" || g.state === "rough fix" ? "warn" : "bad",
    `GPS: ${g ? g.state : "none set up"}`);
}

// The station's own channel, or the call's while there is one.
function panelDisplay() {
  const s = PANEL.status, r = s.radio, c = panelTalking(), ap = s.beacon.auto_power;
  const speed = $("#p-speed"), power = $("#p-power");
  $("#p-mhz").textContent = (c ? c.freq_mhz : r.freq_mhz).toFixed(3);
  const mode = c && (c.mode === "auto" ? PANEL.voice.sends : c.mode);
  speed.textContent = c ? `SF${c.sf} · ${SPEECH[mode] || mode}` : `SF${r.sf} · ${r.bw_khz} kHz ▾`;
  power.textContent = ap.on && ap.level_dbm < ap.max_dbm ? `${Math.round(ap.level_dbm)} dBm auto ▾` : `${Math.round(r.antenna_dbm)} dBm ▾`;
  power.hidden = !!c;
  speed.disabled = power.disabled = !!c;
}

// A line on the display for each thing that needs someone to act. Nothing when all is well.
function panelWarn(kind, text, hash) {
  const e = el(hash ? "a" : "div", `warnline ${kind}`, hash ? `${text} ›` : text);
  if (hash) e.href = hash;
  return e;
}

function panelWarnings() {
  const s = PANEL.status, r = s.radio, ig = s.igate, mq = s.mqtt, bl = s.ble, g = s.gps, out = [];
  if (r.state === "error") out.push(panelWarn("bad", `Radio problem: ${r.error}`, "#settings/radio"));
  if (s.callsign === "N0CALL") out.push(panelWarn("warn", "Set your callsign to start", "#settings/station"));
  if (bl.passkey) out.push(panelWarn("warn", `Type this passkey on the phone: ${bl.passkey}`));
  else if (bl.unpaired) out.push(panelWarn("bad", "The phone is connected but not paired, so nothing it sends gets through. "
    + "Disconnect in the app, connect again and type the passkey shown here."));
  else if (bl.state === "unavailable") out.push(panelWarn("bad", `Bluetooth is not available: ${bl.error}`, "#settings/phone"));
  // an app cannot be told over Bluetooth that its packet was turned down, so the station says it here
  if (typeof bl.refused_s_ago === "number" && bl.refused_s_ago < 60) {
    out.push(panelWarn("warn", `Not sent for the phone: ${bl.last_refusal}`, "#settings/phone"));
  }
  if (ig.state === "connected" && !ig.verified) out.push(panelWarn("bad", "APRS-IS login not verified: check the callsign and passcode", "#settings/relay"));
  if (ig.state === "error") out.push(panelWarn("bad", `Can't reach APRS-IS: ${ig.error}`, "#settings/relay"));
  if (mq.state === "error") out.push(panelWarn("bad", `Can't reach the MQTT server: ${mq.error}`, "#settings/relay"));
  const nf = r.measures_noise === false ? null : r.noise;
  if (nf && nf.avg_dbm > -97) out.push(panelWarn(nf.avg_dbm > -85 ? "bad" : "warn", nf.avg_dbm > -85
    ? `Noise floor ${nf.avg_dbm} dBm, much too high: something near the antenna is drowning out weak stations`
    : `Noise floor ${nf.avg_dbm} dBm, a little high: the weakest stations may be missed`));
  const trouble = g && { "not connected": `GPS not connected: ${g.error || g.device}`, "no data": "GPS connected, but no data is arriving",
    garbled: "GPS data is garbled: check the baud rate" }[g.state];
  if (trouble) out.push(panelWarn("warn", trouble, "#settings/station"));
  put($("#p-warns"), ...out);
}

// ---------- the switches, and the choices under them ----------

function panelSwitch(name, lamp, value, words) {
  const b = $(`#p-switches [data-switch="${name}"]`);
  b.className = [lamp, PANEL.choosing === name ? "open" : ""].filter(Boolean).join(" ");
  b.title = words;
  b.lastElementChild.textContent = value;
}

function panelSwitches() {
  const s = PANEL.status, b = s.beacon, ig = s.igate, mq = s.mqtt, bl = s.ble, dg = s.digi;
  panelSwitch("beacon", b.enabled ? "on" : "", !b.enabled ? "Off" : b.smart && b.smart.on ? "Smart" : inMinutes(b.interval_min * 60),
    "Automatic position beacons");
  const server = (x, good) => !x.enabled ? "" : x.state === "connected" && good ? "on" : x.state === "connected" || x.state === "error" ? "bad" : "warn";
  panelSwitch("igate", server(ig, ig.verified), ig.enabled ? "On" : "Off",
    `APRS-IS: ${ig.state === "connected" ? (ig.verified ? "logged in" : "not verified") : ig.state}`);
  panelSwitch("mqtt", server(mq, true), mq.enabled ? "On" : "Off", `MQTT: ${mq.state}`);
  panelSwitch("digi", dg.mode === "off" ? "" : "on", DIGI_NAMES[dg.mode], `Digipeater${dg.waiting ? `, ${dg.waiting} waiting to go out` : ""}`);
  panelSwitch("ble", !bl.enabled ? "" : bl.passkey ? "warn" : bl.unpaired || bl.state === "unavailable" ? "bad" : "on", bl.enabled ? "On" : "Off",
    `Phone over Bluetooth: ${bl.unpaired ? "connected but not paired" : bl.state === "advertising" ? "waiting for a phone" : bl.state}`);
}

// A few powers worth choosing, in dBm at the antenna, from what this board can do.
function panelPowers(r) {
  let want = [10, 17, 20, 24].filter((w) => w >= r.min_antenna_dbm && w <= r.max_antenna_dbm);
  if (r.power_levels) want = want.map((w) => r.power_levels.reduce((a, b) => (Math.abs(b - w) < Math.abs(a - w) ? b : a)));
  return [...new Set([...want, r.max_antenna_dbm, r.set_dbm].map(Math.round))].sort((a, b) => a - b);
}

// What a switch offers: rows of [title, [[label, the settings it changes, chosen now]]], and a note.
function panelChoices(name) {
  const s = PANEL.status, r = s.radio;
  const onOff = (now, change) => [["Off", change(false), !now], ["On", change(true), !!now]];
  if (name === "beacon") return { rows: [["Beacons", onOff(s.beacon.enabled, (enabled) => ({ beacon: { enabled } }))]],
    note: s.beacon.enabled ? "How often, and Smart Beaconing, are under Settings, Beacon." : "Turning them on may send one right away." };
  if (name === "igate") return { rows: [["APRS-IS", onOff(s.igate.enabled, (enabled) => ({ igate: { enabled } }))]],
    note: "Sends what this station hears to APRS-IS. For licensed amateurs." };
  if (name === "mqtt") return { rows: [["MQTT", onOff(s.mqtt.enabled, (enabled) => ({ mqtt: { enabled } }))]],
    note: "Shares what this station hears with the LoRa APRS map." };
  if (name === "digi") return { rows: [["Digipeater", Object.entries(DIGI_NAMES).map(([mode, label]) => [label, { digi: { mode } }, s.digi.mode === mode])]],
    note: "Fill-in repeats stations that ask for WIDE1-1. Wide also repeats WIDE2." };
  if (name === "ble") return { rows: [["Phone", onOff(s.ble.enabled, (enabled) => ({ ble: { enabled } }))]],
    note: "Lets a phone APRS app use this station over Bluetooth." };
  const speeds = [...new Set([7, 12, r.sf])].sort((a, b) => a - b);
  return { rows: [["Speed", speeds.map((sf) => [`SF${sf}`, { radio: { sf } }, sf === r.sf])],
    ["Power", panelPowers(r).map((p) => [`${p}`, { radio: { power_dbm: p } }, p === Math.round(r.set_dbm)])]],
    note: (r.multi_sf ? "This board hears every speed; this sets the one you send on. "
      : "Only stations on the same speed hear you. SF12 reaches farther and is much slower. ")
      + "Power is dBm at the antenna" + (s.beacon.auto_power.on ? ", the most auto reduced power will use" : "") + ". Frequency is under Settings." };
}

function panelChooser() {
  const box = $("#p-choose"), name = PANEL.choosing, switches = $("#p-switches");
  for (const b of $("#tab-status").querySelectorAll("[data-switch]")) {
    b.setAttribute("aria-expanded", String(b.dataset.switch === name));
    b.classList.toggle("open", b.dataset.switch === name);
  }
  box.hidden = !name;
  if (!name) return;
  // the speed and power choices open under the display, the others under their switch
  if (name === "radio" && box.nextElementSibling !== switches) switches.before(box);
  else if (name !== "radio" && box.previousElementSibling !== switches) switches.after(box);
  const { rows, note } = panelChoices(name);
  put(box, ...rows.map(([title, options]) => {
    const row = el("div", "t"), group = el("span", "opts");
    group.setAttribute("role", "group");
    group.setAttribute("aria-label", title);
    for (const [label, changes, chosen] of options) {
      const b = el("button", chosen ? "on" : "", label);
      b.type = "button";
      b.setAttribute("aria-pressed", String(chosen));
      b.dataset.set = JSON.stringify(changes);
      b.disabled = PANEL.busy;
      group.append(b);
    }
    row.append(el("b", "", title), group);
    return row;
  }), el("p", PANEL.error ? "bad" : "", PANEL.error || (PANEL.busy ? "Setting…" : note)));
}

// A switch flipped here must not be undone by saving a settings form that was filled in before it.
function panelTellForm(changes) {
  if (!saved) return;
  for (const [group, values] of Object.entries(changes)) {
    for (const [key, value] of Object.entries(values)) {
      const input = $(`#settings-form [name="${group}.${key}"]`);
      if (!input) continue;
      if (input.type === "checkbox") input.checked = value; else input.value = value;
      saved[`${group}.${key}`] = String(value);
    }
  }
  saveBar();
}

async function panelSet(changes) {
  if (PANEL.busy) return;
  PANEL.busy = true;
  PANEL.error = "";
  panelChooser();
  try {
    const r = await api("/api/settings", changes);
    if (r.errors && Object.keys(r.errors).length) PANEL.error = Object.values(r.errors).join(" ");
    else {
      panelTellForm(changes);
      PANEL.choosing = "";
    }
  } catch (e) { PANEL.error = e.message; }
  PANEL.busy = false;
  await poll();                                    // (app.js) so the switch shows what the station now says
  panelChooser();
}

// ---------- a voice call ----------

// A call asked for (ringing, or our own still unanswered) is a card of its own.
function panelRing() {
  const c = panelCall(), asked = !!c && c.state !== "incall";
  $("#p-ring").hidden = !asked;
  $("#tab-status").classList.toggle("asked", asked);          // room to scroll past the card on a phone
  if (!asked) return;
  const ringing = c.state === "ringing";
  const near = PANEL.voice.stations.find((s) => s.call === c.peer);
  const facts = ringing ? [near && near.rssi !== null ? `you hear it ${near.rssi} dBm` : "", whereText(c), `${c.left_s} s to answer`]
    : [c.state === "calling" ? `${c.left_s} s` : "", whereText(c)];
  $("#p-ring-who").textContent = c.peer;
  $("#p-ring-what").textContent = ringing ? "is calling you" : c.state === "calling" ? "Calling…" : "Connecting…";
  $("#p-ring-facts").textContent = PANEL.callError || facts.filter(Boolean).join(" · ");
  $("#p-answer").hidden = $("#p-decline").hidden = !ringing;
  $("#p-cancel").hidden = ringing;
}

// A connected call: the display shows it, and the keys become Hold to talk and End.
function panelInCall() {
  const c = panelTalking(), d = PANEL.voice, box = $("#p-call");
  $("#p-idle").hidden = $("#p-keys").hidden = $("#p-switches").hidden = !!c;
  box.hidden = $("#p-callkeys").hidden = !c;
  if (!c) return;
  const talking = d.state === "talking";
  const sub = talking ? `● You are on the air · ${d.left_s} s left` : c.receiving || d.state === "hearing" ? "is talking"
    : c.peer_heard ? "in the call" : "Waiting to hear them…";
  const facts = [whereText(c), c.heard_us_rssi == null ? "" : `heard you ${c.heard_us_rssi} dBm`,
    c.report ? `got ${c.report.got} of ${c.report.total}, margin ${c.report.margin >= 0 ? "+" : ""}${c.report.margin} dB` : ""];
  box.className = talking ? "callbox air" : "callbox";
  put(box, el("div", "who", c.peer), el("div", "sub", sub), el("div", "facts-line", PANEL.callError || facts.filter(Boolean).join(" · ")));
}

// ---------- from app.js and voice.js ----------

function panelDraw() {
  if (!PANEL.status) return;
  panelLamps();
  panelDisplay();
  panelWarnings();
  panelSwitches();
  panelRing();
  panelInCall();
  if (panelTalking()) PANEL.choosing = "";         // the radio is not to be changed under a call
  panelChooser();
}

function panelStatus(s) {
  const b = s.beacon, c = s.counts, now = Date.now() / 1000;
  PANEL.status = s;
  $("#p-next").textContent = b.last && now - b.last.time < 6 ? `Sent a beacon, ${b.last.airtime_ms} ms on air`
    : b.enabled ? `Beacon in ${inMinutes(b.next_in_s)}` : "Automatic beacons off";
  const talk = $("#p-talk");                        // no sign of voice until it is chosen in Settings
  talk.textContent = s.voice ? "Talk" : "Message";
  talk.setAttribute("href", s.voice ? "#calls" : "#messages");
  const up = s.uptime_s < 172800 ? inMinutes(s.uptime_s) : `${Math.floor(s.uptime_s / 86400)} d`;
  put($("#p-counts"), ...[`RX ${c.rx_ok}`, `TX ${c.tx}`, `To net ${c.gated}`, `Rpt ${c.repeated}`, `Up ${up}`].map((t) => el("span", "", t)));
  panelDraw();
}

function panelVoice(d) {
  if (PANEL.voice && PANEL.voice.call.state !== d.call.state) PANEL.callError = "";
  PANEL.voice = d;
  panelDraw();
}

function panelCallFailed(message) {
  PANEL.callError = message;
  panelDraw();
}

// ---------- the stations: the meter, and last heard ----------

function panelRow(s) {
  const li = el("li"), who = el("div"), signal = el("span", "psig");
  who.append(callLink(s.call), el("div", "muted small", s.what));
  const y = s.you_hear, own = y && s.t - y.t < 60;      // the latest we had from it came from its own transmitter
  const bars = el("span", `bars s${own && y.level ? y.level : 0}`);
  bars.setAttribute("aria-hidden", "true");
  bars.append(el("i"), el("i"), el("i"));
  signal.append(bars, el("span", "muted small", own ? (y.level ? `${y.rssi} dBm` : "heard") : s.group === "them" ? "heard you" : "relayed"));
  li.append(who, signal, el("span", "muted small", age(s.t)));
  return li;
}

// The meter shows the last packet that came with a strength straight from its sender: a relayed
// packet's strength is the digipeater's, and between packets there is nothing to show.
function panelHeard(list) {
  let last = null;
  for (const s of list) if (s.you_hear && s.you_hear.level && (!last || s.you_hear.t > last.you_hear.t)) last = s;
  const y = last && last.you_hear;
  const lit = y ? Math.max(1, Math.min(20, Math.round((y.rssi - METER_FLOOR) / METER_STEP))) : 0;
  [...$("#p-meter").children].forEach((seg, i) => { seg.className = i < lit ? `l${y.level}` : ""; });
  if (y) {
    const who = el("span");
    who.append(callLink(last.call), ` ${age(y.t)} ago`);
    put($("#p-heard"), who, el("span", `w${y.level}`, `${y.rssi} dBm · SNR ${Math.round(y.snr)}`));
  } else put($("#p-heard"), el("span", "muted", "Nothing heard yet"));
  put($("#p-last"), ...list.slice(0, 4).map(panelRow));
  $("#p-last-none").hidden = list.length > 0;
}

function panelOut(d) {
  const [kind, , , head, detail] = verdict(d);
  put($("#p-out"), el("b", kind === "yes" ? "good" : "", `● ${head}`), ` · ${detail}`);
}

async function panelRefresh() {
  try {
    const [around, hears] = await Promise.all([api("/api/stations?period=all"), api("/api/hears-you")]);
    panelHeard(around.stations);
    panelOut(hears);
  } catch (e) { /* the header already says the station can't be reached */ }
}

function panelShown() {
  panelRefresh();
  if (typeof callsShown === "function") callsShown();      // (voice.js) a call may be waiting
}

// ---------- taps ----------

$("#tab-status").addEventListener("click", (e) => {
  const choice = e.target.closest("#p-choose button[data-set]");
  if (choice) {
    if (choice.getAttribute("aria-pressed") !== "true") return panelSet(JSON.parse(choice.dataset.set));
    PANEL.choosing = "";                                    // the one already chosen: just close
    return panelChooser();
  }
  const key = e.target.closest("[data-switch]");
  if (!key || !PANEL.status) return;
  PANEL.choosing = PANEL.choosing === key.dataset.switch ? "" : key.dataset.switch;
  PANEL.error = "";
  panelChooser();
});
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !PANEL.choosing || page !== "status") return;
  PANEL.choosing = "";
  panelChooser();
});

// Details stays as it was left.
try { $("#p-details").open = localStorage.getItem("details") === "open"; } catch (e) { /* not kept between visits */ }
$("#p-details").addEventListener("toggle", () => {
  try { localStorage.setItem("details", $("#p-details").open ? "open" : "closed"); } catch (e) { /* fine */ }
});

setInterval(() => { if (!document.hidden && page === "status") panelRefresh(); }, 5000);
if (page === "status") panelRefresh();      // app.js opened the page before this file loaded
if (lastStatus) panelStatus(lastStatus);
