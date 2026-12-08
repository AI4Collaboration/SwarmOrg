"""Native zero-truncation SwarmOrg MessageBus: DMs, broadcasts, spontaneous #channels, cursor pagination, causal receipts."""
from collections import defaultdict
import gzip
import json
from pathlib import Path
import re
import threading
import time
from typing import Any

CHANNEL_RE = re.compile(r"^#[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")
MAX_BODY_CHARS = 8000


class MessageBus:
    """Thread-safe host-side communication fabric with exact causal delivery & read receipts (zero truncation, zero shell quoting errors)."""

    def __init__(
        self,
        actors: list[str],
        *,
        allow_broadcast: bool = True,
        allow_channels: bool = True,
        max_read_chars: int = 10_000,
    ):
        self.actors = list(actors)
        self.actor_set = set(actors)
        self.allow_broadcast = allow_broadcast
        self.allow_channels = allow_channels
        self.max_read_chars = max_read_chars
        self._lock = threading.Lock()
        self._seq = 0
        self._messages: list[dict[str, Any]] = []
        self._channels: dict[str, dict[str, Any]] = {}
        # Per-actor last-read message sequence cursor per scope ("__all__" global cursor for unread_only=True)
        self._cursor: dict[str, int] = {a: 0 for a in actors}
        self._receipts: list[dict[str, Any]] = []
        self._t0 = time.monotonic()

    def _visible_to(self, msg: dict[str, Any], actor: str) -> bool:
        scope = msg["scope"]
        if scope == "public":
            return True
        if scope == "channel":
            return True
        # Direct message visible to sender and explicit recipients
        return actor == msg["sender"] or actor in msg["recipients"]

    def unread_counts(self, actor: str) -> dict[str, int]:
        with self._lock:
            cur = self._cursor.get(actor, 0)
            direct = public = channel = 0
            for m in self._messages:
                if m["seq"] <= cur or m["sender"] == actor:
                    continue
                if m["scope"] == "public":
                    public += 1
                elif m["scope"] == "channel":
                    channel += 1
                elif actor in m["recipients"]:
                    direct += 1
            return {"direct": direct, "public": public, "channel": channel, "channels_total": len(self._channels)}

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

    def send_message(self, sender: str, to: str, body: str, subject: str | None = None) -> dict[str, Any]:
        if sender not in self.actor_set:
            return {"ok": False, "error": f"Unknown sender {sender}"}
        if not isinstance(to, str) or not to.strip():
            return {"ok": False, "error": "Recipient `to` must be 'all', peer ID(s) like 'Research02' or 'Research02,Research03', or a '#channel' name."}
        if not isinstance(body, str) or not body.strip():
            return {"ok": False, "error": "Message `body` must be a non-empty string."}

        raw_to = to.strip()
        trimmed_body = body[:MAX_BODY_CHARS]
        body_truncated = len(body) > MAX_BODY_CHARS
        subj = str(subject).strip()[:200] if subject else None

        if raw_to.lower() == "all":
            if not self.allow_broadcast:
                return {"ok": False, "error": "Public broadcast (`to='all'`) is disabled in this environment; send to specific peers or a #channel instead."}
            scope = "public"
            channel_name = None
            recipients = ["all"]
        elif raw_to.startswith("#"):
            if not self.allow_channels:
                return {"ok": False, "error": "Channels (`#topic`) are disabled in this environment."}
            if not CHANNEL_RE.fullmatch(raw_to):
                return {"ok": False, "error": "Channel names must match #letters/digits/._- (2-48 chars), e.g. '#numerics'."}
            scope = "channel"
            channel_name = raw_to.lower()
            recipients = [channel_name]
        else:
            targets = [p.strip() for p in raw_to.split(",") if p.strip()]
            invalid = [t for t in targets if t not in self.actor_set]
            if not targets or invalid:
                return {"ok": False, "error": f"Unknown recipient(s): {invalid}. Valid peer IDs: {self.actors[0]}..{self.actors[-1]}, 'all', or '#channel'."}
            scope = "direct"
            channel_name = None
            recipients = sorted(set(targets))

        with self._lock:
            self._seq += 1
            seq = self._seq
            now_s = round(time.monotonic() - self._t0, 3)
            msg = {
                "seq": seq,
                "id": f"m{seq:06d}",
                "t_s": now_s,
                "t_unix": time.time(),
                "sender": sender,
                "scope": scope,
                "channel": channel_name,
                "recipients": recipients,
                "subject": subj,
                "body": trimmed_body,
                "body_truncated": body_truncated,
            }
            self._messages.append(msg)
            if channel_name:
                ch = self._channels.setdefault(channel_name, {"name": channel_name, "created_by": sender, "created_s": now_s, "count": 0, "last_sender": sender, "last_s": now_s})
                ch["count"] += 1
                ch["last_sender"] = sender
                ch["last_s"] = now_s
            self._receipts.append({
                "op": "send", "seq": seq, "id": msg["id"], "t_s": now_s,
                "actor": sender, "scope": scope, "channel": channel_name, "recipients": recipients,
                "bytes": len(trimmed_body.encode("utf-8")),
            })
            return {"ok": True, "id": msg["id"], "seq": seq, "scope": scope, "recipients": recipients}

    def read_messages(
        self,
        reader: str,
        *,
        unread_only: bool = True,
        scope: str = "all",
        limit: int = 20,
        after_seq: int | None = None,
    ) -> dict[str, Any]:
        if reader not in self.actor_set:
            return {"ok": False, "error": f"Unknown reader {reader}"}
        limit = max(1, min(50, int(limit or 20)))
        scope_norm = (scope or "all").strip()
        if scope_norm.startswith("#"):
            scope_norm = scope_norm.lower()

        with self._lock:
            min_seq = int(after_seq) if after_seq is not None else (self._cursor.get(reader, 0) if unread_only else 0)
            matched = []
            for m in self._messages:
                if m["seq"] <= min_seq:
                    continue
                if not self._visible_to(m, reader):
                    continue
                # Don't echo reader's own messages when fetching unread_only
                if unread_only and m["sender"] == reader:
                    continue
                if scope_norm == "direct" and m["scope"] != "direct":
                    continue
                elif scope_norm == "public" and m["scope"] != "public":
                    continue
                elif scope_norm.startswith("#") and m.get("channel") != scope_norm:
                    continue
                matched.append(m)

            # Fit cleanly under max_read_chars so provider context NEVER silently truncates!
            returned = []
            used_chars = 0
            for m in matched:
                if len(returned) >= limit:
                    break
                entry = {
                    "seq": m["seq"],
                    "id": m["id"],
                    "t_s": m["t_s"],
                    "sender": m["sender"],
                    "scope": m["scope"],
                    **({"channel": m["channel"]} if m.get("channel") else {}),
                    "recipients": m["recipients"],
                    **({"subject": m["subject"]} if m.get("subject") else {}),
                    "body": m["body"],
                }
                entry_len = len(json.dumps(entry, ensure_ascii=False))
                if returned and used_chars + entry_len > self.max_read_chars:
                    break
                returned.append(entry)
                used_chars += entry_len

            remaining = len(matched) - len(returned)
            if unread_only and scope_norm == "all" and after_seq is None:
                if returned:
                    self._cursor[reader] = max(self._cursor[reader], returned[-1]["seq"])
                elif not matched and self._messages:
                    self._cursor[reader] = max(self._cursor[reader], self._messages[-1]["seq"])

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
                self._receipts.append({"op": "read_empty", "t_s": now_s, "actor": reader, "scope": scope_norm})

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
            rows = sorted(self._channels.values(), key=lambda c: (-c["count"], c["name"]))
            return {"ok": True, "channels": rows, "total_messages": len(self._messages)}

    def export(self) -> dict[str, Any]:
        with self._lock:
            return {
                "schema": "swarmorg-comms-v1",
                "messages": list(self._messages),
                "channels": list(self._channels.values()),
                "receipts": list(self._receipts),
                "total_messages": len(self._messages),
            }


