"""Refined native zero-truncation SwarmOrg MessageBus: O(1) unread badges, indexed scopes, exact per-message read state, mixed multi-target sends, #channels."""
import json
import re
import threading
import time
from typing import Any

CHANNEL_RE = re.compile(r"^#[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")
MAX_BODY_CHARS = 8000


class MessageBus:
    """Thread-safe host-side communication fabric with O(1) unread tracking, scope indices & exact per-message read state."""

    def __init__(
        self,
        actors: list[str],
        *,
        allow_broadcast: bool = True,
        allow_channels: bool = True,
        max_read_chars: int = 24_000,
    ):
        self.actors = list(actors)
        self.actor_set = set(actors)
        # Map case-insensitive canonical names and common shorthands (e.g. 'R24', 'r02', 'research24') -> 'Research24'
        self._actor_aliases: dict[str, str] = {}
        for a in actors:
            self._actor_aliases[a.lower()] = a
            m = re.fullmatch(r"Research0*(\d+)", a, re.I)
            if m:
                num = int(m.group(1))
                self._actor_aliases[f"r{num}"] = a
                self._actor_aliases[f"r{num:02d}"] = a
                self._actor_aliases[f"research{num}"] = a
                self._actor_aliases[f"research{num:02d}"] = a
        self.allow_broadcast = allow_broadcast
        self.allow_channels = allow_channels
        self.max_read_chars = max_read_chars
        self._lock = threading.Lock()
        self._seq = 0
        self._messages: list[dict[str, Any]] = []
        self._public_msgs: list[dict[str, Any]] = []
        self._channel_msgs: list[dict[str, Any]] = []
        self._by_channel: dict[str, list[dict[str, Any]]] = {}
        self._direct_by_actor: dict[str, list[dict[str, Any]]] = {a: [] for a in actors}
        self._channels: dict[str, dict[str, Any]] = {}
        # Exact set of message seqs already read by each actor + O(1) unread counters
        self._seen_seqs: dict[str, set[int]] = {a: set() for a in actors}
        self._unread_direct: dict[str, int] = {a: 0 for a in actors}
        self._unread_public: dict[str, int] = {a: 0 for a in actors}
        self._unread_channel: dict[str, int] = {a: 0 for a in actors}
        self._unread_by_channel: dict[str, dict[str, int]] = {a: {} for a in actors}
        self._receipts: list[dict[str, Any]] = []
        self._t0 = time.monotonic()

    @property
    def total_messages(self) -> int:
        return self._seq

    def _visible_to(self, msg: dict[str, Any], actor: str) -> bool:
        scope = msg["scope"]
        if scope in ("public", "channel"):
            return True
        return actor == msg["sender"] or actor in msg["recipients"]

    def unread_counts(self, actor: str) -> dict[str, int]:
        with self._lock:
            return {
                "direct": self._unread_direct.get(actor, 0),
                "public": self._unread_public.get(actor, 0),
                "channel": self._unread_channel.get(actor, 0),
                "channels_total": len(self._channels),
            }

    def unread_badge(self, actor: str) -> str:
        c = self.unread_counts(actor)
        parts = []
        if c["direct"]:
            parts.append(f"{c['direct']} unread direct")
        if c["public"]:
            parts.append(f"{c['public']} unread public")
        if c["channel"]:
            parts.append(f"{c['channel']} unread channel")
        if not parts:
            return ""
        extra = f" ({c['channels_total']} active #channels)" if c["channels_total"] else ""
        return f"[messages: {', '.join(parts)}{extra}]"

    def send_message(self, sender: str, to: Any, body: str, subject: str | None = None) -> dict[str, Any]:
        if sender not in self.actor_set:
            return {"ok": False, "error": f"Unknown sender {sender}"}
        if isinstance(to, list):
            tokens = [str(x).strip() for x in to if str(x).strip()]
        elif isinstance(to, str):
            tokens = [p.strip() for p in to.split(",") if p.strip()]
        else:
            tokens = []
        if not tokens:
            return {"ok": False, "error": "Recipient `to` must be 'all', peer ID(s) like 'Research02', or '#channel' name(s)."}
        if not isinstance(body, str) or not body.strip():
            return {"ok": False, "error": "Message `body` must be a non-empty string."}

        want_public = False
        channels: list[str] = []
        direct_peers: list[str] = []
        invalid: list[str] = []
        for tok in tokens:
            if tok.lower() == "all":
                want_public = True
            elif tok.startswith("#"):
                if not CHANNEL_RE.fullmatch(tok):
                    invalid.append(tok)
                else:
                    ch = tok.lower()
                    if ch not in channels:
                        channels.append(ch)
            elif tok.lower() in self._actor_aliases:
                canon = self._actor_aliases[tok.lower()]
                if canon not in direct_peers:
                    direct_peers.append(canon)
            else:
                invalid.append(tok)

        if invalid:
            return {"ok": False, "error": f"Invalid target(s): {invalid}. Use 'all', peer IDs ({self.actors[0]}..{self.actors[-1]}), or '#channel' names."}
        if want_public and not self.allow_broadcast:
            return {"ok": False, "error": "Public broadcast (`all`) is disabled in this environment; send to specific peers or a #channel instead."}
        if channels and not self.allow_channels:
            return {"ok": False, "error": "Topic #channels are disabled in this environment."}

        trimmed_body = body[:MAX_BODY_CHARS]
        body_truncated = len(body) > MAX_BODY_CHARS
        body_bytes = len(trimmed_body.encode("utf-8"))
        subj = str(subject).strip()[:200] if subject else None

        envelopes: list[tuple[str, str | None, list[str]]] = []
        if want_public:
            envelopes.append(("public", None, ["all"]))
        for ch in channels:
            envelopes.append(("channel", ch, [ch]))
        if direct_peers:
            envelopes.append(("direct", None, sorted(direct_peers)))

        created_ids: list[str] = []
        with self._lock:
            now_s = round(time.monotonic() - self._t0, 3)
            now_unix = time.time()
            for scope, ch_name, recipients in envelopes:
                self._seq += 1
                seq = self._seq
                mid = f"m{seq:06d}"
                entry = {
                    "seq": seq,
                    "id": mid,
                    "t_s": now_s,
                    "sender": sender,
                    "scope": scope,
                    **({"channel": ch_name} if ch_name else {}),
                    "recipients": recipients,
                    **({"subject": subj} if subj else {}),
                    "body": trimmed_body,
                }
                entry_len = len(json.dumps(entry, ensure_ascii=False))
                msg = {
                    "seq": seq,
                    "id": mid,
                    "t_s": now_s,
                    "t_unix": now_unix,
                    "sender": sender,
                    "scope": scope,
                    "channel": ch_name,
                    "recipients": recipients,
                    "subject": subj,
                    "body": trimmed_body,
                    "body_truncated": body_truncated,
                    "_entry": entry,
                    "_entry_len": entry_len,
                }
                self._messages.append(msg)
                self._seen_seqs[sender].add(seq)
                created_ids.append(mid)

                if scope == "public":
                    self._public_msgs.append(msg)
                    for a in self.actors:
                        if a != sender:
                            self._unread_public[a] += 1
                elif scope == "channel" and ch_name is not None:
                    self._channel_msgs.append(msg)
                    self._by_channel.setdefault(ch_name, []).append(msg)
                    ch_obj = self._channels.setdefault(ch_name, {
                        "name": ch_name, "created_by": sender, "created_s": now_s,
                        "count": 0, "last_sender": sender, "last_s": now_s, "last_subject": subj,
                    })
                    ch_obj["count"] += 1
                    ch_obj["last_sender"] = sender
                    ch_obj["last_s"] = now_s
                    if subj:
                        ch_obj["last_subject"] = subj
                    for a in self.actors:
                        if a != sender:
                            self._unread_channel[a] += 1
                            by_ch = self._unread_by_channel[a]
                            by_ch[ch_name] = by_ch.get(ch_name, 0) + 1
                else:
                    # Direct message: index under sender + unique recipients
                    indexed = set(recipients)
                    indexed.add(sender)
                    for a in indexed:
                        self._direct_by_actor[a].append(msg)
                    for r in recipients:
                        if r != sender:
                            self._unread_direct[r] += 1

                self._receipts.append({
                    "op": "send", "seq": seq, "id": mid, "t_s": now_s,
                    "actor": sender, "scope": scope, "channel": ch_name, "recipients": recipients,
                    "bytes": body_bytes,
                })
        return {
            "ok": True,
            "id": created_ids[0],
            "ids": created_ids,
            "delivered": len(created_ids),
            "targets": [ch or ",".join(recs) for _, ch, recs in envelopes],
        }

    def read_messages(
        self,
        reader: str,
        *,
        unread_only: bool = True,
        scope: str = "all",
        limit: int = 30,
        after_seq: int | None = None,
    ) -> dict[str, Any]:
        if reader not in self.actor_set:
            return {"ok": False, "error": f"Unknown reader {reader}"}
        limit = max(1, min(100, int(limit or 30)))
        scope_norm = (scope or "all").strip().lower()

        with self._lock:
            seen = self._seen_seqs[reader]
            min_seq = int(after_seq) if after_seq is not None else 0

            if scope_norm == "direct":
                source = self._direct_by_actor[reader]
            elif scope_norm == "public":
                source = self._public_msgs
            elif scope_norm in ("channel", "channels"):
                source = self._channel_msgs
            elif scope_norm.startswith("#"):
                source = self._by_channel.get(scope_norm, ())
            else:
                source = self._messages

            matched = []
            need_vis_check = scope_norm == "all"
            for m in source:
                if after_seq is not None and m["seq"] <= min_seq:
                    continue
                if need_vis_check and not self._visible_to(m, reader):
                    continue
                if unread_only and (m["seq"] in seen or m["sender"] == reader):
                    continue
                matched.append(m)

            returned = []
            newly_read: list[dict[str, Any]] = []
            used_chars = 0
            for m in matched:
                if len(returned) >= limit:
                    break
                entry_len = m["_entry_len"]
                if returned and used_chars + entry_len > self.max_read_chars:
                    break
                returned.append(m["_entry"])
                newly_read.append(m)
                used_chars += entry_len

            # Mark every returned message as read and decrement O(1) unread counters cleanly
            by_ch = self._unread_by_channel[reader]
            for m in newly_read:
                seq = m["seq"]
                if seq not in seen:
                    seen.add(seq)
                    if m["sender"] != reader:
                        sc = m["scope"]
                        if sc == "public":
                            self._unread_public[reader] = max(0, self._unread_public[reader] - 1)
                        elif sc == "channel":
                            self._unread_channel[reader] = max(0, self._unread_channel[reader] - 1)
                            ch = m["channel"]
                            if ch in by_ch:
                                nv = by_ch[ch] - 1
                                if nv <= 0:
                                    del by_ch[ch]
                                else:
                                    by_ch[ch] = nv
                        elif reader in m["recipients"]:
                            self._unread_direct[reader] = max(0, self._unread_direct[reader] - 1)

            remaining = len(matched) - len(returned)
            now_s = round(time.monotonic() - self._t0, 3)
            if returned:
                self._receipts.append({
                    "op": "read",
                    "t_s": now_s,
                    "actor": reader,
                    "scope": scope_norm,
                    "unread_only": unread_only,
                    "messages": [{"id": x["id"], "seq": x["seq"], "sender": x["sender"], "scope": x["scope"], "channel": x.get("channel")} for x in returned],
                })
            else:
                self._receipts.append({"op": "read_empty", "t_s": now_s, "actor": reader, "scope": scope_norm, "unread_only": unread_only})

            return {
                "ok": True,
                "messages": returned,
                "returned": len(returned),
                "remaining_unread": remaining,
                "next_after_seq": returned[-1]["seq"] if returned else min_seq,
                "active_channels": sorted(self._channels.keys()),
            }

    def list_channels(self, actor: str) -> dict[str, Any]:
        with self._lock:
            unread_by_ch = self._unread_by_channel.get(actor, {})
            rows = [
                {**c, "unread": unread_by_ch.get(c["name"], 0)}
                for c in sorted(self._channels.values(), key=lambda c: (-c["count"], c["name"]))
            ]
            return {"ok": True, "channels": rows, "total_messages": len(self._messages)}

    def export(self) -> dict[str, Any]:
        with self._lock:
            clean_msgs = [{k: v for k, v in m.items() if not k.startswith("_")} for m in self._messages]
            return {
                "schema": "swarmorg-comms-v2",
                "messages": clean_msgs,
                "channels": list(self._channels.values()),
                "receipts": list(self._receipts),
                "total_messages": len(clean_msgs),
            }


