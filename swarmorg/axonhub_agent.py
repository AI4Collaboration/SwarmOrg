"""OpenRouter and AxonHub adapter with provider-reported reasoning and tool calls."""
import asyncio
from functools import partial
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from time import perf_counter
from typing import Any
from urllib.parse import urlparse
import weakref

import httpx

from swarmorg import pilot_timing, prompt_cache, settings, telemetry, traces
from swarmorg.client import (
    AUTH_FATAL, RESPONSE_ERRORS, RETRYABLE, ActorRequest, ChatClient, ContentFilterError, ContextLengthError,
    RequestRejected, RetryExhausted, RequestWindow, RunBudget, error_status,
)
from swarmorg.identity import ModelIdentityError, response_ids, validate_deployments
from swarmorg.scoring import unique_fields


def _default_models() -> dict[str, str]:
    cfg = settings.load_config()
    merged: dict[str, str] = {}
    for alias, entry in cfg["models"].items():
        merged[alias] = entry["model_id"]
    for extra in (cfg["turn_ablation"]["extra_models"], cfg["portfolio_extra_models"]):
        for alias, entry in extra.items():
            merged[alias] = entry["model_id"]
    return merged


DEFAULT_MODELS: dict[str, str] = _default_models()
_DEFAULT_CATALOG: dict[str, dict[str, str]] = {alias: {"model_id": mid} for alias, mid in DEFAULT_MODELS.items()}
_THINKING_MODES = ("high", "medium", "low", "none")
_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str, RequestWindow | None], ChatClient]] = (
    weakref.WeakKeyDictionary()
)


def resolve_model_id(alias: str) -> str:
    mapping = dict(DEFAULT_MODELS)
    if raw := os.environ.get("SWARMORG_MODEL_MAP", "").strip():
        override = (json.loads(Path(raw).expanduser().read_bytes(), object_pairs_hook=unique_fields)
                    if not raw.lstrip().startswith("{") else json.loads(raw, object_pairs_hook=unique_fields))
        if not isinstance(override, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                                     for k, v in override.items()):
            raise ValueError("SWARMORG_MODEL_MAP must map model aliases to nonempty deployment IDs")
        mapping.update({k: v.strip() for k, v in override.items()})
        validate_deployments(_DEFAULT_CATALOG, {a: mapping[a] for a in DEFAULT_MODELS})
    if alias not in mapping:
        raise ValueError(f"Unknown pilot model alias {alias!r}; set SWARMORG_MODEL_MAP or use {sorted(mapping)}")
    return mapping[alias]


def resolve_thinking_level() -> str | None:
    level = os.environ.get("SWARMORG_THINKING_LEVEL", "high").strip().lower()
    if level not in _THINKING_MODES:
        raise ValueError(f"Expected SWARMORG_THINKING_LEVEL in {_THINKING_MODES}, got {level!r}")
    return None if level == "none" else level


def resolve_service_tier() -> str | None:
    """Opt in to a Chat Completions tier without changing unconfigured runs."""
    tier = os.environ.get("SWARMORG_SERVICE_TIER", "").strip().lower()
    if tier not in ("", "default", "priority"):
        raise ValueError("SWARMORG_SERVICE_TIER must be default, priority or unset")
    return tier or None


def _is_anthropic_model(model_id: str) -> bool:
    low = model_id.lower()
    return low.startswith(("anthropic/", "claude-")) or ".anthropic.claude-" in low


def _use_anthropic_messages(api_base: str, model_id: str) -> bool:
    if os.environ.get("SWARMORG_ANTHROPIC_MESSAGES", "1").strip() == "0":
        return False
    if prompt_cache.is_openrouter(api_base) or _cache_mode(api_base) == "openrouter":
        return False
    return _is_anthropic_model(model_id)


def _anthropic_messages_url(api_base: str) -> str:
    base = api_base.rstrip("/")
    if base.endswith("/v1"):
        return base + "/messages"
    return base + "/v1/messages"


