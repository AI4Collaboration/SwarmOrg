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
MAX_SUBJECT_CHARS = 200
MINIMAL_INFO = "send(to, body) accepts comma-separated peer IDs or 'all' alone. read() returns unread messages."


def _visible_post(entry):
    return {key: entry[key] for key in ("sender", "recipients", "body")}


def tool_evidence(name, row):
    """Join operator-only IDs to minimal tool replies for the existing archive readers."""
    result = json.loads(row["content"])
    if name not in ("send", "read"):
        return name, result
    if result.get("ok"):
        ids = row.get("_message_ids")
        if not isinstance(ids, list) or len(ids) != (1 if name == "send" else len(result["messages"])):
            raise ValueError("Missing or inconsistent message IDs")
        if name == "send":
            result["ids"] = ids
        else:
            for post, mid in zip(result["messages"], ids, strict=True):
                post["id"] = mid
    return ("send_message" if name == "send" else "read_messages"), result


def _after_seq(messages: Sequence[Any], seq: int) -> int:
    return bisect_right(messages, seq, key=lambda m: m.seq) if seq > 0 else 0


class _Post:
    __slots__ = ("seq", "scope", "channel", "sender", "entry", "t_unix", "receipt", "recipient_set", "length")

    def __init__(self, seq: int, scope: str, channel: str | None, sender: str, entry: dict[str, Any],
                 t_unix: float, receipt: dict[str, Any], recipient_set: frozenset[str] | None, length: int):
        self.seq = seq
        self.scope = scope
        self.channel = channel
        self.sender = sender
        self.entry = entry
        self.t_unix = t_unix
        self.receipt = receipt
        self.recipient_set = recipient_set
        self.length = length


