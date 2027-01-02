// The Map pages: who hears whom, where you were heard, and the maps kept on the Pi. The base map comes from
// the Pi's own files, drawn as the iPhone app draws its saved map; stations and RF links are drawn over it on
// a canvas. Call signs come off the air, so text is only ever set as text.
"use strict";

const MP = {
  period: "24h", links: false,
  map: null, libs: null, failed: "", styleKey: "", size: "",
  data: null, cover: null, maps: null, regions: null,
  chosen: "", moved: false, fitted: "", spots: [], asking: 0,
  picked: 0, coverClosed: false, noMapClosed: false,     // the beacon tapped; cards put away with ×
};
try {
  MP.period = ["1h", "24h", "7d"].includes(localStorage.getItem("mapPeriod")) ? localStorage.getItem("mapPeriod") : "24h";
  MP.links = localStorage.getItem("mapLinks") === "1";
} catch (e) { /* not kept between visits */ }

const LINK_COLOR = { 3: "#1f9d3a", 2: "#f08c00", 1: "#e03131", 0: "#757575" };
const HEARD_COLOR = { 3: "#1f9d3a", 2: "#f08c00", 1: "#e03131", 0: "#4d78a8" };     // 0: heard, no figures
const CASING = "rgba(11, 15, 18, 0.6)";

const onMap = () => page === "map" || page === "coverage";
const narrowPage = () => window.innerWidth < 860;

// ---------- the base map ----------

function addScript(src) {
  return new Promise((done, fail) => {
    const s = document.createElement("script");
    s.src = src;
    s.onload = done;
    s.onerror = () => { s.remove(); fail(new Error("The map's program did not load.")); };
    document.head.append(s);
  });
}

// The map's two libraries are large: loaded from the Pi the first time a map is opened.
function mapLibs() {
  if (!MP.libs) {
    MP.libs = (async () => {
      if (!$("link[data-map]")) {
        const css = document.createElement("link");
        css.rel = "stylesheet";
        css.href = "/vendor/maplibre-gl-5.24.2.css";
        css.dataset.map = "1";
        document.head.append(css);
      }
      await addScript("/vendor/maplibre-gl-5.24.2.js");
      await addScript("/vendor/pmtiles-4.5.0.js");
      maplibregl.addProtocol("pmtiles", new pmtiles.Protocol().tile);
    })().catch((e) => { MP.libs = null; throw e; });
  }
  return MP.libs;
}

// The iPhone app's style for its saved map (OfflineStyle.swift).
function mapStyle(areas) {
  const sources = {};
  areas.forEach((a, i) => {
    sources[`a${i}`] = { type: "vector", url: `pmtiles://${location.origin}/maps/${a.id}.pmtiles`, minzoom: 0, maxzoom: 14 };
  });
  const layers = (id, type, layer, extra) => areas.map((a, i) =>
    Object.assign({ id: `${id}-${i}`, type, source: `a${i}`, "source-layer": layer }, extra));
  const kind = (names) => ["in", ["get", "kind"], ["literal", names]];
  const polygon = ["==", ["geometry-type"], "Polygon"], line = ["==", ["geometry-type"], "LineString"];
  const round = { "line-cap": "round", "line-join": "round" };
  const width = (a, b, c) => ["interpolate", ["exponential", 1.4], ["zoom"], 9, a, 13, b, 18, c];
  const font = ["NotoSans-Regular"];
  const halo = { "text-color": "#3c3c3c", "text-halo-color": "#faf9f4", "text-halo-width": 1.4 };
  const roads = [["minor_road", "#ffffff", width(0.3, 1.6, 11), 11], ["medium_road", "#ffffff", width(1, 2.6, 15), 9],
    ["major_road", "#facd64", width(1.6, 3.6, 18), 0], ["highway", "#f59637", width(2, 4.6, 20), 0]];
  return {
    version: 8, sources, glyphs: `${location.origin}/fonts/{fontstack}/{range}.pbf`,
    layers: [{ id: "outside", type: "background", paint: { "background-color": "#d5d3cd" } },
      ...layers("earth", "fill", "earth", { filter: polygon, paint: { "fill-color": "#f2efe8" } }),
      ...layers("green", "fill", "landuse", { filter: kind(["park", "nature_reserve", "forest", "wood", "national_park",
        "protected_area", "golf_course", "grass", "scrub"]), paint: { "fill-color": "#d6e8c8" } }),
      ...layers("water", "fill", "water", { filter: polygon, paint: { "fill-color": "#a5cdeb" } }),
      ...layers("streams", "line", "water", { filter: line, minzoom: 11, paint: { "line-color": "#a5cdeb", "line-width": width(0.5, 1, 3) } }),
      ...layers("buildings", "fill", "buildings", { minzoom: 14.5, paint: { "fill-color": "#e0dcd3" } }),
      ...layers("path", "line", "roads", { filter: kind(["path"]), minzoom: 12,
        paint: { "line-color": "#a8946c", "line-width": width(0.5, 1, 2.5), "line-dasharray": [2, 1.5] } }),
      ...roads.flatMap(([k, , w, from]) => layers(`case-${k}`, "line", "roads", { filter: kind([k]), minzoom: from, layout: round,
        paint: { "line-color": "#c4beb2", "line-gap-width": w, "line-width": 1 } })),
      ...roads.flatMap(([k, colour, w, from]) => layers(`road-${k}`, "line", "roads", { filter: kind([k]), minzoom: from,
        layout: round, paint: { "line-color": colour, "line-width": w } })),
      ...layers("shields", "symbol", "roads", { filter: ["all", kind(["highway", "major_road"]), ["has", "shield_text"]], minzoom: 9,
        layout: { "symbol-placement": "line", "symbol-spacing": 350, "text-field": ["get", "shield_text"], "text-font": font,
          "text-size": 10, "text-rotation-alignment": "viewport" },
        paint: { "text-color": "#111111", "text-halo-color": "#ffffff", "text-halo-width": 3 } }),
      ...layers("roadnames", "symbol", "roads", { filter: ["has", "name"], minzoom: 13.5,
        layout: { "symbol-placement": "line", "text-field": ["get", "name"], "text-font": font, "text-size": 11 }, paint: halo }),
      ...layers("places", "symbol", "places", { filter: ["==", ["get", "kind"], "locality"],
        layout: { "text-field": ["get", "name"], "text-font": font, "text-size": ["interpolate", ["linear"], ["zoom"], 7, 11, 13, 16],
          "symbol-sort-key": ["-", 0, ["coalesce", ["get", "population"], 0]] }, paint: halo })],
  };
}

