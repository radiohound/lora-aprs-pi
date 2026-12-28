// The Voice tab: call a station, answer a call, hold the button to talk through the headset on the Pi.
"use strict";

(() => {
  const button = $("#v-ptt"), form = $("#v-settings");
  let held = false, id = null, beat = null;
  let page = "home";            // home | talk | settings, when there is no call
  let data = null, listed = "", said = "";

  const compass = (deg) => ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round((deg || 0) / 45) % 8];
  const modeName = (m) => m === "2400ec" ? "2400 EC" : m === "neural" ? "neural 2400" : m === "neural-ec" ? "neural EC" : m;
  const post = (path, body) => api(path, body).then(poll).catch((e) => { $("#v-note").textContent = e.message; });

  function view() {
    const c = data.call.state;
    return c === "ringing" ? "ringing" : c === "incall" ? "incall" : c !== "idle" ? "calling" : page;
  }

  function stationList() {
    const key = JSON.stringify(data.stations.map((s) => [s.call, Math.round(s.time / 60)])) + data.enabled;
    if (key === listed) return;                // not rebuilt under a finger
    listed = key;
    $("#v-stations").replaceChildren(...data.stations.map((s) => {
      const row = el("div", "v-st"), text = el("div");
      text.append(el("b", "", s.call), el("small", "", [ago(s.time), s.rssi == null ? null : `${Math.round(s.rssi)} dBm`,
        s.distance_km == null ? null : `${s.distance_km} km`].filter(Boolean).join(" · ")));
      const go = el("button", "primary", "Call");
      go.type = "button";
      go.disabled = !data.enabled;
      go.addEventListener("click", () => post("/api/voice/call", { to: s.call }));
      row.append(text, go);
      return row;
    }));
    if (!data.stations.length) $("#v-stations").append(el("p", "hint", "No stations heard yet."));
  }

  function show() {
    const v = view(), c = data.call;
    for (const e of $("#tab-voice").querySelectorAll("[data-in]")) e.hidden = !e.dataset.in.split(" ").includes(v);
    const talking = data.state === "talking", hearing = data.state === "hearing";
    const inCall = v === "incall" || v === "calling" || v === "ringing";
    const freq = inCall ? c.freq_mhz : data.freq_mhz, sf = inCall ? c.sf : data.sf, mode = inCall ? c.mode : data.mode;
    $("#v-channel").textContent = v === "settings" ? "Voice settings" : `${freq.toFixed(3)} MHz · SF${sf} · ${mode === "auto" ? "auto: " + modeName(data.sends) : modeName(mode)}`;
    let who = "\u00a0", sub = "\u00a0", note = "\u00a0";
    if (v === "ringing") { who = c.peer; sub = "is calling you"; note = `${c.left_s} s`; }
    else if (v === "calling") { who = c.peer; sub = c.state === "calling" ? `Calling… ${c.left_s} s` : "Connecting…"; }
    else if (v === "incall") {
      who = c.peer;
      sub = talking ? `You're on the air · ${data.left_s} s left` : [c.receiving || hearing ? "is talking" : c.peer_heard ? null : "Waiting to hear them…",
        c.distance_km == null ? null : `${c.distance_km} km ${compass(c.bearing)}`,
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
    for (const e of [$("#v-who"), $("#v-sub"), $("#v-note")]) e.hidden = (v === "home" || v === "settings") && e.textContent.trim() === "";
    if (note !== said) { said = note; $("#v-note").textContent = note; }     // an error stays until something new is said
    if (!held) button.textContent = hearing ? "Listen" : "Hold to talk";
    button.disabled = !held && data.state !== "ready";
    button.classList.toggle("tx", talking);
    stationList();
  }

  // the settings file holds the radio chip's power; show what reaches the antenna
  function powerLabels() {
    if (!data.power) return;
    for (const select of [form.elements.power_dbm, $("#parrot-power")]) {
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
  }

  let shown = "", asked = 0;
  const mine = (r) => r.kind === "mine";

  async function recordings() {
    if (!data.settings.parrot && !data.settings.record) { $("#v-recordings").hidden = true; return; }
    $("#v-recordings").hidden = view() !== "home";
    if (Date.now() - asked < 5000) return;
    asked = Date.now();
    const list = (await api("/api/voice/recordings")).recordings;
    const key = JSON.stringify(list.map((r) => [r.name, r.echo_sent, r.audio, r.received, r.distance_km, r.base_heard && r.base_heard.got]));
    if (key === shown) return;                 // not rebuilt while one is playing
    const first = !shown;                      // the newest starts opened
    shown = key;
    const open = new Set([...$("#v-rec-list").querySelectorAll("details[open]")].map((d) => d.dataset.name));
    $("#v-rec-list").replaceChildren(...list.map((r, i) => {
      const box = el("details", "v-rec"), head = el("summary");
      box.dataset.name = r.name;
      box.open = open.has(r.name) || (first && i === 0);
      head.append(el("b", "", [r.call, new Date(r.time * 1000).toLocaleTimeString(), r.distance_km == null ? null : `${r.distance_km} km`].filter((x) => x != null).join(" · ")),
        el("small", "", mine(r) ? [r.failed || (r.base_heard ? `home heard ${r.base_heard.got} of ${r.base_heard.total}` : "no report from home"),
          r.received == null ? "no echo" : `echo ${r.received} of ${r.total}`].join(" · ") : `${r.received} of ${r.total} packets · SF${r.sf} ${modeName(r.mode)}`));
      const rows = el("dl", "rows"), lost = r.lost_numbers;
      const add = (name, value) => { const d = el("div"); d.append(el("dt", "", name), el("dd", "", value)); rows.append(d); };
      const pair = (a, b, unit) => a == null ? "–" : `${a} / ${b} ${unit}`;
      if (mine(r)) {
        const h = r.base_heard;
        add("Home heard", h ? `${h.got} of ${h.total}, RSSI ${h.rssi_avg} / ${h.rssi_min} dBm, SNR ${h.snr} dB` : "no report");
        add("Echo", r.received == null ? "not heard" : `${r.received} of ${r.total}, ${r.identical || 0} identical`);
        add("Speed", r.speed_mph == null ? "–" : `${r.speed_mph} mph`);
        add("GPS time (UTC)", r.gps_utc || "–");
      }
      add("Position", r.latitude == null ? (mine(r) ? "no GPS fix" : "not received") : `${r.latitude}, ${r.longitude}${["this transmission", "GPS"].includes(r.position_from) ? "" : " (" + r.position_from + ")"}`);
      add("Distance", r.distance_km == null ? "–" : `${r.distance_km} km, ${r.bearing}°`);
      if (!mine(r) || r.received != null) {                  // the figures for what was heard here
      add("Lost", lost.length ? `${lost.length} (no. ${lost.slice(0, 12).join(", ")}${lost.length > 12 ? "…" : ""})` : "none");
      add("Damaged", `${r.broken}${r.repaired ? `, ${r.repaired} repaired` : ""}`);
      add("RSSI avg / worst", pair(r.rssi_avg, r.rssi_min, "dBm"));
      add("SNR avg / worst", pair(r.snr_avg, r.snr_min, "dB"));
      add("Noise floor", r.noise_dbm == null ? "not measured" : `${r.noise_dbm} dBm`);
      }
      if (!mine(r)) add("Sent back", r.echo_sent == null ? "–" : `${r.echo_sent} packets`);
      box.append(head, rows);
      if (r.audio) {
        const audio = el("audio");
        audio.controls = true;
        audio.preload = "none";
        audio.src = `/api/voice/recordings/${r.name}.wav`;
        box.append(audio);
      }
      const link = el("a", "", "Download the packet log");
      link.href = `/api/voice/recordings/${r.name}.json`;
      box.append(link);
      return box;
    }));
    if (!list.length) $("#v-rec-list").append(el("p", "hint", "Nothing recorded yet."));
  }

  async function poll() {
    try { data = await api("/api/voice"); } catch (e) { button.disabled = !held; return; }
    if (data.call.state === "ringing" && $("#tab-voice").hidden) window.show("voice");     // someone is calling
    if (!$("#tab-voice").hidden) show();
    powerLabels();
    if (!$("#tab-voice").hidden) recordings().catch(() => {});
    if (!$("#tab-voice").hidden && data.one_radio && data.enabled && view() === "talk") {
      api("/api/voice/listen", {}).catch(() => {});        // keep the radio on the voice channel
    }
  }

  function fill() {
    for (const e of form.querySelectorAll("select")) {
      const v = String(data.settings[e.name]);
      if (![...e.options].some((o) => o.value === v)) e.add(new Option(v, v));      // set by hand in the file
      e.value = v;
    }
    $("#v-save-msg").textContent = "";
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const voice = {};
    for (const s of form.querySelectorAll("select")) voice[s.name] = s.value === "true" ? true : s.value === "false" ? false : s.value;
    try {
      const r = await api("/api/settings", { voice });
      const problems = Object.values(r.errors || {});
      $("#v-save-msg").textContent = problems.length ? problems.join(" ") : "Saved.";
      poll();
    } catch (err) { $("#v-save-msg").textContent = err.message; }
  });
  $("#v-to-talk").addEventListener("click", () => { page = "talk"; show(); });
  $("#v-to-settings").addEventListener("click", () => { page = "settings"; fill(); show(); });
  $("#v-back").addEventListener("click", () => { stop(); page = "home"; show(); });
  $("#v-answer").addEventListener("click", () => post("/api/voice/answer", {}));
  $("#v-decline").addEventListener("click", () => post("/api/voice/decline", {}));
  $("#v-end").addEventListener("click", () => { stop(); post("/api/voice/end", {}); });
  $("#v-other").addEventListener("submit", (e) => { e.preventDefault(); post("/api/voice/call", { to: $("#v-other-call").value }); });

  function stop() {
    if (!held) return;
    held = false;
    clearInterval(beat);
    button.classList.remove("tx");
    button.textContent = "Hold to talk";
    if (id !== null) api("/api/voice/stop", { id }).catch(() => {});      // if this is lost, the Pi stops by itself
    id = null;
  }

  async function start() {
    if (held || button.disabled) return;
    held = true;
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
      $("#v-note").textContent = e.message;
    }
  }

  button.addEventListener("pointerdown", (e) => { e.preventDefault(); button.setPointerCapture(e.pointerId); start(); });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) button.addEventListener(name, stop);
  button.addEventListener("contextmenu", (e) => e.preventDefault());
  window.addEventListener("blur", stop);
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });

  let turn = 0;
  setInterval(() => {                              // often on the Voice tab, now and then elsewhere to notice a call
    turn += 1;
    if (!document.hidden && !$("#t-voice").hidden && (!$("#tab-voice").hidden || turn % 4 === 0)) poll();
  }, 500);
})();
