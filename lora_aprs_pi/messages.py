"""APRS messages: reading them, keeping them in conversations, and sending them with acks and retries.

Read in the APRS 1.2 draft c (chapter 14) and APRS101:
  :ADDRESSEE:text{number      the addressee is a fixed 9 characters, padded with spaces; the text is up to 67 characters
                              (longer text is seen on the air and is always shown whole); the number is optional,
                              "{" plus up to 5 letters or digits
  :CALL     :ackNNN           an ack; ":CALL     :rejNNN" a rejection
  a message without a number is never acked; a numbered one is acked, every copy of it, at least 30 s apart, but shown only once
  ALL, QST, CQ                group addresses: read, never acked
  BLN0..BLN9 / BLNA..BLNZ     bulletins and announcements (optional group name after the digit): never acked; a new line with the same
                              ID from the same station replaces the old one
  reply-ack  {MM}AA           our number MM plus a free ack for the other station's message AA: a received AA acks our message AA, and
                              the "}AA" is cut off before the duplicate check. We read it; sending it is not built (support elsewhere
                              is not verified).

What is built on top of that: conversations per callsign with unread counts, delivery states (queued, sent try n of N with a countdown,
delivered, rejected, failed), retries that start slow (LoRa is slow) and double, one open message per addressee at a time,
group text (one individual acked message per member, shown as one), delete one / many / a conversation / everything with an undo
window, a bulletin board, and canned replies. Everything is plain readable text: nothing here encrypts or hides anything.
"""

import collections
import copy
import hashlib
import json
import logging
import os
import re
import threading
import time

from . import config, emoticons

log = logging.getLogger("messages")

MAX_TEXT = 67                      # characters we send (the spec's limit); longer received text is kept whole
NUMBER_RE = re.compile(r"^[A-Za-z0-9]{1,5}(\}[A-Za-z0-9]{0,5})?$")
ACK_RE = re.compile(r"^(ack|rej)([A-Za-z0-9]{1,5}(\}[A-Za-z0-9]{0,5})?)$")
CALL_RE = re.compile(r"^(?=[A-Z0-9]*[0-9])(?=[A-Z0-9]*[A-Z])[A-Z0-9]{3,6}(-[0-9]{1,2})?$")   # 3-6 letters/digits with at least one of each, optional SSID
GROUP_ADDRESSES = ("ALL", "QST", "CQ")
NO_ACK_ADDRESSES = GROUP_ADDRESSES

# Retries. The classic AFSK schedule (8 s, decaying) is far too fast for LoRa at SF12, where one message plus its ack is about 5 s of air.
# After the first send we wait RETRY_S[0] seconds, then send again and wait RETRY_S[1] ... (about 31 minutes in all, as aprs.org suggests).
RETRY_S = (30, 60, 120, 240, 480, 960)
MAX_TRIES = len(RETRY_S)           # transmissions of one message
BUSY_RETRY_S = 30                  # the channel was busy: try again this soon, without using up a try
CONTROL_RETRY_S = 9                # voice call messages: tried again this often, CONTROL_TRIES times, never kept
CONTROL_TRIES = 4
MSG_GAP_S = 3.0                    # never two of our messages closer than this
ACK_SPACING_S = 30                 # acks of the same message at least this far apart (digipeaters suppress duplicates for 30 s)
DUP_WINDOW_S = 20 * 60             # the same sender, number and text inside this window is the same message
UNDO_S = 10                        # how long a delete can be undone
MAX_MESSAGES = 2000
MAX_BULLETINS = 100
MAX_GROUP_MEMBERS = 12             # a hard stop; the page warns from SOFT_GROUP_MEMBERS up
SOFT_GROUP_MEMBERS = 8
MAX_GROUPS = 20
CANNED_DEFAULT = ["OK", "QSL", "On my way", "Where are you?", "Running late", "73"]
ACTIVE = ("queued", "sending")


# ---- reading and building packets ----