async function mapMake() {
  await mapLibs();
  if (MP.map) return;
  MP.map = new maplibregl.Map({
    container: "map-base", style: mapStyle([]), center: [-40, 42], zoom: 1.5, maxZoom: 17, fadeDuration: 0,
    attributionControl: false, dragRotate: false, pitchWithRotate: false, touchPitch: false,
  });
  MP.map.touchZoomRotate.disableRotation();
  MP.map.keyboard.disableRotation();
  MP.map.on("render", mapDraw);
  MP.map.on("click", mapTap);
  MP.map.on("movestart", (e) => { if (e.originalEvent) MP.moved = true; });
}

// The map fills the window below the page's heading.
function mapSize() {
  const box = $("#map-box");
  const top = box.getBoundingClientRect().top + window.scrollY;
  const below = narrowPage() ? $(".menu").getBoundingClientRect().height + 8 : 20;
  const height = `${Math.max(320, Math.round(window.innerHeight - top - below))}px`;
  if (box.style.height !== height) box.style.height = height;
  const size = `${box.clientWidth}x${height}`;
  if (MP.map && size !== MP.size) { MP.size = size; MP.map.resize(); }
}

// ---------- stations and links on the canvas ----------

const near = (a, b) => {                       // within 150 m: one spot for a home with several radios
  const y = (a.lat - b.lat) * 111320, x = (a.lon - b.lon) * 111320 * Math.cos(a.lat * Math.PI / 180);
  return x * x + y * y < 150 * 150;
};

// The spots to draw, the most important first: me, the chosen station, its neighbours, then the busiest.
function spotsOf(D, chosen) {
  const busy = {}, linked = new Set();
  for (const l of D.links) {
    busy[l.tx] = (busy[l.tx] || 0) + 1;
    busy[l.rx] = (busy[l.rx] || 0) + 1;
    if (l.tx === chosen) linked.add(l.rx);
    if (l.rx === chosen) linked.add(l.tx);
  }
  const all = D.stations.slice();
  if (D.me) all.push({ call: D.call, lat: D.me.lat, lon: D.me.lon, me: true, t: 0 });
  const rank = (s) => s.me ? 0 : s.call === chosen ? 1 : linked.has(s.call) ? 2 : 3;
  all.sort((a, b) => rank(a) - rank(b) || (busy[b.call] || 0) - (busy[a.call] || 0) || b.t - a.t || (a.call < b.call ? -1 : 1));
  const spots = [], of = new Map();
  for (const s of all) {
    let spot = spots.find((p) => near(p, s));
    if (!spot) { spot = { lat: s.lat, lon: s.lon, names: [], first: s }; spots.push(spot); }
    spot.names.push(s.call);
    if (linked.has(s.call)) spot.linked = true;
    of.set(s.call, spot);
  }
  return { spots, of };
}

// A line stops short of both its stations, so that the roads around them can be seen.
function trimmed(a, b) {
  const dx = b.x - a.x, dy = b.y - a.y, long = Math.hypot(dx, dy);
  if (long <= 48) return [a, b];
  return [{ x: a.x + dx / long * 12, y: a.y + dy / long * 12 }, { x: b.x - dx / long * 12, y: b.y - dy / long * 12 }];
}

