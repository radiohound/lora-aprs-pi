// The station page's Numbers, Who it hears and Way there tabs, and Compare both ways. Read from
// /api/station/numbers, /hears, /way and /api/compare. Uses el(), put(), table(), row(), cell(),
// strength(), callLink(), muted(), whereText() and age() from stations.js. Call signs come off the
// air, so text is only ever set as text.
"use strict";

const SVG = "http://www.w3.org/2000/svg";

function svg(name, attrs, text) {
  const e = document.createElementNS(SVG, name);
  for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}

function box(cls, ...what) {
  const d = el("div", cls);
  d.append(...what);
  return d;
}

function factRow(name, ...what) {
  const tr = el("tr");
  tr.append(cell("muted", "", name), cell("", "", ...what));
  return tr;
}

function dot(cls) {
  const i = el("i", `dot ${cls}`);
  i.setAttribute("aria-hidden", "true");
  return i;
}

const signed = (n) => (n > 0 ? "+" : "") + n;
const times = (n) => (n === 1 ? "once" : `${n} times`);
const packets = (n) => (n ? `${n} ${n === 1 ? "packet" : "packets"}` : "none");

// "today", "yesterday" or a day of the week
function dayName(t) {
  const label = dayLabel(t);                                  // (messages.js)
  return label === "Today" || label === "Yesterday" ? label.toLowerCase() : label.split(",")[0];
}

// ---------- numbers ----------

function numberCell(side, make) {
  if (!side) return [muted("not known")];
  const [value, note] = make(side);
  const b = value === null ? muted("not known") : el("b", "", value);
  return note ? [b, el("small", "", note)] : [b];
}

function bothWays(d) {
  const t = el("table", "facts nums"), head = el("tr");
  const th = (cls, title, words) => {
    const h = el("th");
    h.append(dot(cls), title, el("small", "", words));
    return h;
  };
  head.append(el("th"), th("tx-dot", "TX", "they hear you"), th("rx-dot", "RX", "you hear them"));
  t.append(head);
  const line = (name, make) => {
    const tr = el("tr");
    tr.append(cell("muted", "", name), cell("", "", ...numberCell(d.tx, (s) => make(s, true))),
      cell("", "", ...numberCell(d.rx, (s) => make(s, false))));
    t.append(tr);
  };
  line("Signal", (s) => [`${s.rssi} dBm`, `${age(s.t)} ago`]);
  line("Above the noise (SNR)", (s) => [`${Math.round(s.snr)} dB`]);
  line("To spare", (s) => [`${s.margin} dB`]);
  line("Frequency off by", (s) => [s.fo_hz === null || s.fo_hz === undefined ? null : `${signed((s.fo_hz / 1000).toFixed(1))} kHz`]);
  line("Least power needed", (s, tx) => s.least_dbm === null ? [null, tx ? "what you sent is not known" : "its power is not known"]
    : [`${s.least_dbm} dBm`, `${tx ? "you send" : "it sends"} ${Math.round(s.with_dbm)}`]);
  return t;
}

