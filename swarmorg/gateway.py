"""Hardened single shared async HTTP/2 keep-alive OpenRouter gateway: chunked + keep-alive local server, header-adaptive TPM pacing, 15x 429 retry."""
import asyncio
from collections import deque
from copy import deepcopy
import gzip
import importlib.util
import json
from pathlib import Path
import random
import re
import secrets
import time
import uuid
from typing import Any

import httpx

RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531)))
NON_RETRYABLE_CODES = frozenset({400, 401, 402, 403, 404, 422})
AUTH_FATAL_CODES = frozenset({401, 402, 403})
BYOK_STRIP_STRICT_PREFIXES = ("deepseek/", "z-ai/", "moonshotai/", "nvidia/")
_RESET_RE = re.compile(r"(?:(\d+)m)?(\d+(?:\.\d+)?)s")
_HAS_H2 = importlib.util.find_spec("h2") is not None


class FatalProviderError(RuntimeError):
    """Non-recoverable auth/billing error (401/402/403) that should halt the cohort."""


class ContextLengthError(RuntimeError):
    """Provider rejected request because a single actor exceeded the context limit."""


def _parse_reset_seconds(val: str | None) -> float | None:
    if not val:
        return None
    val = val.strip()
    try:
        return float(val)
    except ValueError:
        pass
    m = _RESET_RE.fullmatch(val)
    if m:
        mins = float(m.group(1) or 0)
        secs = float(m.group(2) or 0)
        return mins * 60.0 + secs
    return None


def _strip_schema_keywords(obj: Any, *, strip_strict: bool = False) -> Any:
    if isinstance(obj, dict):
        drop = {"uniqueItems", "strict"} if strip_strict else {"uniqueItems"}
        return {k: _strip_schema_keywords(v, strip_strict=strip_strict) for k, v in obj.items() if k not in drop}
    if isinstance(obj, list):
        return [_strip_schema_keywords(x, strip_strict=strip_strict) for x in obj]
    return obj


def _text_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "\n".join(item.get("text", "") for item in content if isinstance(item, dict) and "text" in item)


def _prune_messages_to_budget(messages: list[dict[str, Any]], max_context_tokens: int) -> tuple[list[dict[str, Any]], int]:
    """Keep system + opening prompt and the newest whole assistant/tool exchanges fitting within max_context_tokens (~4 chars/tok)."""
    if max_context_tokens <= 0 or len(messages) <= 3:
        return messages, 0
    # Reserve headroom for tool schemas & output tokens
    char_budget = max(8000, int(max_context_tokens * 3.6))
    est = lambda ms: sum(len(json.dumps(m, ensure_ascii=False, separators=(",", ":"))) for m in ms)
    if est(messages) <= char_budget:
        return messages, 0
    # Preserve leading system + first user message
    head_end = 0
    while head_end < len(messages) and messages[head_end].get("role") == "system":
        head_end += 1
    if head_end < len(messages) and messages[head_end].get("role") == "user":
        head_end += 1
    head = messages[:head_end]
    tail = messages[head_end:]
    # Group tail into atomic turns starting at each assistant (or standalone user) message so tool_calls stay paired with tool outputs
    groups: list[list[dict[str, Any]]] = []
    for m in tail:
        role = m.get("role")
        if role == "tool" and groups:
            groups[-1].append(m)
        else:
            groups.append([m])
    kept_groups: list[list[dict[str, Any]]] = []
    used = est(head) + 256
    for grp in reversed(groups):
        g_sz = est(grp)
        if kept_groups and used + g_sz > char_budget:
            break
        kept_groups.append(grp)
        used += g_sz
    kept_groups.reverse()
    dropped = len(groups) - len(kept_groups)
    if dropped <= 0:
        return messages, 0
    notice = {"role": "user", "content": f"[{dropped} earlier turn(s) omitted due to the {max_context_tokens:,}-token context window.]"}
    pruned = head + [notice] + [m for g in kept_groups for m in g]
    return pruned, dropped


