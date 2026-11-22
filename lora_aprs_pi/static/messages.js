// The Messages tab: conversations, a thread per callsign, group texts, bulletins, groups and quick replies.
// Plain JavaScript like app.js (which it shares $, api, el, ago and inMinutes with). Everything from the air is shown with textContent only.
"use strict";

const MSG_ROUTE = START_HASH;                 // "#messages/thread/N0TEST-7" and so on (app.js keeps the hash it started with)
const EMOJI = {
  "smile": "🙂", "sad": "🙁", "wink": "😉", "grin": "😀", "laughing": "😆", "tongue": "😛", "surprised": "😮", "neutral": "😐",
  "unsure": "😕", "crying": "😢", "crying hard": "😭", "kiss": "😘", "heart": "❤️", "broken heart": "💔", "thumbs up": "👍",
  "thumbs down": "👎", "wave": "👋", "cheer": "🙌", "cool": "😎", "angel": "😇", "angry": "😠", "unimpressed": "😑",
  "happy": "😊", "cute": "😺",
};
const M = { view: "list", call: null, gid: null, overview: null, thread: null, selecting: false, selected: new Set(),
            firstUnread: null, undoTimer: null, estTimer: null, openAction: null, confirmDelete: false };

// ---------- small helpers ----------

function mParts(parts) {                      // the text with emoticons drawn as icons; the ASCII is what was sent
  const span = el("span", "mtext");
  for (const p of parts) {
    if (p.e) {
      const e = el("span", "emo", EMOJI[p.e] || p.a);
      e.title = p.a;
      e.setAttribute("role", "img");
      e.setAttribute("aria-label", p.e);
      span.append(e);
    } else span.append(document.createTextNode(p.t));
  }
  return span;
}

