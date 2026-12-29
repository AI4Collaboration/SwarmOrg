"""Built-in OpenAI-compatible / AxonHub adapter with provider-reported reasoning and tool calls (`--agent swarmorg.axonhub_agent`)."""
import asyncio
from functools import partial
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import random
from time import perf_counter
from typing import Any
from urllib.parse import urlparse
import weakref

import httpx

from swarmorg import pilot_timing, prompt_cache, settings, telemetry
from swarmorg.client import (
    AUTH_FATAL, RESPONSE_ERRORS, RETRYABLE, ActorRequest, ChatClient, ContentFilterError, ContextLengthError,
    RequestRejected, RetryExhausted, RequestWindow, RunBudget,
)
from swarmorg.identity import ModelIdentityError, response_ids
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
_THINKING_MODES = ("high", "medium", "low", "none")
_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str, RequestWindow | None], ChatClient]] = (
    weakref.WeakKeyDictionary()
)
_ANTHROPIC_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, httpx.AsyncClient]] = (
    weakref.WeakKeyDictionary()
)


def resolve_model_id(alias: str) -> str:
    mapping = dict(DEFAULT_MODELS)
    if raw := os.environ.get("SWARMORG_MODEL_MAP", "").strip():
        override = (json.loads(Path(raw).expanduser().read_bytes(), object_pairs_hook=unique_fields)
                    if not raw.startswith("{") else json.loads(raw, object_pairs_hook=unique_fields))
        if not isinstance(override, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                                     for k, v in override.items()):
            raise ValueError("SWARMORG_MODEL_MAP must map model aliases to nonempty deployment IDs")
        mapping.update({k: v.strip() for k, v in override.items()})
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
    if prompt_cache.is_openrouter(api_base):
        return False
    return _is_anthropic_model(model_id)


def _anthropic_messages_url(api_base: str) -> str:
    base = api_base.rstrip("/")
    if base.endswith("/v1"):
        return base + "/messages"
    return base + "/v1/messages"


def _expected_anthropic_ids(model_id: str) -> set[str]:
    tail = model_id.rsplit("/", 1)[-1]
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