// Signal to spare through today: what we heard of it (a line), and what it said of us (dots).
function chart(d) {
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  const today = (list) => list.filter(([t]) => t >= midnight / 1000);
  const heard = today(d.heard), told = today(d.told), all = [...heard, ...told];
  if (!all.length) return el("p", "muted", "Nothing recorded yet today.");
  const W = 360, H = 200, L = 26, R = 46, T = 8, B = 20;
  const now = Date.now() / 1000;
  const first = Math.min(...all.map(([t]) => t));
  const start = Math.max(midnight / 1000, Math.min(new Date(first * 1000).setMinutes(0, 0, 0) / 1000, now - 3600));
  // anything past 40 dB is simply plenty: it sits at the top, so the weak end stays readable
  const top = Math.max(...all.map(([, v]) => v));
  const max = Math.min(40, Math.max(32, Math.ceil(top / 10) * 10));
  const x = (t) => L + (t - start) / Math.max(now - start, 60) * (W - L - R);
  const y = (v) => T + (1 - Math.min(Math.max(v, 0), max) / max) * (H - T - B);
  const s = svg("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": `Signal to spare today, in dB. ${heard.length ? `You hear it: latest ${Math.round(heard[heard.length - 1][1])}. ` : ""}`
      + `${told.length ? `It hears you: latest ${Math.round(told[told.length - 1][1])}.` : ""}` });
  for (const [lo, hi, color, name] of [[12, max, "--listen", "Strong"], [3, 12, "--tx", "Good"], [0, 3, "--fault", "Weak"]]) {
    s.append(svg("rect", { x: L, y: y(hi), width: W - L - R, height: y(lo) - y(hi), style: `fill: var(${color})`, opacity: ".09" }),
      svg("text", { x: W - R + 6, y: (y(lo) + y(hi)) / 2 + 4 }, name));
  }
  for (let v = 0; v <= max; v += 10) {
    s.append(svg("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: "grid" }),
      svg("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, v === max && top > max ? `${v}+` : String(v)));
  }
  // the line breaks where nothing was heard for an hour: a straight stretch would look like readings
  const runs = [];
  for (const p of heard) {
    if (!runs.length || p[0] - runs[runs.length - 1].at(-1)[0] > 3600) runs.push([]);
    runs[runs.length - 1].push(p);
  }
  for (const run of runs) {
    if (run.length > 1) s.append(svg("polyline", { class: "rx-line", points: run.map(([t, v]) => `${x(t)},${y(v)}`).join(" ") }));
    else s.append(svg("circle", { cx: x(run[0][0]), cy: y(run[0][1]), r: 2.5, class: "rx-mark" }));
  }
  if (heard.length) s.append(svg("circle", { cx: x(heard.at(-1)[0]), cy: y(heard.at(-1)[1]), r: 4.5, class: "rx-mark ring" }));
  for (const [t, v] of told) s.append(svg("circle", { cx: x(t), cy: y(v), r: 5, class: "tx-mark ring" }));
  const hhmm = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  s.append(svg("text", { x: L, y: H - 5 }, hhmm(start)), svg("text", { x: W - R, y: H - 5, "text-anchor": "end" }, "now"));
  const half = new Date((start + now) / 2 * 1000).setMinutes(0, 0, 0) / 1000;
  if (x(half) - L > 50 && W - R - x(half) > 50) s.append(svg("text", { x: x(half), y: H - 5, "text-anchor": "middle" }, hhmm(half)));

  // touch or point at it: the reading nearest in time
  const hair = svg("line", { y1: T, y2: H - B, class: "hair", visibility: "hidden" });
  s.append(hair);
  const tip = el("div", "tip-over");
  tip.hidden = true;
  const points = [...heard.map(([t, v]) => [t, v, "RX"]), ...told.map(([t, v]) => [t, v, "TX"])];
  const wrap = box("chart-box", s, tip);
  const point = (e) => {
    const r = s.getBoundingClientRect(), at = (e.clientX - r.left) / r.width * W;
    const near = points.reduce((a, b) => (Math.abs(x(b[0]) - at) < Math.abs(x(a[0]) - at) ? b : a));
    hair.setAttribute("x1", x(near[0]));
    hair.setAttribute("x2", x(near[0]));
    hair.setAttribute("visibility", "visible");
    tip.textContent = `${hhmm(near[0])} · ${near[2]} ${Math.round(near[1])} dB to spare`;
    tip.style.left = `${Math.min(Math.max(x(near[0]) / W * 100, 22), 70)}%`;
    tip.hidden = false;
  };
  s.addEventListener("pointermove", point);
  s.addEventListener("pointerdown", point);
  s.addEventListener("pointerleave", () => { tip.hidden = true; hair.setAttribute("visibility", "hidden"); });
  return wrap;
}

function renderNumbers(d) {
  const legend = box("legend", box("", dot("rx-dot"), "RX · you hear them"), box("", dot("tx-dot"), "TX · they hear you"));
  const left = box("card", el("h3", "", "Both ways, latest"), bothWays(d),
    el("p", "muted small", "To spare: how far above the weakest that can be decoded. Least power keeps 10 dB to spare."));
  const right = box("card", el("h3", "", "Today, dB to spare"), legend, chart(d),
    el("p", "muted small", "A TX dot: it told you how it heard you. Readings are kept from the day this was installed."));
  const t = el("table", "facts");
  const first = new Date(d.first * 1000);
  const firstText = first.toDateString() === new Date().toDateString() ? `today ${clock(d.first)}`
    : first.toLocaleDateString([], { day: "numeric", month: "short" });
  t.append(factRow("First heard", el("b", "", firstText)), factRow("Heard today", el("b", "", packets(d.today.heard))),
    factRow("Passed on to you today", el("b", "", packets(d.today.passed))),
    factRow("Its radio", ...(d.radio ? [el("b", "", `SF${d.radio.sf} · ${d.radio.bw_khz} kHz${d.radio.cr ? ` · ${d.radio.cr}` : ""}`), " ",
      el("span", "tag", d.radio.how)] : [muted("not known")])));
  const since = box("card", el("h3", "", "Since you first heard it"), t);
  // the chart is rebuilt only when its readings change, so a touch on it is not lost every few seconds
  const now = JSON.stringify([d.call, d.heard, d.told, Math.floor(Date.now() / 600000)]);
  const pane = $("#one-numbers");
  if (pane.dataset.chart !== now || !pane.firstChild) {
    pane.dataset.chart = now;
    pane.replaceChildren(box("two", left, right), since);
  } else {
    put(pane.firstChild.firstChild, ...left.childNodes);
    put(pane.lastChild, ...since.childNodes);
  }
}

// ---------- who it hears ----------

function renderWho(d) {
  const out = [];
  const logged = d.log === "ok";
  out.push(box("pills", el("span", "pill", "✓ Your radio"),
    el("span", logged ? "pill" : "pill off", logged ? "✓ Its log, on the map" : "✗ Its log")));
  if (d.log === "offline") out.push(box("orange", el("b", "", "No internet here"), el("br"),
    "This is only what your own radio picked up, so the list is likely short."));
  else if (d.log === "none") out.push(box("orange", el("b", "", "Its log is not on the map"), el("br"),
    "This is only what your own radio picked up, so the list is likely short."));
  const n = d.stations.length;
  out.push(el("p", "muted", n ? `${n} ${n === 1 ? "station" : "stations"} in the last 24 hours`
    : "Nothing yet shows who it hears. That takes a packet through it, or its log on the map."));
  if (n) {
    const t = table(["Station it hears", "How well", "Packets", "Last", "RX · you hear them"]);
    t.tBodies[0].append(...d.stations.map((s) => {
      const how = s.me ? (s.signal ? "you · from its report" : s.how === "ack" ? "you · it answered a message"
        : "you · it repeated your packets")
        : s.how === "report" ? "from its LACF report" : `${d.call} repeated its packets`;
      const who = cell("c-call", "", callLink(s.call), el("div", "muted small", logged ? s.what : how));
      const signal = s.signal && s.signal.level ? [strength(s.signal), el("span", "muted small", ` ${s.signal.rssi} dBm`)]
        : [muted("no strength")];
      return row(s.call, [who, cell("c-hears", "It hears it", ...signal), cell(s.n ? "c-got" : "c-got none", "Packets", s.n ? String(s.n) : "–"),
        cell("c-age", "", when(s.t)), cell(s.you === null ? "c-how none" : "c-how", "RX · you hear them", s.you === null ? "" : s.you ? "yes" : "no")]);
    }));
    out.push(t, el("p", "muted small", `Strengths are as measured where ${d.call} is.`));
  }
  if (logged) out.push(el("p", "foot", "Its log comes from the public map, which only has stations that share theirs."));
  else if (n) out.push(box("more", el("b", "", "Expect more than this"), "Stations you did not hear it repeat are missing."));
  put($("#one-who"), ...out);
}

// ---------- way there ----------

const HOP = { measured: () => "you measured", report: () => "its LACF report", log: (hearer) => `from ${hearer}'s log` };

function renderWay(d) {
  if (!d.known) return put($("#one-way"), el("p", "empty", "Not known yet. The way shows once a packet from it arrives."));
  const list = el("ul", "hops");
  d.nodes.forEach((node, i) => {
    const me = node.what === "you", last = i === d.nodes.length - 1;
    const li = el("li", "st");
    li.append(me ? el("b", "", "You") : i && !last ? callLink(node.call) : el("b", "", node.call),
      el("span", "muted", me ? node.call : [node.what, whereText(node)].filter(Boolean).join(" · ")));
    list.append(li);
    if (last) return;
    const leg = d.legs[i], hearer = node.call, link = el("li", `link l${leg.level || 0}`);
    if (leg.level) link.append(strength(leg), ...(leg.rssi === null ? [] : [el("span", "muted small", `${leg.rssi} dBm`)]),
      el("span", "tag", HOP[leg.how](hearer)), ...(leg.weakest ? [el("span", "muted small", "the weakest hop")] : []));
    else link.append(muted("strength not known"));
    list.append(link);
  });
  const about = box("card", el("h3", "", "About this way"), el("p", "", d.legs.length === 1
    ? "You hear it directly. Yours may go back another way."
    : `This is how its packets came to you, ${times(d.week)} this week. Yours may go back another way.`));
  const t = el("table", "facts");
  for (const a of d.also) {
    t.append(factRow("Also seen", el("b", "", `${a.via.length ? `Through ${a.via.join(", ")}` : "Direct"}, ${times(a.n)}`), " ",
      muted(dayName(a.t))));
  }
  if (d.without) {
    const w = d.without.way;
    t.append(factRow(`If ${d.without.relay} is off`,
      el("b", "", w === null ? "No other way known" : w.length ? `Through ${w.join(", ")}` : "It has reached you directly")));
  }
  if (t.rows.length) about.append(t);
  put($("#one-way"), box("way", list, about));
}

const TABS = { numbers: renderNumbers, who: renderWho, way: renderWay };

// ---------- compare both ways ----------

const GRADES = { check: ["CHECK", "warn"], noise: ["NOISE", "warn"], normal: ["NORMAL", "fine"], unknown: ["CAN'T TELL", ""] };

// Two points on one scale of dBm: how strongly each hears the other.
function dumbbell(them, you, lo, hi) {
  const W = 380, x = (v) => 40 + (v - lo) / (hi - lo) * (W - 80);
  const a = Math.min(them, you), b = Math.max(them, you);
  const s = svg("svg", { class: "chart", viewBox: `0 0 ${W} 34`, role: "img",
    "aria-label": `they hear you ${them} dBm, you hear them ${you} dBm` });
  s.append(svg("line", { x1: 10, x2: W - 10, y1: 17, y2: 17, class: "grid" }),
    svg("line", { x1: x(a), x2: x(b), y1: 17, y2: 17, class: "span" }),
    svg("circle", { cx: x(them), cy: 17, r: 6, class: "tx-mark ring" }), svg("circle", { cx: x(you), cy: 17, r: 6, class: "rx-mark ring" }),
    svg("text", { x: x(a) - 10, y: 21, "text-anchor": "end" }, String(a)), svg("text", { x: x(b) + 10, y: 21 }, String(b)));
  return s;
}

const POWERS = [10, 14, 17, 20, 22, 27, 30, 33];       // dBm, what radios here are commonly set to

// The user's word for what a station sends with: no verdict without it.
function powerPick(call, dbm) {
  const label = el("label", "power-pick", "Its power"), s = el("select"), now = dbm === null ? "" : String(dbm);
  const values = ["", ...POWERS.map(String)];
  if (!values.includes(now)) values.push(now);
  for (const v of values) {
    const o = el("option", "", v === "" ? "not set" : `${v} dBm`);
    o.value = v;
    if (v === now) o.setAttribute("selected", "");       // as an attribute, so that put() sees a change
    s.append(o);
  }
  s.addEventListener("change", async () => {
    s.blur();                                             // the page may redraw again
    try { await api("/api/station/power", { call, dbm: s.value === "" ? null : Number(s.value) }); }
    catch (e) { s.value = now; alert(e.message); }
    stationsRefresh();
  });
  label.append(s);
  return label;
}

const fewPackets = (n) => n && n < 5 ? `, ${n} ${n === 1 ? "packet" : "packets"} only` : "";

function compareCard(r, lo, hi) {
  const [word, cls] = GRADES[r.verdict];
  const chip = el("span", `grade ${cls}`, r.verdict === "noise" ? `NOISE ${r.noise > 0 ? "HERE" : "THERE"}` : word);
  const head = box("card-head", callLink(r.call), chip);
  const from = el("p", "muted small",
    `TX: ${saidBy(r.source)}, ${mapDay(r.them_t)}${fewPackets(r.n)}. RX: your radio, ${mapDay(r.you_t)}.`);
  return box("card", head, dumbbell(r.them, r.you, lo, hi), el("p", "", r.text), from,
    r.announced ? el("p", "muted small", `Its power: ${r.their_dbm} dBm, as it announces.`) : powerPick(r.call, r.their_dbm));
}

function renderCompare(d) {
  const open = document.activeElement;                     // a list being picked from must not be swapped away
  if (open && open.tagName === "SELECT" && $("#compare-list").contains(open)) return;
  const values = d.stations.flatMap((r) => [r.them, r.you]);
  const lo = Math.min(-130, ...values), hi = Math.max(-60, ...values);      // one scale for all, so cards compare
  put($("#compare-list"), ...d.stations.map((r) => compareCard(r, lo, hi)));
  const only = $("#compare-only");                          // they hear you: nothing to set beside it
  only.hidden = !d.heard_only.length;
  put(only, el("h3", "", "They hear you, you have not heard them"), ...d.heard_only.map((r) => {
    const p = el("p", "");
    p.append(el("b", "", r.call), ` ${r.rssi} dBm, SNR ${Math.round(r.snr)} `,
      el("span", "muted small", `${saidBy(r.source)}, ${mapDay(r.t)}${fewPackets(r.n)}`));
    return p;
  }));
  const none = $("#compare-none");
  none.hidden = d.stations.length > 0;
  none.textContent = "Nothing to compare yet: no station you have heard has said how it hears you, and the public map "
    + "has no such report from the last week. Ricardo's iGates answer when asked; LACF 3 digipeaters say so when your "
    + "beacons are LACF 3 (Settings, Beacon)." + (d.map ? "" : " The public map can't be read just now.");
  const more = $("#compare-more");
  more.hidden = !d.one_way;
  more.textContent = `${d.one_way} more ${d.one_way === 1 ? "is" : "are"} one way only: no report from ${d.one_way === 1 ? "it" : "them"} yet.`;
  const btn = $("#compare-ask"), n = Math.min(d.askable.length, 4);
  btn.hidden = !n;
  btn.textContent = n === 1 ? "Ask the one that can answer" : `Ask the ${n} that can answer`;
}

$("#compare-ask").addEventListener("click", async () => {
  const btn = $("#compare-ask"), said = $("#compare-asked");
  btn.disabled = true;
  try {
    const r = await api("/api/compare/ask", {});
    said.textContent = r.error || `Asking ${r.asked}, one at a time. Their answers show here.`;
  } catch (e) { said.textContent = e.message; }
  said.hidden = false;
  setTimeout(() => { said.hidden = true; }, 60000);
  btn.disabled = false;
  stationsRefresh();
});