function clock(t) {
  return new Date(t * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}
function dayLabel(t) {
  const d = new Date(t * 1000), now = new Date();
  const same = (a, b) => a.toDateString() === b.toDateString();
  if (same(d, now)) return "Today";
  const y = new Date(now); y.setDate(now.getDate() - 1);
  return same(d, y) ? "Yesterday" : d.toLocaleDateString([], { weekday: "long", month: "short", day: "numeric" });
}
function when(t) {                            // short, for lists
  const s = Date.now() / 1000 - t;
  return s < 86400 ? clock(t) : dayLabel(t);
}
function heardText(h) {
  if (!h) return "Not heard yet";
  let s = `Heard ${ago(h.time)}, ${Math.round(h.rssi)} dBm`;
  if (h.distance_km !== null && h.distance_km !== undefined) s += `, ${h.distance_km} km`;
  if (h.via) s += `, ${h.via}`;
  return s;
}
function stateText(m) {
  switch (m.state) {
    case "queued": return m.next_in_s > 1 ? `Waiting to send, in ${inMinutes(m.next_in_s)}` : "Waiting to send";
    case "sending": return `Sent, try ${m.tries} of ${m.max_tries}, next try in ${inMinutes(m.next_in_s || 0)}`;
    case "acked": return "✓ Delivered";
    case "sent": return "Sent (no ack expected)";
    case "rejected": return "✗ The other station rejected it";
    case "failed": return `✗ No ack after ${m.max_tries} tries`;
    case "cancelled": return "Cancelled";
    default: return "";
  }
}
function stateClass(s) { return s === "acked" ? "ok" : ["failed", "rejected"].includes(s) ? "bad" : "wait"; }

function mBack(label, fn) {
  const b = el("button", "quiet back", `‹ ${label}`);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
}
function mBtn(text, fn, cls = "quiet") {
  const b = el("button", cls, text);
  b.type = "button";
  b.addEventListener("click", fn);
  return b;
}
function mErr(text) { const p = $("#m-err"); p.textContent = text || ""; p.hidden = !text; }

// ---------- the tab ----------

function messagesStatus(m) {                  // called from renderStatus with {unread, pending}
  const b = $("#msg-badge"), n = m ? m.unread : 0;
  b.hidden = !n;
  b.textContent = n > 99 ? "99+" : String(n);
}

let routeUsed = false;
function messagesShown() {
  if (routeUsed) {                            // coming back to the tab: the view is still there, just refresh it
    history.replaceState(null, "", M.view === "list" ? "#messages" : `#messages/${M.view}`);
    return mRefresh();
  }
  routeUsed = true;                           // the first time: honour a link like #messages/thread/N0TEST-7
  const route = MSG_ROUTE.startsWith("#messages/") ? MSG_ROUTE.slice(10).split("/") : [];
  if (route[0] === "thread" && route[1]) return mOpenThread(decodeURIComponent(route.slice(1).join("/")));
  if (route[0] === "group" && route[1]) return mOpenGroup(+route[1]);
  if (["new", "bulletins", "groups"].includes(route[0])) return mGo(route[0]);
  mGo("list");
}

function mGo(view) {
  M.view = view;
  M.selecting = false; M.selected.clear(); M.confirmDelete = false; M.openAction = null;
  for (const v of ["list", "thread", "group", "new", "bulletins", "groups"]) $(`#mv-${v}`).hidden = v !== view;
  mErr("");
  history.replaceState(null, "", `#messages${view === "list" ? "" : "/" + view}`);
  if (view === "list") mRefresh();
  if (view === "new") mNewShown();
  if (view === "bulletins") mBulletins();
  if (view === "groups") mGroups();
  window.scrollTo(0, 0);
}

async function mRefresh() {
  if ($("#tab-messages").hidden) return;
  try {
    if (M.view === "list") { M.overview = await api("/api/messages"); mRenderList(); }
    else if (M.view === "thread") await mLoadThread(false);
    else if (M.view === "group") await mLoadGroup(false);
    else if (M.view === "bulletins") await mBulletins(true);
    else if (!M.overview) M.overview = await api("/api/messages");
  } catch (e) { /* the status lamp already says the station can't be reached */ }
}
setInterval(mRefresh, 3000);

// ---------- conversation list ----------

function mRenderList() {
  const o = M.overview;
  $("#m-me").textContent = o.me && o.me !== "N0CALL" ? `This station: ${o.me}` : "Set your callsign in Settings before sending";
  const ul = $("#m-convs");
  ul.replaceChildren();
  for (const c of o.conversations) {
    const li = el("li", c.unread ? "unread" : "");
    const b = el("button", "row");
    b.type = "button";
    const l1 = el("div", "line1");
    l1.append(el("span", "who", c.call));
    if (c.other_ssid) l1.append(el("span", "tag", `for ${c.other_ssid}`));
    if (c.unread) l1.append(el("span", "badge", String(c.unread)));
    l1.append(el("span", "when", when(c.last)));
    const l2 = el("div", "what");
    const mark = c.last_dir === "out" ? (c.last_state === "acked" ? "✓ " : ["failed", "rejected"].includes(c.last_state) ? "✗ " : "… ") : "";
    l2.append(mark, mParts(c.preview_parts));
    b.append(l1, l2);
    b.addEventListener("click", () => mOpenThread(c.call));
    li.append(b);
    ul.append(li);
  }
  const gl = $("#m-gsent");
  gl.replaceChildren();
  for (const g of o.groups_sent) {
    const li = el("li");
    const b = el("button", "row");
    b.type = "button";
    const l1 = el("div", "line1");
    l1.append(el("span", "who", `Group: ${g.name}`), el("span", "when", when(g.time)));
    const l2 = el("div", "what");
    l2.append(mParts(g.preview_parts));
    const l3 = el("div", `state ${g.failed ? "bad" : g.delivered === g.total ? "ok" : "wait"}`,
                  `Delivered ${g.delivered} of ${g.total}` + (g.failed ? `, ${g.failed} failed` : g.waiting ? `, ${g.waiting} waiting` : ""));
    b.append(l1, l2, l3);
    b.addEventListener("click", () => mOpenGroup(g.group_id));
    li.append(b);
    gl.append(li);
  }
  $("#m-gh").hidden = !o.groups_sent.length;
  $("#m-empty").hidden = o.conversations.length > 0;
  const bb = $("#m-bul-badge");
  bb.hidden = !o.bulletins_unread;
  bb.textContent = String(o.bulletins_unread);
}

// ---------- a thread ----------

async function mOpenThread(call) {
  M.call = call.toUpperCase();
  M.firstUnread = null;
  M.thread = null;
  mGo("thread");
  history.replaceState(null, "", `#messages/thread/${encodeURIComponent(M.call)}`);
  $("#m-to").textContent = M.call;
  $("#m-text").value = "";
  mCount();
  await mLoadThread(true);
  $("#m-text").focus();
}

async function mLoadThread(first) {
  const t = await api(`/api/messages/thread?call=${encodeURIComponent(M.call)}`);
  if (first) {
    const unread = t.messages.filter((m) => m.dir === "in" && !m.read);
    M.firstUnread = unread.length ? unread[0].id : null;
    if (unread.length) api("/api/messages/read", { call: M.call }).catch(() => {});
  }
  M.thread = t;
  mRenderThread(first);
  mCanned("#m-canned-t", "#m-text");
}

function mRenderThread(scrollDown) {
  const t = M.thread;
  $("#m-heard").textContent = heardText(t.heard);
  const box = $("#m-msgs");
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  box.replaceChildren();
  if (!t.messages.length) box.append(el("p", "empty", "No messages with this station yet."));
  let day = "";
  for (const m of t.messages) {
    const d = dayLabel(m.time);
    if (d !== day) { box.append(el("div", "day", d)); day = d; }
    if (m.id === M.firstUnread) box.append(el("div", "newline", "New messages"));
    box.append(mBubble(m));
  }
  const sel = M.selecting && M.selected.size;
  $("#m-select").textContent = M.selecting ? "Done" : "Select";
  $("#m-delsel").hidden = !M.selecting;
  $("#m-delsel").textContent = `Delete selected (${M.selected.size})`;
  $("#m-delsel").disabled = !sel;
  $("#m-delconv").hidden = M.selecting;
  if (scrollDown || nearBottom) box.scrollTop = box.scrollHeight;
}

function mBubble(m) {
  const out = m.dir === "out";
  const wrap = el("div", `bub ${out ? "out" : "in"}${M.selected.has(m.id) ? " picked" : ""}`);
  if (M.selecting) {
    const c = el("input");
    c.type = "checkbox";
    c.checked = M.selected.has(m.id);
    c.setAttribute("aria-label", "Select this message");
    c.addEventListener("change", () => { c.checked ? M.selected.add(m.id) : M.selected.delete(m.id); mRenderThread(false); });
    wrap.append(c);
  }
  const body = el("div", "body");
  body.append(mParts(m.parts));
  if (m.state === "other_ssid") body.append(el("div", "warn", `This was addressed to ${m.to}, not this station, so it was not acknowledged.`));
  const meta = el("div", "meta");
  meta.append(clock(m.time));
  if (!out) {
    if (m.via) meta.append(` · ${m.via}`);
    if (m.rssi !== null && m.rssi !== undefined) meta.append(` · ${Math.round(m.rssi)} dBm`);
    if (m.copies > 1) meta.append(` · heard ${m.copies} times`);
  } else {
    meta.append(" · ", el("span", `state ${stateClass(m.state)}`, stateText(m)));
    if (m.group) meta.append(` · group ${m.group}`);
  }
  body.append(meta);
  if (M.openAction === m.id && !M.selecting) body.append(mActions(m));
  wrap.append(body);
  if (!M.selecting) {
    wrap.addEventListener("click", (ev) => {
      if (ev.target.closest("button")) return;
      M.openAction = M.openAction === m.id ? null : m.id;
      mRenderThread(false);
    });
  }
  return wrap;
}

function mActions(m) {
  const bar = el("div", "actions");
  if (m.dir === "out" && ["queued", "sending"].includes(m.state)) bar.append(mBtn("Stop retrying", () => mDo("/api/messages/cancel", { id: m.id })));
  if (m.dir === "out" && ["failed", "rejected", "cancelled"].includes(m.state)) bar.append(mBtn("Send again", () => mDo("/api/messages/resend", { id: m.id })));
  if (m.dir === "in") bar.append(mBtn("Reply", () => { M.openAction = null; mRenderThread(false); $("#m-text").focus(); }));
  bar.append(mBtn("Delete", () => mDelete({ ids: [m.id] }, "message"), "quiet danger"));
  return bar;
}

async function mDo(path, body) {
  try { await api(path, body); await mRefresh(); } catch (e) { mErr(e.message); }
}

async function mDelete(body, what) {
  try {
    const r = await api("/api/messages/delete", body);
    if (!r.deleted) return;
    M.selected.clear(); M.selecting = false; M.openAction = null;
    mUndo(`Deleted ${r.deleted} ${what}${r.deleted === 1 ? "" : "s"}`, r.undo, r.undo_s);
    if (M.view === "group" && !(await mGroupStillThere())) return mGo("list");
    await mRefresh();
  } catch (e) { mErr(e.message); }
}

function mUndo(text, token, seconds) {
  clearTimeout(M.undoTimer);
  $("#m-undo-text").textContent = text;
  $("#m-undo-btn").onclick = async () => {
    try { await api("/api/messages/undo", { token }); } catch (e) { mErr(e.message); }
    $("#m-undo").hidden = true;
    mRefresh();
  };
  $("#m-undo").hidden = false;
  M.undoTimer = setTimeout(() => { $("#m-undo").hidden = true; }, (seconds || 10) * 1000);
}

$("#m-select").addEventListener("click", () => { M.selecting = !M.selecting; M.selected.clear(); mRenderThread(false); });
$("#m-delsel").addEventListener("click", () => mDelete({ ids: [...M.selected] }, "message"));
$("#m-delconv").addEventListener("click", () => {
  const box = $("#m-delconv-ask");
  box.hidden = !box.hidden;
});
$("#m-delconv-yes").addEventListener("click", async () => { $("#m-delconv-ask").hidden = true; await mDelete({ call: M.call }, "message"); mGo("list"); });
$("#m-delconv-no").addEventListener("click", () => { $("#m-delconv-ask").hidden = true; });
$("#m-back-t").addEventListener("click", () => mGo("list"));

// ---------- typing a message ----------

function mCount() {
  const text = $("#m-text").value, max = (M.overview && M.overview.limits.max_text) || 67;
  const c = $("#m-count");
  c.textContent = `${text.length} / ${max}`;
  c.classList.toggle("bad", text.length > max);
  $("#m-send").disabled = !text.trim() || text.length > max;
}

function mEstimate(to, text, out, groupCount) {
  clearTimeout(M.estTimer);
  if (!text.trim()) { out.textContent = ""; return; }
  M.estTimer = setTimeout(async () => {
    try {
      const e = await api(`/api/messages/estimate?to=${encodeURIComponent(to)}&text=${encodeURIComponent(text)}`);
      const each = e.air_s + e.ack_air_s;
      out.textContent = groupCount
        ? `About ${(each * groupCount).toFixed(1)} s on the air for ${groupCount} people at SF${e.sf}, if every one is acked on the first try`
        : `About ${e.air_s} s on the air, its ack ${e.ack_air_s} s (SF${e.sf})`;
    } catch (err) { out.textContent = ""; }
  }, 300);
}

$("#m-text").addEventListener("input", () => { mCount(); mEstimate(M.call, $("#m-text").value, $("#m-est"), 0); });
$("#m-text").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.shiftKey) { ev.preventDefault(); $("#m-form").requestSubmit(); } });
$("#m-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const text = $("#m-text").value;
  $("#m-send").disabled = true;
  try {
    await api("/api/messages/send", { to: M.call, text });
    $("#m-text").value = ""; mCount(); $("#m-est").textContent = ""; mErr("");
    M.firstUnread = null;
    await mLoadThread(true);
  } catch (e) { mErr(e.message); mCount(); }
});

