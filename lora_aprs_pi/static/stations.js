// The Stations pages: who is around, who hears you, and one station. Read from /api/stations,
// /api/station and /api/hears-you. Call signs come off the air, so text is only ever set as text.
"use strict";

const ST = { period: "hour", asking: false };
try { ST.period = localStorage.getItem("period") || "hour"; } catch (e) { /* not kept between visits */ }

const MILES = /^en-(US|GB)$/i.test(navigator.language || "");
const LEVELS = { 3: "Strong", 2: "Good", 1: "Weak" };
const GROUPS = [["both", "TX + RX · You hear each other", ""], ["them", "TX · They hear you", "not heard by you"],
                ["you", "RX · You hear them", "do they hear you? not known"], ["relay", "Heard through a digipeater", "not heard directly"]];
const SPAN = { hour: "in the last hour", today: "today", all: "in the last 30 days" };

// ---------- pieces ----------

const muted = (text) => el("span", "muted", text);

function whereText(s) {
  if (s.distance_km === null || s.distance_km === undefined) return "";
  const d = MILES ? s.distance_km * 0.621371 : s.distance_km;
  const point = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(s.bearing / 45) % 8];
  return `${d < 10 ? d.toFixed(1) : Math.round(d)} ${MILES ? "mi" : "km"} ${point}`;
}

function age(t) {
  const s = Math.max(0, Math.round(Date.now() / 1000 - t));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return s < 86400 ? `${Math.floor(s / 3600)} h` : `${Math.floor(s / 86400)} d`;
}

// Three bars and the word for a signal with a level, such as "Strong".
function strength(x) {
  const box = el("span", "strength"), bars = el("span", `bars s${x.level}`);
  bars.setAttribute("aria-hidden", "true");
  bars.append(el("i"), el("i"), el("i"));
  box.append(bars, el("span", `w${x.level}`, LEVELS[x.level]));
  return box;
}

function hearsCell(h) {
  if (!h) return muted("not known");
  return h.level ? strength(h) : el("span", "", "heard you");
}

function youCell(s) {
  if (s.you_hear && s.you_hear.level) return strength(s.you_hear);
  return muted(s.group === "them" ? "not heard" : s.group === "relay" ? "not directly" : "heard");
}

// Whose report a strength is, and its day.
const SAID_BY = { answer: "it told you", call: "said on a call", events: "its MQTT report", link9: "lora.link9.net",
                  jon: "N7UV's feed", report: "it said so" };
const saidBy = (source) => SAID_BY[source] || "the public map";

