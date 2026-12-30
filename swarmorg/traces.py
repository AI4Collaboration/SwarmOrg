"""Private rollout evidence. Nothing in this module enters the agent conversation."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import os
import zlib

from swarmorg.telemetry import usage_counts


REASONING_FIELDS = ("reasoning_content", "reasoning", "reasoning_details", "reasoning_summary",
                    "thinking", "thinking_blocks")
_current = ContextVar("swarmorg_provider_attempts", default=None)


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_text(v) for v in value)
    if isinstance(value, dict):
        kind = str(value.get("type", "")).lower()
        if "encrypted" not in kind and "redacted" not in kind:
            for key in ("text", "summary", "thinking", "content"):
                if key in value and (part := _text(value[key])):
                    return part
    return ""


def reasoning_text(msg):
    """Select a readable representation once. Providers often mirror the same text in several fields."""
    for key in REASONING_FIELDS:
        if (value := _text(msg.get(key))).strip():
            return value
    return ""


def split_content(blocks):
    """Keep returned reasoning blocks out of visible assistant text."""
    visible, thinking = [], []
    for part in blocks:
        if isinstance(part, str):
            visible.append(part)
        elif isinstance(part, dict):
            if part.get("type") in ("text", "output_text") and isinstance(part.get("text"), str):
                visible.append(part["text"])
            elif part.get("type") in ("thinking", "reasoning", "reasoning_text", "redacted_thinking"):
                thinking.append(part)
    return visible, thinking


def reasoning_status(msg, text):
    if text:
        return "text"
    # Step usage can include an earlier, failed send. Only the delivered response counts here.
    provider = msg.get("_provider")
    usage = provider[-1].get("usage") if provider else msg.get("_usage")
    if usage_counts(usage)["reasoning_tokens"]:
        return "tokens_only"
    return "no_text"


@contextmanager
def capture():
    """Isolate concurrent actors, including overlapping cohorts with the same member IDs."""
    attempts = []
    token = _current.set(attempts)
    try:
        yield attempts
    finally:
        _current.reset(token)


def begin(protocol, body):
    attempts = _current.get()
    if attempts is None:
        return None
    # Record the settings actually sent on this attempt, including compatibility fallbacks.
    keys = ("model", "reasoning_effort", "reasoning", "thinking", "output_config", "max_tokens",
            "max_completion_tokens", "service_tier", "session_id", "cache_control", "plugins", "provider")
    row = {"protocol": protocol, "request": {k: body[k] for k in keys if k in body}}
    attempts.append(row)
    return row


def current():
    attempts = _current.get()
    return attempts[-1] if attempts else None


def response_headers(response):
    """Keep correlation IDs without saving authentication headers or cookies."""
    row = current()
    if row is not None:
        row["http_status"] = response.status_code
        row["http_version"] = response.http_version
        for name in ("x-request-id", "request-id", "ah-trace-id", "ah-thread-id"):
            if value := response.headers.get(name):
                row[name] = value


def chat_response(data):
    """Retain the original tool IDs, arguments and provider fields before tool normalization."""
    row = current()
    if row is None or not isinstance(data, dict):
        return
    row.pop("partial", None)
    for key in ("id", "model", "provider", "created", "service_tier", "system_fingerprint", "usage"):
        if key in data:
            row[key] = data[key]
    choices = data.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        choice = choices[0]
        for key in ("message", "finish_reason", "native_finish_reason", "logprobs"):
            if key in choice:
                row[key] = choice[key]


def assistant(msg, data, stamp, attempts):
    saved = dict(msg, _clock=stamp, _finish_reason=data["choices"][0].get("finish_reason"))
    if data.get("usage"):
        saved["_usage"] = data["usage"]
    if data.get("_timing"):
        saved["_timing"] = data["_timing"]
    if attempts:
        # Avoid storing an identical successful reply twice. Failed attempts remain self-contained.
        last = attempts[-1]
        if isinstance(last.get("message"), dict):
            last["message"] = {k: v for k, v in last["message"].items() if k not in msg or msg[k] != v}
        saved["_provider"] = attempts
    return saved


def tool(result):
    raw, reply, stamp = result
    ids = {"_message_ids": raw["_message_ids"]} if "_message_ids" in raw else {}
    return {**reply, "_clock": stamp, **ids}


class Transcript:
    """Write one gzip JSON array incrementally, off the event loop, in actor order."""

    def __init__(self, path, prompts):
        self.path = path
        self.partial = path.with_suffix(".gz.partial")
        self.pending = list(prompts)
        self.closed = False
        self.ready = asyncio.Event()
        self.ready.set()
        self.compressor = zlib.compressobj(1, wbits=31)
        self.digest = sha256()
        self.size = 0
        self.task = asyncio.create_task(self._drain())

    def append(self, message):
        self.pending.append(message)
        self.ready.set()

    def finish(self):
        self.closed = True
        self.ready.set()
        return self.task

    async def _drain(self):
        while True:
            await self.ready.wait()
            self.ready.clear()
            batch, self.pending = self.pending, []
            final = self.closed
            await asyncio.to_thread(self._write, batch, final)
            if final:
                return {"bytes": self.size, "sha256": self.digest.hexdigest()}

    def _write(self, batch, final):
        first = self.size == 0
        text = ",\n".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) for m in batch)
        text = ("[\n" if first else ",\n" if batch else "") + text + ("\n]\n" if final else "")
        chunk = self.compressor.compress(text.encode(errors="backslashreplace"))
        chunk += self.compressor.flush(zlib.Z_FINISH if final else zlib.Z_SYNC_FLUSH)
        # Reopen between batches so idle members never hold one file descriptor each.
        with self.partial.open("xb" if first else "ab") as f:
            f.write(chunk)
        self.size += len(chunk)
        self.digest.update(chunk)
        if final:
            os.link(self.partial, self.path)
            self.partial.unlink()
