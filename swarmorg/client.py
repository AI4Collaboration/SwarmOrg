"""Async HTTP/1.1 OpenAI-compatible chat client with 400 parameter auto-adaptation, retries, TPM pacing, and cost guardrails."""
import asyncio
from collections import deque
from dataclasses import dataclass
import json
import math
import random
import re
import time
from typing import Any

import httpx

RETRYABLE = frozenset({408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531)))
AUTH_FATAL = frozenset({401, 402, 403})
_RESET_RE = re.compile(r"(?:(\d+)m)?(\d+(?:\.\d+)?)s")


class FatalProviderError(RuntimeError):
    """Non-recoverable auth/billing/budget error."""


class ContextLengthError(RuntimeError):
    """Single actor exceeded provider context window."""


class RequestRejected(RuntimeError):
    """A request that cannot be retried unchanged."""


def _nonnegative(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _count(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def usage_counts(usage: dict) -> dict:
    """Keep unknown fields out of totals; never infer a total from a partial breakdown."""
    usage = usage if isinstance(usage, dict) else {}
    prompt = _count(usage.get("prompt_tokens"))
    completion = _count(usage.get("completion_tokens"))
    total = _count(usage.get("total_tokens"))
    if usage.get("total_tokens") is None and prompt is not None and completion is not None:
        total = prompt + completion
    details = usage.get("prompt_tokens_details")
    return {
        "prompt_tokens": prompt or 0,
        "completion_tokens": completion or 0,
        "tokens": total or 0,
        "cached_tokens": (_count(details.get("cached_tokens")) or 0) if isinstance(details, dict) else 0,
        "cost_usd": _nonnegative(usage.get("cost")) or 0.0,
    }


@dataclass
class RunBudget:
    """One ledger for all models on the matrix event loop, including failed attempts."""

    max_tokens: int = 0
    max_cost_usd: float = 0
    tokens: int = 0
    cost_usd: float = 0
    stopped: str = ""

    def __post_init__(self):
        tokens, cost = _count(self.max_tokens), _nonnegative(self.max_cost_usd)
        if tokens is None or cost is None:
            raise ValueError("Run limits must be finite and non-negative")
        self.max_tokens, self.max_cost_usd = tokens, cost
        self._halted = asyncio.Event()

    def stop(self, reason: str):
        self.stopped = self.stopped or reason
        self._halted.set()

    def check(self):
        if self.stopped:
            raise FatalProviderError(self.stopped)

    async def _wait(self, delay: float):
        """Interrupt long rate-limit and retry waits when any model stops the run."""
        self.check()
        try:
            async with asyncio.timeout(delay):
                await self._halted.wait()
        except TimeoutError:
            pass
        self.check()

    def record(self, usage: dict, counts: dict):
        tokens, cost = _count(counts["tokens"]), _nonnegative(counts["cost_usd"])
        self.tokens += tokens or 0
        self.cost_usd += cost or 0.0
        if self.max_tokens and not tokens:
            self.stop("Provider did not report token usage for --max-run-tokens")
            self.check()
        elif self.max_cost_usd and (cost is None or not isinstance(usage, dict) or _nonnegative(usage.get("cost")) is None):
            self.stop("Provider did not report a valid usage.cost for --max-run-cost-usd")
            self.check()
        elif self.max_tokens and self.tokens >= self.max_tokens:
            self.stop("Run token limit reached")
        elif self.max_cost_usd and self.cost_usd >= self.max_cost_usd:
            self.stop("Run cost limit reached")


def _parse_reset(val: str | None) -> float | None:
    if not val:
        return None
    val = val.strip()
    if m := _RESET_RE.fullmatch(val):
        return _nonnegative(float(m.group(1) or 0) * 60.0 + float(m.group(2)))
    return _nonnegative(val)


async def _parse_sse(resp: httpx.Response) -> dict[str, Any]:
    """Reassemble OpenAI-compatible SSE chunks into a chat.completion object."""
    rid, model, role, finish = "", "", "assistant", None
    content: list[str] = []
    reasoning: list[str] = []
    reasoning_content: list[str] = []
    refusal: list[str] = []
    reasoning_details: list[Any] = []
    tcs: dict[int, dict[str, Any]] = {}
    call_indexes: dict[str, int] = {}
    usage = None
    error = None
    saw_chunk = False
    async for line in resp.aiter_lines():
        if not line or not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload:
            continue
        if payload == "[DONE]":
            break
        chunk = json.loads(payload)
        if not isinstance(chunk, dict):
            continue
        saw_chunk = True
        if chunk.get("id"):
            rid = str(chunk["id"])
        if chunk.get("model"):
            model = str(chunk["model"])
        if chunk.get("usage") is not None:
            usage = chunk["usage"]
        if chunk.get("error") is not None:
            error = chunk["error"]
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        c0 = choices[0]
        if c0.get("finish_reason"):
            finish = c0["finish_reason"]
        delta = c0.get("delta")
        if not isinstance(delta, dict):
            continue
        if delta.get("role"):
            role = delta["role"]
        if isinstance(delta.get("content"), str) and delta["content"]:
            content.append(delta["content"])
        if isinstance(delta.get("reasoning"), str) and delta["reasoning"]:
            reasoning.append(delta["reasoning"])
        if isinstance(delta.get("reasoning_content"), str) and delta["reasoning_content"]:
            reasoning_content.append(delta["reasoning_content"])
        if isinstance(delta.get("refusal"), str) and delta["refusal"]:
            refusal.append(delta["refusal"])
        if isinstance(delta.get("reasoning_details"), list):
            reasoning_details.extend(delta["reasoning_details"])
        for tc in delta.get("tool_calls") or ():
            if not isinstance(tc, dict):
                raise RequestRejected("Malformed streamed tool call")
            call_id = tc.get("id") or ""
            idx = tc.get("index")
            if not isinstance(call_id, str):
                raise RequestRejected("Invalid streamed tool ID")
            if idx is None:
                if call_id:
                    idx = call_indexes.get(call_id, max(tcs, default=-1) + 1)
                elif len(tcs) <= 1:
                    idx = next(iter(tcs), 0)
                else:
                    raise RequestRejected("Ambiguous tool fragment without an index or ID")
            if type(idx) is not int or idx < 0:
                raise RequestRejected("Invalid streamed tool index")
            cur = tcs.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            if call_id:
                if call_indexes.setdefault(call_id, idx) != idx or cur["id"] not in ("", call_id):
                    raise RequestRejected("Conflicting streamed tool IDs and indexes")
                cur["id"] = call_id
            for k, v in tc.items():
                if k in ("index", "id"):
                    continue
                if k == "function" and isinstance(v, dict):
                    if isinstance(v.get("name"), str) and v["name"] and v["name"] != cur["function"]["name"]:
                        cur["function"]["name"] += v["name"]
                    if isinstance(v.get("arguments"), str) and v["arguments"]:
                        cur["function"]["arguments"] += v["arguments"]
                elif k == "function":
                    if v is not None:
                        raise RequestRejected("Malformed streamed tool function")
                elif k == "type" and v:
                    cur["type"] = v
                elif v is not None:
                    cur[k] = v
    if not saw_chunk:
        raise json.JSONDecodeError("Empty SSE stream", "", 0)
    msg: dict[str, Any] = {"role": role, "content": "".join(content) if content else (None if tcs else "")}
    if reasoning:
        msg["reasoning"] = "".join(reasoning)
    if reasoning_content:
        msg["reasoning_content"] = "".join(reasoning_content)
    if refusal:
        msg["refusal"] = "".join(refusal)
    if reasoning_details:
        msg["reasoning_details"] = reasoning_details
    if tcs:
        msg["tool_calls"] = [tcs[i] for i in sorted(tcs)]
    out: dict[str, Any] = {"id": rid, "object": "chat.completion", "model": model,
                           "choices": [{"index": 0, "message": msg, "finish_reason": finish}]}
    if usage is not None:
        out["usage"] = usage
    if error is not None:
        out["error"] = error
    return out


class ChatClient:
    def __init__(
        self,
        *,
        api_base: str,
        api_key: str,
        model_id: str,
        tpm_limit: int = 0,
        rpm_limit: int = 0,
        max_inflight: int = 128,
        max_retries: int = 5,
        request_timeout: float = 300.0,
        max_run_cost_usd: float = 0.0,
        budget: RunBudget | None = None,
    ):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.tpm_limit, self.rpm_limit, inflight, retries = map(_count, (tpm_limit, rpm_limit, max_inflight, max_retries))
        if None in (self.tpm_limit, self.rpm_limit, inflight, retries):
            raise ValueError("TPM, RPM, concurrency and retry limits must be finite non-negative integers")
        self.max_retries = max(1, retries)
        self.budget = budget or RunBudget(max_cost_usd=max_run_cost_usd)
        self.request_timeout = _nonnegative(request_timeout)
        if not self.request_timeout:
            raise ValueError("Request timeout must be finite and positive")
        self._sem = asyncio.Semaphore(max(1, inflight))
        self._window: deque[tuple[float, int]] = deque()
        self._rpm_window: deque[float] = deque()
        self._win_tok = 0
        self._inflight_est = 0
        self._cooldown = 0.0
        self._drop_reasoning = False
        self._drop_effort = False
        self._use_mct = False
        self._drop_stream_options = False
        self.stats = {"requests": 0, "retries": 0, "rate_limits": 0, **usage_counts({})}
        self._client = httpx.AsyncClient(
            http2=False,
            timeout=httpx.Timeout(self.request_timeout, connect=30.0),
            limits=httpx.Limits(max_connections=512, max_keepalive_connections=512, keepalive_expiry=30.0),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "SwarmOrg/1.0"},
        )

    def _adapt(self, req: dict[str, Any]) -> dict[str, Any]:
        body = dict(req)
        if self._drop_reasoning:
            body.pop("reasoning", None)
        if self._drop_effort:
            body.pop("reasoning_effort", None)
        if self._use_mct and "max_tokens" in body:
            body["max_completion_tokens"] = body.pop("max_tokens")
        if self._drop_stream_options:
            body.pop("stream_options", None)
        return body

    def _learn_400(self, low: str, sent: dict) -> bool:
        # Match the rejected payload, even if a peer has already applied this fix.
        changed = False
        unsupported = any(w in low for w in ("unknown", "unrecognized", "extra", "unsupported", "not supported", "not allowed"))
        if unsupported and "reasoning_effort" in sent and "reasoning_effort" in low:
            self._drop_effort = True
            changed = True
        if unsupported and "reasoning" in sent and re.search(r"\breasoning\b", low):
            self._drop_reasoning = True
            changed = True
        if "max_tokens" in sent and "max_completion_tokens" in low and "max_tokens" in low:
            self._use_mct = True
            changed = True
        if "stream_options" in sent and "stream_options" in low:
            self._drop_stream_options = True
            changed = True
        return changed

    def _delay(self, est: int) -> float:
        now = time.monotonic()
        if now < self._cooldown:
            # Stagger concurrent callers so 64-128 actors do not wake in a thundering herd.
            return (self._cooldown - now) + random.uniform(0, 1.5)
        if self.rpm_limit:
            while self._rpm_window and now - self._rpm_window[0] >= 60.0:
                self._rpm_window.popleft()
            if len(self._rpm_window) >= self.rpm_limit:
                return max(0.05, 60.0 - (now - self._rpm_window[0]))
        if self.tpm_limit:
            while self._window and now - self._window[0][0] >= 60.0:
                _, old = self._window.popleft()
                self._win_tok -= old
            # Only poll when an outstanding response could free enough capacity.
            if self._window and self._win_tok + est > self.tpm_limit:
                return 60.0 - (now - self._window[0][0])
            if self._inflight_est and self._win_tok + self._inflight_est + est > self.tpm_limit:
                return 1.0
        return 0.0

    async def _post(self, url: str, raw: bytes, est: int, attempt: int, *, stream: bool = False) -> tuple[int, httpx.Headers, dict[str, Any] | None, bytes]:
        self._inflight_est += est
        self.stats["requests"] += 1
        if attempt > 1:
            self.stats["retries"] += 1
        if self.rpm_limit:
            self._rpm_window.append(time.monotonic())
        try:
            # HTTPX read timeouts alone do not bound a response that drips bytes.
            async with asyncio.timeout(self.request_timeout):
                if stream:
                    async with self._client.stream("POST", url, content=raw) as resp:
                        ct = (resp.headers.get("content-type") or "").lower()
                        if resp.status_code == 200 and "text/event-stream" in ct:
                            return 200, resp.headers, await _parse_sse(resp), b""
                        return resp.status_code, resp.headers, None, await resp.aread()
                resp = await self._client.post(url, content=raw)
                return resp.status_code, resp.headers, None, resp.content
        finally:
            self._inflight_est -= est

    def _record(self, usage: dict, est: int):
        counts = usage_counts(usage)
        for key, value in counts.items():
            self.stats[key] += value
        self.budget.record(usage, counts)
        if self.tpm_limit:
            # Missing usage still consumes pacing capacity, never reported usage.
            tokens = counts["tokens"] or est
            self._window.append((time.monotonic(), tokens))
            self._win_tok += tokens

    def _note_headers(self, headers: httpx.Headers):
        rem = _nonnegative(headers.get("x-ratelimit-remaining-tokens"))
        lim = _nonnegative(headers.get("x-ratelimit-limit-tokens"))
        if lim and rem is not None and rem < max(lim * 0.2, self._inflight_est * 1.2):
            reset = _parse_reset(headers.get("x-ratelimit-reset-tokens")) or 2.0
            self._cooldown = max(self._cooldown, time.monotonic() + min(4.0, max(0.4, reset * 0.15)))

    async def chat_completion(self, request_body: dict[str, Any]) -> dict[str, Any]:
        self.budget.check()
        url = f"{self.api_base}/chat/completions"
        adapted = None
        for attempt in range(1, self.max_retries + 1):
            retry_after = None
            status = None
            try:
                async with self._sem:
                    # Peers can learn a parameter change during any queue or backoff.
                    while True:
                        self.budget.check()
                        body = self._adapt(request_body)
                        if body != adapted:
                            adapted = body
                            raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
                            est = len(raw) // 4 + 2000
                        if not (delay := self._delay(est)):
                            break
                        await self.budget._wait(delay)
                    status, headers, data, raw_resp = await self._post(url, raw, est, attempt, stream=bool(adapted.get("stream")))
                self._note_headers(headers)
                retry_after = _parse_reset(headers.get("retry-after"))
                streamed = data is not None
                if data is None:
                    try:
                        data = json.loads(raw_resp)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        if status == 200:
                            self._record({}, est)
                            raise
                        data = None
                usage = data.get("usage") if isinstance(data, dict) else None
                error = data.get("error") if isinstance(data, dict) else None
                if usage or (status == 200 and not error):
                    self._record(usage or {}, est)
                if status == 200:
                    if not isinstance(data, dict):
                        raise RequestRejected("Expected a chat completion object")
                    if not error:
                        choices = data.get("choices")
                        if isinstance(choices, list) and choices and isinstance(choices[0], dict) and isinstance(choices[0].get("message"), dict):
                            msg = choices[0]["message"]
                            # A proxy may close a stream cleanly in the middle of an answer.
                            # Account for reported usage above, but never dispatch partial calls.
                            if streamed:
                                finish = choices[0].get("finish_reason")
                                if not finish:
                                    raise RequestRejected("Incomplete stream without finish_reason")
                                calls = msg.get("tool_calls") or []
                                if finish == "tool_calls" and not calls:
                                    raise RequestRejected("Stream finished without its tool calls")
                                if finish not in ("length", "content_filter") and any(
                                    not c["id"] or not c["function"]["name"] for c in calls
                                ):
                                    raise RequestRejected("Incomplete streamed tool call")
                            if msg.get("tool_calls") or msg.get("content") or msg.get("refusal") or choices[0].get("finish_reason") in ("length", "content_filter"):
                                return data
                            detail, status = "Empty assistant message", None
                        else:
                            detail, status = "Empty choices/message", None
                    else:
                        code = error.get("code") if isinstance(error, dict) else None
                        if str(code).isdecimal():
                            status = int(code)
                        detail = str(error)
                else:
                    detail = raw_resp.decode("utf-8", "replace")
            except (TimeoutError, httpx.TransportError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                detail = f"{type(exc).__name__}: {exc}"
                status = None

            low = detail.lower()
            if status in AUTH_FATAL:
                self.budget.stop(f"Provider rejected credentials or billing (HTTP {status})")
                self.budget.check()
            if "context length" in low or "maximum context" in low or "context_length_exceeded" in low:
                raise ContextLengthError(detail[:300])
            if status == 400 and self._learn_400(low, adapted) and attempt < self.max_retries:
                continue
            if status is not None and status not in RETRYABLE:
                raise RequestRejected(f"HTTP {status}: {detail[:400]}")
            shared_cooldown = status in (429, 503)
            if retry_after is not None:
                delay = retry_after
            elif shared_cooldown:
                # Span a 60s upstream RPM/capacity window instead of burning all retries in ~18s.
                delay = min(60.0, 3.0 * 2.0 ** (attempt - 1))
            else:
                delay = min(45.0, 1.5 * 1.8 ** (attempt - 1))
            delay += random.uniform(0, 0.5)
            if status == 429:
                self.stats["rate_limits"] += 1
            if shared_cooldown:
                self._cooldown = max(self._cooldown, time.monotonic() + delay)
            if attempt == self.max_retries:
                raise RuntimeError(f"Request failed after {attempt} attempts ({status}): {detail[:400]}")
            if not shared_cooldown:  # All callers observe 429/503 cooldowns at dispatch.
                await self.budget._wait(delay)

    async def close(self) -> None:
        await self._client.aclose()