function mapDay(t) {
  const label = dayLabel(t);                                  // (messages.js)
  if (label === "Today" || label === "Yesterday") return label.toLowerCase();
  return new Date(t * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
}

function callLink(call) {
  const a = el("a", "call", call);
  a.href = `#stations/call/${encodeURIComponent(call)}`;
  return a;
}

function cell(cls, label, ...what) {
  const td = el("td", cls);
  if (label) td.dataset.label = label;
  td.append(...what);
  return td;
}

// A row that opens its station. The call is a real link; the rest of the row is a convenience.
function row(call, cells) {
  const tr = el("tr", "row");
  tr.append(...cells);
  tr.addEventListener("click", (e) => { if (e.target.tagName !== "A") location.hash = `#stations/call/${encodeURIComponent(call)}`; });
  return tr;
}

function groupRow(cols, title, note) {
  const tr = el("tr", "group"), th = el("th", "", title);
  th.colSpan = cols;
  if (note) th.append(el("span", "", note));
  tr.append(th);
  return tr;
}

function table(heads) {
  const t = el("table", "list"), tr = el("tr");
  tr.append(...heads.map((h) => el("th", "", h)));
  const head = el("thead");
  head.append(tr);
  t.append(head, el("tbody"));
  return t;
}

// Replaces what a box shows only when it changed, so a button or link is not swapped out mid-click.
function put(box, ...nodes) {
  const next = el("div");
  next.append(...nodes);
  if (next.innerHTML !== box.innerHTML) box.replaceChildren(...next.childNodes);
}

// ---------- around you ----------

function renderAround(d) {
  for (const b of $("#around-period").children) b.setAttribute("aria-pressed", String(b.dataset.period === d.period));
  const n = d.stations.length;
  $("#around-lede").textContent = n ? `${n} ${n === 1 ? "station" : "stations"} ${SPAN[d.period]}. Click one for the rest.`
    : `No stations ${SPAN[d.period]}. They show up here as they are heard.`;
  if (!n) return put($("#around-list"));
  const t = table(["Station", "What it is", "TX · they hear you", "RX · you hear them", "Where", "Heard", "Can do"]);
  const body = t.tBodies[0];
  for (const [group, title, note] of GROUPS) {
    const here = d.stations.filter((s) => s.group === group);
    if (!here.length) continue;
    body.append(groupRow(7, title, note));
    for (const s of here) {
      const what = cell("c-what muted", "", s.what);
      if (whereText(s)) what.append(el("span", "narrow", ` · ${whereText(s)}`));
      body.append(row(s.call, [
        cell("c-call", "", callLink(s.call)), what,
        cell("c-hears", "TX · they hear you", hearsCell(s.hears_you)), cell("c-you", "RX · you hear them", youCell(s)),
        cell("c-where", "", whereText(s) || muted("–")), cell("c-age muted", "", age(s.t)),
        cell("c-can", "", ...s.can.map((c) => el("span", "cap", c))),
      ]));
    }
  }
  put($("#around-list"), t);
}

// ---------- who hears you ----------

// Whether we are getting out: [kind, headline, sentence] for "Who hears you", then the same in a
// few words, for the front panel's display.
function verdict(d) {
  const last = d.beacon, got = d.stations.filter((r) => r.beacon), n = got.length;
  const recent = [...d.stations, ...d.earlier].filter((r) => d.now - r.t < 3600).sort((a, b) => b.t - a.t)[0];
  if (n) return ["yes", "Yes, you are getting out", `${n} ${n === 1 ? "station" : "stations"} heard your beacon of ${clock(last.t)}, ${ago(last.t)}`,
    "Getting out", `${got[0].call} ${got[0].tags.includes("repeated you") ? "repeated you" : "heard you"}` + (n > 1 ? `, and ${n - 1} more` : "")];
  if (last && d.now - last.t < 60) return ["", "Listening…", `Your beacon of ${clock(last.t)} has just gone out`, "Listening…", "your beacon has just gone out"];
  if (recent) return ["yes", "Yes, you have been heard", `${recent.call} heard you ${ago(recent.t)}.`
    + (last ? ` Nothing yet about your beacon of ${clock(last.t)}.` : ""), "Heard", `${recent.call} heard you ${ago(recent.t)}`];
  if (last) return ["", "Not heard yet", `No station has repeated or answered your beacon of ${clock(last.t)}. `
    + "One may still have heard it: only digipeaters repeat.", "Not heard yet", "no repeat or answer so far"];
  return ["", "Not known yet", (d.beacon_on ? "" : "Automatic beacons are off. ")
    + "Send a beacon: stations that repeat or answer it show up here.", "Not known yet", "send a beacon to find out"];
}

const lastOf = (n) => n === 1 ? "Your last beacon" : `Of your last ${n || 12}`;

function gotText(got, of) {
  if (!of || !got) return "–";
  if (got < of) return `at least ${got}`;
  return of === 1 ? "yes" : `all ${of}`;
}

function hearsRow(r, of, earlier) {
  // a station the public map says heard you, which you have not heard, has no page of its own
  const who = cell("c-call", "", r.what ? callLink(r.call) : el("b", "", r.call),
    el("div", "muted small", r.what || "Not heard by your radio"));
  const signal = r.signal && r.signal.level ? [strength(r.signal), el("span", "muted small", ` ${r.signal.rssi} dBm`)]
    : [muted("no strength reported")];
  const how = cell("c-how", "", ...r.tags.map((x) => el("span", "tag", x)));
  if (r.mapped) how.append(el("span", "tag", `${saidBy(r.mapped.source)}, ${mapDay(r.mapped.t)}`));
  if (earlier || (!r.beacon && !r.mapped)) how.append(el("span", "muted small", ` ${ago(r.t)}`));
  const got = gotText(r.got, r.of), place = whereText(r);
  const cells = [
    who, cell("c-hears", "", ...signal), cell(got === "–" ? "c-got none" : "c-got", lastOf(of), got),
    cell(place ? "c-where" : "c-where none", "", place || muted("–")), how,
  ];
  if (r.what) return row(r.call, cells);
  const still = el("tr", "row still");                         // no page to open
  still.append(...cells);
  return still;
}

function card(title, ...what) {
  const c = el("div", "card tip");
  c.append(el("h3", "", title), ...what);
  return c;
}

function tipCards(d) {
  const a = d.advice, out = [];
  const fromMap = [...d.stations, ...d.earlier, ...d.mapped].some((r) => r.mapped);
  if (a.power) {
    const p = a.power;
    const text = p.count === 1 ? `${p.call} hears you with room to spare. ${p.dbm} dBm instead of ${p.now} would be enough.`
      : `At ${p.dbm} dBm instead of ${p.now}, every station that gave a strength would still hear you well.`;
    const btn = el("button", "quiet", `Use ${p.dbm} dBm`);
    btn.type = "button";
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const r = await api("/api/settings", { radio: { power_dbm: p.dbm } });
        if (r.errors && Object.keys(r.errors).length) alert(Object.values(r.errors).join(" "));
      } catch (e) { alert(e.message); }
      stationsRefresh();
    });
    out.push(card("Tip", el("p", "", text),
      el("p", "muted small", "This sets the maximum power under Settings, Radio, which messages use too."
        + (p.silent ? " Stations that gave no strength might stop hearing you." : "")), btn));
  }
  if (a.cr) {
    const now = `4/${a.cr.now}`;
    const text = a.cr.weak ? (a.cr.now === 8 ? `${now} is right for a weak link.`
        : `${now} now. Your weakest report has little to spare: 4/8 would help.`)
      : a.cr.roomy && a.cr.now > 5 ? `${now} now. With room to spare on every report, 4/5 would do.` : `${now} is right while strong.`;
    out.push(card("Coding rate", el("p", "", text),
      el("p", "muted small", "On a weak link 4/8 helps: about 40% longer on air. Settings, Radio.")));
  } else if ((d.stations.length || d.earlier.length) && !fromMap) {
    out.push(card("Signal strength", el("p", "small", "No station has said how strongly it hears you. Ricardo's iGates can be "
      + "asked from their station page. LACF 3 digipeaters say so when your beacons are LACF 3 (Settings, Beacon).")));
  }
  if (fromMap) {
    out.push(card("About map readings", el("p", "small", "Strengths from the public map were reported by other "
      + "stations, some of them days ago. Nothing is sent on air to get them.")));
  }
  return out;
}