class MessageBus:
    def __init__(self, actors: list[str], *, max_read_chars: int = 24_000, start: float | None = None,
                 minimal: bool = False):
        self.minimal = minimal
        self.actors = list(actors)
        self.actor_set = set(actors)
        self._exited: set[str] = set()
        self._aliases: dict[str, str] = {}
        pad = max(2, len(str(len(actors))))
        for a in actors:
            self._aliases[a.lower()] = a
            if m := re.fullmatch(r"Research0*(\d+)", a, re.I):
                n = int(m.group(1))
                for k in {f"r{n}", f"r{n:02d}", f"r{n:0{pad}d}",
                          f"research{n}", f"research{n:02d}", f"research{n:0{pad}d}"}:
                    self._aliases[k] = a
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
        # O(1) broadcast/channel unread accounting: subtract own/read counts from global totals.
        self._direct_unread: dict[str, int] = {a: 0 for a in actors}
        self._seen_public: dict[str, int] = {a: 0 for a in actors}
        self._seen_chan_total: dict[str, int] = {a: 0 for a in actors}
        self._seen_ch: dict[str, dict[str, int]] = {a: {} for a in actors}
        self._frozen_unread: dict[str, dict[str, int]] = {}
        self._frozen_unread_ch: dict[str, dict[str, int]] = {}
        self._receipts: list[dict[str, Any]] = []
        self._t0 = time.monotonic() if start is None else start

    @property
    def total_messages(self) -> int:
        return len(self._messages)

    def _unread_for_locked(self, actor: str) -> dict[str, int]:
        if actor in self._frozen_unread:
            return self._frozen_unread[actor]
        return {
            "direct": self._direct_unread[actor],
            "public": len(self._public) - self._seen_public[actor],
            "channel": len(self._chan_msgs) - self._seen_chan_total[actor],
        }

    def mark_exited(self, actor: str) -> None:
        """Close this inbox at the same boundary used by the turn audit."""
        with self._lock:
            if actor not in self.actor_set:
                raise ValueError(f"Unknown actor {actor}")
            if actor not in self._exited:
                self._frozen_unread[actor] = self._unread_for_locked(actor)
                ch_seen = self._seen_ch[actor]
                self._frozen_unread_ch[actor] = {
                    ch: info["count"] - ch_seen.get(ch, 0) for ch, info in self._channels.items()
                }
                self._exited.add(actor)

    def unread_counts(self, actor: str) -> dict[str, int]:
        with self._lock:
            return self._unread_for_locked(actor).copy()

    def unread_badge(self, actor: str) -> str:
        with self._lock:
            if actor not in self.actor_set:
                return ""
            u = self._unread_for_locked(actor)
            if self.minimal:
                count = sum(u.values())
                return f"[messages: {count} unread]" if count else ""
            parts = [f"{u[k]} unread {k}" for k in ("direct", "public", "channel") if u.get(k)]
            if not parts:
                return ""
            extra = f" ({len(self._channels)} active #channels)" if self._channels else ""
            return f"[messages: {', '.join(parts)}{extra}]"

    def minimal_call(self, actor: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """No persistent addresses. Each delivery uses only this call's recipients."""
        if not self.minimal or name not in ("send", "read"):
            return {"ok": False, "error": "Unknown tool"}
        if name == "read":
            if args:
                return {"ok": False, "error": "read takes no arguments"}
            page = self.read_messages(actor)
            if not page["ok"]:
                return page
            return {"ok": True, "messages": [_visible_post(m) for m in page["messages"]],
                    "remaining_unread": page["remaining_unread"],
                    "_message_ids": [m["id"] for m in page["messages"]]}
        if args.keys() != {"to", "body"} or not isinstance(args["to"], str):
            return {"ok": False, "error": "Expected send(to, body)"}
        target = args["to"].strip().lower()
        if target != "all" and any(part.strip() not in self._aliases for part in target.split(",")):
            return {"ok": False, "error": "Use comma-separated participant IDs or 'all' alone"}
        receipt = self.send_message(actor, target, args["body"])
        result = {"ok": receipt["ok"]}
        for key in ("error", "direct_exited"):
            if receipt.get(key):
                result[key] = receipt[key]
        if receipt["ok"]:
            result["_message_ids"] = receipt["ids"]
        return result

    def send_message(self, sender: str, to: Any, body: str, subject: str | None = None) -> dict[str, Any]:
        if sender not in self.actor_set:
            return {"ok": False, "error": f"Unknown sender {sender}"}
        tokens = [str(x).strip() for x in (to if isinstance(to, list) else (to.split(",") if isinstance(to, str) else [])) if str(x).strip()]
        if not tokens:
            return {"ok": False, "error": "Recipient `to` must be 'all', peer ID(s), or '#channel' name(s)."}
        if not isinstance(body, str) or not body.strip():
            return {"ok": False, "error": "Message `body` must be a non-empty string."}
        if len(body) > MAX_BODY_CHARS:
            return {"ok": False, "error": f"Nothing sent. Split the {len(body)} characters into messages "
                                          f"of at most {MAX_BODY_CHARS} characters each."}
        subj = str(subject).strip() if subject else None
        if subj and len(subj) > MAX_SUBJECT_CHARS:
            return {"ok": False, "error": f"Nothing sent. Subject limit is {MAX_SUBJECT_CHARS} characters."}
        # A JSON escape can decode to a lone surrogate. Validate before any
        # inbox, counter or receipt changes, including on partial deliveries.
        try:
            body_bytes = len(body.encode())
            if subj:
                subj.encode()
        except UnicodeEncodeError:
            return {"ok": False, "error": "Expected valid UTF-8 message text."}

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
        if self.minimal:
            # read() only returns unread peer messages. The sender's own
            # history never constitutes delivery, even under an alias.
            peers.discard(sender)
            if not want_pub and not peers:
                return {"ok": False, "error": "Address at least one other participant."}
        envelopes = ([("public", None, ["all"])] if want_pub else []) + [("channel", c, [c]) for c in chans]
        ids: list[str] = []
        with self._lock:
            if sender in self._exited:
                return {"ok": False, "error": "Sender has exited"}
            if self.minimal and want_pub and len(self.actor_set) == len(self._exited) + 1:
                return {"ok": False, "error": "No other active participants."}
            now_s, now_u = round(time.monotonic() - self._t0, 3), time.time()
            recipients = sorted(peers - self._exited)
            exited = sorted(peers & self._exited)
            if recipients:
                envelopes.append(("direct", None, recipients))
            if exited:
                # Retain failed addresses for the operator without publishing
                # a phantom message or exposing them to other recipients.
                self._receipts.append({"op": "direct_exited", "actor": sender, "t_s": now_s, "recipients": exited})
            for scope, ch, recs in envelopes:
                seq = len(self._messages) + 1
                mid = f"m{seq:06d}"
                entry = {"seq": seq, "id": mid, "t_s": now_s, "sender": sender, "scope": scope, **({"channel": ch} if ch else {}), "recipients": recs, **({"subject": subj} if subj else {}), "body": body}
                # Hidden global counters and timestamps must not affect a reader's page size.
                visible = _visible_post(entry) if self.minimal else entry
                msg = _Post(
                    seq, scope, ch, sender, entry, now_u,
                    {"id": mid, "seq": seq, "sender": sender, "scope": scope, "channel": ch},
                    frozenset(recs) if scope == "direct" else None,
                    len(json.dumps(visible, ensure_ascii=False)),
                )
                self._messages.append(msg)
                self._seen[sender].add(seq)
                ids.append(mid)
                if scope == "public":
                    self._public.append(msg)
                    self._seen_public[sender] += 1
                elif scope == "channel" and ch:
                    self._chan_msgs.append(msg)
                    self._by_chan.setdefault(ch, []).append(msg)
                    info = self._channels.setdefault(ch, {"name": ch, "created_by": sender, "created_s": now_s, "count": 0, "last_sender": sender, "last_s": now_s, "last_subject": subj})
                    info["count"] += 1
                    info["last_sender"], info["last_s"] = sender, now_s
                    if subj:
                        info["last_subject"] = subj
                    self._seen_chan_total[sender] += 1
                    self._seen_ch[sender][ch] = self._seen_ch[sender].get(ch, 0) + 1
                else:
                    self._direct[sender].append(msg)
                    for r in recs:
                        if r != sender:
                            self._direct[r].append(msg)
                            self._direct_unread[r] += 1
                self._receipts.append({"op": "send", "seq": seq, "id": mid, "t_s": now_s, "actor": sender, "scope": scope, "channel": ch, "recipients": recs, "bytes": body_bytes})
        return {"ok": bool(ids), "ids": ids, "posted": len(ids),
                **({"id": ids[0]} if ids else {"error": "All direct recipients have exited"}),
                # The sender's own copy is history, never an unread peer delivery.
                "direct_enqueued": [peer for peer in recipients if peer != sender], "direct_exited": exited,
                "body_truncated": False,
                "targets": [c or ",".join(r) for _, c, r in envelopes]}

    def read_messages(self, reader: str, *, unread_only: bool = True, scope: str = "all", limit: int = 30, after_seq: int | None = None) -> dict[str, Any]:
        if reader not in self.actor_set:
            return {"ok": False, "error": f"Unknown reader {reader}"}
        limit = max(1, min(100, int(limit or 30)))
        sc = (scope or "all").strip().lower()
        if sc == "channels":
            sc = "channel"
        elif sc in ("private", "dm", "dms"):
            sc = "direct"
        with self._lock:
            if reader in self._exited:
                return {"ok": False, "error": "Reader has exited"}
            seen, min_seq = self._seen[reader], (int(after_seq) if after_seq is not None else 0)
            unread = self._unread_for_locked(reader)
            if sc == "all":
                src, count = self._messages, sum(unread.values())
            elif sc in unread:
                src = {"direct": self._direct[reader], "public": self._public, "channel": self._chan_msgs}[sc]
                count = unread[sc]
            elif CHANNEL_RE.fullmatch(sc):
                ch_info = self._channels.get(sc)
                ch_unread = (ch_info["count"] - self._seen_ch[reader].get(sc, 0)) if ch_info else 0
                src, count = self._by_chan.get(sc, ()), ch_unread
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

            out, receipts, used = [], [], 0
            resume = start
            for idx in range(start, len(src)):
                if not scan_tail and (len(out) == matched or len(out) == limit):
                    break
                m = src[idx]
                if sc == "all" and m.scope == "direct" and reader != m.sender and reader not in m.recipient_set:
                    continue
                if unread_only and m.seq in seen:
                    continue
                if scan_tail:
                    matched += 1
                if len(out) >= limit or (out and used + m.length > self.max_read_chars):
                    if not scan_tail:
                        break
                    limit = len(out)
                    continue
                out.append(m.entry)
                receipts.append(m.receipt)
                used += m.length
                resume = idx + 1
                if m.seq not in seen:
                    seen.add(m.seq)
                    if m.scope == "public":
                        self._seen_public[reader] += 1
                    elif m.scope == "channel":
                        self._seen_chan_total[reader] += 1
                        if m.channel:
                            self._seen_ch[reader][m.channel] = self._seen_ch[reader].get(m.channel, 0) + 1
                    else:
                        self._direct_unread[reader] -= 1
            if unread_only and not scan_tail and src:
                positions[sc] = len(src) if len(out) == matched else resume
            now_s = round(time.monotonic() - self._t0, 3)
            self._receipts.append(
                {"op": "read", "t_s": now_s, "actor": reader, "scope": sc, "unread_only": unread_only, "messages": receipts}
                if out else {"op": "read_empty", "t_s": now_s, "actor": reader, "scope": sc, "unread_only": unread_only}
            )
            return {"ok": True, "messages": out, "returned": len(out), "remaining_unread": matched - len(out), "next_after_seq": out[-1]["seq"] if out else min_seq, "active_channels": sorted(self._channels)}

    def list_channels(self, actor: str) -> dict[str, Any]:
        with self._lock:
            frozen = self._frozen_unread_ch.get(actor)
            ch_seen = self._seen_ch.get(actor, {})
            rows = [
                {**c, "unread": (frozen.get(c["name"], 0) if frozen is not None
                                 else (c["count"] - ch_seen.get(c["name"], 0) if actor in self.actor_set else 0))}
                for c in sorted(self._channels.values(), key=lambda c: (-c["count"], c["name"]))
            ]
            return {"ok": True, "channels": rows, "exited": sorted(self._exited), "total_messages": len(self._messages)}

    def export(self) -> dict[str, Any]:
        with self._lock:
            msgs = [{**m.entry, "t_unix": m.t_unix, "channel": m.channel,
                     "subject": m.entry.get("subject"), "body_truncated": False}
                    for m in self._messages]
            return {"schema": "swarmorg-comms-v2", "messages": msgs, "channels": list(self._channels.values()), "receipts": list(self._receipts), "total_messages": len(msgs)}


def comms_tools(*, minimal=False) -> list[dict[str, Any]]:
    if minimal:
        return [
            {"name": "send",
             "description": (f"Send up to {MAX_BODY_CHARS} characters to comma-separated peer IDs or 'all' alone. "
                             "Recipients see the addresses. IDs are in /workspace/environment.txt."),
             "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "body": {"type": "string"}},
                            "required": ["to", "body"], "additionalProperties": False}},
            {"name": "read", "description": "Return unread messages oldest first and mark that page read.",
             "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
        ]
    return [
        {"name": "send_message",
         "description": f"Send up to {MAX_BODY_CHARS} characters to comma-separated peer IDs, "
                        "all, or public #topics. posted counts messages. direct_enqueued lists inboxes, "
                        "direct_exited lists unavailable recipients. Inbox placement does not confirm reading.",
         "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "body": {"type": "string"},
                                                        "subject": {"type": "string"}}, "required": ["to", "body"]}},
        {"name": "read_messages",
         "description": "Return messages immediately, oldest first, marking them read. Scope defaults to all "
                        "(public, channel, direct). Use #topic for one public topic. Defaults to 30 unread messages. "
                        "Set unread_only=false for history or pass next_after_seq as after_seq for the next page.",
         "parameters": {"type": "object", "properties": {"unread_only": {"type": "boolean"}, "scope": {"type": "string"},
                                                        "limit": {"type": "integer"}, "after_seq": {"type": "integer"}}}},
        {"name": "list_channels", "description": "List public #topics, unread counts and participants who have exited.", "parameters": {"type": "object", "properties": {}}},
    ]