// One way of a chosen station's link, as the iPhone app draws it: it starts clear of the station that sent,
// ends under an arrowhead that stops short of the station that heard, and sits to the right of the way it goes,
// so that the two ways lie side by side.
function way(a, b, width, nameAbove) {
  const dx = b.x - a.x, dy = b.y - a.y, long = Math.hypot(dx, dy), half = 5 + 0.6 * width;
  if (!long) return null;
  const ux = dx / long, uy = dy / long, right = { x: -uy * 4, y: ux * 4 };
  const move = (p, by) => ({ x: p.x + ux * by + right.x, y: p.y + uy * by + right.y });
  let tip = 12;
  if (!nameAbove && uy < -0.35) tip = Math.max(tip, Math.min(22 / -uy, 30 / Math.max(Math.abs(ux), 0.01)));   // clear of the name
  const start = 24, back = tip + 1.15 * half;
  if (long <= start + back + half) return { from: move(a, 0), to: move(b, 0) };
  const head = move(b, -back);
  return { from: move(a, start), to: { x: head.x - ux * half / 2, y: head.y - uy * half / 2 }, head, half, ux, uy };
}

function stroke(g, from, to, color, width, dash) {
  g.beginPath();
  g.moveTo(from.x, from.y);
  g.lineTo(to.x, to.y);
  g.strokeStyle = color;
  g.lineWidth = width;
  g.lineCap = dash ? "butt" : "round";
  g.setLineDash(dash || []);
  g.stroke();
  g.setLineDash([]);
}

// The RF links: one line for a pair (the weaker of its two ways), or, with a station chosen, each way for itself.
function drawLinks(g, D, at, of, chosen) {
  const directed = !!chosen && D.links.some((l) => l.tx === chosen || l.rx === chosen);
  const between = new Map(), above = new Map();
  for (const l of D.links) {
    if (directed && l.tx !== chosen && l.rx !== chosen) continue;
    const a = of.get(l.tx), b = of.get(l.rx);
    if (!a || !b || a === b) continue;
    const key = directed || at.get(a).x <= at.get(b).x ? [a, b] : [b, a];
    const id = `${key[0].names[0]}>${key[1].names[0]}`;
    const line = between.get(id) || { a: key[0], b: key[1], level: 0, n: 0 };
    line.level = directed ? Math.max(line.level, l.level) : !line.level ? l.level : l.level ? Math.min(line.level, l.level) : line.level;
    line.n += l.n;
    between.set(id, line);
  }
  const lines = [...between.values()].sort((x, y) => x.level - y.level);
  if (directed) {
    const comes = new Map();
    for (const l of lines) {
      const a = at.get(l.a), b = at.get(l.b), uy = (b.y - a.y) / (Math.hypot(b.x - a.x, b.y - a.y) || 1);
      const c = comes.get(l.b) || {};
      if (uy < -0.35) c.below = true;
      if (uy > 0.35) c.above = true;
      comes.set(l.b, c);
    }
    for (const [spot, c] of comes) if (c.below && !c.above) above.set(spot, true);
  }
  const heads = [];
  for (const l of lines) {
    const width = 2 + Math.min(l.n, 12) * 0.4;          // thicker for more packets
    let from, to;
    if (directed) {
      const w = way(at.get(l.a), at.get(l.b), width, above.has(l.b));
      if (!w) continue;
      ({ from, to } = w);
      if (w.head) heads.push(Object.assign({ level: l.level }, w));
    } else [from, to] = trimmed(at.get(l.a), at.get(l.b));
    stroke(g, from, to, CASING, width + 3);
    stroke(g, from, to, LINK_COLOR[l.level], width, l.level === 1 ? [2.5 * width, 2 * width] : null);
  }
  for (const a of heads) {
    const k = a.half / 9, tip = 10.35 * k, back = 9 * k;
    g.beginPath();
    g.moveTo(a.head.x + a.ux * tip, a.head.y + a.uy * tip);
    g.lineTo(a.head.x - a.ux * back - a.uy * back, a.head.y - a.uy * back + a.ux * back);
    g.lineTo(a.head.x - a.ux * back + a.uy * back, a.head.y - a.uy * back - a.ux * back);
    g.closePath();
    g.fillStyle = LINK_COLOR[a.level];
    g.fill();
    g.strokeStyle = "#fff";
    g.lineWidth = 1.5 * k;
    g.lineJoin = "round";
    g.stroke();
  }
  return { directed, above };
}

function disc(g, p, r, fill, ring, ringWidth) {
  g.beginPath();
  g.arc(p.x, p.y, r, 0, 2 * Math.PI);
  g.fillStyle = fill;
  g.fill();
  if (ring) { g.strokeStyle = ring; g.lineWidth = ringWidth; g.stroke(); }
}

function dot(g, p, me, chosen, dim) {
  g.globalAlpha = dim ? 0.45 : 1;
  if (chosen) disc(g, p, me ? 14 : 11, "rgba(27, 111, 184, 0.45)");
  disc(g, p, me ? 10.5 : 7.5, "rgba(0, 0, 0, 0.35)");
  disc(g, p, me ? 9.5 : 6.5, "#fff");
  disc(g, p, me ? 6.5 : 4.5, me ? "#1b6fb8" : chosen ? "#222" : "#555");
  g.globalAlpha = 1;
}