function renderHears(d) {
  const [kind, head, line] = verdict(d);
  $("#hears-verdict").textContent = head;
  $("#hears-verdict").className = `verdict ${kind}`;
  $("#hears-lede").textContent = line;
  const of = d.beacons;
  if (d.stations.length || d.earlier.length || d.mapped.length) {
    const t = table(["Station", "TX · how well they hear you", lastOf(of), "Where", "How we know"]);
    const body = t.tBodies[0];
    body.append(...d.stations.map((r) => hearsRow(r, of, false)));
    if (d.earlier.length) body.append(groupRow(5, "Earlier", ""), ...d.earlier.map((r) => hearsRow(r, of, true)));
    if (d.mapped.length) {
      body.append(groupRow(5, "From the public map", "last 7 days"), ...d.mapped.map((r) => hearsRow(r, of, false)));
    }
    put($("#hears-list"), t);
  } else put($("#hears-list"));
  put($("#hears-tips"), ...tipCards(d));
}

// ---------- one station ----------

// What each kind of thing we saw is called, and what it shows.
function eventText(e) {
  const dbm = () => `${e.rssi} dBm, SNR ${e.snr} dB`;
  switch (e.kind) {
    case "message": return ["Sent you a message", "which you heard directly"];
    case "own": return [e.x === "position" ? "Sent its own beacon" : e.x === "message" ? "Sent a message"
      : e.x === "status" ? "Sent its status" : "Sent a packet", "which you heard directly"];
    case "relayed": return [`Reached you through ${e.x}`, "not heard directly"];
    case "passed": return [`Passed ${e.x} on to you`, `so it hears ${e.x}`];
    case "repeated": return [`Repeated your ${e.x}`, e.exact ? "and said how well it heard you" : "so it heard you"];
    case "ack": return ["Answered your message", e.direct ? "so it got it" : "by way of a digipeater"];
    case "answer": return ["Told you how it hears you", dbm()];
    case "call": return ["Said on a call how it hears you", dbm()];
    case "voice": return ["Heard it talking", "on the voice channel"];
    case "internet": return ["Put internet packets on the air", "so it is an iGate"];
    case "asked": return ["You asked how it hears you", ""];
    default: return [e.kind, ""];
  }
}

