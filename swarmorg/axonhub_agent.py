"""Built-in OpenAI-compatible / AxonHub adapter for `swarmorg.portfolio_pilot --agent swarmorg.axonhub_agent`."""
import asyncio
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
import weakref

from swarmorg import pilot_timing, prompt_cache, settings, telemetry
from swarmorg.client import ActorRequest, ChatClient, RequestWindow, RunBudget
from swarmorg.identity import ModelIdentityError, response_ids
from swarmorg.scoring import unique_fields

def _default_models() -> dict[str, str]:
    cfg = settings.load_config()
    merged = {"luna": "openai/gpt-6-luna"}
    for alias, entry in cfg["models"].items():
        merged[alias] = entry["model_id"]
    for extra in (cfg["turn_ablation"]["extra_models"], cfg["portfolio_extra_models"]):
        for alias, entry in extra.items():
            merged[alias] = entry["model_id"]
    return merged


DEFAULT_MODELS: dict[str, str] = _default_models()
_THINKING_MODES = ("high", "medium", "low", "none")
_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], ChatClient]] = (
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


def _client_for(api_base: str, api_key: str, model_id: str, *, max_retries: int, request_timeout: float) -> ChatClient:
    loop = asyncio.get_running_loop()
    pool = _CLIENTS.setdefault(loop, {})
    key = (api_base, model_id)
    client = pool.get(key)
    if client is None:
        max_inflight = int(os.environ.get("SWARMORG_CLIENT_MAX_INFLIGHT", "256"))
        budget = RunBudget(0, 0, gateway=RequestWindow(max_inflight=max_inflight, initial_inflight=max_inflight))
        cache_mode = os.environ.get("SWARMORG_PROMPT_CACHE", "axonhub").strip()
        client = ChatClient(
            api_base=api_base, api_key=api_key, model_id=model_id,
            max_retries=max_retries, request_timeout=request_timeout,
            budget=budget, cache_mode=cache_mode, max_inflight=max_inflight,
        )
        pool[key] = client
    return client


async def close_clients() -> None:
    loop = asyncio.get_running_loop()
    pool = _CLIENTS.pop(loop, None) or {}
    for client in pool.values():
        await client.close()


def _record_step_telemetry(data: dict[str, Any]) -> None:
    timing = data.get("_timing") or {}
    raw_usage = data.get("usage")
    counts = telemetry.usage_counts(raw_usage) if isinstance(raw_usage, dict) else {}
    req_ms = float(timing.get("http_ms") or 0.0)
    throttle_ms = float(timing.get("backoff_ms") or 0.0)
    kw: dict[str, Any] = {}
    if counts.get("prompt_reports"):
        kw["prompt_tokens"] = counts["prompt_tokens"]
    if counts.get("completion_reports"):
        kw["completion_tokens"] = counts["completion_tokens"]
    if counts.get("tokens"):
        kw["total_tokens"] = counts["tokens"]
    if counts.get("cache_read_reports"):
        kw["cached_tokens"] = counts["cached_tokens"]
    if counts.get("cache_write_reports"):
        kw["cache_write_tokens"] = counts["cache_write_tokens"]
    if counts.get("cost_reports"):
        kw["cost_usd"] = counts["cost_usd"]
    pilot_timing.record_api(req_ms, status=200, throttle_ms=throttle_ms, **kw)


def make_agent(member: str, prompt: str, tools: dict[str, dict], *, model: str, seed: int, bundle: int):
    """Create a stateful per-member step coroutine backed by AxonHub / OpenAI-compatible gateway."""
    del seed, bundle
    api_base = os.environ.get("OPENAI_BASE_URL", "").strip()
    if not api_base:
        raise RuntimeError("Set OPENAI_BASE_URL to the gateway /v1 endpoint for swarmorg.axonhub_agent")
    parsed = urlparse(api_base)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"Invalid OPENAI_BASE_URL: {api_base!r}")
    key_file_env = os.environ.get("OPENAI_API_KEY_FILE", "").strip()
    api_key = settings.resolve_api_key(Path(key_file_env) if key_file_env else None, api_base=api_base)
    model_id = resolve_model_id(model)
    expected = response_ids(model_id)
    effort = resolve_thinking_level()
    max_tokens = int(os.environ.get("SWARMORG_MAX_OUTPUT_TOKENS", "65536"))
    max_retries = int(os.environ.get("SWARMORG_MAX_RETRIES", "10"))
    request_timeout = float(os.environ.get("SWARMORG_REQUEST_TIMEOUT", "600"))
    cache_mode = os.environ.get("SWARMORG_PROMPT_CACHE", "axonhub").strip()
    hints = prompt_cache.hint_fields(cache_mode, api_base, model_id)
    conv_hints = prompt_cache.new_conversation(hints)

    openai_tools = [
        {"type": "function", "function": {"name": name, "description": spec["description"],
                                          "parameters": spec["parameters"]}}
        for name, spec in tools.items()
    ]
    history: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    pending_ids: list[str] = []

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
                             max_retries=max_retries, request_timeout=request_timeout)
        req = ActorRequest(
            model=model_id,
            tools=openai_tools,
            messages=history,
            stream=True,
            on_stream_output=pilot_timing.heartbeat,
            stream_options={"include_usage": True},
            max_tokens=max_tokens,
            **conv_hints,
        )
        req.actor = member
        if effort:
            req.update(reasoning_effort=effort, reasoning={"effort": effort, "summary": "auto"})

        data = await client.chat_completion(req)
        reported = data.get("model")
        if not isinstance(reported, str) or reported not in expected:
            raise ModelIdentityError(f"Expected {model_id!r} response for {model!r}, got {reported!r}")
        _record_step_telemetry(data)

        choice = data["choices"][0]
        finish = choice.get("finish_reason")
        msg = choice["message"]
        if finish in ("length", "content_filter"):
            return {"finish_reason": finish, "content": msg.get("content")}
        tcs = msg.get("tool_calls") or []
        if not tcs:
            text = (msg.get("content") or msg.get("refusal") or "").strip() or "Completed."
            history.append({"role": "assistant", "content": text})
            return text

        actions: list[tuple[str, dict[str, Any]]] = []
        clean_tcs: list[dict[str, Any]] = []
        pending_ids = []
        for tc in tcs:
            fn = tc["function"]
            name = fn["name"]
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            except (ValueError, TypeError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            actions.append((name, args))
            pending_ids.append(tc["id"])
            clean_tcs.append({"id": tc["id"], "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
        history.append({"role": "assistant", "content": msg.get("content"), "tool_calls": clean_tcs})
        return actions

    return step