def parse_info(info):
    """:ADDRESSEE:text{number  ->  dict, or None when it is not a message.

    kind is "message", "ack" or "rej". number is the whole number as sent ("12" or "12}7"), mm its message part, aa the reply-ack part."""
    if len(info) < 11 or info[0] != ":" or info[10] != ":":
        return None
    out = {"addressee": info[1:10].strip().upper(), "text": info[11:], "number": None, "mm": None, "aa": None, "kind": "message"}
    text, brace, number = out["text"].rpartition("{")
    if brace and NUMBER_RE.match(number):
        out["text"], out["number"] = text, number
        out["mm"], _, aa = number.partition("}")
        out["aa"] = aa or None
    m = ACK_RE.match(out["text"]) if out["number"] is None else None
    if m:
        out["kind"] = m.group(1)
        out["number"] = m.group(2)
        out["mm"], _, aa = m.group(2).partition("}")
        out["aa"] = aa or None
    return out


def build_info(to, text, number=None):
    """The information field of a message packet."""
    return ":" + to.upper().ljust(9)[:9] + ":" + text + ("{" + str(number) if number is not None else "")


def check_text(text):
    """A problem with text we are about to send, or None. Plain printable ASCII only, so every client and radio can read it."""
    if not text.strip():
        return "Type a message first"
    if len(text) > MAX_TEXT:
        return f"Too long: {len(text)} characters, {MAX_TEXT} at most"
    bad = sorted({c for c in text if not (" " <= c <= "~") or c in "{|~"})
    if bad:
        shown = " ".join("new line" if c == "\n" else repr(c)[1:-1] for c in bad)
        return f"These characters can't be sent: {shown} (plain ASCII only, and no {{ | ~)"
    return None


# ---- the messenger ----