def _expected_anthropic_ids(model_id: str) -> set[str]:
    tail = model_id.rsplit("/", 1)[-1].split(":", 1)[0]
    low = tail.lower()
    if ".anthropic." in low:
        tail = tail[low.index(".anthropic.") + len(".anthropic."):]
    elif low.startswith("anthropic."):
        tail = tail[len("anthropic."):]
    alt = tail.replace(".", "-")
    dot = tail.replace("-5-6", "-5.6").replace("-5-5", "-5.5").replace("-4-5", "-4.5")
    return {model_id, tail, alt, dot, f"anthropic/{tail}", f"anthropic/{alt}", f"anthropic/{dot}"}


def _gateway() -> str:
    base = os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
    if not base:
        raise RuntimeError("Set OPENAI_BASE_URL to the gateway /v1 endpoint for swarmorg.axonhub_agent")
    parsed = urlparse(base)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.port == 0):
        raise ValueError("Expected an HTTP(S) gateway URL without credentials, query or fragment")
    return base


def _http2():
    return os.environ.get("SWARMORG_HTTP2", "0") == "1"


def _cache_mode(base: str) -> str:
    mode = os.environ.get("SWARMORG_PROMPT_CACHE", "axonhub").strip()
    if prompt_cache.is_openrouter(base) and mode in ("auto", "axonhub"):
        return "openrouter"
    return mode


def pilot_profile(model: str) -> dict:
    """Bind routing and inference settings without putting credentials in the registration."""
    base, deployment = _gateway(), resolve_model_id(model)
    catalog_id = DEFAULT_MODELS.get(model, deployment)
    messages = _use_anthropic_messages(base, deployment)
    cache = _cache_mode(base)
    prompt_cache.hint_fields(cache, base, catalog_id)
    max_tokens = int(os.environ.get("SWARMORG_MAX_OUTPUT_TOKENS", "65536"))
    if max_tokens < 1:
        raise ValueError("SWARMORG_MAX_OUTPUT_TOKENS must be positive")
    max_retries = int(os.environ.get("SWARMORG_MAX_RETRIES", "10"))
    request_timeout = float(os.environ.get("SWARMORG_REQUEST_TIMEOUT", "600"))
    if max_retries < 1 or not math.isfinite(request_timeout) or request_timeout <= 0:
        raise ValueError("Expected positive SWARMORG_MAX_RETRIES and finite positive SWARMORG_REQUEST_TIMEOUT")
    expected_ids = _expected_anthropic_ids(catalog_id) if messages else response_ids(catalog_id)
    if messages and _expected_anthropic_ids(deployment) & expected_ids:
        expected_ids = expected_ids | {deployment}
    return dict(endpoint_sha256=sha256(base.encode()).hexdigest(), deployment=deployment,
                http_attempts=max_retries, request_timeout_seconds=request_timeout,
                protocol="messages" if messages else "chat/completions", http2_enabled=_http2(),
                response_ids=sorted(expected_ids),
                requested_tier=None if messages else resolve_service_tier(),
                thinking_level=resolve_thinking_level(), prompt_cache=cache, max_output_tokens=max_tokens)


def client_limit(default=256):
    value = int(os.environ.get("SWARMORG_CLIENT_MAX_INFLIGHT", default))
    if value < 1:
        raise ValueError("SWARMORG_CLIENT_MAX_INFLIGHT must be positive")
    return value


def bind_chat(limits, cell):
    """Use the pilot windows on each HTTP send, leaving both free during backoff."""
    return partial(make_agent, model=cell["model"], seed=cell["seed"], bundle=cell["bundle"],
                   budget=limits.budget, pacing=limits.local[cell["model"]])


def _client_for(api_base: str, api_key: str, model_id: str, *, max_retries: int, request_timeout: float,
                budget: RunBudget | None = None, pacing: RequestWindow | None = None) -> ChatClient:
    loop = asyncio.get_running_loop()
    pool = _CLIENTS.setdefault(loop, {})
    key = (api_base, model_id, pacing)
    client = pool.get(key)
    if client is None:
        max_inflight = pacing.ceiling if pacing is not None else client_limit()
        cache_mode = _cache_mode(api_base)
        client = ChatClient(
            api_base=api_base, api_key=api_key, model_id=model_id,
            max_retries=max_retries, request_timeout=request_timeout,
            budget=budget, pacing=pacing, cache_mode=cache_mode, max_inflight=max_inflight, http2=_http2(),
        )
        pool[key] = client
    return client