function label(g, text, x, y, dim) {
  g.globalAlpha = dim ? 0.6 : 1;
  g.strokeStyle = "rgba(255, 255, 255, 0.95)";
  g.lineWidth = 3.5;
  g.lineJoin = "round";
  g.strokeText(text, x, y);
  g.fillStyle = "#222";
  g.fillText(text, x, y);
  g.globalAlpha = 1;
}

function drawStations(g) {
  const D = MP.data;
  if (!D) return;
  const chosen = MP.chosen;
  const { spots, of } = spotsOf(D, chosen);
  const at = new Map(spots.map((s) => [s, MP.map.project([s.lon, s.lat])]));
  const drawn = MP.links ? drawLinks(g, D, at, of, chosen) : { directed: false, above: new Map() };
  const dim = (s) => drawn.directed && !s.linked && !s.first.me && !s.names.includes(chosen);
  for (const s of spots.slice().reverse()) dot(g, at.get(s), s.first.me, s.names.includes(chosen), dim(s));
  g.font = "700 12px system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
  g.textAlign = "center";
  g.textBaseline = "top";
  const used = spots.map((s) => { const p = at.get(s); return [p.x - 7, p.y - 7, p.x + 7, p.y + 7]; });
  for (const s of spots) {
    const p = at.get(s), me = s.first.me;
    const text = s.names[0] + (me ? " · you" : "") + (s.names.length > 1 ? ` +${s.names.length - 1}` : "");
    const wide = g.measureText(text).width, half = wide / 2, out = me ? 12 : 9;
    const below = [p.x - half, p.y + out, p.x + half, p.y + out + 14];
    const over = [p.x - half, p.y - out - 14, p.x + half, p.y - out];
    const sides = [[p.x + out, p.y - 7, p.x + out + wide, p.y + 7], [p.x - out - wide, p.y - 7, p.x - out, p.y + 7]];
    const place = (drawn.above.has(s) ? [over, below, ...sides] : [below, over, ...sides]).find((r) =>
      !used.some((u) => r[0] < u[2] && r[2] > u[0] && r[1] < u[3] && r[3] > u[1]));
    if (!place) continue;
    used.push(place);
    label(g, text, (place[0] + place[2]) / 2, place[1] + 1, dim(s));
  }
  MP.spots = spots.map((s) => Object.assign({ call: s.names[0], names: s.names }, at.get(s)));
}

// ---------- where you were heard ----------

const bestLevel = (point) => Math.max(0, ...point.by.map((b) => b.level));

// The beacon the card is about: the one tapped, else the latest.
function shownBeacon() {
  const C = MP.cover;
  if (!C || !C.points.length || MP.coverClosed) return null;
  return C.points.find((p) => p.t === MP.picked) || C.points[C.points.length - 1];
}

function drawCoverage(g) {
  const C = MP.cover;
  if (!C) return;
  const spots = [], shown = shownBeacon();
  for (const p of C.points) {
    const at = MP.map.project([p.lon, p.lat]);
    spots.push({ x: at.x, y: at.y, t: p.t });
    if (p !== shown) coverDot(g, at, p, false);
  }
  if (C.me) {
    const at = MP.map.project([C.me.lon, C.me.lat]);
    dot(g, at, true, false, false);
    g.font = "700 12px system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
    g.textAlign = "center";
    g.textBaseline = "top";
    label(g, "you, now", at.x, at.y + 13);
  }
  if (shown) coverDot(g, MP.map.project([shown.lon, shown.lat]), shown, true);
  MP.spots = spots;
}

function coverDot(g, at, point, chosen) {
  if (chosen) disc(g, at, 12, "rgba(27, 111, 184, 0.45)");
  if (!point.by.length) {
    disc(g, at, 7, "#fff", "#6b6b6b", 2);
    return;
  }
  disc(g, at, 8, "rgba(0, 0, 0, 0.35)");
  disc(g, at, 7, "#fff");
  disc(g, at, 5, HEARD_COLOR[bestLevel(point)]);
}

function mapDraw() {
  const box = $("#map-box"), canvas = $("#map-over");
  const w = box.clientWidth, h = box.clientHeight, sharp = window.devicePixelRatio || 1;
  if (!w || !h) return;
  if (canvas.width !== Math.round(w * sharp) || canvas.height !== Math.round(h * sharp)) {
    canvas.width = Math.round(w * sharp);
    canvas.height = Math.round(h * sharp);
  }
  const g = canvas.getContext("2d");
  g.setTransform(sharp, 0, 0, sharp, 0, 0);
  g.clearRect(0, 0, w, h);
  MP.spots = [];
  if (page === "coverage") drawCoverage(g);
  else if (page === "map") drawStations(g);
}