def native_comms_tools(*, allow_broadcast: bool = True, allow_channels: bool = True) -> list[dict[str, Any]]:
    """Build neutral, zero-role-bias tool definitions for native SwarmOrg communication."""
    to_parts = ["one or more peer IDs (e.g. 'Research02' or 'Research02,Research05')"]
    if allow_broadcast:
        to_parts.append("'all' for a public message")
    if allow_channels:
        to_parts.append("one or more '#channel' topic names (e.g. '#numerics')")
    tools = [
        {
            "name": "send_message",
            "description": f"Send a message to {', '.join(to_parts)}. Comma-separated combinations are supported.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Target address(es): 'all', peer ID(s), '#channel'(s), or comma-separated combinations."},
                    "body": {"type": "string", "description": "Message text."},
                    "subject": {"type": "string", "description": "Optional short subject line."},
                },
                "required": ["to", "body"],
            },
        },
        {
            "name": "read_messages",
            "description": "Read unread or historical messages with automatic per-message read tracking and pagination (never truncated).",
            "parameters": {
                "type": "object",
                "properties": {
                    "unread_only": {"type": "boolean", "description": "If true (default), return only messages you have not yet read."},
                    "scope": {"type": "string", "description": "'all' (default), 'direct', 'public', 'channel', or a specific '#channel' name."},
                    "limit": {"type": "integer", "description": "Max messages to return per call (1-100, default 30)."},
                    "after_seq": {"type": "integer", "description": "Optional sequence cursor to paginate forward."},
                },
            },
        },
    ]
    if allow_channels:
        tools.append({
            "name": "list_channels",
            "description": "List active topic #channels created by participants, with message and unread counts.",
            "parameters": {"type": "object", "properties": {}},
        })
    return tools