class Messenger:
    """Conversations, bulletins and the send queue. Thread safe: the radio loop and the web page both use it."""

    def __init__(self, path, call_fn, heard_fn=None, clock=time.time):
        self.path = path
        self.call_fn = call_fn                   # our callsign with SSID
        self.heard_fn = heard_fn                 # call -> {"time", "rssi", "snr", "distance_km", "via"} or None
        self.clock = clock
        self.lock = threading.RLock()
        self.messages = []                       # oldest first
        self.bulletins = []
        self.groups = {}                         # name -> [calls]
        self.canned = list(CANNED_DEFAULT)
        self.next_id = 1
        self.next_number = 1
        self.next_group = 1
        self._ackq = []                          # acks waiting to go out
        self.control = []                        # voice call messages: sent and acked like any other, never shown or saved
        self.control_hook = None                 # hook(sender, text) -> True when it was a voice call message
        self._control_seen = {}                  # (sender, number, text) -> when, so a retry does not ring twice
        self._acked_at = {}                      # (sender, mm) -> when we last acked it
        self._not_before = 0.0
        self._trash = {}                         # undo token -> {"time", "messages", "bulletins"}
        self._dirty = False
        self._saved_at = 0.0
        self.load()

    # ---- keeping it ----

    def load(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            log.exception("messages file unreadable; starting empty (the old file is kept as .bad)")
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass
            return
        with self.lock:
            # messages kept for "another SSID of ours" by an earlier version are dropped: only messages to this station are kept
            self.messages = [m for m in data.get("messages", []) if m.get("state") != "other_ssid"]
            self.bulletins = list(data.get("bulletins", []))
            self.groups = {str(k): list(v) for k, v in data.get("groups", {}).items()}
            self.canned = [str(c) for c in data.get("canned", CANNED_DEFAULT)] or list(CANNED_DEFAULT)
            self.next_id = int(data.get("next_id", 1))
            self.next_number = int(data.get("next_number", 1))
            self.next_group = int(data.get("next_group", 1))
            for m in self.messages:               # a message that was on its way when the power went: it carries on
                self.next_id = max(self.next_id, m["id"] + 1)

    def flush(self, force=False):
        """Write to the card: at most every few seconds, and always when forced (stop)."""
        now = self.clock()
        with self.lock:
            if not self._dirty or not (force or now - self._saved_at >= 5):
                return
            data = {"version": 1, "messages": self.messages, "bulletins": self.bulletins, "groups": self.groups,
                    "canned": self.canned, "next_id": self.next_id, "next_number": self.next_number,
                    "next_group": self.next_group}
            self._dirty = False
            self._saved_at = now
            try:
                config.save(self.path, data)
            except OSError:
                log.exception("could not save the messages")
                self._dirty = True

    def _touch(self):
        self._dirty = True

    def _me(self):
        return (self.call_fn() or "").upper()

    # ---- receiving ----

    def on_rx(self, pkt, rssi=None, snr=None, now=None):
        """A parsed packet from aprs.parse(); only messages do anything."""
        info = pkt.get("info") or ""
        got = parse_info(info) if pkt.get("type") == "message" else None
        if not got:
            return
        now = self.clock() if now is None else now
        src, me = pkt["source"].upper(), self._me()
        if not me or me == "N0CALL" or src == me:
            return                                # our own packet coming back from a digipeater
        path = pkt.get("path") or ""
        via = "digipeater" if "*" in path else "direct"
        to = got["addressee"]
        with self.lock:
            if to == me and got["kind"] == "message" and self.control_hook and got["text"].upper().startswith("VOICE"):
                if self._got_control(src, got, now):
                    return
            if to == me:
                if got["kind"] in ("ack", "rej") and self._got_ack(src, got, now):
                    pass
                elif got["text"].startswith("?") and got["number"] is None:
                    return                        # a query: no number, never acked, not a conversation
                else:                             # an ordinary message (also "reject" or "ackbar" when no message of ours has that number)
                    if got["kind"] != "message":
                        got = dict(got, kind="message", number=None, mm=None, aa=None)
                    self._got_message(src, got, now, rssi, snr, via, path)
            elif to.startswith("BLN"):
                self._got_bulletin(src, to, got["text"], now, "announcement" if len(to) == 4 and to[3].isalpha() else "bulletin")
            elif to.startswith("NWS-"):
                self._got_bulletin(src, to, got["text"], now, "nws")
            elif to in GROUP_ADDRESSES:
                self._got_bulletin(src, to, got["text"], now, "group", unique=True)
            self._touch()

    def _got_ack(self, src, got, now):
        """An ack or rej from src for one of our messages (also the AA of a reply-ack)."""
        want = "acked" if got["kind"] == "ack" else "rejected"
        for c in self.control:
            if c["to"] == src and c["number"] == got["mm"]:
                c["state"] = want
                self.control.remove(c)
                return True
        for m in reversed(self.messages):
            if m["dir"] == "out" and m["conv"] == src and m.get("number") == got["mm"] and m["state"] in ACTIVE + ("failed",):
                m["state"] = want
                m["done"] = now
                return True
        return False

    def _got_control(self, src, got, now):
        key = (src, got["mm"], got["text"])
        again = got["mm"] is not None and now - self._control_seen.get(key, -1e9) < 60
        if not again and not self.control_hook(src, got["text"]):
            return False
        self._control_seen[key] = now
        if got["aa"]:
            self._got_ack(src, {"kind": "ack", "mm": got["aa"]}, now)
        if got["number"] is not None and not any(a["key"] == (src, got["mm"]) for a in self._ackq):
            self._ackq.append({"key": (src, got["mm"]), "to": src, "text": "ack" + got["number"], "due": now, "tries": 0,
                               "direct": True})
        return True

    def send_control(self, to, text, now=None):
        """A voice call message. Its "state" becomes acked, rejected or failed."""
        now = self.clock() if now is None else now
        with self.lock:
            number = str(self.next_number)
            self.next_number = self.next_number % 99999 + 1
            c = {"to": to.upper(), "text": text, "number": number, "state": "queued", "tries": 0, "next_try": now}
            self.control.append(c)
        return c

    def drop_control(self, c):
        with self.lock:
            if c in self.control:
                self.control.remove(c)

    def _got_message(self, src, got, now, rssi, snr, via, path):
        mm = got["mm"]
        if got["aa"]:                             # reply-ack: the AA part acks our message AA
            self._got_ack(src, {"kind": "ack", "mm": got["aa"]}, now)
        dup = None
        if mm is not None:
            for m in reversed(self.messages):
                if now - m["time"] > DUP_WINDOW_S:
                    break
                if m["dir"] == "in" and m["conv"] == src and m.get("number") == mm and m["text"] == got["text"]:
                    dup = m
                    break
        if got["number"] is not None:             # a numbered message is acked, every copy of it, 30 s apart
            key = (src, mm)
            if now - self._acked_at.get(key, -1e9) >= ACK_SPACING_S and not any(a["key"] == key for a in self._ackq):
                self._ackq.append({"key": key, "to": src, "text": "ack" + got["number"], "due": now, "tries": 0})
        if dup:
            dup["copies"] = dup.get("copies", 1) + 1
            return
        self._store_in(src, got, now, rssi, snr, via, path)

    def _store_in(self, src, got, now, rssi, snr, via, path):
        m = {"id": self._take_id(), "conv": src, "dir": "in", "time": now, "text": got["text"], "number": got["mm"],
             "state": "received", "read": False, "rssi": rssi, "snr": snr, "via": via, "path": path}
        self.messages.append(m)
        self._trim()

    def _got_bulletin(self, src, ident, text, now, kind, unique=False):
        key = f"{src}|{ident}" + (f"|{hashlib.sha1(text.encode()).hexdigest()[:8]}" if unique else "")
        for b in self.bulletins:
            if b["key"] == key:
                if b["text"] != text:             # the same ID with new text replaces the old line and alerts again
                    b["text"], b["unread"], b["changed"] = text, True, True
                    b["first_text_time"] = now
                b["last"] = now
                b["count"] += 1
                return
        self.bulletins.append({"key": key, "source": src, "ident": ident, "kind": kind, "text": text, "first": now, "last": now,
                               "count": 1, "unread": True, "changed": False})
        if len(self.bulletins) > MAX_BULLETINS:
            self.bulletins.sort(key=lambda b: b["last"])
            del self.bulletins[0]

    def _take_id(self):
        i, self.next_id = self.next_id, self.next_id + 1
        return i

    def _trim(self):
        extra = len(self.messages) - MAX_MESSAGES
        if extra > 0:                             # the oldest finished ones go first, never one still on its way
            drop = [m["id"] for m in self.messages if m["state"] not in ACTIVE][:extra]
            self.messages = [m for m in self.messages if m["id"] not in drop]

    # ---- sending ----

    def send(self, to, text, group=None, now=None):
        """Queue a message. Returns (message, None) or (None, "what is wrong")."""
        now = self.clock() if now is None else now
        to = (to or "").strip().upper()
        err = check_text(text)
        me = self._me()
        if not me or me == "N0CALL":
            return None, "Set your callsign in Settings before sending"
        if err:
            return None, err
        if not (CALL_RE.match(to) or to in NO_ACK_ADDRESSES):
            return None, f"{to or 'The address'} is not a callsign (like K6ATV-7)"
        if to == me:
            return None, "That is this station's own callsign"
        with self.lock:
            return self._queue(to, text, group, now), None

    def _queue(self, to, text, group, now):
        number = None
        if to not in NO_ACK_ADDRESSES:
            used = {m.get("number") for m in self.messages if m["dir"] == "out" and m["state"] in ACTIVE + ("failed",)}
            for _ in range(99999):
                n = str(self.next_number)
                self.next_number = self.next_number % 99999 + 1
                if n not in used:
                    number = n
                    break
        m = {"id": self._take_id(), "conv": to, "dir": "out", "time": now, "text": text, "number": number, "state": "queued",
             "tries": 0, "next_try": now, "read": True}
        if group:
            m["group"], m["group_id"] = group
        self.messages.append(m)
        self._trim()
        self._touch()
        return m

    def send_group(self, name, text, now=None):
        """One acked message to every member of a saved group. Returns (summary, None) or (None, problem)."""
        now = self.clock() if now is None else now
        with self.lock:
            members = self.groups.get(name)
            if members is None:
                return None, f"There is no group called {name}"
            me = self._me()
            to = [c for c in members if c != me]
            if not to:
                return None, "The group has no one else in it"
            err = check_text(text)
            if err:
                return None, err
            gid = self.next_group
            self.next_group += 1
            sent, problems = [], []
            for c in to:
                m, e = self.send(c, text, group=(name, gid), now=now)
                (sent if m else problems).append(m or f"{c}: {e}")
            if not sent:
                return None, "; ".join(problems)
            return {"group_id": gid, "name": name, "count": len(sent), "problems": problems,
                    "warning": f"{len(sent)} recipients: this will take a while on the air" if len(sent) > SOFT_GROUP_MEMBERS else None}, None

    def _expire(self, now):
        for m in self.messages:
            if m["dir"] == "out" and m["state"] == "sending" and m["tries"] >= MAX_TRIES and now >= m["next_try"]:
                m["state"], m["done"] = "failed", now
                self._touch()

    def next_tx(self, now=None, control_only=False):
        """The next thing to put on the air, or None: {"kind": "ack"|"msg", "to", "info", ...}. One thing at a time; acks go first."""
        now = self.clock() if now is None else now
        with self.lock:
            self._expire(now)
            for a in self._ackq:
                if a["due"] <= now:
                    return {"kind": "ack", "to": a["to"], "info": build_info(a["to"], a["text"]), "ref": a,
                            "direct": a.get("direct", False)}
            for c in list(self.control):
                if c["next_try"] > now:
                    continue
                if c["tries"] >= CONTROL_TRIES:
                    c["state"] = "failed"
                    self.control.remove(c)
                    continue
                return {"kind": "control", "to": c["to"], "info": build_info(c["to"], c["text"], c["number"]), "ref": c,
                        "direct": True}
            if control_only:
                return None
            if now < self._not_before:
                return None
            # A message already sent and waiting for its ack keeps its own retry schedule and never holds up a
            # newer one. Messages not yet sent go to one station in order: only the oldest of them may go.
            heads, ready = {}, []
            for m in self.messages:
                if m["dir"] != "out" or m["state"] not in ACTIVE:
                    continue
                if m["state"] == "sending":
                    if m["next_try"] <= now:
                        ready.append(m)
                else:
                    heads.setdefault(m["conv"], m)
            ready += [m for m in heads.values() if m["next_try"] <= now]
            if not ready:
                return None
            m = min(ready, key=lambda x: (x["next_try"], x["id"]))
            return {"kind": "msg", "to": m["conv"], "info": build_info(m["conv"], m["text"], m["number"]), "ref": m, "id": m["id"]}

    def tx_done(self, item, now=None):
        """The item from next_tx is on the air."""
        now = self.clock() if now is None else now
        with self.lock:
            ref = item["ref"]
            if item["kind"] == "ack":
                self._ackq = [a for a in self._ackq if a is not ref]
                self._acked_at[ref["key"]] = now
                return
            if item["kind"] == "control":
                ref["tries"] += 1
                ref["state"], ref["next_try"] = "sending", now + CONTROL_RETRY_S
                return
            ref["tries"] += 1
            ref["last_try"] = now
            if ref["number"] is None:             # a group address: nothing will ack it
                ref["state"], ref["done"] = "sent", now
            else:
                ref["state"] = "sending"
                ref["next_try"] = now + RETRY_S[min(ref["tries"], MAX_TRIES) - 1]
            self._not_before = now + MSG_GAP_S
            self._touch()

    def tx_failed(self, item, now=None, hold=BUSY_RETRY_S):
        """The item could not be sent now (channel busy, radio down): try again soon, without using up a try."""
        now = self.clock() if now is None else now
        with self.lock:
            ref = item["ref"]
            if item["kind"] == "ack":
                ref["tries"] += 1
                ref["due"] = now + 5
                if ref["tries"] >= 3:
                    self._ackq = [a for a in self._ackq if a is not ref]
            else:
                ref["next_try"] = now + hold

    # ---- the web page's side ----

    def _find(self, mid):
        for m in self.messages:
            if m["id"] == mid:
                return m
        return None

    def cancel(self, mid):
        with self.lock:
            m = self._find(mid)
            if m and m["dir"] == "out" and m["state"] in ACTIVE:
                m["state"], m["done"] = "cancelled", self.clock()
                self._touch()
                return True
            return False

    def resend(self, mid, now=None):
        """Try a failed, rejected or cancelled message again (same number: a copy that did arrive is not shown twice)."""
        now = self.clock() if now is None else now
        with self.lock:
            m = self._find(mid)
            if m and m["dir"] == "out" and m["state"] in ("failed", "rejected", "cancelled"):
                m.update(state="queued", tries=0, next_try=now)
                m.pop("done", None)
                self._touch()
                return True
            return False

    def resend_group_missed(self, gid, now=None):
        n = 0
        with self.lock:
            for m in list(self.messages):
                if m.get("group_id") == gid and m["state"] in ("failed", "rejected", "cancelled") and self.resend(m["id"], now):
                    n += 1
        return n

    def mark_read(self, call=None, bulletins=False):
        """A conversation read (by callsign), and/or all bulletins read."""
        with self.lock:
            if call:
                for m in self.messages:
                    if m["dir"] == "in" and m["conv"] == call.upper():
                        m["read"] = True
            if bulletins:
                for b in self.bulletins:
                    b["unread"] = False
            self._touch()

    def unread(self):
        with self.lock:
            return (sum(1 for m in self.messages if m["dir"] == "in" and not m["read"]),
                    sum(1 for b in self.bulletins if b["unread"]))

    def pending(self):
        with self.lock:
            return sum(1 for m in self.messages if m["dir"] == "out" and m["state"] in ACTIVE)

    # ---- deleting, with an undo window ----

    def _purge(self, now):
        for tok in [t for t, v in self._trash.items() if now - v["time"] > UNDO_S]:
            del self._trash[tok]

    def _bin(self, msgs, bulls, now):
        self._purge(now)
        if not msgs and not bulls:
            return {"deleted": 0}
        tok = hashlib.sha1(f"{now}{len(msgs)}{len(bulls)}{self.next_id}".encode()).hexdigest()[:12]
        self._trash[tok] = {"time": now, "messages": msgs, "bulletins": bulls}
        self._touch()
        return {"deleted": len(msgs) + len(bulls), "undo": tok, "undo_s": UNDO_S}

    def delete(self, ids=None, call=None, everything=False, bulletin_keys=None, all_bulletins=False, now=None):
        """Delete messages (by id, a whole conversation, or everything) and/or bulletins. A message still being retried stops being
        retried. Returns {"deleted": n, "undo": token}: undo() within UNDO_S seconds puts it all back."""
        now = self.clock() if now is None else now
        with self.lock:
            ids = set(ids or [])
            call = call.upper() if call else None
            gone = [m for m in self.messages if everything or m["id"] in ids or (call and m["conv"] == call)]
            gone_ids = {m["id"] for m in gone}
            self.messages = [m for m in self.messages if m["id"] not in gone_ids]
            keys = set(bulletin_keys or [])
            bgone = [b for b in self.bulletins if all_bulletins or b["key"] in keys]
            self.bulletins = [b for b in self.bulletins if b not in bgone]
            return self._bin(gone, bgone, now)

    def undo(self, token, now=None):
        now = self.clock() if now is None else now
        with self.lock:
            self._purge(now)
            got = self._trash.pop(token, None)
            if not got:
                return False
            self.messages = sorted(self.messages + got["messages"], key=lambda m: m["id"])
            self.bulletins = got["bulletins"] + self.bulletins
            self._touch()
            return True

    # ---- groups and canned replies ----

    def set_group(self, name, members):
        name = (name or "").strip()
        if not re.match(r"^[A-Za-z0-9 _-]{1,20}$", name):
            return "A group name is 1 to 20 letters, digits, spaces, - or _"
        calls = []
        for c in members:
            c = c.strip().upper()
            if c and c not in calls:
                if not CALL_RE.match(c):
                    return f"{c} is not a callsign (like K6ATV-7)"
                calls.append(c)
        if not calls:
            return "Add at least one callsign"
        if len(calls) > MAX_GROUP_MEMBERS:
            return f"A group holds at most {MAX_GROUP_MEMBERS} callsigns: each one costs a message and an ack on the air"
        with self.lock:
            if name not in self.groups and len(self.groups) >= MAX_GROUPS:
                return f"At most {MAX_GROUPS} groups"
            self.groups[name] = calls
            self._touch()
        return None

    def delete_group(self, name):
        with self.lock:
            if self.groups.pop(name, None) is not None:
                self._touch()
                return True
            return False

    def set_canned(self, lines):
        clean = []
        for line in lines:
            line = str(line).strip()
            if line:
                err = check_text(line)
                if err:
                    return f"{line[:20]}: {err}"
                clean.append(line)
        with self.lock:
            self.canned = clean[:20]
            self._touch()
        return None

    # ---- what the page shows ----

    def _view(self, m, now):
        v = {k: m[k] for k in ("id", "dir", "time", "text", "number", "state", "read", "rssi", "snr", "via", "path", "to", "group", "group_id",
                               "copies", "tries", "done") if k in m}
        v["parts"] = emoticons.split(m["text"])
        if m["dir"] == "out":
            v["max_tries"] = MAX_TRIES
            if m["state"] == "sending":
                v["next_in_s"] = max(0, round(m["next_try"] - now))
            elif m["state"] == "queued":
                v["next_in_s"] = max(0, round(m["next_try"] - now))
        return v

    def _heard(self, call):
        return self.heard_fn(call) if self.heard_fn else None

    def thread(self, call):
        now = self.clock()
        call = call.upper()
        with self.lock:
            msgs = [self._view(m, now) for m in self.messages if m["conv"] == call]
            return {"call": call, "messages": msgs, "heard": self._heard(call), "me": self._me()}

    def group_thread(self, gid):
        now = self.clock()
        with self.lock:
            rows = [m for m in self.messages if m.get("group_id") == gid]
            if not rows:
                return None
            members = [{"call": m["conv"], "id": m["id"], **{k: v for k, v in self._view(m, now).items() if k in
                       ("state", "tries", "max_tries", "next_in_s")}} for m in rows]
            return {"group_id": gid, "name": rows[0]["group"], "text": rows[0]["text"], "parts": emoticons.split(rows[0]["text"]),
                    "time": rows[0]["time"], **self._rollup(rows), "members": members}

    @staticmethod
    def _rollup(rows):
        delivered = sum(1 for m in rows if m["state"] == "acked")
        failed = sum(1 for m in rows if m["state"] in ("failed", "rejected", "cancelled"))
        return {"total": len(rows), "delivered": delivered, "failed": failed, "waiting": len(rows) - delivered - failed}

    def overview(self):
        now = self.clock()
        with self.lock:
            convs = collections.OrderedDict()
            for m in self.messages:
                c = convs.setdefault(m["conv"], {"call": m["conv"], "count": 0, "unread": 0})
                c["count"] += 1
                c["last"] = m["time"]
                c["last_dir"] = m["dir"]
                c["preview"] = m["text"][:60]
                c["preview_parts"] = emoticons.split(c["preview"])
                c["last_state"] = m["state"]
                if m["dir"] == "in" and not m["read"]:
                    c["unread"] += 1
            for c in convs.values():
                c["heard"] = self._heard(c["call"])
            by_group = collections.OrderedDict()
            for m in self.messages:
                if m.get("group_id") is not None:
                    by_group.setdefault(m["group_id"], []).append(m)
            groups_sent = [{"group_id": gid, "name": rows[0]["group"], "preview": rows[0]["text"][:60], "preview_parts": emoticons.split(rows[0]["text"][:60]), "time": rows[0]["time"],
                            **self._rollup(rows)} for gid, rows in by_group.items()]
            unread, bunread = self.unread()
            return {"me": self._me(), "conversations": sorted(convs.values(), key=lambda c: -c["last"]),
                    "groups_sent": sorted(groups_sent, key=lambda g: -g["time"]), "unread": unread, "bulletins_unread": bunread,
                    "pending": self.pending(), "groups": copy.deepcopy(self.groups), "canned": list(self.canned),
                    "limits": {"max_text": MAX_TEXT, "soft_group": SOFT_GROUP_MEMBERS, "max_group": MAX_GROUP_MEMBERS,
                               "undo_s": UNDO_S, "retry_s": list(RETRY_S), "max_tries": MAX_TRIES}}

    def bulletin_list(self):
        with self.lock:
            out = []
            for b in sorted(self.bulletins, key=lambda b: (b["source"], b["ident"], -b["last"])):
                v = dict(b)
                v["parts"] = emoticons.split(b["text"])
                out.append(v)
            return out