function mapTap(e) {
  let best = null, least = 24;
  for (const s of MP.spots) {
    const d = Math.hypot(s.x - e.point.x, s.y - e.point.y);
    if (d < least) { best = s; least = d; }
  }
  if (page === "coverage") {
    if (best) { MP.picked = best.t; MP.coverClosed = false; }
  } else {
    MP.chosen = best ? best.call : "";
  }
  mapCard();
  mapDraw();
  if (MP.moved) keepInSight(best);
  else mapFit(true, true);          // the card comes or goes: make room for it
}

// The public map reaches hundreds of miles: "who hears whom" opens on your own part of it, every station within
// AROUND_KM and at least the nearest few. The rest is drawn too; zoom out to see it.
const AROUND_KM = 100, AROUND_LEAST = 3;
function aroundYou(D) {
  const placed = D.stations.filter((s) => s.distance_km !== null).sort((a, b) => a.distance_km - b.distance_km);
  if (!D.me || !placed.length) return D.stations;                 // nowhere to measure from
  const near = placed.filter((s, i) => s.distance_km <= AROUND_KM || i < AROUND_LEAST);
  return near.concat(D.stations.filter((s) => s.call === MP.chosen && !near.includes(s)));
}

// Your surroundings (or all your beacons), clear of the card: at first and whenever a station there comes or goes,
// until the map is moved by hand or a station is chosen; and with the ◎ button.
function mapFit(again, ease) {
  if (!MP.map) return;
  const D = page === "coverage" ? MP.cover : MP.data;
  if (!D || !MP.maps) return;
  const points = (page === "coverage" ? D.points : aroundYou(D)).map((p) => [p.lon, p.lat]);
  if (D.me) points.push([D.me.lon, D.me.lat]);
  const key = `${page} ${points.map(String).sort().join(" ")}`;
  if (!again && (MP.moved || MP.chosen || key === MP.fitted)) return;
  if (!points.length) {
    for (const a of MP.maps.areas) points.push([a.bounds[0], a.bounds[1]], [a.bounds[2], a.bounds[3]]);
    if (!points.length) return;
  }
  const b = new maplibregl.LngLatBounds(points[0], points[0]);
  for (const p of points) b.extend(p);
  const narrow = narrowPage(), card = $("#map-card"), box = $("#map-box");
  const padding = { top: 60, bottom: narrow ? 100 : 60, left: 50, right: narrow ? 70 : 90 };
  if (!card.hidden) {
    if (narrow) padding.bottom = Math.min(card.offsetHeight + 30, box.clientHeight - padding.top - 80);
    else padding.right = card.offsetWidth + 100;
  }
  MP.map.fitBounds(b, { padding, maxZoom: 12.5, duration: ease ? 300 : 0 });
  MP.fitted = key;
}

// A station tapped where its card then opens is moved out from under it.
function keepInSight(spot) {
  const card = $("#map-card");
  if (!spot || card.hidden) return;
  const box = $("#map-box").getBoundingClientRect(), c = card.getBoundingClientRect();
  const x = spot.x + box.x, y = spot.y + box.y;
  if (x < c.left - 25 || x > c.right + 25 || y < c.top - 30 || y > c.bottom + 25) return;
  const to = narrowPage() ? { x: box.width / 2, y: (c.top - box.y) / 2 } : { x: (c.left - box.x) / 2, y: box.height / 2 };
  MP.map.panBy([spot.x - to.x, spot.y - to.y], { duration: 300 });
}

// ---------- what floats over the map ----------

const swatch = (color, cls) => { const i = el("i", cls); if (color) i.style.background = color; return i; };