function mCanned(listSel, textSel) {
  const box = $(listSel);
  box.replaceChildren();
  const lines = (M.overview && M.overview.canned) || [];
  for (const line of lines) {
    box.append(mBtn(line, () => { const t = $(textSel); t.value = line; t.dispatchEvent(new Event("input")); t.focus(); }, "chip"));
  }
}

// ---------- a group text ----------

async function mOpenGroup(gid) {
  M.gid = gid;
  mGo("group");
  history.replaceState(null, "", `#messages/group/${gid}`);
  await mLoadGroup(true);
}

async function mGroupStillThere() {
  try { await api(`/api/messages/thread?group=${M.gid}`); return true; } catch (e) { return false; }
}

async function mLoadGroup(first) {
  let g;
  try { g = await api(`/api/messages/thread?group=${M.gid}`); } catch (e) { return mGo("list"); }
  $("#m-gtitle").textContent = `Group: ${g.name}`;
  const text = $("#m-gtext");
  text.replaceChildren(mParts(g.parts), el("div", "meta", `${clock(g.time)}`));
  const sum = el("p", `state big ${g.failed ? "bad" : g.delivered === g.total ? "ok" : "wait"}`,
                 `Delivered ${g.delivered} of ${g.total}` + (g.failed ? `, ${g.failed} did not get it` : g.waiting ? `, ${g.waiting} still waiting` : ""));
  $("#m-gsum").replaceChildren(sum);
  const ul = $("#m-gmembers");
  ul.replaceChildren();
  for (const m of g.members) {
    const li = el("li");
    li.append(el("span", "who", m.call), " ", el("span", `state ${stateClass(m.state)}`, stateText(Object.assign({ max_tries: m.max_tries }, m))));
    const bar = el("span", "inline");
    if (["queued", "sending"].includes(m.state)) bar.append(mBtn("Stop", () => mDo("/api/messages/cancel", { id: m.id })));
    if (["failed", "rejected", "cancelled"].includes(m.state)) bar.append(mBtn("Again", () => mDo("/api/messages/resend", { id: m.id })));
    bar.append(mBtn("Chat", () => mOpenThread(m.call)));
    li.append(bar);
    ul.append(li);
  }
  $("#m-gmissed").hidden = !g.failed;
  $("#m-gmissed").onclick = () => mDo("/api/messages/resend_group", { group_id: g.group_id });
  $("#m-gdel").onclick = () => mDelete({ ids: g.members.map((m) => m.id) }, "message");
}
$("#m-back-g").addEventListener("click", () => mGo("list"));