async def close_clients() -> None:
    loop = asyncio.get_running_loop()
    for client in (_CLIENTS.pop(loop, None) or {}).values():
        await client.close()


def _record_step_telemetry(data: dict[str, Any], *, requested_tier=None) -> None:
    timing = data.get("_timing") or data
    raw_usage = data.get("usage")
    counts = telemetry.usage_counts(raw_usage) if isinstance(raw_usage, dict) else {}
    req_ms = float(timing.get("http_ms") or 0.0)
    throttle_ms = float(timing.get("backoff_ms") or 0.0)
    kw: dict[str, Any] = {}
    if counts.get("prompt_reports"):
        kw["prompt_tokens"] = counts["prompt_tokens"]
    if counts.get("completion_reports"):
        kw["completion_tokens"] = counts["completion_tokens"]
    if counts.get("reasoning_reports"):
        kw["reasoning_tokens"] = counts["reasoning_tokens"]
    if counts.get("tokens"):
        kw["total_tokens"] = counts["tokens"]
    if counts.get("cache_read_reports"):
        kw["cached_tokens"] = counts["cached_tokens"]
    if counts.get("cache_write_reports"):
        kw["cache_write_tokens"] = counts["cache_write_tokens"]
    if counts.get("cost_reports"):
        kw["cost_usd"] = counts["cost_usd"]
    pilot_timing.record_api(req_ms, status=data.get("status", 200), throttle_ms=throttle_ms,
                            cancelled=data.get("cancelled", False),
                            requested_tier=requested_tier, service_tier=data.get("service_tier"), **kw)


def _tool_output(result: str | dict) -> str:
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def _tool_input(raw):
    """Keep malformed arguments distinct from a valid zero-argument read()."""
    try:
        value = json.loads(raw, object_pairs_hook=unique_fields) if isinstance(raw, str) else raw
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {"_invalid_arguments": True}


async def _parse_messages(resp, usage):
    blocks: dict[int, dict[str, Any]] = {}
    provider = traces.current()
    if provider is not None:
        provider.update(partial=blocks, usage=usage)
    stop_reason: str | None = None
    served_model: str | None = None
    saw_message_stop = False
    stream_err: Any = None
    async for line in resp.aiter_lines():
        if not line or not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        ev = json.loads(raw)
        etype = ev.get("type")
        if etype == "error":
            stream_err = ev.get("error") or ev
            break
        if etype == "message_start":
            m = ev.get("message") or {}
            served_model = m.get("model")
            if provider is not None:
                provider.update(id=m.get("id"), model=served_model)
            for k, v in (m.get("usage") or {}).items():
                if v is not None:
                    usage[k] = v
        elif etype == "content_block_start":
            idx = int(ev["index"])
            cb = ev["content_block"]
            btype = cb["type"]
            if btype == "thinking":
                blocks[idx] = {"type": "thinking", "thinking": [cb.get("thinking", "")],
                               "signature": [cb.get("signature", "")]}
            elif btype == "redacted_thinking":
                blocks[idx] = {"type": "redacted_thinking", "data": cb.get("data", "")}
            elif btype == "text":
                blocks[idx] = {"type": "text", "text": [cb.get("text", "")]}
            elif btype == "tool_use":
                blocks[idx] = {**cb, "_json": []}
            elif provider is not None:
                provider.setdefault("other_blocks", {})[idx] = cb
            pilot_timing.heartbeat()
        elif etype == "content_block_delta":
            idx = int(ev["index"])
            dl = ev["delta"]
            dtype = dl.get("type")
            cur = blocks.get(idx)
            if cur is not None:
                if dtype == "thinking_delta":
                    cur["thinking"].append(dl.get("thinking", ""))
                elif dtype == "signature_delta":
                    cur["signature"].append(dl.get("signature", ""))
                elif dtype == "text_delta":
                    cur["text"].append(dl.get("text", ""))
                elif dtype == "input_json_delta":
                    cur["_json"].append(dl.get("partial_json", ""))
                elif provider is not None:
                    provider.setdefault("other_deltas", []).append([idx, dl])
            elif provider is not None:
                provider.setdefault("other_deltas", []).append([idx, dl])
            pilot_timing.heartbeat()
        elif etype == "message_delta":
            stop_reason = (ev.get("delta") or {}).get("stop_reason") or stop_reason
            if provider is not None:
                provider["finish_reason"] = stop_reason
            for k, v in (ev.get("usage") or {}).items():
                if v is not None:
                    usage[k] = v
        elif etype == "message_stop":
            saw_message_stop = True

    if stream_err is not None:
        return None, [], served_model, stream_err
    if not saw_message_stop or stop_reason is None:
        return None, [], served_model, None
    ordered = [blocks[idx] for idx in sorted(blocks)]
    for b in ordered:
        if b["type"] == "text":
            b["text"] = "".join(b["text"])
        elif b["type"] == "thinking":
            b["thinking"] = "".join(b["thinking"])
            b["signature"] = "".join(b["signature"])
    calls = [b for b in ordered if b["type"] == "tool_use"]
    if stop_reason == "tool_use" and not calls:
        return None, [], served_model, None
    for b in calls:
        if stop_reason not in ("max_tokens", "refusal") and (not b.get("id") or not b.get("name")):
            return None, [], served_model, None
        raw_json = "".join(b.pop("_json"))
        b["input"] = _tool_input(raw_json or b.get("input", {}))
        if provider is not None and raw_json and b["input"] == {"_invalid_arguments": True}:
            provider.setdefault("invalid_tool_inputs", []).append(raw_json)
    if provider is not None:
        provider["blocks"] = ordered
        provider.pop("partial")
    return stop_reason, ordered, served_model, None