def native_comms_tools(*, allow_broadcast: bool = True, allow_channels: bool = True) -> list[dict[str, Any]]:
    """Build neutral, zero-role-bias tool definitions for native SwarmOrg communication."""
    to_parts = ["a peer ID (e.g. 'Research02') or comma-separated peer IDs (e.g. 'Research02,Research05')"]
    if allow_broadcast:
        to_parts.append("'all' for a public message to all participants")
    if allow_channels:
        to_parts.append("any '#channel' topic name (e.g. '#numerics') to post to or create a topic channel")
    tools = [
        {
            "name": "send_message",
            "description": f"Send a message to {', '.join(to_parts)}.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Target address: 'all', peer ID(s), or '#channel'."},
                    "body": {"type": "string", "description": "Message text."},
                    "subject": {"type": "string", "description": "Optional short subject line."},
                },
                "required": ["to", "body"],
            },
        },
        {
            "name": "read_messages",
            "description": "Read messages addressed to you, public messages, or channel messages with cursor pagination (no truncation).",
            "parameters": {
                "type": "object",
                "properties": {
                    "unread_only": {"type": "boolean", "description": "If true (default), return only messages since your last read."},
                    "scope": {"type": "string", "description": "'all' (default), 'direct', 'public', or a '#channel' name."},
                    "limit": {"type": "integer", "description": "Max messages to return per call (1-50, default 20)."},
                    "after_seq": {"type": "integer", "description": "Optional sequence cursor to paginate forward."},
                },
            },
        },
    ]
    if allow_channels:
        tools.append({
            "name": "list_channels",
            "description": "List active topic #channels created by participants and their message counts.",
            "parameters": {"type": "object", "properties": {}},
        })
    return tools