// ---------- a new message ----------

async function mNewShown() {
  if (!M.overview) { try { M.overview = await api("/api/messages"); } catch (e) { return; } }
  const sel = $("#n-group");
  sel.replaceChildren(el("option", "", "—"));
  sel.firstChild.value = "";
  for (const name of Object.keys(M.overview.groups)) { const o = el("option", "", `${name} (${M.overview.groups[name].length})`); o.value = name; sel.append(o); }
  $("#n-group-row").hidden = !Object.keys(M.overview.groups).length;
  const calls = new Set(M.overview.conversations.map((c) => c.call));
  try { for (const e of (await api("/api/heard?since=0")).heard) if (e.dir === "rx" && e.source) calls.add(e.source); } catch (e) { /* optional */ }
  const dl = $("#n-calls");
  dl.replaceChildren();
  for (const c of [...calls].sort()) { const o = el("option"); o.value = c; dl.append(o); }
  mCanned("#m-canned-n", "#n-text");
  mNewCount();
}

function mNewCount() {
  const text = $("#n-text").value, max = (M.overview && M.overview.limits.max_text) || 67;
  const c = $("#n-count");
  c.textContent = `${text.length} / ${max}`;
  c.classList.toggle("bad", text.length > max);
  const grp = $("#n-group").value;
  $("#n-send").disabled = !text.trim() || text.length > max || !(grp || $("#n-to").value.trim());
  const n = grp ? M.overview.groups[grp].length : 0;
  $("#n-warn").hidden = !(grp && n > M.overview.limits.soft_group);
  mEstimate($("#n-to").value.trim() || "N0CALL", text, $("#n-est"), n);
}
for (const id of ["#n-text", "#n-to"]) $(id).addEventListener("input", mNewCount);
$("#n-group").addEventListener("change", () => { $("#n-to").disabled = !!$("#n-group").value; mNewCount(); });
$("#n-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const text = $("#n-text").value, group = $("#n-group").value, to = $("#n-to").value.trim().toUpperCase();
  $("#n-send").disabled = true;
  try {
    const r = await api("/api/messages/send", group ? { group, text } : { to, text });
    $("#n-text").value = ""; $("#n-to").value = "";
    if (r.group) return mOpenGroup(r.group.group_id);
    mOpenThread(to);
  } catch (e) { mErr(e.message); mNewCount(); }
});
$("#m-back-n").addEventListener("click", () => mGo("list"));