async def _stream_anthropic_turn(client: ChatClient, url, payload: ActorRequest, headers, *,
                                 expected_ids, model_alias, mutable_tail):
    """Share per-send rate limits, backoff and recovery with Chat Completions."""
    raw = payload.encode(payload, mutable_tail=mutable_tail)
    for attempt in range(1, client.max_retries + 1):
        status = response_headers = None
        usage = {}
        global_scope = False
        async with client.admit(len(raw) // 4 + 2000, attempt) as epochs:
            t0 = perf_counter()
            provider = traces.begin("messages", payload)
            if provider is not None:
                provider.update({k.lower(): headers[k] for k in prompt_cache.AXONHUB_HEADERS if k in headers})
            try:
                response = client.stream(url, raw, headers, shared_generation=epochs[1])
                async with asyncio.timeout(client.request_timeout), response as resp:
                    response_headers = resp.headers
                    status = resp.status_code
                    if status != 200:
                        detail = (await resp.aread()).decode("utf-8", "replace")
                        try:
                            data = json.loads(detail)
                        except ValueError:
                            data = None
                        if isinstance(data, dict):
                            status = error_status(status, data.get("error") or data)
                    else:
                        stop, blocks, served, error = await _parse_messages(resp, usage)
                        if error:
                            detail = json.dumps(error)
                            status = error_status(200, error)
                        elif not stop:
                            status, detail = None, "Incomplete Anthropic message or tool call"
                            if provider is not None:
                                provider.update(failure_kind="incomplete_stream", failure_stage="body")
                            client.stats["incomplete_streams"] += 1
                        elif not isinstance(served, str) or served not in expected_ids:
                            _record_step_telemetry(dict(http_ms=round(1000 * (perf_counter() - t0), 3),
                                                        status=200, usage=usage))
                            raise ModelIdentityError(
                                f"Expected {client.model_id!r} response for {model_alias!r}, got {served!r}"
                            )
                        else:
                            await client.accept(epochs, response_headers)
                            return stop, blocks, usage, served, round(1000 * (perf_counter() - t0), 3)
            except asyncio.CancelledError:
                if provider is not None:
                    provider["cancelled"] = True
                _record_step_telemetry(dict(http_ms=1000 * (perf_counter() - t0), status=None,
                                            usage=usage, cancelled=True))
                raise
            except RESPONSE_ERRORS as exc:
                if provider is not None:
                    provider.update(failure_kind=type(exc).__name__,
                                    failure_stage="request" if response_headers is None else "body")
                detail, status = f"{type(exc).__name__}: {exc}", None
                global_scope = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
            finally:
                if provider is not None:
                    provider.update(status=status, http_ms=round(1000 * (perf_counter() - t0), 3))

        timing = dict(http_ms=round(1000 * (perf_counter() - t0), 3), status=status, usage=usage)
        low = detail.lower()
        if status is None or status in RETRYABLE:
            delay, shared = client.backoff(epochs, attempt, status, response_headers,
                                           transport_fault=status is None, global_scope=global_scope)
            if attempt < client.max_retries:
                timing["backoff_ms"] = round(1000 * delay, 3)
                if provider is not None:
                    provider["backoff_ms"] = timing["backoff_ms"]
            _record_step_telemetry(timing)
            if attempt == client.max_retries:
                raise RetryExhausted(f"Messages failed after {attempt} attempts: {detail[:300]}", delay)
            if not shared:
                with pilot_timing.waiting("retry_ms"):
                    await client.budget._wait(delay)
            continue

        _record_step_telemetry(timing)
        if status in AUTH_FATAL:
            client.budget.stop(f"Provider rejected credentials or billing (HTTP {status})")
            client.budget.check()
        if "context length" in low or "prompt is too long" in low or "too many tokens" in low:
            raise ContextLengthError(detail[:300])
        if (status in (400, 422) and "output_config" in payload
                and attempt < client.max_retries and any(k in low for k in ("adaptive", "output_config", "display"))):
            # Keep the negotiated format on this conversation's subsequent turns.
            budget_tok = max(1024, min(16384, payload["max_tokens"] // 2))
            payload["thinking"] = {"type": "enabled", "budget_tokens": budget_tok}
            del payload["output_config"]
            raw = payload.encode(payload, mutable_tail=mutable_tail)
            continue
        if any(w in low for w in ("content_filter", "usage policy", "safety", "blocked")):
            raise ContentFilterError(detail[:300])
        raise RequestRejected(f"HTTP {status}: {detail[:400]}")


def _make_anthropic_step(
    prompt: str,
    tools: dict[str, dict],
    *,
    cache_mode: str,
    api_base: str,
    api_key: str,
    model_alias: str,
    model_id: str,
    expected_ids: set[str],
    effort: str | None,
    max_tokens: int,
    max_retries: int,
    request_timeout: float,
    budget: RunBudget | None,
    pacing: RequestWindow | None,
):
    url = _anthropic_messages_url(api_base)
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01",
               "anthropic-beta": "interleaved-thinking-2025-05-14"}
    use_cache = cache_mode != "off"
    if cache_mode == "axonhub":
        conversation = prompt_cache.new_conversation(("prompt_cache_key",))
        headers.update(prompt_cache.routing_headers(cache_mode, conversation, {}))

    anth_tools = [
        {"name": name, "description": spec["description"], "input_schema": spec["parameters"]}
        for name, spec in tools.items()
    ]
    if anth_tools and use_cache:
        anth_tools[-1] = {**anth_tools[-1], "cache_control": {"type": "ephemeral"}}

    first_block: dict[str, Any] = {"type": "text", "text": prompt}
    if use_cache:
        first_block["cache_control"] = {"type": "ephemeral"}
    history: list[dict[str, Any]] = [{"role": "user", "content": [first_block]}]
    payload = ActorRequest(model=model_id, max_tokens=max_tokens, stream=True, tools=anth_tools, messages=history)
    if effort:
        payload["thinking"] = {"type": "adaptive", "display": "summarized"}
        payload["output_config"] = {"effort": effort}
    pending_ids: list[str] = []

    async def step(results: list[dict | str]):
        nonlocal pending_ids
        mutable_tail = 0
        if results:
            if len(results) != len(pending_ids):
                raise ValueError("Mismatched tool result count in axonhub_agent")
            tool_blocks: list[dict[str, Any]] = []
            for tc_id, res in zip(pending_ids, results, strict=True):
                tool_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": tc_id,
                    "content": _tool_output(res),
                })
            if use_cache:
                # The tools and opening have fixed breakpoints. Keep one extra
                # result marked when a long turn exceeds Claude's 20-block lookup.
                gap = len(history[-1]["content"]) + len(tool_blocks)
                mutable_tail = 3 if len(history) >= 2 and gap >= 20 else 1
                for previous in history[:-mutable_tail:2]:
                    previous["content"][-1].pop("cache_control", None)
                tool_blocks[-1]["cache_control"] = {"type": "ephemeral"}
            history.append({"role": "user", "content": tool_blocks})
            pending_ids = []

        client = _client_for(api_base, api_key, model_id, max_retries=max_retries, request_timeout=request_timeout,
                             budget=budget, pacing=pacing)
        stop_reason, blocks, usage, served_model, http_ms = await _stream_anthropic_turn(
            client, url, payload, headers, expected_ids=expected_ids, model_alias=model_alias,
            mutable_tail=mutable_tail,
        )
        payload.release_encoded()
        _record_step_telemetry({"usage": usage, "http_ms": http_ms})

        cot_parts = [b["thinking"] for b in blocks if b["type"] == "thinking" and b.get("thinking")]
        cot_text = "\n\n".join(cot_parts)
        text_parts = [b["text"] for b in blocks if b["type"] == "text" and b.get("text")]
        visible_text = "".join(text_parts)
        cot_meta: dict[str, Any] = {"adapter_model": served_model}
        if cot_text:
            cot_meta["reasoning_content"] = cot_text

        if stop_reason == "max_tokens":
            return {"finish_reason": "length", "content": visible_text or None, **cot_meta}
        if stop_reason == "refusal":
            return {"finish_reason": "content_filter", "content": visible_text or None, **cot_meta}

        tool_uses = [b for b in blocks if b["type"] == "tool_use"]
        if not tool_uses:
            final_text = visible_text.strip() or "Completed."
            history.append({"role": "assistant", "content": blocks or [{"type": "text", "text": final_text}]})
            return {"final": final_text, **cot_meta}

        actions = [(tu["name"], tu["input"]) for tu in tool_uses]
        pending_ids = [tu["id"] for tu in tool_uses]
        history.append({"role": "assistant", "content": blocks})
        return {"actions": actions, "content": visible_text or None, **cot_meta}

    step.accepts_json_results = True
    return step