// The button under "It hears you", or what became of the question. Nothing just after an answer.
function askRow(d) {
  const answered = d.hears_you && d.hears_you.signal && d.hears_you.signal.t >= d.asked_t;
  const since = d.asked_t ? Date.now() / 1000 - d.asked_t : Infinity;
  if (ST.asking) return el("p", "muted small", "Asking…");
  if (!answered && since < 180) return el("p", "muted small", `Asked ${ago(d.asked_t)}. Waiting for its answer…`);
  if (since < 60) return null;                  // the station would refuse a second question this soon
  const box = el("div", "askline"), btn = el("button", "quiet", "Ask how it hears you");
  btn.type = "button";
  btn.addEventListener("click", async () => {
    ST.asking = true;
    btn.disabled = true;
    try { await api("/api/station/ask", { call: d.call }); } catch (e) { ST.asking = false; alert(e.message); }
    setTimeout(() => { ST.asking = false; stationsRefresh(); }, 2500);
  });
  box.append(btn, el("span", "muted small", "one short question on air"));
  return box;
}

function renderOne(d) {
  $("#one-none").hidden = true;
  $("#one-body").hidden = false;
  $("#one-call").textContent = $("#one-crumb").textContent = d.call;
  const seen = d.you_hear || d.via ? "heard" : "last seen";
  const through = d.via && (!d.you_hear || d.via.t > d.you_hear.t) ? `, through ${d.via.by}` : "";
  $("#one-what").textContent = [d.what + (d.plain_only_so_far ? ", not using LACF" : ""), whereText(d), `${seen} ${ago(d.t)}${through}`]
    .filter(Boolean).join(" · ");

  const h = d.hears_you;
  const got = d.got && d.of ? (d.got === d.of ? `got all ${d.of} of your last ${d.of === 1 ? "beacon" : "beacons"}`
    : `got at least ${d.got} of your last ${d.of}`) : "";
  let head, line;
  if (!h) [head, line] = [muted("Not known"), "Nothing yet shows that it has heard you."];
  else if (h.signal && h.signal.level) [head, line] = [strength(h.signal), [`${h.signal.rssi} dBm`, ago(h.signal.t), got].filter(Boolean).join(" · ")];
  else [head, line] = [el("span", "w3", "Yes"), ["How strongly: not known", got || ago(h.t)].join(" · ")];
  const top = el("div", "headline");
  top.append(head);
  const ask = d.askable ? askRow(d) : null;
  put($("#one-hears"), top, el("div", "muted", line), ...(ask ? [ask] : []));

  const y = d.you_hear, mine = el("div", "headline");
  mine.append(y && y.level ? strength(y) : muted("Not directly"));
  put($("#one-youhear"), mine, el("div", "muted", y && y.level ? `${y.rssi} dBm · ${ago(y.t)}`
    : d.via ? `Its packets reach you through ${d.via.by}.` : "You have not heard it."));

  put($("#one-can"), ...d.can.map(([name, value, how]) => {
    const tr = el("tr");
    tr.append(cell("muted", "", name), cell("", "", value ? el("b", "", value) : muted("not known")),
      cell("how-tag", "", ...(how ? [el("span", "tag", how)] : [])));
    return tr;
  }));

  put($("#one-how"), ...d.events.map((e) => {
    const [title, note] = eventText(e), li = el("li"), text = el("div");
    text.append(el("b", "", title), el("small", "", note));
    li.append(el("time", "", when(e.t)), text);
    return li;
  }));
}