// ---------- bulletins ----------

async function mBulletins(quiet) {
  const r = await api("/api/messages/bulletins");
  const ul = $("#b-list");
  ul.replaceChildren();
  $("#b-empty").hidden = r.bulletins.length > 0;
  for (const b of r.bulletins) {
    const li = el("li", b.unread ? "unread" : "");
    const l1 = el("div", "line1");
    l1.append(el("span", "who", b.ident.trim()), el("span", "from", `from ${b.source}`));
    if (b.changed) l1.append(el("span", "tag sent", "Updated"));
    if (b.kind === "announcement") l1.append(el("span", "tag", "Announcement"));
    l1.append(el("span", "when", ago(b.last)));
    li.append(l1);
    const t = el("div", "comment");
    t.append(mParts(b.parts));
    li.append(t);
    const row = el("div", "what", `Heard ${b.count} time${b.count === 1 ? "" : "s"}`);
    row.append(" ", mBtn("Clear", () => mDelete({ bulletins: [b.key] }, "bulletin"), "quiet danger"));
    li.append(row);
    ul.append(li);
  }
  if (!quiet && r.bulletins.some((b) => b.unread)) api("/api/messages/read", { bulletins: true }).catch(() => {});
}
$("#b-clear").addEventListener("click", () => mDelete({ bulletins: true }, "bulletin"));
$("#m-back-b").addEventListener("click", () => mGo("list"));

