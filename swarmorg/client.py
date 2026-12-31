"""Async HTTP/1.1 OpenAI-compatible chat client with 400 parameter auto-adaptation, retries, TPM pacing, and cost guardrails."""
import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import json
import random
import re
import time
from time import perf_counter
from typing import Any

import anyio
import httpx

from swarmorg import prompt_cache, traces
from swarmorg.identity import ModelIdentityError
from swarmorg.pilot_timing import record_admission, waiting
from swarmorg.scoring import unique_fields
from swarmorg.telemetry import AttemptTiming, count as _count, nonnegative as _nonnegative, timing_counts, usage_counts

RETRYABLE = frozenset({408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531)))
AUTH_FATAL = frozenset({401, 402, 403})
# Some HTTP backends let a disconnected stream escape without an HTTPX wrapper.
TRANSPORT_ERRORS = (TimeoutError, httpx.TransportError, anyio.EndOfStream,
                    anyio.BrokenResourceError, anyio.ClosedResourceError)
RESPONSE_ERRORS = (*TRANSPORT_ERRORS, json.JSONDecodeError, UnicodeDecodeError)
STREAM_INTERRUPTED = frozenset({"upstream_stream_interrupted", "stream_interrupted"})
_HINT_GRACE_SECONDS = 0.2
_FAULT_THRESHOLD = 3
_RESET_RE = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?(?:(\d+)ms)?")


class FatalProviderError(RuntimeError):
    """Non-recoverable auth/billing/budget error."""


class ContextLengthError(RuntimeError):
    """Single actor exceeded provider context window."""


class ContentFilterError(RuntimeError):
    """Single actor was blocked by a provider safety or usage-policy filter."""


class RequestRejected(RuntimeError):
    """The client cannot return a dispatchable response for this turn."""


class RetryExhausted(RequestRejected):
    """Only transient failures may qualify for a fresh, separately recorded rollout."""

    def __init__(self, message: str, retry_after: float):
        super().__init__(message)
        self.retry_after = retry_after


class _IncompleteStream(Exception):
    """Transport ended before a complete response was available to the runner."""


