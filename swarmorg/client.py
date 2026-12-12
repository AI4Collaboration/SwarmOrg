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


def usage_counts(usage: dict) -> dict:
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "tokens": int(usage.get("total_tokens") or prompt + completion),
        "cached_tokens": int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0),
        "cost_usd": float(usage.get("cost") or 0),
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
        if self.max_tokens < 0 or not math.isfinite(self.max_cost_usd) or self.max_cost_usd < 0:
            raise ValueError("Run limits must be finite and non-negative")

    def check(self):
        if self.stopped:
            raise FatalProviderError(self.stopped)

    def record(self, usage: dict, counts: dict):
        self.tokens += counts["tokens"]
        self.cost_usd += counts["cost_usd"]
        if self.max_tokens and counts["tokens"] <= 0:
            self.stopped = "Provider did not report token usage for --max-run-tokens"
            raise FatalProviderError(self.stopped)
        elif self.max_cost_usd and (usage.get("cost") is None or not math.isfinite(counts["cost_usd"]) or counts["cost_usd"] < 0):
            self.stopped = "Provider did not report a valid usage.cost for --max-run-cost-usd"
            raise FatalProviderError(self.stopped)
        elif self.max_tokens and self.tokens >= self.max_tokens:
            self.stopped = "Run token limit reached"
        elif self.max_cost_usd and self.cost_usd >= self.max_cost_usd:
            self.stopped = "Run cost limit reached"


def _parse_reset(val: str | None) -> float | None:
    if not val:
        return None
    val = val.strip()
    try:
        return float(val)
    except ValueError:
        m = _RESET_RE.fullmatch(val)
        return (float(m.group(1) or 0) * 60.0 + float(m.group(2))) if m else None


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
        self.tpm_limit = max(0, int(tpm_limit))
        self.max_retries = max(1, int(max_retries))
        self.budget = budget or RunBudget(max_cost_usd=max_run_cost_usd)
        self.request_timeout = request_timeout
        self._sem = asyncio.Semaphore(max(1, int(max_inflight)))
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
            timeout=httpx.Timeout(request_timeout, connect=30.0),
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

    def _learn_400(self, low: str) -> None:
        if "reasoning_effort" in low:
            self._drop_effort = True
        if "reasoning" in low and any(w in low for w in ("unknown", "unrecognized", "extra", "unsupported")):
            self._drop_reasoning = True
        if "max_completion_tokens" in low and "max_tokens" in low:
            self._use_mct = True

    async def _pace(self, est: int) -> None:
        while True:
            self.budget.check()
            now = time.monotonic()
            if now < self._cooldown:
                await asyncio.sleep(min(2.0, self._cooldown - now))
                continue
            if self.tpm_limit > 0:
                while self._window and now - self._window[0][0] >= 60.0:
                    _, old = self._window.popleft()
                    self._win_tok = max(0, self._win_tok - old)
                if self._win_tok + self._inflight_est + est > self.tpm_limit and (self._window or self._inflight_est > 0):
                    await asyncio.sleep(max(0.25, min(3.0, (60.05 - (now - self._window[0][0])) if self._window else 1.0)))
                    continue
            return

    async def _post(self, url: str, raw: bytes) -> httpx.Response:
        est = len(raw) // 4 + 2000
        async with self._sem:
            await self._pace(est)
            self._inflight_est += est
            self.stats["requests"] += 1
            try:
                # HTTPX read timeouts alone do not bound a response that drips bytes.
                async with asyncio.timeout(self.request_timeout):
                    return await self._client.post(url, content=raw)
            finally:
                self._inflight_est -= est

    def _note_headers(self, headers: httpx.Headers):
        try:
            rem = float(headers["x-ratelimit-remaining-tokens"])
            lim = float(headers["x-ratelimit-limit-tokens"])
        except (KeyError, ValueError):
            return
        if lim > 0 and rem < max(lim * 0.2, self._inflight_est * 1.2):
            reset = _parse_reset(headers.get("x-ratelimit-reset-tokens")) or 2.0
            self._cooldown = max(self._cooldown, time.monotonic() + min(4.0, max(0.4, reset * 0.15)))

    async def chat_completion(self, request_body: dict[str, Any]) -> dict[str, Any]:
        self.budget.check()
        url = f"{self.api_base}/chat/completions"
        raw = None
        for attempt in range(1, self.max_retries + 1):
            if raw is None:
                adapted = self._adapt(request_body)
                raw = json.dumps(adapted, ensure_ascii=False, separators=(",", ":")).encode()
            retry_after = None
            status = None
            try:
                resp = await self._post(url, raw)
                self._note_headers(resp.headers)
                status = resp.status_code
                retry_after = _parse_reset(resp.headers.get("retry-after"))
                if status == 200:
                    data = resp.json()
                    if not isinstance(data, dict):
                        raise RequestRejected("Expected a chat completion object")
                    error = data.get("error")
                    if not error or data.get("usage"):
                        usage = data.get("usage") or {}
                        counts = usage_counts(usage)
                        for key, value in counts.items():
                            self.stats[key] += value
                        self.budget.record(usage, counts)
                        if self.tpm_limit and counts["tokens"]:
                            self._window.append((time.monotonic(), counts["tokens"]))
                            self._win_tok += counts["tokens"]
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
                        status = int(code) if str(code).isdigit() else None
                        detail = str(error)
                else:
                    detail = resp.text
            except (TimeoutError, httpx.TransportError, json.JSONDecodeError) as exc:
                detail = f"{type(exc).__name__}: {exc}"
                status = None

            low = detail.lower()
            if status in AUTH_FATAL:
                self.budget.stopped = f"Provider rejected credentials or billing (HTTP {status})"
                raise FatalProviderError(self.budget.stopped)
            if "context length" in low or "maximum context" in low or "context_length_exceeded" in low:
                raise ContextLengthError(detail[:300])
            if status == 400 and attempt < self.max_retries:
                # Another in-flight request may already have learned the same fix.
                self._learn_400(low)
                if self._adapt(request_body) != adapted:
                    raw = None
                    self.stats["retries"] += 1
                    continue
            if status is not None and status not in RETRYABLE and not (
                status == 400 and "rejected by the upstream model" in low
            ):
                raise RequestRejected(f"HTTP {status}: {detail[:400]}")
            if status == 429:
                self.stats["rate_limits"] += 1
            if attempt == self.max_retries:
                raise RuntimeError(f"Request failed after {attempt} attempts ({status}): {detail[:400]}")
            self.budget.check()
            self.stats["retries"] += 1
            delay = retry_after if retry_after is not None else min(45.0, 1.5 * 1.8 ** (attempt - 1))
            delay = max(0.0, delay) + random.uniform(0, 0.5)
            if status == 429:
                self._cooldown = max(self._cooldown, time.monotonic() + delay)
            await asyncio.sleep(delay)

    async def close(self) -> None:
        await self._client.aclose()