function mapLegend() {
  const box = $("#map-legend");
  const show = page === "map" && MP.links && !!MP.data && !(narrowPage() && !$("#map-card").hidden);
  box.hidden = !show;
  if (!show) return;
  const keys = [[3, "Strong"], [2, "Good"], [1, "Weak"]];
  if (MP.data.links.some((l) => !l.level)) keys.push([0, "Not measured"]);
  put(box, ...keys.map(([level, word]) => { const k = el("span", "mkey"); k.append(swatch(LINK_COLOR[level]), word); return k; }),
    el("span", "hint", MP.data.links.length ? (narrowPage() ? "Thicker link: more packets. Tap a station for arrows." : "Thicker link: more packets")
      : MP.data.feed === "offline" ? "The public map can't be read." : "No RF links known yet."));
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many || `${one}s`}`;

const cardButton = (text, cls, click) => {
  const b = el("button", cls, text);
  b.type = "button";
  b.addEventListener("click", click);
  return b;
};

function closeButton(close) {
  const x = cardButton("×", "x", () => { close(); mapCard(); mapDraw(); if (!MP.moved) mapFit(true, true); });
  x.setAttribute("aria-label", "Close");
  return x;
}

function stationCard() {
  const D = MP.data, call = MP.chosen;
  const me = call === D.call;
  const s = D.stations.find((x) => x.call === call);
  if (!me && !s) return null;
  const parts = [closeButton(() => { MP.chosen = ""; }), el("h3", "", me ? `${call} · you` : call)];
  if (!me) {
    const where = whereText(s);
    parts.push(el("p", "muted", [s.what, where && `${where} of you`, `${s.heard ? "heard" : "last seen"} ${age(s.t)} ago`]
      .filter(Boolean).join(" · ")));
  }
  if (MP.links) {
    const hears = D.links.filter((l) => l.rx === call), heard = D.links.filter((l) => l.tx === call);
    const rows = document.createElement("table");
    const row = (name, value, level) => {
      const tr = document.createElement("tr");
      tr.append(el("td", "", name), el("td", level ? `w${level}` : "", value));
      rows.append(tr);
    };
    if (!me) {
      const tx = D.links.find((l) => l.tx === D.call && l.rx === call), rx = D.links.find((l) => l.tx === call && l.rx === D.call);
      const word = (l) => !l ? "Not known" : { 3: "Strong", 2: "Good", 1: "Weak", 0: "Yes" }[l.level];
      row("TX · it hears you", word(tx), tx && tx.level);
      row("RX · you hear it", word(rx), rx && rx.level);
    }
    row("Hears", plural(hears.length, "station"));
    row("Heard by", plural(heard.length, "station"));
    parts.push(rows);
    const only = (D.through[call] || []).filter((c) => c !== call);
    if (only.length) {
      const p = el("p", "only");
      const names = only.length > 3 ? `${only.slice(0, 3).join(", ")} and ${only.length - 3} more`
        : only.length > 1 ? `${only.slice(0, -1).join(", ")} and ${only[only.length - 1]}` : only[0];
      p.append(el("b", "", names), ` ${only.length > 1 ? "reach" : "reaches"} you only through ${me ? "you" : "it"}.`);
      if (!me) parts.push(p);
    }
  }
  if (!me) {
    const buttons = el("div", "card-btns");
    if (s.known) buttons.append(cardButton("Station page", "go", () => { location.hash = `#stations/call/${encodeURIComponent(call)}`; }));
    buttons.append(cardButton("Message", "", () => { show("messages"); mOpenThread(call); }));
    parts.push(buttons);
  }
  const spot = MP.spots.find((x) => x.names && x.names.includes(call));
  if (spot && spot.names.length > 1) {
    const also = el("p", "also");
    also.append("Also here: ", ...spot.names.filter((n) => n !== call).map((n) =>
      cardButton(n, "", () => { MP.chosen = n; mapCard(); mapDraw(); })));
    parts.push(also);
  }
  if (MP.links) parts.push(el("p", "muted small", "Arrows point to who heard. " + (D.feed === "offline"
    ? "From your Pi only: the public map can't be read." : "From your Pi and the public map.")));
  return parts;
}

// Is the Pi somewhere no saved map reaches? (Nothing to offer outside the states and countries listed.)
function offTheMaps() {
  return !MP.maps.areas.length || (MP.maps.covered === false && !!MP.maps.here);
}

function noMapCard() {
  const here = MP.maps.here;
  const buttons = el("div", "card-btns");
  if (here) buttons.append(cardButton(`Download ${here.name}`, "go", () => askSize(here.id)));
  buttons.append(cardButton(here ? "Other area" : "Choose an area", here ? "" : "go", () => { location.hash = "#map/offline"; }));
  return [closeButton(() => { MP.noMapClosed = true; }),
    el("h3", "", MP.maps.areas.length ? "No saved map where you are" : "No map saved on your Pi yet"),
    el("p", "muted", `${page === "coverage" ? "Your beacons show" : MP.links ? "Stations and RF links show" : "Stations show"} now. Download your area for roads and towns.`),
    buttons];
}

const clockTime = (t) => {
  const d = new Date(t * 1000), time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? time : `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`;
};

function beaconCard() {
  const C = MP.cover;
  if (!C.points.length) {
    return [el("p", "", C.me ? `No beacons sent ${{ "1h": "in the last hour", "24h": "in the last day", "7d": "in the last week" }[MP.period]}.`
      : "Set this station's position (Settings, Station) to see where you were heard.")];
  }
  const b = shownBeacon();
  if (!b) return null;
  const heard = el("p");
  if (!b.by.length) heard.append("No station is known to have heard it.");
  else {
    heard.append("Heard by ");
    b.by.forEach((r, i) => {
      if (i) heard.append(i === b.by.length - 1 ? " and " : ", ");
      heard.append(el("b", "", r.call), r.level ? ` (${{ 3: "Strong", 2: "Good", 1: "Weak" }[r.level]})` : "");
    });
    heard.append(".");
  }
  const key = el("p", "muted small keys");
  const seen = new Set(C.points.flatMap((point) => point.by.map((r) => r.level)));     // only the strengths there are
  for (const [color, word] of [[3, "Strong"], [2, "Good"], [1, "Weak"]].filter(([level]) => seen.has(level))
    .map(([level, word]) => [HEARD_COLOR[level], word]).concat([[HEARD_COLOR[0], "Heard"], ["", "No report"]])) {
    const k = el("span", "mkey");
    k.append(swatch(color, color ? "dot-key" : "dot-key none"), word);
    key.append(k);
  }
  const parts = [closeButton(() => { MP.coverClosed = true; }), el("h3", "", `Beacon of ${clockTime(b.t)}`), heard, key,
    el("p", "muted small", `${plural(C.sent, "beacon")} sent, ${C.heard} reported heard`)];
  if (C.one_place && C.points.length > 1) parts.push(el("p", "muted small", "All sent from one place. With a GPS on the Pi this fills in as it moves."));
  return parts;
}

