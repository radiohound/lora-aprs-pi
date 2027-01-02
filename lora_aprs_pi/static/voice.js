// The Calls page: call a station, answer a call, hold the button to talk through the headset on the Pi.
// And the Recordings page: what the range tests kept. Words and bars for signal and place come from
// stations.js, which loads first.
"use strict";

(() => {
  const talkKeys = [$("#v-ptt"), $("#p-ptt")];       // the Calls page's button and the front panel's key
  let button = talkKeys[0];                          // the one being held
  let held = false, id = null, beat = null;
  let idle = "home";            // home | talk: the screen when there is no call
  let data = null, listed = "", said = "";

  const modeName = (m) => m === "2400ec" ? "2400 EC" : m === "neural" ? "neural 2400" : m === "neural-ec" ? "neural EC" : m;
  const fail = (message) => {
    $("#v-note").textContent = message;
    if (typeof panelCallFailed === "function") panelCallFailed(message);
  };
  const post = (path, body) => api(path, body).then(poll).catch((e) => fail(e.message));

  function talkKey(key) {                            // what a talk button says and whether it can be held
    const mine = held && key === button;
    if (!mine) key.textContent = data.state === "hearing" ? "Listen" : "Hold to talk";
    key.disabled = !mine && data.state !== "ready";
    key.classList.toggle("tx", data.state === "talking");
  }

  function view() {
    const c = data.call.state;
    return c === "ringing" ? "ringing" : c === "incall" ? "incall" : c !== "idle" ? "calling" : idle;
  }

  function stationRows() {
    const key = JSON.stringify(data.stations.map((s) => [s.call, s.what, s.level, s.rssi, whereText(s)])) + data.enabled;
    if (key === listed) {                      // not rebuilt under a finger: only the ages move on
      [...$("#v-stations").children].forEach((row, i) => {
        const cell = row.querySelector(".c-age"), now = age(data.stations[i].time);
        if (cell.textContent !== now) cell.textContent = now;
      });
      return;
    }
    listed = key;
    $("#v-stations").replaceChildren(...data.stations.map((s) => {
      const row = el("tr", "row"), who = el("td", "c-call"), hear = el("td", "c-hear"), act = el("td", "c-act");
      const where = el("td", whereText(s) ? "c-where" : "c-where none", whereText(s));
      who.append(el("b", "", s.call), el("small", "", s.what));
      if (s.level) hear.append(strength(s), " ");
      if (s.rssi !== null) hear.append(muted(`${s.rssi} dBm`));
      const go = el("button", "primary", "Call");
      go.type = "button";
      go.disabled = !data.enabled;
      go.addEventListener("click", () => post("/api/voice/call", { to: s.call }));
      act.append(go);
      row.append(who, hear, where, el("td", "c-age", age(s.time)), act);
      return row;
    }));
    $("#v-stations").closest("table").hidden = !data.stations.length;
    $("#v-none").hidden = !!data.stations.length;
  }

  function draw() {
    const v = view(), c = data.call;
    for (const e of $("#tab-voice").querySelectorAll("[data-in]")) e.hidden = !e.dataset.in.split(" ").includes(v);
    const talking = data.state === "talking", hearing = data.state === "hearing";
    const inCall = v === "incall" || v === "calling" || v === "ringing";
    const freq = inCall ? c.freq_mhz : data.freq_mhz, sf = inCall ? c.sf : data.sf, mode = inCall ? c.mode : data.mode;
    $("#v-channel").textContent = `${freq.toFixed(3)} MHz · SF${sf} · ${mode === "auto" ? "auto: " + modeName(data.sends) : modeName(mode)}`;
    let who = "\u00a0", sub = "\u00a0", note = "\u00a0";
    if (v === "ringing") { who = c.peer; sub = "is calling you"; note = `${c.left_s} s`; }
    else if (v === "calling") { who = c.peer; sub = c.state === "calling" ? `Calling… ${c.left_s} s` : "Connecting…"; }
    else if (v === "incall") {
      who = c.peer;
      sub = talking ? `You're on the air · ${data.left_s} s left` : [c.receiving || hearing ? "is talking" : c.peer_heard ? null : "Waiting to hear them…",
        whereText(c) || null,
        c.heard_us_rssi == null ? null : `heard you ${c.heard_us_rssi} dBm`].filter(Boolean).join(" · ") || "\u00a0";
      if (c.report) note = `${c.peer} heard ${c.report.got} of ${c.report.total}, margin ${c.report.margin >= 0 ? "+" : ""}${c.report.margin} dB`;
    } else if (v === "talk") {
      who = talking ? "You're on the air" : hearing ? (data.who || "Someone") : "\u00a0";
      sub = talking ? `${data.left_s} s left` : !hearing && data.who ? `Last heard: ${data.who}` : "\u00a0";
      note = !data.enabled ? "Turn voice on in Settings." : data.one_radio ? "APRS is paused while this screen is open."
        : "Everyone monitoring the channel hears you.";
    } else if (v === "home") {
      sub = !data.enabled ? "Voice is off: turn it on in Settings." : c.reason || "\u00a0";
    }
    $("#v-who").textContent = who;
    $("#v-sub").textContent = sub;
    for (const e of [$("#v-who"), $("#v-sub"), $("#v-note")]) e.hidden = v === "home" && e.textContent.trim() === "";
    if (note !== said) { said = note; $("#v-note").textContent = note; }     // an error stays until something new is said
    talkKey($("#v-ptt"));
    stationRows();
  }

  // the settings file holds the radio chip's power; show what reaches the antenna
  function powerLabels() {
    if (!data || !data.power) return;
    const select = $("#voice-power");
    const at = (o) => { const c = Math.min(Number(o.value), data.power.max_chip), t = data.power.antenna_by_chip;
      return t && t[c] !== undefined ? t[c] : c + data.power.gain; };
    const seen = new Set([...select.selectedOptions].map(at));
    for (const o of select.options) {
      // written only when it changes: rewriting a list that is open can reset the choice being made
      const text = `${at(o)} dBm at the antenna`, hide = !o.selected && seen.has(at(o));   // the radio's power setting caps the higher ones
      if (o.textContent !== text) o.textContent = text;
      if (o.hidden !== hide) o.hidden = hide;
      seen.add(at(o));
    }
  }
  // for Settings → Voice, also when voice is off and nothing is polled
  window.voiceLabels = () => api("/api/voice").then((d) => { data = d; powerLabels(); }).catch(() => {});

  // ---------- recordings ----------

  const FIRST = 8;                     // rows before "Show all"
  const mine = (r) => r.kind === "mine";
  const players = new Map();           // name → its audio element, kept so a rebuilt list does not cut off what is playing
  const opened = new Set();
  let list = [], total = 0, shown = "", asked = 0, everything = false, first = true;

  async function recordings() {
    if (Date.now() - asked < 5000) return;
    asked = Date.now();
    const got = await api("/api/voice/recordings");
    list = got.recordings;
    total = got.total;
    if (first && list.length) { opened.add(list[0].name); first = false; }       // the newest starts opened
    listRecordings();
  }

  function far(r) {
    if (r.distance_km == null) return "–";
    const d = MILES ? r.distance_km * 0.621371 : r.distance_km;
    return `${d < 10 ? d.toFixed(1) : Math.round(d)} ${MILES ? "mi" : "km"}`;
  }

  function day(t) {
    const d = new Date(t * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return "Today";
    if (d.toDateString() === new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1).toDateString()) return "Yesterday";
    return d.toLocaleDateString([], { month: "short", day: "numeric" });
  }

  const playLabel = (b, playing) => { b.textContent = playing ? "❚❚" : "▶\uFE0E"; b.setAttribute("aria-label", playing ? "Pause" : "Play"); };

  function player(name) {
    let audio = players.get(name);
    if (audio) return audio;
    audio = el("audio");
    audio.controls = true;
    audio.preload = "none";
    audio.src = `/api/voice/recordings/${name}.wav`;
    const marks = () => { for (const b of $("#rec-list").querySelectorAll("button.play")) if (b.dataset.name === name) playLabel(b, !audio.paused); };
    for (const event of ["play", "pause", "ended"]) audio.addEventListener(event, marks);
    audio.addEventListener("play", () => { for (const [other, a] of players) if (other !== name) a.pause(); });
    players.set(name, audio);
    return audio;
  }

  // one recording: its line, and under it the figures and the sound
  function recording(r) {
    const row = el("tr", "row"), more = el("tr", "detail"), inside = el("td"), h = r.base_heard;
    const td = (cls, label, value, quiet) => {
      const c = el("td", cls, quiet ? "" : value);
      if (quiet) c.append(muted(value));
      if (label) c.dataset.label = label;
      row.append(c);
      return c;
    };
    td("c-age", null, new Date(r.time * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
    td("c-call", null, "").append(el("b", "", r.call));
    if (!mine(r)) td("c-got", "Home heard", `${r.received} of ${r.total}`);
    else if (r.failed || !h) td("c-got", "Home heard", r.failed || "no report", true);
    else td("c-got", "Home heard", `${h.got} of ${h.total}`);
    if (mine(r)) td("c-echo", "Echo", r.received == null ? "no echo" : `${r.received} of ${r.total}`, r.received == null);
    else td("c-echo", "Echo", r.echo_sent == null ? "–" : `sent back ${r.echo_sent}`, r.echo_sent == null);
    td("c-signal", "Signal", r.rssi_avg == null ? "–" : `${Math.round(r.rssi_avg)} dBm`, r.rssi_avg == null);
    td(r.distance_km == null ? "c-far none" : "c-far", "Distance", far(r), r.distance_km == null);
    const listen = td("c-play", null, "");
    if (r.audio) {
      const b = el("button", "play");
      b.type = "button";
      b.dataset.name = r.name;
      playLabel(b, players.has(r.name) && !players.get(r.name).paused);
      b.addEventListener("click", (e) => { e.stopPropagation(); const a = player(r.name); if (a.paused) a.play().catch(() => {}); else a.pause(); });
      listen.append(b);
    }
    const fold = el("button", "fold-row");
    fold.type = "button";
    fold.setAttribute("aria-label", "Details");
    td("c-more", null, "").append(fold);
    const set = () => {
      const open = opened.has(r.name);
      more.hidden = !open;
      row.classList.toggle("open", open);
      fold.textContent = open ? "▾" : "▸";
      fold.setAttribute("aria-expanded", String(open));
    };
    row.addEventListener("click", () => { if (!opened.delete(r.name)) opened.add(r.name); set(); });

    const figures = el("dl", "figs"), lost = r.lost_numbers || [];
    const add = (name, value) => { const d = el("div"); d.append(el("dt", "", name), el("dd", "", value)); figures.append(d); };
    const pair = (a, b, unit) => a == null ? "–" : `${a} / ${b} ${unit}`;
    if (mine(r) && h) add("Home heard", `${h.got} of ${h.total}, RSSI ${h.rssi_avg} / ${h.rssi_min} dBm, SNR ${h.snr} dB`);
    if (mine(r)) add("Echo", r.received == null ? "not heard" : `${r.received} of ${r.total}, ${r.identical || 0} identical`);
    else add("Sent back", r.echo_sent == null ? "–" : `${r.echo_sent} packets`);
    if (!mine(r) || r.received != null) {                  // the figures for what was heard here
      add("Lost", lost.length ? `${lost.length} (no. ${lost.slice(0, 12).join(", ")}${lost.length > 12 ? "…" : ""})` : "none");
      add("Damaged", `${r.broken}${r.repaired ? `, ${r.repaired} repaired` : ""}`);
      add("Noise floor", r.noise_dbm == null ? "not measured" : `${r.noise_dbm} dBm`);
      add("RSSI avg / worst", pair(r.rssi_avg, r.rssi_min, "dBm"));
      add("SNR avg / worst", pair(r.snr_avg, r.snr_min, "dB"));
    }
    add("Position", r.latitude == null ? (mine(r) ? "no GPS fix" : "not received") : `${r.latitude}, ${r.longitude}${["this transmission", "GPS"].includes(r.position_from) ? "" : " (" + r.position_from + ")"}`);
    if (r.distance_km != null) add("Distance", `${far(r)}, ${r.bearing}°`);
    if (mine(r)) add("Speed", r.speed_mph == null ? "–" : `${r.speed_mph} mph`);
    if (mine(r) && r.gps_utc) add("GPS time (UTC)", r.gps_utc);
    if (r.sf && r.mode) add("Speech", `SF${r.sf} ${modeName(r.mode)}`);

    const foot = el("div", "rec-foot"), link = el("a", "", "Download the packet log");
    link.href = `/api/voice/recordings/${r.name}.json`;
    if (r.audio) foot.append(player(r.name));
    foot.append(link);
    inside.colSpan = 8;
    inside.append(figures, foot);
    more.append(inside);
    set();
    return [row, more];
  }

  function listRecordings() {
    const testing = !!(data && (data.settings.parrot || data.settings.record));
    $("#v-rec-note").hidden = !total && !testing;
    $("#v-rec-n").textContent = total;
    const key = JSON.stringify([everything, testing, total, new Date().toDateString(), list.map((r) => [r.name, r.echo_sent, r.audio, r.received, r.distance_km, r.base_heard && r.base_heard.got])]);
    if (key === shown) return;                 // not rebuilt while one is being read
    shown = key;
    $("#rec-lede").textContent = !total ? "\u00a0" : total > list.length ? `${total} range tests. The newest ${list.length} are here; the CSV has them all.`
      : `${total} range test${total === 1 ? "" : "s"}, newest first`;
    $("#rec-csv").hidden = !total;
    $("#rec-table").hidden = !list.length;
    $("#rec-none").hidden = !!list.length;
    if (!list.length) {
      const link = el("a", "", "Voice settings");
      link.href = "#settings/voice";
      $("#rec-none").replaceChildren(...(testing ? ["Nothing recorded yet."] : ["Nothing recorded yet. To test your range, turn on Parrot mode or Record my range tests in ", link, "."]));
    }
    const rows = [];
    let last = null;
    for (const r of everything ? list : list.slice(0, FIRST)) {
      if (day(r.time) !== last) {
        last = day(r.time);
        const group = el("tr", "group"), name = el("th", "", last);
        name.colSpan = 8;
        group.append(name);
        rows.push(group);
      }
      rows.push(...recording(r));
    }
    $("#rec-list").replaceChildren(...rows);
    $("#rec-more").hidden = everything || list.length <= FIRST;
    $("#rec-more").textContent = `Show all ${list.length}`;
  }
  $("#rec-more").addEventListener("click", () => { everything = true; listRecordings(); });

  async function poll() {
    try { data = await api("/api/voice"); } catch (e) { for (const key of talkKeys) key.disabled = !held; return; }
    // someone is calling: the front panel answers it where it is; any other page gives way to Calls
    if (data.call.state === "ringing" && $("#tab-voice").hidden && page !== "status") window.show("calls");
    talkKey($("#p-ptt"));
    if (typeof panelVoice === "function") panelVoice(data);
    const calling = !$("#tab-voice").hidden;
    if (calling) draw();
    powerLabels();
    if (calling || !$("#tab-recordings").hidden) recordings().catch(() => {});
    if (calling && data.one_radio && data.enabled && view() === "talk") {
      api("/api/voice/listen", {}).catch(() => {});        // keep the radio on the voice channel
    }
  }
  // app.js calls this on coming to either page, so it does not wait for the next turn
  window.callsShown = () => { asked = 0; poll(); };

  $("#v-to-talk").addEventListener("click", () => { idle = "talk"; draw(); });
  $("#v-back").addEventListener("click", () => { stop(); idle = "home"; draw(); });
  $("#v-answer").addEventListener("click", () => post("/api/voice/answer", {}));
  $("#v-decline").addEventListener("click", () => post("/api/voice/decline", {}));
  $("#v-end").addEventListener("click", () => { stop(); post("/api/voice/end", {}); });
  $("#v-other").addEventListener("submit", (e) => { e.preventDefault(); post("/api/voice/call", { to: $("#v-other-call").value }); });
  $("#p-answer").addEventListener("click", () => post("/api/voice/answer", {}));
  $("#p-decline").addEventListener("click", () => post("/api/voice/decline", {}));
  $("#p-end").addEventListener("click", () => { stop(); post("/api/voice/end", {}); });
  $("#p-cancel").addEventListener("click", () => post("/api/voice/end", {}));

  function stop() {
    if (!held) return;
    held = false;
    clearInterval(beat);
    button.classList.remove("tx");
    button.textContent = "Hold to talk";
    if (id !== null) api("/api/voice/stop", { id }).catch(() => {});      // if this is lost, the Pi stops by itself
    id = null;
  }

  async function start(key) {
    if (held || key.disabled) return;
    held = true;
    button = key;
    button.textContent = "Release to stop";
    try {
      const r = await api("/api/voice/start", {});
      if (r.error || r.id === undefined) throw new Error(r.error || "Could not start.");
      if (!held) { await api("/api/voice/stop", { id: r.id }); return; }    // let go while we asked (or typed the password)
      id = r.id;
      button.classList.add("tx");
      beat = setInterval(async () => {
        try { if ((await api("/api/voice/keep", { id })).left_s === null) stop(); } catch (e) { stop(); }
      }, 400);
    } catch (e) {
      stop();
      fail(e.message);
    }
  }

  for (const key of talkKeys) {
    key.addEventListener("pointerdown", (e) => { e.preventDefault(); key.setPointerCapture(e.pointerId); start(key); });
    for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) key.addEventListener(name, stop);
    key.addEventListener("contextmenu", (e) => e.preventDefault());
  }
  window.addEventListener("blur", stop);
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });

  let turn = 0;
  setInterval(() => {              // often on the Calls page and during a call, now and then elsewhere to notice one
    turn += 1;
    const live = !$("#tab-voice").hidden || (page === "status" && data && data.call.state !== "idle");
    if (!document.hidden && !$("#t-voice").hidden && (live || turn % 4 === 0)) poll();
  }, 500);

  if (PAGES[page].place === "calls") window.callsShown();      // app.js opened the page before this file loaded
  else if (page === "voice") window.voiceLabels();
})();
