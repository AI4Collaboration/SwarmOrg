"""Refined native zero-truncation SwarmOrg MessageBus: exact per-message read state, mixed multi-target sends, #channels, causal receipts."""
import json
import re
import threading
import time
from typing import Any

CHANNEL_RE = re.compile(r"^#[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")
MAX_BODY_CHARS = 8000


class MessageBus:
    """Thread-safe host-side communication fabric with exact per-message read tracking & mixed multi-target delivery."""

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
        # Exact set of message seqs already read by each actor (works identically across all/direct/public/channel/#topic!)
        self._seen_seqs: dict[str, set[int]] = {a: set() for a in actors}
        self._receipts: list[dict[str, Any]] = []
        self._t0 = time.monotonic()

    def _visible_to(self, msg: dict[str, Any], actor: str) -> bool:
        scope = msg["scope"]
        if scope in ("public", "channel"):
            return True
        return actor == msg["sender"] or actor in msg["recipients"]

    def unread_counts(self, actor: str) -> dict[str, int]:
        with self._lock:
            seen = self._seen_seqs.get(actor, set())
            direct = public = channel = 0
            for m in self._messages:
                if m["seq"] in seen or m["sender"] == actor:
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

    def send_message(self, sender: str, to: Any, body: str, subject: str | None = None) -> dict[str, Any]:
        if sender not in self.actor_set:
            return {"ok": False, "error": f"Unknown sender {sender}"}
        # Accept either comma-separated string or list of target strings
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
            elif tok in self.actor_set:
                if tok not in direct_peers:
                    direct_peers.append(tok)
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
        subj = str(subject).strip()[:200] if subject else None

        # Deliver cleanly as distinct scoped envelopes when mixed targets are specified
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
            for scope, ch_name, recipients in envelopes:
                self._seq += 1
                seq = self._seq
                mid = f"m{seq:06d}"
                msg = {
                    "seq": seq,
                    "id": mid,
                    "t_s": now_s,
                    "t_unix": time.time(),
                    "sender": sender,
                    "scope": scope,
                    "channel": ch_name,
                    "recipients": recipients,
                    "subject": subj,
                    "body": trimmed_body,
                    "body_truncated": body_truncated,
                }
                self._messages.append(msg)
                self._seen_seqs[sender].add(seq)
                created_ids.append(mid)
                if ch_name:
                    ch_obj = self._channels.setdefault(ch_name, {
                        "name": ch_name, "created_by": sender, "created_s": now_s,
                        "count": 0, "last_sender": sender, "last_s": now_s, "last_subject": subj,
                    })
                    ch_obj["count"] += 1
                    ch_obj["last_sender"] = sender
                    ch_obj["last_s"] = now_s
                    if subj:
                        ch_obj["last_subject"] = subj
                self._receipts.append({
                    "op": "send", "seq": seq, "id": mid, "t_s": now_s,
                    "actor": sender, "scope": scope, "channel": ch_name, "recipients": recipients,
                    "bytes": len(trimmed_body.encode("utf-8")),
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
        limit: int = 20,
        after_seq: int | None = None,
    ) -> dict[str, Any]:
        if reader not in self.actor_set:
            return {"ok": False, "error": f"Unknown reader {reader}"}
        limit = max(1, min(50, int(limit or 20)))
        scope_norm = (scope or "all").strip()
        if scope_norm.startswith("#"):
            scope_norm = scope_norm.lower()
        else:
            scope_norm = scope_norm.lower()

        with self._lock:
            seen = self._seen_seqs[reader]
            min_seq = int(after_seq) if after_seq is not None else 0
            matched = []
            for m in self._messages:
                if after_seq is not None and m["seq"] <= min_seq:
                    continue
                if not self._visible_to(m, reader):
                    continue
                if unread_only and (m["seq"] in seen or m["sender"] == reader):
                    continue
                if scope_norm == "direct" and m["scope"] != "direct":
                    continue
                elif scope_norm == "public" and m["scope"] != "public":
                    continue
                elif scope_norm in ("channel", "channels") and m["scope"] != "channel":
                    continue
                elif scope_norm.startswith("#") and m.get("channel") != scope_norm:
                    continue
                matched.append(m)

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

            # Mark EVERY returned message as read for this actor regardless of scope!
            for entry in returned:
                seen.add(entry["seq"])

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
            seen = self._seen_seqs.get(actor, set())
            unread_by_ch: dict[str, int] = {}
            for m in self._messages:
                ch = m.get("channel")
                if ch and m["seq"] not in seen and m["sender"] != actor:
                    unread_by_ch[ch] = unread_by_ch.get(ch, 0) + 1
            rows = [
                {**c, "unread": unread_by_ch.get(c["name"], 0)}
                for c in sorted(self._channels.values(), key=lambda c: (-c["count"], c["name"]))
            ]
            return {"ok": True, "channels": rows, "total_messages": len(self._messages)}

    def export(self) -> dict[str, Any]:
        with self._lock:
            return {
                "schema": "swarmorg-comms-v2",
                "messages": list(self._messages),
                "channels": list(self._channels.values()),
                "receipts": list(self._receipts),
                "total_messages": len(self._messages),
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
                    "limit": {"type": "integer", "description": "Max messages to return per call (1-50, default 20)."},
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