function mapCard() {
  const box = $("#map-card");
  let parts = null;
  if (MP.failed) parts = [el("h3", "", "The map can't be drawn"), el("p", "muted", MP.failed)];
  else if (page === "coverage" && MP.cover) parts = beaconCard();
  else if (page === "map" && MP.data && MP.chosen) parts = stationCard();
  if (!parts && MP.maps && !MP.noMapClosed && page === "map" && !MP.chosen && offTheMaps()) parts = noMapCard();
  box.hidden = !parts;
  if (parts) put(box, ...parts);
  mapLegend();
}

// The page around the map: heading, period and buttons.
function mapChrome() {
  const cover = page === "coverage";
  const timed = cover || MP.links;
  $("#h-map").textContent = cover ? "Where you were heard" : "Who hears whom";
  $("#map-lede").textContent = cover ? "Your beacons, and who heard them"
    : !MP.links ? "The stations your Pi heard in the last day"
      : MP.data && MP.data.feed === "offline" ? "What your Pi heard. The public map can't be read." : "What your Pi heard, and the public map";
  $("#map-period").hidden = !timed;
  $("#map-chips").hidden = !timed;
  for (const b of document.querySelectorAll("#map-period button, #map-chips button")) b.setAttribute("aria-pressed", String(b.dataset.period === MP.period));
  $("#map-links").hidden = cover;
  $("#map-links").setAttribute("aria-pressed", String(MP.links));
  $("#map-attr").hidden = !(MP.maps && MP.maps.areas.length);
}

// ---------- reading from the Pi ----------

function mapStyleNow() {
  const key = MP.maps.areas.map((a) => a.id).join();
  if (MP.map && key !== MP.styleKey) {
    MP.styleKey = key;
    MP.map.setStyle(mapStyle(MP.maps.areas));
  }
}

async function mapRefresh() {
  if (!onMap()) return;
  const asking = ++MP.asking, cover = page === "coverage";
  try {
    const [maps, data] = await Promise.all([api("/api/maps"), api(cover ? `/api/map/coverage?period=${MP.period}`
      : `/api/map?period=${MP.links ? MP.period : "24h"}&links=${MP.links ? 1 : 0}`)]);   // no period to choose without links
    if (asking !== MP.asking || !onMap()) return;
    MP.maps = maps;
    if (cover) MP.cover = data;
    else MP.data = data;
    mapStyleNow();
    mapChrome();
    mapSize();
    mapDraw();                  // so that the spots are there for the card
    mapCard();
    mapFit(false);
  } catch (e) { /* the status lamp already says the station can't be reached */ }
}

async function mapShown(name) {
  if (name === "offline") { offlineRefresh(); return; }
  if (MP.fitted && MP.fitted.split(" ")[0] !== name) { MP.moved = false; MP.chosen = ""; }
  MP.coverClosed = MP.noMapClosed = false;
  $("#map-card").hidden = true;
  mapChrome();
  mapSize();
  try {
    await mapMake();
    MP.failed = "";
  } catch (e) {
    MP.failed = String(e.message || e).includes("WebGL") ? "This browser does not offer the graphics the map needs (WebGL)." : e.message;
    mapCard();
    return;
  }
  mapSize();
  MP.map.resize();
  mapRefresh();
}

// ---------- the maps kept on the Pi ----------

async function askSize(region) {
  try {
    await api("/api/maps/size", { region });
  } catch (e) { alert(e.message); return; }
  if (page !== "offline") { location.hash = "#map/offline"; return; }
  await offlineRefresh();
  $("#area-job").scrollIntoView({ block: "nearest" });
}

async function mapsPost(what, body) {
  try { await api(`/api/maps/${what}`, body || {}); } catch (e) { alert(e.message); }
  offlineRefresh();
}

const megabytes = (bytes) => bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(bytes / 1e6))} MB`;

function areaRow(title, sub, ...buttons) {
  const row = el("div", "row"), text = el("div");
  text.append(el("b", "", title), el("small", "", sub));
  row.append(text, ...buttons);
  return row;
}

function renderAreas() {
  const M = MP.maps;
  const added = (t) => { const d = new Date(t * 1000); return d.toDateString() === new Date().toDateString() ? "added today" : `added ${d.toLocaleDateString([], { month: "short", day: "numeric" })}`; };
  put($("#areas-list"), ...(M.areas.length ? M.areas.map((a) => areaRow(a.name, `${megabytes(a.bytes)} · ${added(a.date)}`,
    cardButton("Delete", "quiet", () => { if (confirm(`Delete the map of ${a.name} from your Pi?`)) mapsPost("delete", { id: a.id }); })))
    : [el("p", "muted", "No map saved yet.")]));
  $("#areas-free").textContent = M.free === null ? "" : `${megabytes(M.free)} free on the Pi's card.`;
  renderJob();
  renderRegions();
}