class RequestWindow:
    """One event-loop admission window for a model or the shared gateway."""

    def __init__(self, *, max_inflight: int, initial_inflight: int | None = None,
                 rpm_limit: int = 0, tpm_limit: int = 0):
        if (type(max_inflight) is not int or max_inflight < 1
                or (initial_inflight is not None and (type(initial_inflight) is not int or initial_inflight < 1))
                or any(type(n) is not int or n < 0 for n in (rpm_limit, tpm_limit))):
            raise ValueError("Expected positive inflight limits and nonnegative integer RPM/TPM limits")
        self.ceiling = max_inflight
        self.limit = min(max_inflight, initial_inflight or max_inflight)
        self.rpm_limit, self.tpm_limit = rpm_limit, tpm_limit
        self._queued: deque[asyncio.Future[int | None]] = deque()
        self._reservation_changed: asyncio.Event | None = None
        self._stopped = ""
        self._leased = self._sending = 0
        self._requests: deque[float] = deque()
        self._usage: deque[tuple[float, int]] = deque()
        self.window_tokens = self.inflight_estimate = 0
        self.cooldown = 0.0
        self.generation = self._successes = 0
        self._faults = 0
        self._wave_peak = 0
        self._probe_recovery = False
        self._draining = 0
        self._saturated = False
        self._recover_to = self.limit
        self.stats = {"inflight": 0, "peak_inflight": 0, "current_limit": self.limit, "backoffs": 0,
                      "queued": 0, "peak_queued": 0, "reservation_waits": 0,
                      "transport_failures": 0, "transport_pauses": 0}

    def _capacity(self):
        # A transport pause probes the new connection while older streams
        # finish. All sends still occupy space under the operator's ceiling.
        return min(self.ceiling, self.limit + self._draining)

    async def __aenter__(self):
        if self._stopped:
            raise FatalProviderError(self._stopped)
        if self._leased < self._capacity():
            self._leased += 1
            return self.generation
        # All mutations run on one loop. Reserve a released slot *before*
        # waking its waiter so a fast actor cannot jump the queue next turn.
        ready = asyncio.get_running_loop().create_future()
        self._queued.append(ready)
        self.stats["queued"] += 1
        self.stats["peak_queued"] = max(self.stats["queued"], self.stats["peak_queued"])
        try:
            generation = await ready
        except asyncio.CancelledError:
            if not ready.cancelled() and ready.result() is not None:
                self._release()  # Cancelled after grant but before resuming.
            raise
        finally:
            self.stats["queued"] -= 1
        if generation is None:
            raise FatalProviderError(self._stopped)
        return generation

    def _grant_slots(self):
        while self._queued and self._leased < self._capacity():
            waiter = self._queued.popleft()
            if not waiter.done():
                self._leased += 1
                waiter.set_result(self.generation)

    def _release(self):
        self._leased -= 1
        self._grant_slots()

    async def __aexit__(self, *exc):
        self._release()

    def stop(self, reason: str):
        self._stopped = reason
        while self._queued:
            waiter = self._queued.popleft()
            if not waiter.done():
                waiter.set_result(None)
        self._wake_reservations()

    def start(self, estimate: int):
        self._sending += 1
        self._wave_peak = 1 if self._sending == 1 else max(self._wave_peak, self._sending)
        if self._sending == self._capacity():
            self._saturated = True
        self.stats["inflight"] = self._sending
        self.stats["peak_inflight"] = max(self.stats["peak_inflight"], self._sending)
        self.inflight_estimate += estimate
        if self.rpm_limit:
            self._requests.append(time.monotonic())

    def finish(self, estimate: int, generation: int | None = None):
        self._sending -= 1
        if self._draining and generation is not None and generation != self.generation:
            self._draining -= 1
        self.stats["inflight"] = self._sending
        self.inflight_estimate -= estimate
        self._wake_reservations()

    def _wake_reservations(self):
        if self._reservation_changed is not None:
            self._reservation_changed.set()
            self._reservation_changed = None

    def reserved(self, estimate: int) -> bool:
        return bool(self.tpm_limit and self.inflight_estimate
                    and self.window_tokens + self.inflight_estimate + estimate > self.tpm_limit)

    async def wait_for_reservation(self):
        """A projected token charge can shrink on completion, or age out before then."""
        if self._reservation_changed is None:
            self._reservation_changed = asyncio.Event()
        event = self._reservation_changed
        self.stats["reservation_waits"] += 1
        expiry = max(0, self._usage[0][0] + 60 - time.monotonic()) if self._usage else None
        try:
            async with asyncio.timeout(expiry):
                await event.wait()
        except TimeoutError:
            pass

    def record(self, tokens: int):
        if self.tpm_limit:
            self._usage.append((time.monotonic(), tokens))
            self.window_tokens += tokens

    def delay(self, estimate: int) -> float:
        """Known time until admission, excluding unresolved in-flight estimates."""
        now = time.monotonic()
        if now < self.cooldown:
            remaining = self.cooldown - now
            return remaining + random.uniform(0, min(1.5, remaining * 0.1))
        if self.rpm_limit:
            while self._requests and now - self._requests[0] >= 60:
                self._requests.popleft()
            if len(self._requests) >= self.rpm_limit:
                return max(0.05, 60 - (now - self._requests[0]))
        if self.tpm_limit:
            while self._usage and now - self._usage[0][0] >= 60:
                self.window_tokens -= self._usage.popleft()[1]
            excess = self.window_tokens + estimate - self.tpm_limit
            if self._usage and excess > 0:
                # Wait once for enough recorded usage to age out, not once per
                # completion. A single oversized estimate can run alone.
                for stamp, tokens in self._usage:
                    excess -= tokens
                    if excess <= 0:
                        break
                return 60 - (now - stamp)
        return 0.0

    def overload(self, generation: int, delay: float):
        self.cooldown = max(self.cooldown, time.monotonic() + delay)
        if generation != self.generation:
            return  # many peers can fail in the same wave; halve only once
        self.generation += 1
        self._successes = 0
        self._saturated = False
        self._recover_to = max(self._recover_to, self.limit)
        # A pool of 256 with 64 overlapping sends must actually slow down.
        # Keep the wave's peak through late replies. An isolated send gives
        # no measurement of simultaneous capacity.
        width = min(self.limit, self._wave_peak) if self._wave_peak > 1 else self.limit
        self.limit = max(1, width // 2)
        self._wave_peak = 0
        self._probe_recovery = False
        self._draining = 0
        self.stats.update(current_limit=self.limit, backoffs=self.generation)

    def transport_failure(self, generation: int, delay: float):
        """Pause a failing route. Only the next real request probes its recovery."""
        self.stats["transport_failures"] += 1
        if generation != self.generation:
            return
        self._faults += 1
        if self._faults >= _FAULT_THRESHOLD:
            # One slow stream is not congestion. A failed probe reopens the pause
            # immediately, and an old in-flight success cannot close it.
            self.overload(generation, max(3.0, delay))
            self.limit = self.stats["current_limit"] = 1
            self._probe_recovery = True
            self._draining = self._sending
            self.stats["transport_pauses"] += 1

    async def success(self, generation: int):
        # Recovery can restore the previous limit. Growth beyond it requires
        # real simultaneous sends, not a long series of low-volume turns.
        target = self.ceiling if self._saturated else self._recover_to
        if generation != self.generation or self._stopped:
            return
        self._faults = 0
        if self.limit >= target:
            return
        self._successes += 1
        if self._successes >= self.limit:
            # A broken connection can recover at startup speed. Explicit
            # congestion still calls for smaller increases.
            self._successes = 0
            growth = self.limit if not self.generation or self._probe_recovery else (self.limit + 3) // 4
            self.limit = min(target, self.limit + growth)
            self._wave_peak = self._sending
            self._saturated = False
            self.stats["current_limit"] = self.limit
            self._grant_slots()


@dataclass
class RunBudget:
    """One ledger for all models on the matrix event loop, including failed attempts."""

    max_tokens: int = 0
    max_cost_usd: float = 0
    tokens: int = 0
    cost_usd: float = 0
    stopped: str = ""
    gateway: RequestWindow | None = None

    def __post_init__(self):
        tokens, cost = _count(self.max_tokens), _nonnegative(self.max_cost_usd)
        if tokens is None or cost is None:
            raise ValueError("Run limits must be finite and non-negative")
        self.max_tokens, self.max_cost_usd = tokens, cost
        self._halted = asyncio.Event()
        self._windows: set[RequestWindow] = set()

    def register(self, *windows: RequestWindow):
        self._windows.update(windows)

    def stop(self, reason: str):
        self.stopped = self.stopped or reason
        self._halted.set()
        for window in self._windows:
            window.stop(self.stopped)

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
    if not val or not val.strip():
        return None
    val = val.strip()
    if m := _RESET_RE.fullmatch(val):
        return _nonnegative(sum(float(part or 0) * unit for part, unit in zip(m.groups(), (3600, 60, 1, .001))))
    return _nonnegative(val)


def _retry_after(headers: httpx.Headers) -> float | None:
    value = headers.get("retry-after")
    if value:
        seconds = _parse_reset(value)
        if seconds is not None:
            return seconds
        try:
            target = parsedate_to_datetime(value)
            if target.tzinfo is not None:
                return max(0.0, target.timestamp() - time.time())
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    milliseconds = _nonnegative(headers.get("retry-after-ms"))
    return milliseconds / 1000 if milliseconds is not None else None


def _reset_delay(headers: httpx.Headers, *, limited: bool = False) -> float | None:
    """Prefer exhausted windows; an unrelated token reset must not block a request reset."""
    exhausted, unspecified = [], []
    for suffix in ("-requests", "-tokens", ""):
        value = headers.get("x-ratelimit-reset" + suffix)
        if not suffix and not value:
            value = headers.get("ratelimit-reset")
        delay = _parse_reset(value)
        if delay is None:
            continue
        # Some gateways return Unix seconds or milliseconds instead of a duration.
        if delay >= 1e9:
            delay = (delay / 1000 if delay >= 1e12 else delay) - time.time()
            if delay < 0:
                continue
        remaining = headers.get("x-ratelimit-remaining" + suffix)
        if not suffix and remaining is None:
            remaining = headers.get("ratelimit-remaining")
        if _nonnegative(remaining) == 0:
            exhausted.append(delay)
        elif limited and remaining is None:
            unspecified.append(delay)
    return max(exhausted or unspecified, default=None)


def _error_tags(error: Any) -> set[str]:
    if not isinstance(error, dict):
        return set()
    return {str(error.get(k, "")).lower() for k in ("code", "type", "status")}


def error_status(status: int, error: Any) -> int:
    """Some compatible gateways carry provider errors inside an HTTP 200 stream."""
    info = error if isinstance(error, dict) else {}
    tags = _error_tags(error)
    if tags & {"insufficient_quota", "insufficient_credits", "billing_hard_limit_reached"}:
        return 402
    if tags & {"invalid_api_key", "authentication_error", "unauthenticated"}:
        return 401
    if status != 200:
        return status
    if code := _count(info.get("code")):
        if 400 <= code < 600:
            return code
    if tags & {"rate_limit_error", "rate_limit_exceeded", "resource_exhausted"}:
        return 429
    if tags & STREAM_INTERRUPTED:
        return 502
    if tags & {"overloaded_error", "server_error", "unavailable", "service_unavailable"}:
        return 503
    if "gateway_timeout" in tags:
        return 504
    if tags & {"upstream_error", "bad_gateway"}:
        return 502
    if "at capacity" in str(error).lower():
        return 503
    return status


def _is_content_filter(low: str, error: Any) -> bool:
    tags = _error_tags(error)
    if tags & {"content_filter", "content_policy_violation", "moderation_blocked"}:
        return True
    if "invalid_prompt" in tags and any(w in low for w in ("usage policy", "safety", "flagged")):
        return True
    # A schema error mentioning an unsupported 'content_filter' field isn't a refusal.
    message = str(error.get("message", "")).lower() if isinstance(error, dict) else low
    return message.strip().removesuffix(".") == "request blocked" or any(
        p in message for p in ("violating our usage policy", "blocked by safety", "blocked by the safety filter")
    )


async def _parse_sse(resp: httpx.Response, timing: AttemptTiming,
                     on_stream_output: Callable[[], None] | None) -> dict[str, Any]:
    """Reassemble OpenAI-compatible SSE chunks into a chat.completion object."""
    rid, model, role, finish = "", "", "assistant", None
    native_finish = None
    service_tier = None
    model_conflict = False
    content: list[str] = []
    reasoning: list[str] = []
    reasoning_content: list[str] = []
    refusal: list[str] = []
    reasoning_details: list[Any] = []
    tcs: dict[int, dict[str, Any]] = {}
    call_indexes: dict[str, int] = {}
    usage = {}
    provider = traces.current()
    extras = {}
    if provider is not None:
        # Keep references to in-flight fragments until a complete message replaces them.
        provider.update(usage=usage, partial=dict(content=content, reasoning=reasoning,
                        reasoning_content=reasoning_content, reasoning_details=reasoning_details,
                        refusal=refusal, tool_calls=tcs, extra=extras))
    timing.stage = "first_output"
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
        if provider is not None and chunk.get("provider"):
            provider["provider"] = chunk["provider"]
        if chunk.get("id"):
            rid = str(chunk["id"])
            if provider is not None:
                provider["id"] = rid
        if isinstance(chunk.get("service_tier"), str) and chunk["service_tier"]:
            service_tier = chunk["service_tier"]
        if chunk.get("model") is not None:
            reported = chunk["model"]
            if not isinstance(reported, str) or (model and reported and model != reported):
                model_conflict = True
            elif reported:
                model = reported
                if provider is not None:
                    provider["model"] = model
        # Some gateways report prompt/cache details early, then completion
        # counts and cost in the trailer. These are snapshots, not deltas.
        if isinstance(chunk.get("usage"), dict):
            for key, value in chunk["usage"].items():
                if isinstance(value, dict) and isinstance(usage.get(key), dict):
                    usage[key].update((k, v) for k, v in value.items() if v is not None)
                elif value is not None:
                    usage[key] = value
        if chunk.get("error") is not None:
            error = chunk["error"]
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            continue
        c0 = choices[0]
        if c0.get("error"):
            error = c0["error"]
        if c0.get("finish_reason"):
            finish = c0["finish_reason"]
            timing.stage = "trailer"
        if c0.get("native_finish_reason"):
            native_finish = c0["native_finish_reason"]
            if provider is not None:
                provider["native_finish_reason"] = native_finish
        delta = c0.get("delta")
        if not isinstance(delta, dict):
            continue
        if delta.get("role"):
            role = delta["role"]
        produced = False
        for key, parts in (("content", content), ("reasoning", reasoning),
                           ("reasoning_content", reasoning_content), ("refusal", refusal)):
            if isinstance(delta.get(key), str) and delta[key]:
                parts.append(delta[key])
                produced = True
        if details := delta.get("reasoning_details"):
            reasoning_details.extend(details if isinstance(details, list) else [details])
            produced = True
        for name in ("reasoning", "reasoning_content", "thinking", "thinking_blocks", "reasoning_summary"):
            value = delta.get(name)
            if isinstance(value, (list, dict)) or (name not in ("reasoning", "reasoning_content") and value):
                extras.setdefault(name, []).extend(value if isinstance(value, list) else [value])
                produced = True
        if isinstance(delta.get("content"), list):
            visible, thinking = traces.split_content(delta["content"])
            content.extend(visible)
            reasoning_details.extend(thinking)
            produced |= bool(delta["content"])
            if provider is not None:
                provider.setdefault("content_blocks", []).extend(delta["content"])
        for tc in delta.get("tool_calls") or ():
            if not isinstance(tc, dict):
                raise RequestRejected("Malformed streamed tool call")
            call_id = tc.get("id") or ""
            idx = tc.get("index")
            if not isinstance(call_id, str):
                raise RequestRejected("Invalid streamed tool ID")
            if idx is None:
                if call_id:
                    idx = call_indexes.get(call_id)
                    if idx is None:
                        idx = max(tcs, default=-1) + 1
                elif len(tcs) <= 1:
                    idx = next(iter(tcs), 0)
                else:
                    raise RequestRejected("Ambiguous tool fragment without an index or ID")
            if type(idx) is not int or idx < 0:
                raise RequestRejected("Invalid streamed tool index")
            if idx not in tcs:
                tcs[idx] = {"id": "", "type": "function", "function": {"name": "", "arguments": []}}
            cur = tcs[idx]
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
                        produced = True
                    if isinstance(v.get("arguments"), str) and v["arguments"]:
                        cur["function"]["arguments"].append(v["arguments"])
                        produced = True
                elif k == "function":
                    if v is not None:
                        raise RequestRejected("Malformed streamed tool function")
                elif k == "type" and v:
                    cur["type"] = v
                elif v is not None:
                    cur[k] = v
        if produced:
            timing.output(perf_counter())
            if on_stream_output is not None:
                on_stream_output()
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
    for key, values in extras.items():
        msg[key] = [msg[key], *values] if key in msg else values
    if tcs:
        # A single source file can arrive in thousands of small deltas.
        # Join once per call instead of copying the growing prefix each time.
        for call in tcs.values():
            fn = call["function"]
            fn["arguments"] = "".join(fn["arguments"])
        msg["tool_calls"] = [tcs[i] for i in sorted(tcs)]
    out: dict[str, Any] = {"id": rid, "object": "chat.completion", "model": model,
                           "choices": [{"index": 0, "message": msg, "finish_reason": finish}]}
    if native_finish:
        out["choices"][0]["native_finish_reason"] = native_finish
    if usage:
        out["usage"] = usage
    if service_tier:
        out["service_tier"] = service_tier
    if model_conflict:
        out["_model_conflict"] = True
    if error is not None:
        out["error"] = error
        out["_partial_output"] = any(v for k, v in msg.items() if k != "role")
    return out


def _compact_json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


class ActorRequest(dict):
    """Runner-owned: append-only messages and immutable tools/options."""

    def __init__(self, *, on_stream_output: Callable[[], None] | None = None,
                 attempts: list[dict] | None = None, **fields):
        super().__init__(fields)
        # Cohorts can share a client. Keep the watchdog callback local to this
        # actor and outside both the request payload and the transcript.
        self.on_stream_output = on_stream_output
        self.attempts = attempts
        self._history = fields["messages"]
        self._encoded = 0
        self._parts: list[bytes] = []
        self._layout = None

    def encode(self, adapted: dict, *, mutable_tail: int = 0) -> bytes:
        # Native Messages moves its cache breakpoints. Only freeze the prefix
        # that will never change, retaining the final marked results separately.
        end = len(self._history) - mutable_tail
        if adapted["messages"] is not self._history or not self._encoded <= end <= len(self._history):
            raise ValueError("Expected an append-only actor transcript")
        if end > self._encoded:
            block = _compact_json(self._history[self._encoded:end])[1:-1]
            self._parts.append((b"," if self._parts else b"") + block)
            self._encoded = end
        tail = b""
        if mutable_tail:
            tail = (b"," if self._parts else b"") + _compact_json(self._history[end:])[1:-1]

        # Encode the tools and options once. Ordered items include the position
        # of the same message list; option changes invalidate the envelope.
        layout = tuple(adapted.items())
        if layout != self._layout:
            i = tuple(adapted).index("messages")
            before, after = dict(layout[:i]), dict(layout[i + 1:])
            self._prefix = _compact_json(before)[:-1] + (b"," if before else b"") + b'"messages":['
            self._suffix = b"]" + (b"," if after else b"") + _compact_json(after)[1:]
            self._layout = layout
        return b"".join((self._prefix, *self._parts, tail, self._suffix))

    def release_encoded(self) -> None:
        """Drop duplicate Python objects only from an adapter's private wire buffer."""
        del self._history[:self._encoded]
        self._encoded = 0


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
        pacing: RequestWindow | None = None,
        cache_mode: str = "auto",
        http2: bool = False,
    ):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.pacing = pacing or RequestWindow(max_inflight=max_inflight, rpm_limit=rpm_limit, tpm_limit=tpm_limit)
        if type(max_retries) is not int or max_retries < 1:
            raise ValueError("max_retries must be a positive integer")
        self.max_retries = max_retries
        self.budget = budget or RunBudget(max_cost_usd=max_run_cost_usd)
        self.gateway = self.budget.gateway or RequestWindow(max_inflight=max_inflight)
        self.budget.register(self.pacing, self.gateway)
        self.request_timeout = _nonnegative(request_timeout)
        if not self.request_timeout:
            raise ValueError("Request timeout must be finite and positive")
        self._use_mct = False
        self._unsupported: set[str] = set()
        router = prompt_cache.is_openrouter(api_base)
        self._openrouter = router or cache_mode == "openrouter"
        self._routing = "openrouter" if router and cache_mode == "auto" else cache_mode
        self._hint_ready = asyncio.Event()
        self._checking_hints = False
        if router or cache_mode == "off":
            self._hint_ready.set()
        self.stats = {"requests": 0, "cancelled_requests": 0, "retries": 0, "rate_limits": 0, "incomplete_streams": 0,
                      "timeout_stages": {}, "last_timeout": None,
                      "cancellation_stages": {}, "last_cancellation": None,
                      "disabled_cache_fields": [], "usage_records": 0, "missing_usage_responses": 0,
                      "missing_usage_causes": {}, "json_fallback": False,
                      "concurrency": self.pacing.stats, **usage_counts({}), **timing_counts()}
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "SwarmOrg/1.0"}
        if self._openrouter:
            # Independent samples even if a gateway preset enables full response caching.
            headers["X-OpenRouter-Cache"] = "false"
        self._client = httpx.AsyncClient(
            http2=http2,
            timeout=httpx.Timeout(self.request_timeout, connect=30.0),
            limits=httpx.Limits(max_connections=max_inflight, max_keepalive_connections=max_inflight, keepalive_expiry=120.0),
            headers=headers,
        )

    def _adapt(self, req: dict[str, Any]) -> dict[str, Any]:
        body = dict(req)
        if self._use_mct and "max_tokens" in body:
            body["max_completion_tokens"] = body.pop("max_tokens")
        if self.stats["json_fallback"] and body.get("stream"):
            body["stream"] = False
        for field in self._unsupported:
            body.pop(field, None)
        return body

    def _learn_rejection(self, low: str, sent: dict, error) -> bool:
        # Match this rejected payload even if a peer already learned the fix.
        fields = (*prompt_cache.FIELDS, "reasoning_effort", "reasoning", "stream_options")
        rejected = prompt_cache.rejected_fields(low, sent, error, fields)
        if self._openrouter and "reasoning" in rejected and "reasoning_effort" not in sent:
            return False
        if rejected:
            self._unsupported.update(rejected)
            self.stats["disabled_cache_fields"] = sorted(self._unsupported.intersection(prompt_cache.FIELDS))
            if "stream_options" in rejected and (self.budget.max_tokens or self.budget.max_cost_usd):
                # A validation failure is safe to adapt. Never replay a successful
                # but unmetered stream under a spend cap.
                self.stats["json_fallback"] = True
            if not any(k in sent and k not in self._unsupported for k in prompt_cache.FIELDS):
                self._hint_ready.set()
        if "max_tokens" in sent and "max_completion_tokens" in low and "max_tokens" in low:
            self._use_mct = True
            return True
        return bool(rejected)

    def _check_headers(self, headers: httpx.Headers):
        if headers.get("x-openrouter-cache-status", "").strip().lower() == "hit":
            self.budget.stop("Gateway replayed a cached response; independent sampling required")
            self.budget.check()
        if self._routing == "auto" and headers.get("AH-Trace-Id"):
            self._routing = "axonhub"

    @asynccontextmanager
    async def admit(self, est: int, attempt: int, *, current=None):
        """Reserve both windows for one HTTP send, including a retry on either wire protocol."""
        while True:
            self.budget.check()
            delay = max(self.pacing.delay(est), self.gateway.delay(est))
            if delay:
                with waiting("rpm_ms"):
                    await self.budget._wait(delay)
                continue
            if self.pacing.reserved(est):
                with waiting("tpm_ms"):
                    await self.pacing.wait_for_reservation()
                continue
            if self.gateway.reserved(est):
                with waiting("tpm_ms"):
                    await self.gateway.wait_for_reservation()
                continue
            async with AsyncExitStack() as slots:
                with waiting("model_slot_ms"):
                    generation = await slots.enter_async_context(self.pacing)
                with waiting("shared_slot_ms"):
                    shared_generation = await slots.enter_async_context(self.gateway)
                self.budget.check()
                if current is not None and not current():
                    yield None
                    return
                if (generation != self.pacing.generation or shared_generation != self.gateway.generation
                        or self.pacing.delay(est) or self.gateway.delay(est)
                        or self.pacing.reserved(est) or self.gateway.reserved(est)):
                    continue
                self.pacing.start(est)
                self.gateway.start(est)
                self.stats["requests"] += 1
                self.stats["retries"] += int(attempt > 1)
                try:
                    record_admission(self.pacing, self.gateway)
                    yield generation, shared_generation
                finally:
                    self.gateway.finish(est, shared_generation)
                    self.pacing.finish(est, generation)
                return

    async def accept(self, epochs, headers):
        self._note_headers(headers)
        await self.pacing.success(epochs[0])
        await self.gateway.success(epochs[1])

    def backoff(self, epochs, attempt, status, headers, *, transport_fault=False, global_scope=False):
        """Apply one congestion signal per wave. Return delay and whether admission enforces it."""
        generation, shared_generation = epochs
        headers = headers or httpx.Headers()
        global_scope = global_scope or headers.get("x-ratelimit-scope", "").strip().lower() == "global"
        retry_after = _retry_after(headers)
        shared_cooldown = status in (429, 503, 529)
        if shared_cooldown and retry_after is None:
            retry_after = _reset_delay(headers, limited=True)
        if retry_after is not None:
            delay = retry_after
        elif shared_cooldown:
            # Span a 60s upstream RPM/capacity window instead of burning all retries in ~18s.
            delay = min(60.0, 3.0 * 2.0 ** (attempt - 1))
        else:
            delay = min(45.0, 1.5 * 1.8 ** (attempt - 1))
        delay += random.uniform(0, min(0.5, max(0.01, delay * 0.1)))
        if status == 429:
            self.stats["rate_limits"] += 1
        window, epoch = (self.gateway, shared_generation) if global_scope else (self.pacing, generation)
        if shared_cooldown:
            window.overload(epoch, delay)
        elif transport_fault or status in (408, 502, 504):
            window.transport_failure(epoch, delay)
        return delay, shared_cooldown

    @asynccontextmanager
    async def stream(self, url, raw, headers, *, shared_generation):
        async with self._client.stream("POST", url, content=raw, headers=headers) as response:
            traces.response_headers(response)
            self._check_headers(response.headers)
            # A connection probe can spend minutes streaming after a successful
            # handshake. Open one more shared slot, then require full replies
            # for further growth. A model pause or an explicit 429 stays intact.
            shared = self.gateway
            if (response.status_code == 200 and shared._probe_recovery
                    and shared.limit == 1 and shared_generation == shared.generation):
                self._note_headers(response.headers)
                await shared.success(shared_generation)
            yield response

    async def _post(self, url: str, raw: bytes, est: int, attempt: int, *, stream: bool,
                    routing: dict[str, str], timing: AttemptTiming, shared_generation: int,
                    on_stream_output: Callable[[], None] | None) -> tuple[int, httpx.Headers, dict[str, Any] | None, bytes]:
        saw_200 = False
        try:
            options = {"headers": routing} if routing else {}
            # HTTPX read timeouts alone do not bound a response that drips bytes.
            async with asyncio.timeout(self.request_timeout):
                if stream:
                    async with self.stream(url, raw, routing, shared_generation=shared_generation) as resp:
                        timing.stage = "body"
                        ct = (resp.headers.get("content-type") or "").lower()
                        if resp.status_code == 200:
                            saw_200 = True
                            self._hint_ready.set()
                            if "text/event-stream" in ct:
                                return 200, resp.headers, await _parse_sse(resp, timing, on_stream_output), b""
                        return resp.status_code, resp.headers, None, await resp.aread()
                resp = await self._client.post(url, content=raw, **options)
                traces.response_headers(resp)
                self._check_headers(resp.headers)
                return resp.status_code, resp.headers, None, resp.content
        except asyncio.CancelledError:
            # A peer can fail while this request is connecting or streaming.
            # We cannot infer whether the gateway received or billed it.
            self.stats["cancelled_requests"] += 1
            timing.record_interruption(self.stats, "cancellation", perf_counter(), attempt)
            raise
        except (*RESPONSE_ERRORS, RequestRejected) as exc:
            if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                timing.record_interruption(self.stats, "timeout", perf_counter(), attempt)
            if saw_200:
                # As with unreadable JSON, do not retry unknown spend under a hard cap.
                self._record({}, est, cause=type(exc).__name__)
            raise

    def _record(self, usage: dict, est: int, *, cause: str = "response"):
        counts = usage_counts(usage)
        self.stats["usage_records"] += 1
        for key, value in counts.items():
            self.stats[key] += value
        if not counts["tokens"]:
            self.stats["missing_usage_responses"] += 1
            causes = self.stats["missing_usage_causes"]
            causes[cause] = causes.get(cause, 0) + 1
        # Missing usage still consumes pacing capacity, never reported usage.
        self.pacing.record(counts["tokens"] or est)
        self.gateway.record(counts["tokens"] or est)
        self.budget.record(usage, counts)

    def _note_headers(self, headers: httpx.Headers):
        window = self.gateway if headers.get("x-ratelimit-scope", "").strip().lower() == "global" else self.pacing
        reset = _reset_delay(headers)
        if reset is not None:
            window.cooldown = max(window.cooldown, time.monotonic() + reset)
            return
        rem = _nonnegative(headers.get("x-ratelimit-remaining-tokens"))
        lim = _nonnegative(headers.get("x-ratelimit-limit-tokens"))
        if lim and rem is not None and rem <= window.inflight_estimate:
            reset = _parse_reset(headers.get("x-ratelimit-reset-tokens")) or 2.0
            window.cooldown = max(window.cooldown, time.monotonic() + min(4.0, max(0.4, reset * 0.15)))

    async def chat_completion(self, request_body: dict[str, Any]) -> dict[str, Any]:
        self.budget.check()
        turn_start = perf_counter()
        # Let one real request discover fast schema rejections. Never serialize
        # a cohort behind a slow first generation or send a separate probe.
        if not self._hint_ready.is_set() and any(k in request_body for k in prompt_cache.FIELDS):
            if not self._checking_hints:
                self._checking_hints = True
                release = asyncio.get_running_loop().call_later(_HINT_GRACE_SECONDS, self._hint_ready.set)
                try:
                    return await self._complete(request_body, turn_start)
                finally:
                    release.cancel()
                    self._hint_ready.set()
            await self._hint_ready.wait()
        return await self._complete(request_body, turn_start)

    async def _complete(self, request_body: dict[str, Any], turn_start: float) -> dict[str, Any]:
        url = f"{self.api_base}/chat/completions"
        adapted = None
        on_output = request_body.on_stream_output if isinstance(request_body, ActorRequest) else None
        attempts = request_body.attempts if isinstance(request_body, ActorRequest) else None
        for attempt in range(1, self.max_retries + 1):
            # Include hint negotiation, request preparation and window waits.
            # A previous HTTP send and its retry sleep belong to turn_ms only.
            queued = turn_start if attempt == 1 else perf_counter()
            headers = None
            status = None
            last_error = None
            transport_fault = global_scope = False
            try:
                while True:
                    self.budget.check()
                    body = self._adapt(request_body)
                    if body != adapted:
                        adapted = body
                        raw = request_body.encode(body) if isinstance(request_body, ActorRequest) else _compact_json(body)
                        est = len(raw) // 4 + 2000
                    # Peers can learn a different wire format while this actor queues.
                    async with self.admit(est, attempt, current=lambda: self._adapt(request_body) == adapted) as epochs:
                        if epochs is None:
                            continue
                        routing = prompt_cache.routing_headers(self._routing, request_body, adapted)
                        http_start = perf_counter()
                        clock = AttemptTiming(http_start, round(1000 * (http_start - queued), 3))
                        provider = traces.begin("chat/completions", adapted)
                        if provider is not None:
                            provider.update({k.lower(): v for k, v in routing.items() if k in prompt_cache.AXONHUB_HEADERS})
                        # Even on JSON fallback, observe the response status before
                        # reading the body so a broken HTTP 200 stays accountable.
                        cancelled = False
                        try:
                            status, headers, data, raw_resp = await self._post(
                                url, raw, est, attempt, stream=bool(request_body.get("stream")), routing=routing,
                                timing=clock, on_stream_output=on_output, shared_generation=epochs[1])
                        except asyncio.CancelledError:
                            cancelled = True
                            raise
                        finally:
                            http_end = perf_counter()
                            if provider is not None:
                                provider.update(status=status, cancelled=cancelled, **clock.metrics(http_end))
                            if attempts is not None:
                                attempts.append(dict(status=status, cancelled=cancelled,
                                                     http_ms=round(1000 * (http_end - http_start), 3)))
                    break
                streamed = data is not None
                if data is None:
                    try:
                        data = json.loads(raw_resp)
                    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                        if status == 200:
                            self._record({}, est, cause=type(exc).__name__)
                            raise
                        data = None
                usage = data.get("usage") if isinstance(data, dict) else None
                traces.chat_response(data)
                if attempts is not None and isinstance(data, dict):
                    attempts[-1].update(usage=usage, service_tier=data.get("service_tier"))
                error = data.get("error") if isinstance(data, dict) else None
                choices = data.get("choices") if isinstance(data, dict) else None
                choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
                error = error or choice.get("error")
                if status != 200 and not error and isinstance(data, dict):
                    error = data
                last_error = error
                interrupted = bool(error and _error_tags(error) & STREAM_INTERRUPTED)
                # Partial output can be billable even when a gateway ends the stream with an error.
                if usage or (status == 200 and (not error or interrupted or (streamed and data.get("_partial_output")))):
                    self._record(usage or {}, est, cause="upstream_error" if error else "response")
                if streamed and data.get("_model_conflict"):
                    raise ModelIdentityError("Gateway returned conflicting model IDs in one stream")
                if status == 200:
                    if not isinstance(data, dict):
                        raise RequestRejected("Expected a chat completion object")
                    finish, msg = choice.get("finish_reason"), choice.get("message")
                    if error:
                        status, detail = error_status(status, error), str(error)
                        if interrupted and status == 502:
                            # A broken stream is not evidence that every actor is over capacity.
                            raise _IncompleteStream(detail[:400])
                    elif finish == "error":
                        status, detail = 502, "Upstream generation failed"
                    elif isinstance(msg, dict):
                        calls = msg.get("tool_calls") or []
                        native = str(choice.get("native_finish_reason") or "").lower()
                        if finish != "content_filter" and native in ("max_tokens", "max_output_tokens", "length"):
                            choice["finish_reason"] = finish = "length"
                        if streamed or (self._openrouter and isinstance(request_body, ActorRequest)):
                            if not finish:
                                raise _IncompleteStream("Incomplete stream without finish_reason")
                            if finish == "tool_calls" and not calls:
                                raise _IncompleteStream("Stream finished without its tool calls")
                            if finish not in ("length", "content_filter") and any(
                                not c.get("id") or not c.get("function", {}).get("name") for c in calls
                            ):
                                raise _IncompleteStream("Incomplete streamed tool call")
                        if self._openrouter and calls and finish not in ("length", "content_filter"):
                            # Decode once before returning any actions. A cut-off
                            # sibling must never cause a partial batch to execute.
                            try:
                                data["_decoded_arguments"] = [
                                    raw if isinstance(raw, dict) else json.loads(raw, object_pairs_hook=unique_fields)
                                    for raw in (c["function"].get("arguments") for c in calls)
                                ]
                            except (TypeError, ValueError) as exc:
                                raise _IncompleteStream("Incomplete tool arguments") from exc
                        if calls or msg.get("content") or msg.get("refusal") or finish in ("length", "content_filter"):
                            await self.accept(epochs, headers)
                            # Operator-only metadata; only choice.message enters the next request.
                            timing = {
                                **clock.metrics(http_end),
                                "turn_ms": round(1000 * (http_end - turn_start), 3),
                                "attempts": attempt,
                                "cache_hints": [name for name in prompt_cache.FIELDS if name in adapted] + list(routing),
                            }
                            for key, value in timing_counts(timing).items():
                                self.stats[key] += value
                            data["_timing"] = timing
                            return data
                        detail, status = "Empty assistant message", None
                    else:
                        detail, status = "Empty choices/message", None
                else:
                    status = error_status(status, error)
                    detail = raw_resp.decode("utf-8", "replace")
            except _IncompleteStream as exc:
                # The actor has not seen this message and no tools in it have been dispatched.
                if provider is not None:
                    provider.update(failure_kind="incomplete_stream", failure_stage=clock.stage)
                self.stats["incomplete_streams"] += 1
                transport_fault = True
                detail, status = str(exc), None
            except RESPONSE_ERRORS as exc:
                if provider is not None:
                    provider.update(failure_kind=type(exc).__name__, failure_stage=clock.stage)
                detail = f"{type(exc).__name__}: {exc}"
                status = None
                transport_fault = isinstance(exc, TRANSPORT_ERRORS)
                # Connection establishment targets the common gateway. A slow
                # generation or an unscoped 502 only implicates this model.
                global_scope = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))

            low = detail.lower()
            if provider is not None:
                provider["status"] = status
            if attempts is not None:
                # A truncated 200 stream is a failed attempt, not a completed response.
                attempts[-1]["status"] = status
            if status in AUTH_FATAL:
                self.budget.stop(f"Provider rejected credentials or billing (HTTP {status})")
                self.budget.check()
            if any(s in low for s in ("context length", "maximum context", "context_length_exceeded",
                                      "context window", "prompt is too long")):
                raise ContextLengthError(detail[:300])
            if status in (400, 422) or (status == 200 and last_error):
                if self._learn_rejection(low, adapted, last_error) and attempt < self.max_retries:
                    continue
            if status is not None and status not in RETRYABLE:
                if _is_content_filter(low, last_error):
                    raise ContentFilterError(detail[:300])
                raise RequestRejected(f"HTTP {status}: {detail[:400]}")
            delay, shared_cooldown = self.backoff(epochs, attempt, status, headers, transport_fault=transport_fault,
                                                  global_scope=global_scope)
            self.budget.check()  # A billed failure may have exhausted the invocation budget.
            if attempt == self.max_retries:
                raise RetryExhausted(f"Request failed after {attempt} attempts ({status}): {detail[:400]}", delay)
            if attempts is not None:
                attempts[-1]["backoff_ms"] = round(1000 * delay, 3)
            if provider is not None:
                provider["backoff_ms"] = round(1000 * delay, 3)
            if not shared_cooldown:  # All callers observe 429/503 cooldowns at dispatch.
                with waiting("retry_ms"):
                    await self.budget._wait(delay)

    async def close(self) -> None:
        await self._client.aclose()