def _responses_to_chat(body: dict[str, Any], served_model: str, cache: dict[str, dict], *, max_context_tokens: int = 0) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    if body.get("instructions"):
        messages.append({"role": "system", "content": _text_content(body["instructions"])})

    def _append(role: str, content: Any = "", calls: list | None = None) -> None:
        row: dict[str, Any] = {"role": role, "content": content}
        if calls:
            row["tool_calls"] = calls
            orig = cache.get(calls[0]["id"], {})
            for k, v in orig.items():
                if k not in ("role", "content", "tool_calls") and v is not None:
                    row[k] = deepcopy(v)
        messages.append(row)

    items = body.get("input", [])
    if isinstance(items, str):
        items = [{"type": "message", "role": "user", "content": items}]
    for item in items:
        kind = item.get("type", "message")
        if kind == "message":
            _append(item["role"], _text_content(item.get("content")))
        elif kind == "function_call":
            call = {
                "id": item["call_id"],
                "type": "function",
                "function": {"name": item["name"], "arguments": item["arguments"]},
            }
            if messages and messages[-1]["role"] == "assistant" and messages[-1].get("tool_calls"):
                messages[-1]["tool_calls"].append(call)
            else:
                _append("assistant", None, [call])
        elif kind == "function_call_output":
            messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": _text_content(item["output"])})

    if max_context_tokens > 0:
        messages, _ = _prune_messages_to_budget(messages, max_context_tokens)
    req: dict[str, Any] = {"model": served_model, "messages": messages, "stream": False}
    tools = []
    for t in body.get("tools", []):
        if t.get("type") == "function":
            tools.append({"type": "function", "function": {k: t[k] for k in ("name", "description", "parameters", "strict") if k in t}})
    if tools:
        strip_strict = served_model.lower().startswith(BYOK_STRIP_STRICT_PREFIXES)
        req["tools"] = _strip_schema_keywords(tools, strip_strict=strip_strict)
    if body.get("max_output_tokens"):
        req["max_tokens"] = body["max_output_tokens"]
    effort = (body.get("reasoning") or {}).get("effort")
    if effort:
        req["reasoning_effort"] = effort
        req["reasoning"] = {"effort": effort, "summary": "auto"}
    return req


def _chat_to_responses_sse(data: dict[str, Any], model_name: str, cache: dict[str, dict]) -> bytes:
    choice = data["choices"][0]
    msg = choice["message"]
    # Cache only non-standard provider metadata fields (e.g. reasoning_details), never full message text/tool_calls
    extra_meta = {k: deepcopy(v) for k, v in msg.items() if k not in ("role", "content", "tool_calls") and v is not None}
    output = []
    for call in msg.get("tool_calls") or []:
        cid = call["id"]
        if extra_meta:
            cache[cid] = extra_meta
        output.append({
            "type": "function_call",
            "id": "fc_" + uuid.uuid4().hex[:16],
            "call_id": cid,
            "name": call["function"]["name"],
            "arguments": call["function"]["arguments"],
            "status": "completed",
        })
    text = msg.get("content") or ""
    if text:
        output.append({
            "type": "message",
            "id": "msg_" + uuid.uuid4().hex[:16],
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        })
    usage = data.get("usage") or {}
    in_tok = int(usage.get("prompt_tokens") or 0)
    out_tok = int(usage.get("completion_tokens") or 0)
    tot_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
    resp = {
        "id": data.get("id") or ("resp_" + uuid.uuid4().hex[:16]),
        "object": "response",
        "status": "completed",
        "model": model_name,
        "output": output,
        "usage": {"input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": tot_tok},
    }
    events = [{"type": "response.created", "response": {**resp, "status": "in_progress", "output": []}}]
    for idx, item in enumerate(output):
        events.append({"type": "response.output_item.added", "output_index": idx, "item": item})
        events.append({"type": "response.output_item.done", "output_index": idx, "item": item})
    events.append({"type": "response.completed", "response": resp})
    return b"".join(f"event: {ev['type']}\ndata: {json.dumps(ev, separators=(',', ':'))}\n\n".encode("utf-8") for ev in events)


