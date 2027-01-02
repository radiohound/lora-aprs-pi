// The Channel page: how busy the frequency has been, from /api/channel. Uses el() from app.js, callLink(), cell() and put()
// from stations.js, svg() and box() from stationtabs.js. Call signs come off the air, so text is only ever set as text.
"use strict";

const CH = { period: "1h" };
try { CH.period = localStorage.getItem("channelPeriod") || "1h"; } catch (e) { /* fine */ }

// SF7 and SF12 have colours of their own; another SF is ink when it is yours, grey when not
const chColor = (sf) => (sf === 7 ? "--ch-sf7" : sf === 12 ? "--ch-sf12" : sf === CH.your ? "--ink" : "--muted");
const chPercent = (x) => (x === null ? "–" : x === 0 ? "0%" : x < 0.001 ? "<0.1%" : x < 0.01 ? `${(x * 100).toFixed(1)}%` : `${Math.round(x * 100)}%`);

function chSwatch(sf) {
  const i = el("i", "ch-sw");
  i.style.background = `var(${chColor(sf)})`;
  i.setAttribute("aria-hidden", "true");
  return i;
}

// pure ALOHA: nobody listens first, so two packets that overlap on one SF are both at risk
function chCollide(busy) {
  if (busy === null) return "";
  if (busy === 0) return "Nothing heard.";
  const n = Math.round(1 / (1 - Math.exp(-2 * busy)));
  return n > 100 ? "Collisions are unlikely." : `About 1 packet in ${n} may collide.`;
}

function chTile(t, first) {
  const head = el("h3");
  head.append(chSwatch(t.sf), first ? `SF${t.sf} · your SF` : `SF${t.sf}`);
  return box("card ch-tile", head,
    box("ch-big", el("b", "", chPercent(t.busy)), el("span", t.level ? `ch-${t.level.toLowerCase()}` : "", t.level || "")),
    el("p", "muted small", chCollide(t.busy)));
}

function chWhoRow(name, sf, what, share, most) {
  const small = el("small");
  small.append(chSwatch(sf), what);
  const bar = el("i");
  bar.style.background = `var(${chColor(sf)})`;
  bar.style.width = `${share > 0 ? Math.max(1, Math.round(share / most * 100)) : 0}%`;
  const li = el("li");
  li.append(box("", name, small), box("", bar), el("em", "", chPercent(share)));
  return li;
}

function chWho(d) {
  const rows = d.who.map((w) => [callLink(w.call), w.sf, w.what, w.share]);
  if (d.rest.n) {
    const sfs = d.rest.sfs.map((sf) => `SF${sf}`);
    rows.push([el("b", "", `${d.rest.n} ${d.rest.n === 1 ? "other" : "others"}`), d.rest.sfs.length === 1 ? d.rest.sfs[0] : 0,
      sfs.length > 1 ? `${sfs.slice(0, -1).join(", ")} and ${sfs.at(-1)}` : sfs.join(""), d.rest.share]);
  } else if (d.rest.share > 0.005) {
    rows.push([el("b", "", "Unreadable packets"), 0, "damaged, or no name on them", d.rest.share]);
  }
  if (d.you.share) rows.push([el("b", "", "You"), d.you.sf, d.you.what, d.you.share]);
  if (!rows.length) return [el("li", "muted", "Nothing heard or sent.")];
  const most = Math.max(...rows.map((r) => r[3]));
  return rows.map((r) => chWhoRow(...r, most));
}

function chTableRow(r) {
  const name = el("td"), busy = el("td");
  name.append(chSwatch(r.sf), el("b", "", `SF${r.sf}`));
  busy.append(el("b", r.level ? `ch-${r.level.toLowerCase()}` : "", chPercent(r.busy)));
  const share = (v) => {
    const bar = el("i", "ch-bar");
    bar.style.background = `var(${chColor(r.sf)})`;
    bar.style.width = `${Math.round(v * 60)}px`;
    const td = el("td", "", chPercent(v));
    td.append(bar);
    return td;
  };
  const tr = el("tr");
  tr.append(name, el("td", "", String(r.stations)), share(r.packets), share(r.air), busy);
  return tr;
}

