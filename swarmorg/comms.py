"""Host-side messages with per-reader unread counts and chronological receipts."""
from bisect import bisect_right
from collections.abc import Sequence
import json
import re
import threading
import time
from typing import Any

CHANNEL_RE = re.compile(r"^#[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")
MAX_BODY_CHARS = 8000


def _after_seq(messages: Sequence[dict[str, Any]], seq: int) -> int:
    return bisect_right(messages, seq, key=lambda m: m["seq"]) if seq > 0 else 0


class MessageBus:
    def __init__(self, actors: list[str], *, allow_broadcast: bool = True, allow_channels: bool = True, max_read_chars: int = 24_000):
        self.actors = list(actors)
        self.actor_set = set(actors)
        self._aliases: dict[str, str] = {}
        for a in actors:
            self._aliases[a.lower()] = a
            if m := re.fullmatch(r"Research0*(\d+)", a, re.I):
                n = int(m.group(1))
                for k in (f"r{n}", f"r{n:02d}", f"research{n}", f"research{n:02d}"):
                    self._aliases[k] = a
        self.allow_broadcast = allow_broadcast
        self.allow_channels = allow_channels
        self.max_read_chars = max_read_chars
        self._lock = threading.Lock()
        self._messages: list[dict[str, Any]] = []
        self._public: list[dict[str, Any]] = []
        self._chan_msgs: list[dict[str, Any]] = []
        self._by_chan: dict[str, list[dict[str, Any]]] = {}
        self._direct: dict[str, list[dict[str, Any]]] = {a: [] for a in actors}
        self._channels: dict[str, dict[str, Any]] = {}
        self._seen: dict[str, set[int]] = {a: set() for a in actors}
        # Each append-only scope has a prefix with no unread messages for this reader.
        self._read_pos: dict[str, dict[str, int]] = {a: {} for a in actors}
        self._unread: dict[str, dict[str, int]] = {a: {"direct": 0, "public": 0, "channel": 0} for a in actors}
        self._unread_ch: dict[str, dict[str, int]] = {a: {} for a in actors}
        self._receipts: list[dict[str, Any]] = []
        self._t0 = time.monotonic()

    @property
    def total_messages(self) -> int:
        return len(self._messages)

    def unread_badge(self, actor: str) -> str:
        with self._lock:
            u = self._unread.get(actor, {})
            parts = [f"{u[k]} unread {k}" for k in ("direct", "public", "channel") if u.get(k)]
            if not parts:
                return ""
            extra = f" ({len(self._channels)} active #channels)" if self._channels else ""
            return f"[messages: {', '.join(parts)}{extra}]"

    def send_message(self, sender: str, to: Any, body: str, subject: str | None = None) -> dict[str, Any]:
        if sender not in self.actor_set:
            return {"ok": False, "error": f"Unknown sender {sender}"}
        tokens = [str(x).strip() for x in (to if isinstance(to, list) else (to.split(",") if isinstance(to, str) else [])) if str(x).strip()]
        if not tokens:
            return {"ok": False, "error": "Recipient `to` must be 'all', peer ID(s), or '#channel' name(s)."}
        if not isinstance(body, str) or not body.strip():
            return {"ok": False, "error": "Message `body` must be a non-empty string."}

        # Channels preserve first mention; direct recipients are sorted below.
        want_pub, chans, peers, bad = False, {}, set(), []
        for tok in tokens:
            low = tok.lower()
            if low == "all":
                want_pub = True
            elif tok.startswith("#"):
                if CHANNEL_RE.fullmatch(tok):
                    chans[low] = None
                else:
                    bad.append(tok)
            elif low in self._aliases:
                peers.add(self._aliases[low])
            else:
                bad.append(tok)
        if bad:
            return {"ok": False, "error": f"Invalid target(s): {bad}"}
        if want_pub and not self.allow_broadcast:
            return {"ok": False, "error": "Public broadcast (`all`) is disabled."}
        if chans and not self.allow_channels:
            return {"ok": False, "error": "Topic #channels are disabled."}

        trimmed, subj = body[:MAX_BODY_CHARS], (str(subject).strip()[:200] if subject else None)
        envelopes = ([("public", None, ["all"])] if want_pub else []) + [("channel", c, [c]) for c in chans] + ([("direct", None, sorted(peers))] if peers else [])
        ids: list[str] = []
        with self._lock:
            now_s, now_u = round(time.monotonic() - self._t0, 3), time.time()
            for scope, ch, recs in envelopes:
                seq = len(self._messages) + 1
                mid = f"m{seq:06d}"
                entry = {"seq": seq, "id": mid, "t_s": now_s, "sender": sender, "scope": scope, **({"channel": ch} if ch else {}), "recipients": recs, **({"subject": subj} if subj else {}), "body": trimmed}
                msg = {**entry, "t_unix": now_u, "channel": ch, "subject": subj, "body_truncated": len(body) > MAX_BODY_CHARS, "_entry": entry, "_len": len(json.dumps(entry, ensure_ascii=False))}
                self._messages.append(msg)
                self._seen[sender].add(seq)
                ids.append(mid)
                if scope == "public":
                    self._public.append(msg)
                    for a in self.actors:
                        if a != sender:
                            self._unread[a]["public"] += 1
                elif scope == "channel" and ch:
                    self._chan_msgs.append(msg)
                    self._by_chan.setdefault(ch, []).append(msg)
                    info = self._channels.setdefault(ch, {"name": ch, "created_by": sender, "created_s": now_s, "count": 0, "last_sender": sender, "last_s": now_s, "last_subject": subj})
                    info["count"] += 1
                    info["last_sender"], info["last_s"] = sender, now_s
                    if subj:
                        info["last_subject"] = subj
                    for a in self.actors:
                        if a != sender:
                            self._unread[a]["channel"] += 1
                            self._unread_ch[a][ch] = self._unread_ch[a].get(ch, 0) + 1
                else:
                    self._direct[sender].append(msg)
                    for r in recs:
                        if r != sender:
                            self._direct[r].append(msg)
                            self._unread[r]["direct"] += 1
                self._receipts.append({"op": "send", "seq": seq, "id": mid, "t_s": now_s, "actor": sender, "scope": scope, "channel": ch, "recipients": recs, "bytes": len(trimmed.encode())})
        return {"ok": True, "id": ids[0], "ids": ids, "delivered": len(ids), "targets": [c or ",".join(r) for _, c, r in envelopes]}

    def read_messages(self, reader: str, *, unread_only: bool = True, scope: str = "all", limit: int = 30, after_seq: int | None = None) -> dict[str, Any]:
        if reader not in self.actor_set:
            return {"ok": False, "error": f"Unknown reader {reader}"}
        limit = max(1, min(100, int(limit or 30)))
        sc = (scope or "all").strip().lower()
        if sc == "channels":
            sc = "channel"
        with self._lock:
            seen, min_seq = self._seen[reader], (int(after_seq) if after_seq is not None else 0)
            unread = self._unread[reader]
            if sc == "all":
                src, count = self._messages, sum(unread.values())
            elif sc in unread:
                src = {"direct": self._direct[reader], "public": self._public, "channel": self._chan_msgs}[sc]
                count = unread[sc]
            elif CHANNEL_RE.fullmatch(sc):
                src, count = self._by_chan.get(sc, ()), self._unread_ch[reader].get(sc, 0)
            else:
                return {"ok": False, "error": "Use all, public, direct, channel, or #topic"}

            # Sequence numbers are contiguous only in the global log.
            start = max(0, min_seq) if sc == "all" else _after_seq(src, min_seq)
            positions = self._read_pos[reader]
            pos = positions.get(sc, 0)
            # A cursor jumping ahead may leave unread holes. Only then must
            # we count the rest of the matching messages after filling a page.
            scan_tail = unread_only and count > 0 and start > pos
            if unread_only:
                start = max(start, pos)
                matched = 0 if scan_tail else count
            elif sc == "all":
                # The three disjoint indexes contain exactly the visible history,
                # including the reader's own sent messages.
                matched = sum(len(stream) - _after_seq(stream, min_seq)
                              for stream in (self._public, self._chan_msgs, self._direct[reader]))
            else:
                matched = len(src) - start

            out, used = [], 0
            resume = start
            for idx in range(start, len(src)):
                if not scan_tail and (len(out) == matched or len(out) == limit):
                    break
                m = src[idx]
                if sc == "all" and m["scope"] == "direct" and reader != m["sender"] and reader not in m["recipients"]:
                    continue
                if unread_only and m["seq"] in seen:
                    continue
                if scan_tail:
                    matched += 1
                if len(out) >= limit or (out and used + m["_len"] > self.max_read_chars):
                    if not scan_tail:
                        break
                    limit = len(out)
                    continue
                out.append(m["_entry"])
                used += m["_len"]
                resume = idx + 1
                if m["seq"] not in seen:
                    seen.add(m["seq"])
                    unread[m["scope"]] -= 1
                    if m["channel"]:
                        self._unread_ch[reader][m["channel"]] -= 1
            if unread_only and not scan_tail and src:
                positions[sc] = len(src) if len(out) == matched else resume
            now_s = round(time.monotonic() - self._t0, 3)
            self._receipts.append(
                {"op": "read", "t_s": now_s, "actor": reader, "scope": sc, "unread_only": unread_only, "messages": [{"id": x["id"], "seq": x["seq"], "sender": x["sender"], "scope": x["scope"], "channel": x.get("channel")} for x in out]}
                if out else {"op": "read_empty", "t_s": now_s, "actor": reader, "scope": sc, "unread_only": unread_only}
            )
            return {"ok": True, "messages": out, "returned": len(out), "remaining_unread": matched - len(out), "next_after_seq": out[-1]["seq"] if out else min_seq, "active_channels": sorted(self._channels)}

    def list_channels(self, actor: str) -> dict[str, Any]:
        with self._lock:
            uc = self._unread_ch.get(actor, {})
            rows = [{**c, "unread": uc.get(c["name"], 0)} for c in sorted(self._channels.values(), key=lambda c: (-c["count"], c["name"]))]
            return {"ok": True, "channels": rows, "total_messages": len(self._messages)}

    def export(self) -> dict[str, Any]:
        with self._lock:
            msgs = [{k: v for k, v in m.items() if not k.startswith("_")} for m in self._messages]
            return {"schema": "swarmorg-comms-v2", "messages": msgs, "channels": list(self._channels.values()), "receipts": list(self._receipts), "total_messages": len(msgs)}


def comms_tools(*, allow_broadcast: bool = True, allow_channels: bool = True) -> list[dict[str, Any]]:
    targets = ["peer ID(s) (e.g. 'Research02')"] + (["'all'"] if allow_broadcast else []) + (["'#channel' topic name(s)"] if allow_channels else [])
    tools = [
        {"name": "send_message", "description": f"Send a message to {', '.join(targets)}. Comma-separated targets supported.", "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "body": {"type": "string"}, "subject": {"type": "string"}}, "required": ["to", "body"]}},
        {"name": "read_messages", "description": "Read unread or historical messages with automatic read tracking and pagination.", "parameters": {"type": "object", "properties": {"unread_only": {"type": "boolean"}, "scope": {"type": "string"}, "limit": {"type": "integer"}, "after_seq": {"type": "integer"}}}},
    ]
    if allow_channels:
        tools.append({"name": "list_channels", "description": "List active topic #channels with message and unread counts.", "parameters": {"type": "object", "properties": {}}})
    return tools
