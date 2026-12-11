"""Async HTTP/2 OpenAI-compatible chat client with 400 parameter auto-adaptation, retries, TPM pacing, and cost guardrails."""
import asyncio
from collections import deque
import importlib.util
import json
import random
import re
import time
from typing import Any

import httpx

RETRYABLE = frozenset({408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531)))
AUTH_FATAL = frozenset({401, 402, 403})
NON_RETRYABLE = frozenset({400, 401, 402, 403, 404, 422})
_RESET_RE = re.compile(r"(?:(\d+)m)?(\d+(?:\.\d+)?)s")
_HAS_H2 = importlib.util.find_spec("h2") is not None


class FatalProviderError(RuntimeError):
    """Non-recoverable auth/billing/budget error."""


class ContextLengthError(RuntimeError):
    """Single actor exceeded provider context window."""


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
        max_retries: int = 20,
        request_timeout: float = 300.0,
        max_run_cost_usd: float = 0.0,
    ):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.tpm_limit = max(0, int(tpm_limit))
        self.max_retries = max(1, int(max_retries))
        self.max_run_cost_usd = max(0.0, float(max_run_cost_usd))
        self._sem = asyncio.Semaphore(max(1, int(max_inflight)))
        self._window: deque[tuple[float, int]] = deque()
        self._win_tok = 0
        self._inflight_est = 0
        self._cooldown = 0.0
        self._drop_reasoning = "openrouter.ai" not in self.api_base.lower()
        self._drop_effort = False
        self._use_mct = False
        self.stats: dict[str, Any] = {"requests": 0, "retries": 0, "rate_limits": 0, "tokens": 0, "cached_tokens": 0, "cost_usd": 0.0}
        self._client = httpx.AsyncClient(
            http2=_HAS_H2,
            timeout=httpx.Timeout(request_timeout, connect=30.0),
            limits=httpx.Limits(max_connections=512, max_keepalive_connections=512, keepalive_expiry=60.0),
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

    def _learn_400(self, low: str) -> bool:
        changed = False
        if "reasoning_effort" in low and not self._drop_effort:
            self._drop_effort, changed = True, True
        if "reasoning" in low and any(w in low for w in ("unknown", "unrecognized", "extra", "unsupported")) and not self._drop_reasoning:
            self._drop_reasoning, changed = True, True
        if "max_completion_tokens" in low and "max_tokens" in low and not self._use_mct:
            self._use_mct, changed = True, True
        return changed

    async def _pace(self, est: int) -> None:
        while True:
            now = time.monotonic()
            if now < self._cooldown:
                await asyncio.sleep(min(2.0, self._cooldown - now))
                continue
            if self.tpm_limit > 0:
                while self._window and now - self._window[0][0] >= 60.0:
                    _, old = self._window.popleft()
                    self._win_tok = max(0, self._win_tok - old)
                if self._win_tok + self._inflight_est + est >= self.tpm_limit and (self._window or self._inflight_est > 0):
                    await asyncio.sleep(max(0.25, min(3.0, (60.05 - (now - self._window[0][0])) if self._window else 1.0)))
                    continue
            return

    async def chat_completion(self, request_body: dict[str, Any]) -> dict[str, Any]:
        if self.max_run_cost_usd > 0 and self.stats["cost_usd"] >= self.max_run_cost_usd:
            raise FatalProviderError(f"Budget guardrail hit: ${self.stats['cost_usd']:.4f} >= ${self.max_run_cost_usd:.4f}")
        url = f"{self.api_base}/chat/completions"
        self.stats["requests"] += 1
        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            raw = json.dumps(self._adapt(request_body), ensure_ascii=False, separators=(",", ":")).encode()
            est = max(2000, len(raw) // 4 + 2000)
            await self._pace(est)
            try:
                self._inflight_est += est
                try:
                    async with self._sem:
                        resp = await self._client.post(url, content=raw)
                finally:
                    self._inflight_est = max(0, self._inflight_est - est)
                rem, lim = resp.headers.get("x-ratelimit-remaining-tokens"), resp.headers.get("x-ratelimit-limit-tokens")
                if rem and lim:
                    try:
                        if float(lim) > 0 and float(rem) < max(float(lim) * 0.2, self._inflight_est * 1.2):
                            self._cooldown = max(self._cooldown, time.monotonic() + min(4.0, max(0.4, (_parse_reset(resp.headers.get("x-ratelimit-reset-tokens")) or 2.0) * 0.15)))
                    except ValueError:
                        pass

                if resp.status_code == 200:
                    data = resp.json()
                    if isinstance(data, dict) and isinstance(data.get("error"), dict):
                        err, low = data["error"], json.dumps(data["error"]).lower()
                        code = int(err["code"]) if str(err.get("code", "")).isdigit() else None
                        if code in AUTH_FATAL:
                            raise FatalProviderError(f"Auth/billing error ({code}): {low[:300]}")
                        if "context length" in low or "maximum context" in low:
                            raise ContextLengthError(low[:300])
                        if code == 400 and self._learn_400(low) and attempt < self.max_retries:
                            self.stats["retries"] += 1; continue
                        if (code in NON_RETRYABLE and not (code == 400 and "rejected by the upstream model" in low)) or attempt == self.max_retries:
                            raise RuntimeError(f"Upstream error ({code}): {low[:400]}")
                        delay = min(45.0, 1.5 * (1.7 ** min(attempt - 1, 5)) + random.uniform(0, 0.8))
                        if code == 429:
                            self.stats["rate_limits"] += 1
                            self._cooldown = max(self._cooldown, time.monotonic() + min(delay, 15.0))
                        self.stats["retries"] += 1
                        await asyncio.sleep(delay); continue
                    if not (isinstance(data, dict) and data.get("choices") and isinstance(data["choices"][0].get("message"), dict)):
                        if attempt == self.max_retries:
                            raise RuntimeError("Upstream returned empty choices/message")
                        self.stats["retries"] += 1
                        await asyncio.sleep(min(20.0, 1.5 * attempt)); continue
                    u = data.get("usage") or {}
                    tok = int(u.get("total_tokens") or 0)
                    if tok > 0:
                        self.stats["tokens"] += tok
                        self._window.append((time.monotonic(), tok))
                        self._win_tok += tok
                    self.stats["cached_tokens"] += int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
                    self.stats["cost_usd"] += float(u.get("cost") or 0.0)
                    return data

                if resp.status_code in AUTH_FATAL:
                    raise FatalProviderError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                low = resp.text.lower()
                if resp.status_code == 400 and ("context length" in low or "maximum context" in low):
                    raise ContextLengthError(resp.text[:300])
                if resp.status_code == 400 and self._learn_400(low) and attempt < self.max_retries:
                    self.stats["retries"] += 1; continue
                if (resp.status_code not in RETRYABLE and not (resp.status_code == 400 and "rejected by the upstream model" in low)) or attempt == self.max_retries:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
                ra = _parse_reset(resp.headers.get("retry-after"))
                if resp.status_code == 429:
                    self.stats["rate_limits"] += 1
                self.stats["retries"] += 1
                delay = min(65.0, max(ra if ra is not None else min(45.0, 1.5 * (1.8 ** min(attempt - 1, 5))), min(15.0, 1.5 * attempt)) + random.uniform(0.3, 2.5))
                if resp.status_code == 429:
                    self._cooldown = max(self._cooldown, time.monotonic() + min(delay, 20.0))
                await asyncio.sleep(delay)
            except (httpx.TimeoutException, httpx.TransportError, json.JSONDecodeError) as exc:
                last_err = exc
                if attempt == self.max_retries:
                    raise RuntimeError(f"Transport failed after {attempt} attempts: {exc}") from exc
                self.stats["retries"] += 1
                await asyncio.sleep(min(30.0, 1.5 * (1.7 ** min(attempt - 1, 5)) + random.uniform(0, 0.5)))
        raise RuntimeError(f"Request failed: {last_err}")

    async def close(self) -> None:
        await self._client.aclose()