function chAdvice(a) {
  const line = (strong, rest) => { const p = el("p"); p.append(el("b", "", strong), rest); return p; };
  const out = [];
  const some = (n, of, sf) => (of === 1 ? `The one station on SF${sf}` : `${n} of the ${of} on SF${sf}`);
  if (a.to7) out.push(line(some(a.to7, a.on12, 12), ` ${a.to7 === 1 ? "is" : "are"} loud enough here for SF7: over 20 times less air time.`));
  if (a.to12) out.push(line(some(a.to12, a.on7, 7), ` ${a.to12 === 1 ? "is weak: SF12 is safer for it." : "are weak: SF12 is safer for them."}`));
  if (!out.length) out.push(el("p", "", a.on7 + a.on12 ? "Nothing to change: what you hear is on the SF that suits its strength."
    : "No station heard on SF7 or SF12 in the last day."));
  out.push(el("p", "muted small", "Judged by what your Pi hears, over the last day. A radio set to only its old SF stops hearing a station that changes."));
  return out;
}

// The last 24 hours, one line for each SF shown above; an hour the station was not listening is left open.
function chChart(d) {
  const sfs = d.tiles.map((t) => t.sf);
  const values = sfs.flatMap((sf) => d.hours[sf].filter((v) => v !== null));
  if (!values.length) return el("p", "muted", "The chart fills as the hours pass.");
  const W = 420, H = 230, L = 32, R = 40, T = 8, B = 24;
  const top = Math.max(0.3, Math.ceil(Math.max(...values) * 20) / 20);
  const x = (i) => L + i * (W - L - R) / 23, y = (v) => T + (H - T - B) * (1 - v / top);
  const s = svg("svg", { class: "chart", viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": "Share of time busy, hour by hour, over the last 24 hours" });
  for (const [lo, hi, word, o] of [[0, 0.05, "Quiet", 0.03], [0.05, 0.12, "Normal", 0.07], [0.12, 0.25, "Busy", 0.12], [0.25, top, "Crowded", 0.18]]) {
    s.append(svg("rect", { x: L, y: y(hi), width: W - L - R, height: y(lo) - y(hi), style: "fill: var(--ink)", opacity: o }),
      svg("text", { x: W - R - 5, y: y(hi) + 12, "text-anchor": "end" }, word));
  }
  for (const v of [0, 0.05, 0.12, 0.25]) {
    s.append(svg("line", { class: "grid", x1: L, x2: W - R, y1: y(v), y2: y(v) }),
      svg("text", { x: L - 5, y: y(v) + 4, "text-anchor": "end" }, `${Math.round(v * 100)}%`));
  }
  const ends = [];
  for (const sf of sfs) {
    const runs = [[]];
    d.hours[sf].forEach((v, i) => { if (v === null) runs.push([]); else runs.at(-1).push([i, v]); });
    for (const run of runs) {
      if (run.length > 1) s.append(svg("polyline", { points: run.map(([i, v]) => `${x(i)},${y(v)}`).join(" "),
        style: `fill: none; stroke: var(${chColor(sf)}); stroke-width: 2; stroke-linejoin: round` }));
      else if (run.length) s.append(svg("circle", { cx: x(run[0][0]), cy: y(run[0][1]), r: 2.5, style: `fill: var(${chColor(sf)})` }));
    }
    const last = runs.flat().at(-1);
    if (last) {
      s.append(svg("circle", { class: "ring", cx: x(last[0]), cy: y(last[1]), r: 4.5, style: `fill: var(${chColor(sf)})` }));
      ends.push({ sf, at: y(last[1]), x: x(last[0]) });
    }
  }
  // name each line at its end, keeping the two names apart
  ends.sort((a, b) => a.at - b.at);
  if (ends.length > 1 && ends[1].at - ends[0].at < 12) { const mid = (ends[0].at + ends[1].at) / 2; ends[0].at = mid - 6; ends[1].at = mid + 6; }
  for (const e of ends) s.append(svg("text", { x: e.x + 8, y: e.at + 4, style: "fill: var(--ink); font-weight: 700" }, `SF${e.sf}`));

  const start = d.hour_ends - 24 * 3600;
  const hour = (i) => new Date((start + i * 3600) * 1000).toLocaleTimeString([], { hour: "numeric" });
  for (const i of [0, 6, 12, 18]) s.append(svg("text", { x: x(i), y: H - 6, "text-anchor": i ? "middle" : "start" }, hour(i)));
  s.append(svg("text", { x: x(23), y: H - 6, "text-anchor": "end" }, "now"));

  // touch or point at it: that hour's figures
  const hair = svg("line", { y1: T, y2: H - B, class: "hair", visibility: "hidden" });
  s.append(hair);
  const tip = el("div", "tip-over");
  tip.hidden = true;
  const point = (ev) => {
    const r = s.getBoundingClientRect(), px = (ev.clientX - r.left) / r.width * W;
    const i = Math.min(23, Math.max(0, Math.round((px - L) / ((W - L - R) / 23))));
    hair.setAttribute("x1", x(i));
    hair.setAttribute("x2", x(i));
    hair.setAttribute("visibility", "visible");
    tip.textContent = `${i === 23 ? "This hour" : hour(i)}: ` + sfs.map((sf) => `SF${sf} ${d.hours[sf][i] === null ? "not listening" : chPercent(d.hours[sf][i])}`).join(", ");
    tip.style.left = `${Math.min(Math.max(x(i) / W * 100, 28), 72)}%`;
    tip.hidden = false;
  };
  s.addEventListener("pointermove", point);
  s.addEventListener("pointerdown", point);
  s.addEventListener("pointerleave", () => { tip.hidden = true; hair.setAttribute("visibility", "hidden"); });
  return box("chart-box", s, tip);
}

function renderChannel(d) {
  CH.your = d.your_sf;
  for (const b of $("#channel-period").children) b.setAttribute("aria-pressed", String(b.dataset.period === d.period));
  $("#channel-lede").textContent = `${d.freq_mhz.toFixed(3)} MHz · what this radio heard and sent` +
    (d.multi_sf ? "" : ` · SF${d.your_sf} only, which is all this radio hears`);
  const early = d.listened_s < 30;
  $("#channel-none").hidden = !early;
  $("#channel-body").hidden = early;
  if (early) {
    $("#channel-none").textContent = "Not enough listening yet: figures show after half a minute.";
    return;
  }
  put($("#channel-tiles"), ...d.tiles.map((t, i) => chTile(t, i === 0)));
  const legend = d.tiles.map((t) => { const span = el("span"); span.append(chSwatch(t.sf), `SF${t.sf}`); return span; });
  put($("#channel-legend"), ...(legend.length > 1 ? legend : []));
  put($("#channel-chart"), chChart(d));
  put($("#channel-who"), ...chWho(d));
  const first = d.who[0];
  $("#channel-loudest").textContent = "Share of all air time." +
    (first && first.busy >= 0.02 ? ` ${first.call} alone keeps SF${first.sf} ${chPercent(first.busy)} busy.` : "");
  $("#channel-multi").hidden = !d.multi_sf;
  if (d.multi_sf) {
    put($("#channel-sfs"), ...d.sfs.map(chTableRow));
    const silent = [5, 6, 7, 8, 9, 10, 11, 12].filter((sf) => !d.sfs.some((r) => r.sf === sf));
    $("#channel-silent").textContent = silent.length === 8 ? "Nothing heard or sent." : !silent.length ? ""
      : `Nothing heard on SF${silent.length > 1 ? `${silent.slice(0, -1).join(", ")} or ${silent.at(-1)}` : silent[0]}.`;
    put($("#channel-advice"), ...chAdvice(d.advice));
  }
  $("#channel-other").hidden = !d.other.length;
  if (d.other.length) {
    put($("#channel-other"), el("b", "", "Other frequencies this radio hears: "),
      d.other.map((o) => `${o.mhz.toFixed(3)} MHz ${chPercent(o.busy)}`).join(" · "));
  }
}

for (const b of $("#channel-period").children) b.addEventListener("click", () => {
  CH.period = b.dataset.period;
  try { localStorage.setItem("channelPeriod", CH.period); } catch (e) { /* fine */ }
  stationsRefresh();
});