// ---------- groups and quick replies ----------

async function mGroups() {
  M.overview = await api("/api/messages");
  const o = M.overview, box = $("#g-list");
  box.replaceChildren();
  for (const [name, members] of Object.entries(o.groups)) box.append(mGroupForm(name, members.join(" ")));
  box.append(mGroupForm("", ""));
  $("#g-canned").value = o.canned.join("\n");
}

function mGroupForm(name, members) {
  const f = el("form", "gform");
  const n = el("input"), m = el("input");
  n.value = name; n.placeholder = "Group name"; n.maxLength = 20; n.setAttribute("aria-label", "Group name");
  m.value = members; m.placeholder = "Callsigns, separated by spaces (N0TEST-7 N0TEST-9)"; m.autocapitalize = "characters"; m.spellcheck = false;
  m.setAttribute("aria-label", "Callsigns");
  if (name) n.readOnly = true;
  const hint = el("p", "hint");
  const warn = () => {
    const k = m.value.split(/[\s,]+/).filter(Boolean).length;
    hint.textContent = k > M.overview.limits.soft_group
      ? `${k} people: every one costs a message and an ack on the air, so a group text will be slow.` : "";
  };
  m.addEventListener("input", warn); warn();
  const save = el("button", "primary", name ? "Save" : "Add group");
  save.type = "submit";
  f.append(n, m, hint, save);
  if (name) f.append(mBtn("Delete group", async () => { try { await api("/api/messages/group_delete", { name }); mGroups(); } catch (e) { mErr(e.message); } }, "quiet danger"));
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try { await api("/api/messages/group", { name: n.value, members: m.value.split(/[\s,]+/).filter(Boolean) }); mErr(""); mGroups(); }
    catch (e) { mErr(e.message); }
  });
  return f;
}
$("#g-canned-save").addEventListener("click", async () => {
  try { await api("/api/messages/canned", { lines: $("#g-canned").value.split("\n") }); mErr(""); M.overview = await api("/api/messages"); $("#g-canned-msg").textContent = "Saved"; }
  catch (e) { mErr(e.message); }
});
$("#m-back-gr").addEventListener("click", () => mGo("list"));

// ---------- the list's buttons ----------

$("#m-new").addEventListener("click", () => mGo("new"));
$("#m-bulletins").addEventListener("click", () => mGo("bulletins"));
$("#m-groups").addEventListener("click", () => mGo("groups"));
$("#m-delall").addEventListener("click", () => { $("#m-delall-ask").hidden = !$("#m-delall-ask").hidden; });
$("#m-delall-no").addEventListener("click", () => { $("#m-delall-ask").hidden = true; });
$("#m-delall-yes").addEventListener("click", async () => { $("#m-delall-ask").hidden = true; await mDelete({ all: true }, "message"); });

// app.js has already run by now: if the page was opened on this tab (a reload, or a link), show it
if (!$("#tab-messages").hidden) messagesShown();
if (lastStatus) messagesStatus(lastStatus.messages);