def pilot_profile(model: str) -> dict:
    """Bind routing and inference settings without putting credentials in the registration."""
    base, deployment = _gateway(), resolve_model_id(model)
    messages = _use_anthropic_messages(base, deployment)
    cache = os.environ.get("SWARMORG_PROMPT_CACHE", "axonhub").strip()
    prompt_cache.hint_fields(cache, base, deployment)
    max_tokens = int(os.environ.get("SWARMORG_MAX_OUTPUT_TOKENS", "65536"))
    if max_tokens < 1:
        raise ValueError("SWARMORG_MAX_OUTPUT_TOKENS must be positive")
    return dict(endpoint_sha256=sha256(base.encode()).hexdigest(), deployment=deployment,
                protocol="messages" if messages else "chat/completions",
                response_ids=sorted(_expected_anthropic_ids(deployment) if messages else response_ids(deployment)),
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
        cache_mode = os.environ.get("SWARMORG_PROMPT_CACHE", "axonhub").strip()
        client = ChatClient(
            api_base=api_base, api_key=api_key, model_id=model_id,
            max_retries=max_retries, request_timeout=request_timeout,
            budget=budget, pacing=pacing, cache_mode=cache_mode, max_inflight=max_inflight,
        )
        pool[key] = client
    return client


def _anthropic_http_for(api_base: str, api_key: str, *, request_timeout: float) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    pool = _ANTHROPIC_CLIENTS.setdefault(loop, {})
    http = pool.get(api_base)
    if http is None:
        max_inflight = client_limit()
        http = httpx.AsyncClient(
            http2=False,
            timeout=httpx.Timeout(request_timeout, connect=30.0),
            limits=httpx.Limits(max_connections=max_inflight, max_keepalive_connections=max_inflight,
                                keepalive_expiry=120.0),
            headers={
                "Authorization": f"Bearer {api_key}",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "interleaved-thinking-2025-05-14",
                "Content-Type": "application/json",
                "User-Agent": "SwarmOrg/1.0",
            },
        )
        pool[api_base] = http
    return http


async def close_clients() -> None:
    loop = asyncio.get_running_loop()
    for client in (_CLIENTS.pop(loop, None) or {}).values():
        await client.close()
    for http in (_ANTHROPIC_CLIENTS.pop(loop, None) or {}).values():
        await http.aclose()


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


def _extract_cot_fields(msg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    rc = msg.get("reasoning_content")
    r = msg.get("reasoning")
    cot = rc if isinstance(rc, str) and rc else (r if isinstance(r, str) and r else "")
    if cot:
        out["reasoning_content"] = cot
    if isinstance(r, str) and r:
        out["reasoning"] = r
    if isinstance(msg.get("reasoning_details"), list) and msg["reasoning_details"]:
        out["reasoning_details"] = msg["reasoning_details"]
    return out


def _tool_input(raw):
    """Keep malformed arguments distinct from a valid zero-argument read()."""
    try:
        value = json.loads(raw, object_pairs_hook=unique_fields) if isinstance(raw, str) else raw
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {"_invalid_arguments": True}


async def _stream_anthropic_turn(
    http: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    *,
    expected_ids: set[str],
    model_alias: str,
    model_id: str,
    max_retries: int,
    request_timeout: float,
) -> tuple[str | None, list[dict[str, Any]], dict[str, Any], str, float]:
    """Stream `/v1/messages` with provider-supplied thinking summaries and signatures."""
    use_budget_fallback = False
    last_detail = "Anthropic stream failed"

    for attempt in range(1, max_retries + 1):
        req_body = dict(payload)
        if use_budget_fallback and "thinking" in req_body:
            budget_tok = max(1024, min(16384, req_body["max_tokens"] // 2))
            req_body["thinking"] = {"type": "enabled", "budget_tokens": budget_tok}
            req_body.pop("output_config", None)

        t0 = perf_counter()
        status: int | None = None
        retry_after: float | None = None
        try:
            async with asyncio.timeout(request_timeout):
                async with http.stream("POST", url, content=json.dumps(req_body, ensure_ascii=False).encode("utf-8")) as resp:
                    status = resp.status_code
                    if ra := resp.headers.get("retry-after"):
                        try:
                            retry_after = max(0.0, float(ra))
                        except ValueError:
                            retry_after = None
                    if status != 200:
                        err_bytes = await resp.aread()
                        last_detail = err_bytes.decode("utf-8", "replace")
                    else:
                        blocks: dict[int, dict[str, Any]] = {}
                        usage: dict[str, Any] = {}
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
                                for k, v in (m.get("usage") or {}).items():
                                    if v is not None:
                                        usage[k] = v
                            elif etype == "content_block_start":
                                idx = int(ev["index"])
                                cb = ev["content_block"]
                                btype = cb["type"]
                                if btype == "thinking":
                                    blocks[idx] = {"type": "thinking", "thinking": cb.get("thinking", ""),
                                                   "signature": cb.get("signature", "")}
                                elif btype == "redacted_thinking":
                                    blocks[idx] = {"type": "redacted_thinking", "data": cb.get("data", "")}
                                elif btype == "text":
                                    blocks[idx] = {"type": "text", "text": cb.get("text", "")}
                                elif btype == "tool_use":
                                    blocks[idx] = {**cb, "_json": []}
                                pilot_timing.heartbeat()
                            elif etype == "content_block_delta":
                                idx = int(ev["index"])
                                dl = ev["delta"]
                                dtype = dl.get("type")
                                cur = blocks.get(idx)
                                if cur is not None:
                                    if dtype == "thinking_delta":
                                        cur["thinking"] += dl.get("thinking", "")
                                    elif dtype == "signature_delta":
                                        cur["signature"] += dl.get("signature", "")
                                    elif dtype == "text_delta":
                                        cur["text"] += dl.get("text", "")
                                    elif dtype == "input_json_delta":
                                        cur["_json"].append(dl.get("partial_json", ""))
                                pilot_timing.heartbeat()
                            elif etype == "message_delta":
                                stop_reason = (ev.get("delta") or {}).get("stop_reason") or stop_reason
                                for k, v in (ev.get("usage") or {}).items():
                                    if v is not None:
                                        usage[k] = v
                            elif etype == "message_stop":
                                saw_message_stop = True

                        if stream_err is not None:
                            last_detail = json.dumps(stream_err)
                            status = 502
                        elif not saw_message_stop or stop_reason is None:
                            last_detail = "Incomplete Anthropic SSE stream without message_stop or stop_reason"
                            status = None
                        else:
                            if not isinstance(served_model, str) or served_model not in expected_ids:
                                raise ModelIdentityError(
                                    f"Expected {model_id!r} response for {model_alias!r}, got {served_model!r}"
                                )
                            ordered: list[dict[str, Any]] = []
                            for idx in sorted(blocks):
                                b = blocks[idx]
                                if b["type"] == "tool_use":
                                    raw_json = "".join(b.pop("_json"))
                                    b["input"] = _tool_input(raw_json or b.get("input", {}))
                                ordered.append(b)
                            if "input_tokens" in usage and "prompt_tokens" not in usage:
                                usage.setdefault("cache_read_input_tokens", 0)
                                usage.setdefault("cache_creation_input_tokens", 0)
                            http_ms = round(1000.0 * (perf_counter() - t0), 3)
                            return stop_reason, ordered, usage, served_model, http_ms
        except asyncio.CancelledError:
            pilot_timing.record_api(round(1000 * (perf_counter() - t0), 3), status=None, cancelled=True)
            raise
        except RESPONSE_ERRORS as exc:
            last_detail = f"{type(exc).__name__}: {exc}"
            status = None

        low = last_detail.lower()
        elapsed_ms = round(1000.0 * (perf_counter() - t0), 3)
        retry = status is None or status in RETRYABLE
        if not retry or attempt == max_retries:
            pilot_timing.record_api(elapsed_ms, status=status)
        if status in AUTH_FATAL:
            raise RequestRejected(f"Anthropic gateway rejected credentials (HTTP {status}): {last_detail[:300]}")
        if "context length" in low or "prompt is too long" in low or "too many tokens" in low:
            raise ContextLengthError(last_detail[:300])
        if status in (400, 422) and not use_budget_fallback and ("adaptive" in low or "output_config" in low or "display" in low):
            use_budget_fallback = True
            continue
        if status is not None and status not in RETRYABLE:
            if any(w in low for w in ("content_filter", "usage policy", "safety", "blocked")):
                raise ContentFilterError(last_detail[:300])
            raise RequestRejected(f"HTTP {status}: {last_detail[:400]}")
        if attempt >= max_retries:
            break
        delay = retry_after if retry_after is not None else min(45.0, 2.0 * (1.8 ** (attempt - 1)))
        delay += random.uniform(0.0, min(0.5, delay * 0.1))
        pilot_timing.record_api(elapsed_ms, status=status, throttle_ms=round(1000.0 * delay, 3))
        await asyncio.sleep(delay)

    raise RetryExhausted(f"Anthropic /v1/messages exhausted {max_retries} attempts: {last_detail[:300]}",
                         retry_after or 0.0)


def _make_anthropic_step(
    member: str,
    prompt: str,
    tools: dict[str, dict],
    *,
    api_base: str,
    api_key: str,
    model_alias: str,
    model_id: str,
    effort: str | None,
    max_tokens: int,
    max_retries: int,
    request_timeout: float,
):
    del member
    url = _anthropic_messages_url(api_base)
    expected_ids = _expected_anthropic_ids(model_id)
    use_cache = os.environ.get("SWARMORG_PROMPT_CACHE", "axonhub").strip() != "off"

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
    pending_ids: list[str] = []

    async def step(results: list[dict[str, Any]]):
        nonlocal pending_ids
        if results:
            if len(results) != len(pending_ids):
                raise ValueError("Mismatched tool result count in axonhub_agent")
            # Keep Anthropic cache_control breakpoints <= 3 by clearing earlier user tool_result cache markers.
            for msg_entry in history[1:]:
                if msg_entry["role"] == "user" and isinstance(msg_entry["content"], list):
                    for blk in msg_entry["content"]:
                        if isinstance(blk, dict):
                            blk.pop("cache_control", None)
            tool_blocks: list[dict[str, Any]] = []
            for tc_id, res in zip(pending_ids, results, strict=True):
                tool_blocks.append({
                    "type": "tool_result",
                    "tool_use_id": tc_id,
                    "content": json.dumps(res, ensure_ascii=False, separators=(",", ":")),
                })
            if tool_blocks and use_cache:
                tool_blocks[-1]["cache_control"] = {"type": "ephemeral"}
            history.append({"role": "user", "content": tool_blocks})
            pending_ids = []

        payload: dict[str, Any] = {
            "model": model_id,
            "max_tokens": max_tokens,
            "stream": True,
            "tools": anth_tools,
            "messages": history,
        }
        if effort:
            payload["thinking"] = {"type": "adaptive", "display": "summarized"}
            payload["output_config"] = {"effort": effort}

        http = _anthropic_http_for(api_base, api_key, request_timeout=request_timeout)
        stop_reason, blocks, usage, served_model, http_ms = await _stream_anthropic_turn(
            http, url, payload,
            expected_ids=expected_ids, model_alias=model_alias, model_id=model_id,
            max_retries=max_retries, request_timeout=request_timeout,
        )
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

    return step


def make_agent(member: str, prompt: str, tools: dict[str, dict], *, model: str, seed: int, bundle: int,
               budget: RunBudget | None = None, pacing: RequestWindow | None = None):
    """Create a stateful per-member step coroutine with provider-reported reasoning and tool calls."""
    del seed, bundle
    api_base = _gateway()
    profile = pilot_profile(model)
    key_file_env = os.environ.get("OPENAI_API_KEY_FILE", "").strip()
    api_key = settings.resolve_api_key(Path(key_file_env) if key_file_env else None, api_base=api_base)
    model_id = profile["deployment"]
    effort = profile["thinking_level"]
    max_tokens = profile["max_output_tokens"]
    max_retries = int(os.environ.get("SWARMORG_MAX_RETRIES", "10"))
    request_timeout = float(os.environ.get("SWARMORG_REQUEST_TIMEOUT", "600"))
    if max_retries < 1 or not math.isfinite(request_timeout) or request_timeout <= 0:
        raise ValueError("Expected positive SWARMORG_MAX_RETRIES and finite positive SWARMORG_REQUEST_TIMEOUT")

    if profile["protocol"] == "messages":
        return _make_anthropic_step(
            member, prompt, tools,
            api_base=api_base, api_key=api_key, model_alias=model, model_id=model_id,
            effort=effort, max_tokens=max_tokens, max_retries=max_retries, request_timeout=request_timeout,
        )

    expected = profile["response_ids"]
    cache_mode = profile["prompt_cache"]
    hints = prompt_cache.hint_fields(cache_mode, api_base, model_id)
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
    if effort:
        req.update(reasoning_effort=effort, reasoning={"effort": effort, "summary": "auto"})
    tier = profile["requested_tier"]
    if tier:
        req["service_tier"] = tier

    async def step(results: list[dict[str, Any]]):
        nonlocal pending_ids
        if results:
            if len(results) != len(pending_ids):
                raise ValueError("Mismatched tool result count in axonhub_agent")
            for tc_id, res in zip(pending_ids, results, strict=True):
                history.append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": json.dumps(res, ensure_ascii=False, separators=(",", ":")),
                })
            pending_ids = []

        client = _client_for(api_base, api_key, model_id,
                             max_retries=max_retries, request_timeout=request_timeout, budget=budget, pacing=pacing)
        attempts.clear()
        try:
            data = await client.chat_completion(req)
        finally:
            for attempt in attempts:
                _record_step_telemetry(attempt, requested_tier=tier)
        if not attempts:
            _record_step_telemetry(data, requested_tier=tier)
        reported = data.get("model")
        if not isinstance(reported, str) or reported not in expected:
            raise ModelIdentityError(f"Expected {model_id!r} response for {model!r}, got {reported!r}")
        if tier == "priority" and data.get("service_tier") not in (None, "", "priority", "fast"):
            raise RequestRejected(f"Requested priority, gateway reported {data['service_tier']!r}")
        choice = data["choices"][0]
        finish = choice.get("finish_reason")
        msg = choice["message"]
        cot_meta = {**_extract_cot_fields(msg), "adapter_model": reported}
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
        for tc in tcs:
            fn = tc["function"]
            name = fn["name"]
            args = _tool_input(fn.get("arguments", "{}"))
            actions.append((name, args))
            pending_ids.append(tc["id"])
            clean_tcs.append({"id": tc["id"], "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
        history.append({"role": "assistant", "content": msg.get("content"), "tool_calls": clean_tcs})
        return {"actions": actions, "content": msg.get("content"), **cot_meta}

    return step