function renderJob() {
  const box = $("#area-job"), job = MP.maps.job;
  box.hidden = !job;
  if (!job) return;
  const parts = [];
  const buttons = el("div", "card-btns");
  const cancel = (text) => cardButton(text, "", () => mapsPost("cancel"));
  if (job.state === "sizing") {
    parts.push(el("p", "", `${job.name}: working out the size… A large one can take a minute or two.`));
    buttons.append(cancel("Cancel"));
  } else if (job.state === "ready") {
    parts.push(el("p", "verdict", `${job.name}: about ${megabytes(job.bytes)}`));
    parts.push(el("p", "muted small", "Street level, the whole of it. The Pi needs internet while it downloads."));
    buttons.append(cardButton("Download", "go", () => mapsPost("download")), cancel("Cancel"));
  } else if (job.state === "downloading") {
    parts.push(el("p", "", `Downloading ${job.name}: ${Math.round(job.progress * 100)}% of ${megabytes(job.bytes)}`));
    const bar = document.createElement("progress");
    bar.max = 1;
    bar.value = job.progress;
    parts.push(bar);
    parts.push(el("p", "muted small", "You can leave this page. The Pi carries on."));
    buttons.append(cancel("Cancel"));
  } else if (job.state === "done") {
    parts.push(el("p", "verdict", `${job.name} is on your Pi`));
    buttons.append(cardButton("Show the map", "go", () => { mapsPost("cancel"); location.hash = "#map"; }), cancel("Close"));
  } else {
    parts.push(el("p", "", `${job.name}: ${job.error}`));
    buttons.append(cancel("Close"));
  }
  parts.push(buttons);
  put(box, ...parts);
}

function renderRegions() {
  if (!MP.regions || !MP.maps) return;
  const want = $("#areas-search").value.trim().toLowerCase();
  const have = new Set(MP.maps.areas.map((a) => a.region));
  const busy = MP.maps.job && MP.maps.job.state === "downloading";
  const row = (r) => {
    let button = el("span", "muted small", "On your Pi");
    if (!have.has(r.id)) {
      button = cardButton("Add", "quiet", () => askSize(r.id));
      button.disabled = busy;
    }
    return areaRow(r.name, r.group, button);
  };
  const here = MP.maps.here;
  const found = MP.regions.filter((r) => !want || r.name.toLowerCase().includes(want));
  if (here && !want) found.sort((a, b) => (b.id === here.id) - (a.id === here.id));
  const key = JSON.stringify([want, [...have], busy, here && here.id]);
  if ($("#regions-list").dataset.key === key) return;      // leave the list, and where it is scrolled to, alone
  $("#regions-list").dataset.key = key;
  $("#regions-list").replaceChildren(...(found.length ? found.map(row) : [el("p", "muted", "No state or country by that name.")]));
}

async function offlineRefresh() {
  if (page !== "offline") return;
  try {
    if (!MP.regions) MP.regions = (await api("/api/maps/regions")).regions;
    MP.maps = await api("/api/maps");
    if (page === "offline") renderAreas();
  } catch (e) { /* the status lamp already says the station can't be reached */ }
}

// ---------- the controls ----------

for (const b of document.querySelectorAll("#map-period button, #map-chips button")) b.addEventListener("click", () => {
  MP.period = b.dataset.period;
  try { localStorage.setItem("mapPeriod", MP.period); } catch (e) { /* fine */ }
  mapChrome();
  mapRefresh();
});
$("#map-links").addEventListener("click", () => {
  MP.links = !MP.links;
  try { localStorage.setItem("mapLinks", MP.links ? "1" : "0"); } catch (e) { /* fine */ }
  if (MP.data) MP.data = Object.assign({}, MP.data, { links: [], through: {}, feed: MP.links ? "ok" : "off" });
  mapChrome();
  mapCard();
  mapDraw();
  mapRefresh();
});
$("#map-zoom-in").addEventListener("click", () => { if (MP.map) { MP.moved = true; MP.map.zoomIn(); } });
$("#map-zoom-out").addEventListener("click", () => { if (MP.map) { MP.moved = true; MP.map.zoomOut(); } });
$("#map-home").addEventListener("click", () => { MP.moved = false; MP.chosen = ""; mapCard(); mapFit(true); mapDraw(); });
$("#areas-search").addEventListener("input", renderRegions);
window.addEventListener("resize", () => { if (onMap()) { mapSize(); mapLegend(); mapDraw(); } });

setInterval(() => { if (!document.hidden && onMap()) mapRefresh(); }, 10000);
setInterval(() => {
  const job = MP.maps && MP.maps.job;
  if (!document.hidden && page === "offline" && job && (job.state === "sizing" || job.state === "downloading")) offlineRefresh();
}, 1500);
// app.js opened the page before this file loaded
document.addEventListener("DOMContentLoaded", () => { if (onMap() || page === "offline") mapShown(page); });
