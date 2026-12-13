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


class ChatClient:
    def __init__(
        self,
        *,
        api_base: str,
        api_key: str,
        model_id: str,
        tpm_limit: int = 0,
        max_inflight: int = 128,
        max_retries: int = 5,
        request_timeout: float = 300.0,
        max_run_cost_usd: float = 0.0,
        budget: RunBudget | None = None,
    ):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.tpm_limit, inflight, retries = map(_count, (tpm_limit, max_inflight, max_retries))
        if None in (self.tpm_limit, inflight, retries):
            raise ValueError("TPM, concurrency and retry limits must be finite non-negative integers")
        self.max_retries = max(1, retries)
        self.budget = budget or RunBudget(max_cost_usd=max_run_cost_usd)
        self.request_timeout = _nonnegative(request_timeout)
        if not self.request_timeout:
            raise ValueError("Request timeout must be finite and positive")
        self._sem = asyncio.Semaphore(max(1, inflight))
        self._window: deque[tuple[float, int]] = deque()
        self._win_tok = 0
        self._inflight_est = 0
        self._cooldown = 0.0
        self._drop_reasoning = "openrouter.ai" not in self.api_base.lower()
        self._drop_effort = False
        self._use_mct = False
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
        return changed

    def _delay(self, est: int) -> float:
        now = time.monotonic()
        if now < self._cooldown:
            return self._cooldown - now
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

    async def _post(self, url: str, raw: bytes, est: int, attempt: int) -> httpx.Response:
        self._inflight_est += est
        self.stats["requests"] += 1
        if attempt > 1:
            self.stats["retries"] += 1
        try:
            # HTTPX read timeouts alone do not bound a response that drips bytes.
            async with asyncio.timeout(self.request_timeout):
                return await self._client.post(url, content=raw)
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
                    resp = await self._post(url, raw, est, attempt)
                self._note_headers(resp.headers)
                status = resp.status_code
                retry_after = _parse_reset(resp.headers.get("retry-after"))
                try:
                    data = resp.json()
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
                    detail = resp.text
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
            delay = retry_after if retry_after is not None else min(45.0, 1.5 * 1.8 ** (attempt - 1))
            delay += random.uniform(0, 0.5)
            if status == 429:
                self.stats["rate_limits"] += 1
                self._cooldown = max(self._cooldown, time.monotonic() + delay)
            if attempt == self.max_retries:
                raise RuntimeError(f"Request failed after {attempt} attempts ({status}): {detail[:400]}")
            if status != 429:  # All callers observe 429 cooldowns at dispatch.
                await self.budget._wait(delay)

    async def close(self) -> None:
        await self._client.aclose()