async def _read_chunked_body(reader: asyncio.StreamReader) -> bytes:
    """Decode RFC 9112 Transfer-Encoding: chunked request bodies safely."""
    out = bytearray()
    while True:
        size_line = await reader.readline()
        if not size_line:
            break
        size_hex = size_line.split(b";", 1)[0].strip()
        if not size_hex:
            continue
        n = int(size_hex, 16)
        if n == 0:
            # Consume trailing headers / final CRLF
            while True:
                trailer = await reader.readline()
                if trailer in (b"", b"\r\n", b"\n"):
                    break
            break
        out.extend(await reader.readexactly(n))
        crlf = await reader.readexactly(2)
        if crlf != b"\r\n":
            break
    return bytes(out)


class SharedGateway:
    """One shared async keep-alive / HTTP2 gateway with chunked keep-alive local server & adaptive TPM pacing."""

    def __init__(
        self,
        *,
        api_base: str,
        api_key: str,
        model_id: str,
        tpm_limit: int = 9_000_000,
        max_inflight: int = 128,
        max_retries: int = 15,
        retry_backoff: float = 1.5,
        request_timeout: float = 300.0,
        keepalive_connections: int = 256,
        http2: bool = True,
        adaptive_header_pacing: bool = True,
        context_window: int = 1_000_000,
        max_context_tokens: int = 0,
        max_run_cost_usd: float = 0.0,
        log_dir: Path | None = None,
    ):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model_id = model_id
        self.tpm_limit = max(0, int(tpm_limit))
        self.max_retries = max(1, int(max_retries))
        self.retry_backoff = float(retry_backoff)
        self.adaptive_header_pacing = adaptive_header_pacing
        self.context_window = max(4096, int(context_window))
        self.max_context_tokens = max(0, int(max_context_tokens))
        self.max_run_cost_usd = max(0.0, float(max_run_cost_usd))
        self.log_dir = log_dir
        if self.log_dir:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        self.token = secrets.token_urlsafe(24)
        self._sem = asyncio.Semaphore(max(1, int(max_inflight)))
        self._token_window: deque[tuple[float, int]] = deque()
        self._window_tokens = 0
        self._inflight_est_tokens = 0
        self._cooldown_until = 0.0
        self._caches: dict[str, dict[str, dict]] = {}
        self._log_handles: dict[tuple[str, str], gzip.GzipFile] = {}
        self._cohort_log_dirs: dict[str, Path] = {}
        self._cohort_stats: dict[str, dict[str, Any]] = {}
        # Auto-learned provider parameter quirks (adapts seamlessly to any OpenAI-compatible API: vLLM, SGLang, OpenAI, LiteLLM, OpenRouter)
        self._is_openrouter = "openrouter.ai" in self.api_base.lower()
        self._drop_reasoning = not self._is_openrouter
        self._drop_reasoning_effort = False
        self._use_max_completion_tokens = False
        if self.log_dir:
            self._cohort_log_dirs["default"] = self.log_dir
        self._client = httpx.AsyncClient(
            http2=bool(http2 and _HAS_H2),
            timeout=httpx.Timeout(request_timeout, connect=30.0),
            limits=httpx.Limits(max_connections=keepalive_connections, max_keepalive_connections=keepalive_connections, keepalive_expiry=60.0),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "SwarmOrg-Gateway/0.3",
            },
        )
        self._server: asyncio.AbstractServer | None = None
        self._active_writers: set[asyncio.StreamWriter] = set()
        self.base_url = ""
        self.stats: dict[str, Any] = {"requests": 0, "retries": 0, "rate_limits": 0, "tokens": 0, "cached_tokens": 0, "cost_usd": 0.0}

    def register_cohort(self, cohort_tag: str, log_dir: Path | None = None) -> None:
        self._cohort_stats[cohort_tag] = {"requests": 0, "retries": 0, "rate_limits": 0, "tokens": 0, "cached_tokens": 0, "cost_usd": 0.0}
        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            self._cohort_log_dirs[cohort_tag] = log_dir

    def cohort_stats(self, cohort_tag: str) -> dict[str, Any]:
        st = dict(self._cohort_stats.get(cohort_tag, self.stats))
        st["cost_usd"] = round(float(st.get("cost_usd", 0.0)), 6)
        return st

    def release_cohort(self, cohort_tag: str) -> None:
        self._cohort_log_dirs.pop(cohort_tag, None)
        self._cohort_stats.pop(cohort_tag, None)
        for key in [k for k in self._log_handles if k[0] == cohort_tag]:
            fh = self._log_handles.pop(key, None)
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass
        prefix = f"{cohort_tag}:"
        for ck in [k for k in self._caches if k.startswith(prefix)]:
            self._caches.pop(ck, None)

    def _bump_stat(self, cohort_tag: str, field: str, delta: int | float = 1) -> None:
        self.stats[field] += delta
        cs = self._cohort_stats.get(cohort_tag)
        if cs is not None:
            cs[field] += delta

    def _log_actor(self, cohort_tag: str, actor: str, record: dict[str, Any]) -> None:
        ldir = self._cohort_log_dirs.get(cohort_tag) or self.log_dir
        if not ldir:
            return
        key = (cohort_tag, actor)
        fh = self._log_handles.get(key)
        if fh is None:
            fh = gzip.open(ldir / f"{actor}.jsonl.gz", "wt", compresslevel=1, encoding="utf-8")
            self._log_handles[key] = fh
        fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")

    async def _pace(self, est_tokens: int = 0) -> None:
        while True:
            now = time.monotonic()
            if self._cooldown_until > now:
                await asyncio.sleep(min(self._cooldown_until - now + random.uniform(0.05, 0.35), 10.0))
                continue
            if self.tpm_limit > 0:
                while self._token_window and now - self._token_window[0][0] >= 60.0:
                    _, old_tok = self._token_window.popleft()
                    self._window_tokens = max(0, self._window_tokens - old_tok)
                # O(1) predictive budget: include currently inflight estimated tokens so 100 agents don't burst into 429!
                if self._window_tokens + self._inflight_est_tokens + est_tokens >= self.tpm_limit and (self._token_window or self._inflight_est_tokens > 0):
                    wait_s = max(0.25, min(3.0, (60.05 - (now - self._token_window[0][0])) if self._token_window else 1.0))
                    await asyncio.sleep(wait_s)
                    continue
            return

    def _note_headers(self, headers: httpx.Headers) -> None:
        if not self.adaptive_header_pacing:
            return
        rem = headers.get("x-ratelimit-remaining-tokens")
        lim = headers.get("x-ratelimit-limit-tokens")
        if rem is not None and lim is not None:
            try:
                rem_f, lim_f = float(rem), float(lim)
                if lim_f > 0 and rem_f < max(lim_f * 0.20, self._inflight_est_tokens * 1.2):
                    reset_s = _parse_reset_seconds(headers.get("x-ratelimit-reset-tokens")) or 2.0
                    pace_s = min(4.0, max(0.4, reset_s * 0.15))
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + pace_s)
            except ValueError:
                pass

    def _adapt_request(self, request_body: dict[str, Any]) -> dict[str, Any]:
        """Adapt optional OpenRouter/OpenAI parameters cleanly for arbitrary OpenAI-compatible servers."""
        body = dict(request_body)
        if self._drop_reasoning:
            body.pop("reasoning", None)
        if self._drop_reasoning_effort:
            body.pop("reasoning_effort", None)
        if self._use_max_completion_tokens and "max_tokens" in body:
            body["max_completion_tokens"] = body.pop("max_tokens")
        return body

    def _learn_compat_from_400(self, err_low: str) -> bool:
        """Detect unsupported optional fields on generic OpenAI-compatible servers and adapt automatically."""
        adapted = False
        if "reasoning_effort" in err_low and not self._drop_reasoning_effort:
            self._drop_reasoning_effort = True
            adapted = True
        if ("reasoning" in err_low and ("unknown" in err_low or "unrecognized" in err_low or "extra" in err_low or "unsupported" in err_low)) and not self._drop_reasoning:
            self._drop_reasoning = True
            adapted = True
        if "max_completion_tokens" in err_low and "max_tokens" in err_low and not self._use_max_completion_tokens:
            self._use_max_completion_tokens = True
            adapted = True
        return adapted

    async def chat_completion(self, request_body: dict[str, Any], *, actor: str = "shared", cohort_tag: str = "default") -> dict[str, Any]:
        if self.max_run_cost_usd > 0 and self.stats["cost_usd"] >= self.max_run_cost_usd:
            raise FatalProviderError(f"Budget guardrail hit: ${self.stats['cost_usd']:.4f} >= max_run_cost_usd (${self.max_run_cost_usd:.4f})")
        url = f"{self.api_base}/chat/completions"
        self._bump_stat(cohort_tag, "requests", 1)
        t0 = time.monotonic()
        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            adapted_req = self._adapt_request(request_body)
            # Serialize once with compact separators (avoids double JSON serialization & cuts wire bytes ~15%)
            body_bytes = json.dumps(adapted_req, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            est_tokens = max(2000, len(body_bytes) // 4 + 2000)
            await self._pace(est_tokens)
            try:
                self._inflight_est_tokens += est_tokens
                try:
                    async with self._sem:
                        resp = await self._client.post(url, content=body_bytes)
                finally:
                    self._inflight_est_tokens = max(0, self._inflight_est_tokens - est_tokens)
                self._note_headers(resp.headers)
                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and isinstance(data.get("error"), dict):
                        err_obj = data["error"]
                        code = err_obj.get("code")
                        msg_low = json.dumps(err_obj).lower()
                        numeric = int(code) if isinstance(code, (int, str)) and str(code).isdigit() else None
                        if numeric in AUTH_FATAL_CODES:
                            raise FatalProviderError(f"Auth/billing error ({code}): {msg_low[:300]}")
                        if "context length" in msg_low or "maximum context" in msg_low:
                            raise ContextLengthError(f"Context limit: {msg_low[:300]}")
                        if numeric == 400 and self._learn_compat_from_400(msg_low) and attempt < self.max_retries:
                            self._bump_stat(cohort_tag, "retries", 1)
                            continue
                        transient_400 = numeric == 400 and "rejected by the upstream model" in msg_low
                        if (numeric in NON_RETRYABLE_CODES and not transient_400) or attempt == self.max_retries:
                            raise RuntimeError(f"Upstream error ({code}): {json.dumps(err_obj)[:400]}")
                        delay = min(45.0, self.retry_backoff * (1.7 ** min(attempt - 1, 5)) + random.uniform(0, 0.8))
                        if numeric == 429:
                            self._bump_stat(cohort_tag, "rate_limits", 1)
                            self._cooldown_until = max(self._cooldown_until, time.monotonic() + min(delay, 15.0))
                        self._bump_stat(cohort_tag, "retries", 1)
                        await asyncio.sleep(delay)
                        continue
                    if not isinstance(data, dict) or not data.get("choices") or not isinstance(data["choices"][0], dict) or not isinstance(data["choices"][0].get("message"), dict):
                        if attempt == self.max_retries:
                            raise RuntimeError("Upstream returned empty choices/message")
                        self._bump_stat(cohort_tag, "retries", 1)
                        await asyncio.sleep(min(20.0, self.retry_backoff * attempt))
                        continue
                    usage_obj = data.get("usage") or {}
                    tot_tok = int(usage_obj.get("total_tokens") or 0)
                    cached_tok = int((usage_obj.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                    req_cost = float(usage_obj.get("cost") or 0.0)
                    if tot_tok > 0:
                        self._bump_stat(cohort_tag, "tokens", tot_tok)
                        self._token_window.append((time.monotonic(), tot_tok))
                        self._window_tokens += tot_tok
                    if cached_tok > 0:
                        self._bump_stat(cohort_tag, "cached_tokens", cached_tok)
                    if req_cost > 0:
                        self._bump_stat(cohort_tag, "cost_usd", req_cost)
                    self._log_actor(cohort_tag, actor, {
                        "at": time.time(),
                        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
                        "attempts": attempt,
                        "usage": usage_obj,
                        "model": data.get("model"),
                        "provider": data.get("provider"),
                    })
                    return data

                if resp.status_code in AUTH_FATAL_CODES:
                    raise FatalProviderError(f"HTTP {resp.status_code}: {resp.text[:400]}")
                resp_low = resp.text.lower()
                if resp.status_code == 400 and ("context length" in resp_low or "maximum context" in resp_low):
                    raise ContextLengthError(f"HTTP 400 context limit: {resp.text[:300]}")
                if resp.status_code == 400 and self._learn_compat_from_400(resp_low) and attempt < self.max_retries:
                    self._bump_stat(cohort_tag, "retries", 1)
                    continue
                transient_http_400 = resp.status_code == 400 and "rejected by the upstream model" in resp_low
                if (resp.status_code not in RETRYABLE_STATUS and not transient_http_400) or attempt == self.max_retries:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:500]}")

                retry_after = _parse_reset_seconds(resp.headers.get("retry-after"))
                if retry_after is None and resp.status_code == 429:
                    try:
                        meta = (resp.json().get("error") or {}).get("metadata") or {}
                        if meta.get("retry_after_seconds") is not None:
                            retry_after = float(meta["retry_after_seconds"])
                    except Exception:
                        pass
                if resp.status_code == 429:
                    self._bump_stat(cohort_tag, "rate_limits", 1)
                self._bump_stat(cohort_tag, "retries", 1)
                base_wait = retry_after if retry_after is not None else min(45.0, self.retry_backoff * (1.8 ** min(attempt - 1, 5)))
                delay = min(65.0, max(base_wait, min(15.0, 1.5 * attempt)) + random.uniform(0.3, 2.5))
                if resp.status_code == 429:
                    self._cooldown_until = max(self._cooldown_until, time.monotonic() + min(delay, 20.0))
                await asyncio.sleep(delay)
            except (httpx.TimeoutException, httpx.TransportError, json.JSONDecodeError) as exc:
                last_err = exc
                if attempt == self.max_retries:
                    raise RuntimeError(f"Transport failed after {attempt} attempts: {exc}") from exc
                self._bump_stat(cohort_tag, "retries", 1)
                await asyncio.sleep(min(30.0, self.retry_backoff * (1.7 ** min(attempt - 1, 5)) + random.uniform(0, 0.5)))
        raise RuntimeError(f"Request failed: {last_err}")

    async def start_local_server(self) -> str:
        """Start keep-alive + chunked-capable local HTTP/1.1 server translating Pi SDK /c/<cohort>/a/<actor>/v1/responses."""
        if self._server is not None and self.base_url:
            return self.base_url
        async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            self._active_writers.add(writer)
            try:
                while True:
                    try:
                        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=120.0)
                    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                        break
                    lines = head.decode("latin1").split("\r\n")
                    if not lines or len(lines[0].split(" ")) < 3:
                        break
                    method, raw_path, _ = lines[0].split(" ", 2)
                    hdrs = {}
                    for ln in lines[1:]:
                        if ":" in ln:
                            k, v = ln.split(":", 1)
                            hdrs[k.strip().lower()] = v.strip()
                    keep_alive = hdrs.get("connection", "").lower() != "close"
                    if hdrs.get("expect", "").lower() == "100-continue":
                        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                        await writer.drain()
                    if "chunked" in hdrs.get("transfer-encoding", "").lower():
                        body_bytes = await _read_chunked_body(reader)
                    else:
                        clen = int(hdrs.get("content-length") or 0)
                        body_bytes = await reader.readexactly(clen) if clen > 0 else b""

                    if hdrs.get("authorization") != f"Bearer {self.token}":
                        self._write_resp(writer, 401, b'{"error":"unauthorized"}', "application/json", keep_alive=False)
                        await writer.drain()
                        break

                    path = raw_path.split("?", 1)[0].rstrip("/")
                    cohort_tag = "default"
                    actor = "shared"
                    parts = [p for p in path.split("/") if p]
                    if len(parts) >= 5 and parts[0] == "c" and parts[2] == "a":
                        cohort_tag = parts[1]
                        actor = parts[3]
                        endpoint = "/" + "/".join(parts[4:])
                    elif len(parts) >= 3 and parts[0] == "a":
                        actor = parts[1]
                        endpoint = "/" + "/".join(parts[2:])
                    else:
                        endpoint = path

                    if method == "GET" and endpoint == "/v1/models":
                        payload = json.dumps({"object": "list", "data": [{"id": self.model_id, "object": "model", "context_window": self.context_window}]}).encode()
                        self._write_resp(writer, 200, payload, "application/json", keep_alive=keep_alive)
                    elif method == "POST" and endpoint == "/v1/responses":
                        try:
                            req_body = json.loads(body_bytes)
                            cache = self._caches.setdefault(f"{cohort_tag}:{actor}", {})
                            chat_req = _responses_to_chat(req_body, self.model_id, cache, max_context_tokens=self.max_context_tokens)
                            data = await self.chat_completion(chat_req, actor=actor, cohort_tag=cohort_tag)
                            sse = _chat_to_responses_sse(data, req_body.get("model") or self.model_id, cache)
                            self._write_resp(writer, 200, sse, "text/event-stream", keep_alive=keep_alive)
                        except FatalProviderError as exc:
                            self._write_resp(writer, 401, json.dumps({"error": {"message": str(exc)}}).encode(), "application/json", keep_alive=False)
                            await writer.drain()
                            break
                        except ContextLengthError as exc:
                            self._write_resp(writer, 400, json.dumps({"error": {"message": str(exc)}}).encode(), "application/json", keep_alive=keep_alive)
                        except Exception as exc:
                            self._write_resp(writer, 502, json.dumps({"error": {"message": str(exc)}}).encode(), "application/json", keep_alive=keep_alive)
                    else:
                        self._write_resp(writer, 404, b'{"error":"not_found"}', "application/json", keep_alive=keep_alive)
                    await writer.drain()
                    if not keep_alive:
                        break
            except Exception:
                pass
            finally:
                self._active_writers.discard(writer)
                try:
                    writer.close()
                except Exception:
                    pass

        self._server = await asyncio.start_server(_handle, "127.0.0.1", 0, limit=16 * 1024 * 1024)
        port = self._server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        return self.base_url

    @staticmethod
    def _write_resp(writer: asyncio.StreamWriter, status: int, body: bytes, ctype: str, *, keep_alive: bool = True) -> None:
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 502: "Bad Gateway"}.get(status, "Error")
        conn = "keep-alive" if keep_alive else "close"
        hdr = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: {conn}\r\n\r\n"
        ).encode("latin1")
        writer.write(hdr + body)

    def actor_api_base(self, actor: str, cohort_tag: str | None = None) -> str:
        if cohort_tag:
            return f"{self.base_url}/c/{cohort_tag}/a/{actor}/v1"
        return f"{self.base_url}/a/{actor}/v1"

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            for w in list(self._active_writers):
                try:
                    w.close()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
        await self._client.aclose()
        for fh in self._log_handles.values():
            try:
                fh.close()
            except Exception:
                pass
        self._log_handles.clear()