// ---------- keeping them current ----------

async function stationsRefresh() {
  const p = page;
  try {
    if (p === "around") renderAround(await api(`/api/stations?period=${ST.period}`));
    else if (p === "hears") renderHears(await api("/api/hears-you?map=1"));
    else if (p === "compare") renderCompare(await api("/api/compare"));      // (stationtabs.js)
    else if (p === "channel") renderChannel(await api(`/api/channel?period=${CH.period}`));      // (channel.js)
    else if (p === "one") {
      const call = openCall, tab = openTab;
      showTab(tab);
      try {
        const d = await api(`/api/station?call=${encodeURIComponent(call)}`);
        const more = tab === "summary" ? null : await api(`/api/station/${tab}?call=${encodeURIComponent(call)}`);
        if (page !== "one" || openCall !== call || openTab !== tab) return;
        renderOne(d);
        if (more) TABS[tab](more, d);                                        // (stationtabs.js)
      } catch (e) {
        $("#one-call").textContent = $("#one-crumb").textContent = call;
        $("#one-what").textContent = "";
        $("#one-none").textContent = e.message;
        $("#one-none").hidden = false;
        $("#one-body").hidden = true;
      }
    }
  } catch (e) { /* the status lamp already says the station can't be reached */ }
}

// The station page's tabs are links, so that a tab can be bookmarked and Back works.
function showTab(tab) {
  for (const a of $("#one-tabs").children) {
    a.setAttribute("href", `#stations/call/${encodeURIComponent(openCall)}${a.dataset.tab === "summary" ? "" : `/${a.dataset.tab}`}`);
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  for (const t of STATION_TABS) $(`#one-${t}`).hidden = t !== tab;
}

function stationsShown(name) {
  if (name === "one" && $("#one-call").textContent !== openCall) {      // another station: no leftovers from the last
    $("#one-body").hidden = true;
    $("#one-none").hidden = true;
    $("#one-what").textContent = "";
    $("#one-call").textContent = $("#one-crumb").textContent = openCall;
    // put() keeps elements whose wording is unchanged, and a button must never carry over to another station
    for (const id of ["#one-hears", "#one-youhear", "#one-can", "#one-how", "#one-numbers", "#one-who", "#one-way"]) $(id).replaceChildren();
    ST.asking = false;
  }
  if (name === "one") showTab(openTab);
  stationsRefresh();
}

for (const b of $("#around-period").children) b.addEventListener("click", () => {
  ST.period = b.dataset.period;
  try { localStorage.setItem("period", ST.period); } catch (e) { /* fine */ }
  stationsRefresh();
});

$("#hears-beacon").addEventListener("click", async () => {
  const btn = $("#hears-beacon");
  btn.disabled = true;
  try { await api("/api/beacon", {}); } catch (e) { alert(e.message); }
  setTimeout(() => { btn.disabled = false; stationsRefresh(); }, 2000);
});

$("#one-message").addEventListener("click", () => {
  const call = openCall;
  show("messages");
  mOpenThread(call);
});

const LIVE = ["around", "hears", "one", "compare", "channel"];          // the pages that keep themselves current
setInterval(() => { if (!document.hidden && LIVE.includes(page)) stationsRefresh(); }, 5000);
// app.js opened the page before this file and stationtabs.js and channel.js loaded, so wait for them
document.addEventListener("DOMContentLoaded", () => { if (LIVE.includes(page)) stationsShown(page); });