def make_agent(member: str, prompt: str, tools: dict[str, dict], *, model: str, seed: int, bundle: int,
               budget: RunBudget | None = None, pacing: RequestWindow | None = None):
    """Create a stateful per-member step coroutine with provider-reported reasoning and tool calls."""
    del seed, bundle
    api_base = _gateway()
    profile = pilot_profile(model)
    api_key = settings.resolve_api_key(api_base=api_base)
    model_id = profile["deployment"]
    effort = profile["thinking_level"]
    max_tokens = profile["max_output_tokens"]
    max_retries = profile["http_attempts"]
    request_timeout = profile["request_timeout_seconds"]

    if profile["protocol"] == "messages":
        return _make_anthropic_step(
            prompt, tools, cache_mode=profile["prompt_cache"],
            api_base=api_base, api_key=api_key, model_alias=model, model_id=model_id,
            expected_ids=set(profile["response_ids"]),
            effort=effort, max_tokens=max_tokens, max_retries=max_retries, request_timeout=request_timeout,
            budget=budget, pacing=pacing,
        )

    expected = profile["response_ids"]
    cache_mode = profile["prompt_cache"]
    router = prompt_cache.is_openrouter(api_base) or cache_mode == "openrouter"
    hints = prompt_cache.hint_fields(cache_mode, api_base, DEFAULT_MODELS.get(model, model_id))
    conv_hints = prompt_cache.new_conversation(hints)

    openai_tools = [
        {"type": "function", "function": {"name": name, "description": spec["description"],
                                          "parameters": spec["parameters"]}}
        for name, spec in tools.items()
    ]
    history: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    pending_ids: list[str] = []
    # The append-only encoder caches the tools and previously encoded messages.
    # Keep one request per member, never one per turn or one shared between members.
    attempts: list[dict] = []
    req = ActorRequest(
        model=model_id, tools=openai_tools, messages=history, stream=True,
        on_stream_output=pilot_timing.heartbeat, attempts=attempts,
        stream_options={"include_usage": True}, max_tokens=max_tokens, **conv_hints,
    )
    req.actor = member
    if router:
        # Never let the gateway silently drop the middle of an actor's history.
        req["plugins"] = [{"id": "context-compression", "enabled": False}]
        req["provider"] = {"require_parameters": True}
        if DEFAULT_MODELS.get(model, model_id).startswith("openai/"):
            req["provider"]["ignore"] = ["amazon-bedrock"]
        if effort:
            req["reasoning"] = {"effort": effort}
    elif effort:
        req.update(reasoning_effort=effort, reasoning={"effort": effort, "summary": "auto"})
    tier = profile["requested_tier"]
    if tier:
        req["service_tier"] = tier

    async def step(results: list[dict | str]):
        nonlocal pending_ids
        if results:
            if len(results) != len(pending_ids):
                raise ValueError("Mismatched tool result count in axonhub_agent")
            for tc_id, res in zip(pending_ids, results, strict=True):
                history.append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": _tool_output(res),
                })
            pending_ids = []

        client = _client_for(api_base, api_key, model_id,
                             max_retries=max_retries, request_timeout=request_timeout, budget=budget, pacing=pacing)
        attempts.clear()
        try:
            data = await client.chat_completion(req)
            req.release_encoded()
        finally:
            for attempt in attempts:
                _record_step_telemetry(attempt, requested_tier=tier)
        if not attempts:
            if traces.current() is None:
                traces.begin("chat/completions", req)
                traces.chat_response(data)
            _record_step_telemetry(data, requested_tier=tier)
        reported = data.get("model")
        if not isinstance(reported, str) or reported not in expected:
            raise ModelIdentityError(f"Expected {model_id!r} response for {model!r}, got {reported!r}")
        if tier == "priority" and data.get("service_tier") not in (None, "", "priority", "fast"):
            raise RequestRejected(f"Requested priority, gateway reported {data['service_tier']!r}")
        choice = data["choices"][0]
        finish = choice.get("finish_reason")
        msg = choice["message"]
        cot_meta = {k: msg[k] for k in traces.REASONING_FIELDS if msg.get(k)}
        cot_meta["adapter_model"] = reported
        if isinstance(msg.get("content"), list):
            visible, thinking = traces.split_content(msg["content"])
            if thinking:
                cot_meta.setdefault("thinking_blocks", thinking)
            msg = dict(msg, content="".join(visible))
        if finish in ("length", "content_filter"):
            return {"finish_reason": finish, "content": msg.get("content"), **cot_meta}
        tcs = msg.get("tool_calls") or []
        if not tcs:
            text = (msg.get("content") or msg.get("refusal") or "").strip() or "Completed."
            history.append({"role": "assistant", "content": text})
            return {"final": text, **cot_meta}

        actions: list[tuple[str, dict[str, Any]]] = []
        clean_tcs: list[dict[str, Any]] = []
        pending_ids = []
        decoded = data.get("_decoded_arguments") if router else None
        for i, tc in enumerate(tcs):
            fn = tc["function"]
            name = fn["name"]
            raw_args = fn.get("arguments", "{}")
            args = _tool_input(raw_args) if decoded is None else decoded[i]
            if not isinstance(args, dict):
                args = {"_invalid_arguments": True}
            actions.append((name, args))
            pending_ids.append(tc["id"])
            if not isinstance(raw_args, str) or args.get("_invalid_arguments"):
                raw_args = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
            call = {"id": tc["id"], "type": "function", "function": {"name": name, "arguments": raw_args}}
            if router and "extra_content" in tc:
                call["extra_content"] = tc["extra_content"]
            clean_tcs.append(call)
        turn = {"role": "assistant", "content": msg.get("content"), "tool_calls": clean_tcs}
        if router:
            # OpenRouter requires the original ordered blocks, including signatures,
            # when continuing a tool call. Never duplicate a plaintext mirror.
            if msg.get("reasoning_details"):
                turn["reasoning_details"] = msg["reasoning_details"]
            elif isinstance(text := msg.get("reasoning") or msg.get("reasoning_content"), str) and text:
                turn["reasoning"] = text
        history.append(turn)
        return {"actions": actions, "content": msg.get("content"), **cot_meta}

    step.accepts_json_results = True
    return step
