"""SwarmOrg cohort runner, multi-model matrix scheduler, lossless archiver, and CLI (`python3.12 -m swarmorg.run`)."""
import argparse
import asyncio
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
import fcntl
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from typing import Any
from urllib.parse import urlparse

from swarmorg.analyze import analyze_cohort, verified_archive_digest
from swarmorg.client import ChatClient, ContextLengthError, FatalProviderError, RequestRejected, RunBudget, usage_counts
from swarmorg.comms import MessageBus, comms_tools
from swarmorg.sandbox import SwarmOrgSandbox
from swarmorg.tasks import PROBLEMS, TASKS, build_cohort_inputs

REPO = Path(__file__).resolve().parents[1]
PROTOCOL = "swarmorg-v4"
BASH_TOOL = {"name": "bash", "description": "Run a bash command inside your Linux workspace.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}
_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_GEMINI_HOST = "generativelanguage.googleapis.com"


def _expand(obj: Any) -> Any:
    if isinstance(obj, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), obj)
    if isinstance(obj, list):
        return [_expand(x) for x in obj]
    return {k: _expand(v) for k, v in obj.items()} if isinstance(obj, dict) else obj


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg = json.loads(Path(__file__).with_name("config.json").read_bytes())
    if path is not None:
        for key, value in json.loads(Path(path).expanduser().read_text()).items():
            if isinstance(value, dict) and key != "models":
                value = {**cfg.get(key, {}), **value}
            cfg[key] = value
    cfg = _expand(cfg)
    if os.environ.get("OPENAI_BASE_URL"):
        cfg["api_base"] = os.environ["OPENAI_BASE_URL"].strip()
    if os.environ.get("SWARMORG_DOCKER_IMAGE"):
        cfg["sandbox"]["image"] = os.environ["SWARMORG_DOCKER_IMAGE"]
    return cfg


def resolve_api_key(key_file: Path | None = None, *, api_base: str = "") -> str:
    url = urlparse(api_base)
    gemini = url.hostname == _GEMINI_HOST
    if gemini and (url.scheme != "https" or url.netloc.lower() not in (_GEMINI_HOST, f"{_GEMINI_HOST}:443")
                   or url.path.rstrip("/") != "/v1beta/openai" or url.params or url.query or url.fragment):
        raise ValueError("Use https://generativelanguage.googleapis.com/v1beta/openai/ for Gemini")
    if key_file:
        key = key_file.expanduser().read_text().strip()
        if not key:
            raise ValueError("Empty --key-file")
        return key
    if url.hostname in _LOCAL_HOSTS:
        return "not-required"
    if gemini:
        # Do not fall back to another provider's credentials, or vice versa.
        if (cand := os.environ.get("GEMINI_API_KEY_FILE")) and (p := Path(cand).expanduser()).is_file() and (v := p.read_text().strip()):
            return v
        if key := os.environ.get("GEMINI_API_KEY", "").strip():
            return key
        raise RuntimeError("Missing Gemini API key. Set GEMINI_API_KEY, GEMINI_API_KEY_FILE, or pass --key-file.")
    for cand in (os.environ.get("OPENAI_API_KEY_FILE"), os.environ.get("OPENROUTER_API_KEY_FILE")):
        if cand and (p := Path(cand).expanduser()).is_file() and (v := p.read_text().strip()):
            return v
    for env in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        if v := os.environ.get(env, "").strip():
            return v
    raise RuntimeError("Missing API key. Set OPENAI_API_KEY (or OPENROUTER_API_KEY) or --key-file (optional for localhost).")


def select_models(cfg: dict[str, Any], aliases: list[str] | None = None, *, oss_only: bool | None = None, custom_models: list[str] | None = None, model_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
    if custom_models:
        out, seen = [], set()
        catalog = {m["model_id"]: m for m in cfg["models"].values()}
        for mid in dict.fromkeys(m.strip() for m in custom_models if m.strip()):
            if mid in cfg["models"]:
                e = {"alias": mid, **cfg["models"][mid]}
                if model_map and mid in model_map: e["model_id"] = model_map[mid]
                out.append(e); seen.add(mid); continue
            base = re.sub(r"[^a-zA-Z0-9._-]+", "-", mid.rsplit("/", 1)[-1]).strip("-._").lower() or "model"
            al, i = base, 2
            while al in seen or al in cfg["models"]:
                al, i = f"{base}-{i}", i + 1
            seen.add(al)
            # Passing a served ID instead of its alias must not drop its pacing limits.
            out.append({"model_id": mid, "free_oss": False, "tpm_limit": 0,
                        "max_inflight": cfg["scheduler"]["max_agents_per_model"],
                        **catalog.get(mid, {}), "alias": al})
        return out
    enforce = cfg.get("oss_only", True) if oss_only is None else oss_only
    chosen = list(dict.fromkeys(aliases or cfg["default_models"]))
    if bad := [n for n in chosen if n not in cfg["models"]]:
        raise ValueError(f"Unknown model alias(es): {bad}. Pass --model <served-id> for arbitrary models.")
    models = [{"alias": n, **cfg["models"][n]} for n in chosen]
    for model in models:
        if model_map and model["alias"] in model_map:
            model["model_id"] = model_map[model["alias"]]
    free = _free_models(cfg)
    if enforce and (blocked := [m["alias"] for m in models if m["model_id"] not in free]):
        raise ValueError(f"Non-OSS models blocked under oss_only: {blocked}")
    return models


def _free_models(cfg):
    return {m["model_id"] for m in cfg["models"].values() if m.get("free_oss") is True}


def _cohort_id(cfg, model_id, task, pop, mode, repeat: int = 1, *, schema: str = PROTOCOL):
    # Suite names, concurrency and run-wide spend limits do not change a cell.
    settings = {k: cfg[k] for k in (
        "thinking_level", "max_turns_per_agent", "max_output_tokens", "cohort_seconds",
        "max_tool_output_chars", "command_timeout_seconds", "max_identical_tool_turns", "sandbox",
    )}
    identity = [schema, cfg["api_base"].rstrip("/"), model_id, task, PROBLEMS[task],
                pop, {**cfg["comms"], "mode": mode}, settings]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:12]
    return f"{task}-n{pop}-{digest}" if repeat == 1 else f"{task}-n{pop}-{digest}-r{repeat}"


def _validate_limits(cfg):
    sched = cfg["scheduler"]
    for settings, keys in (
        (cfg, ("max_turns_per_agent", "max_output_tokens", "max_tool_output_chars", "max_retries", "max_attempts")),
        (sched, ("cohort_concurrency", "max_agents_per_model", "max_concurrent_agents")),
        (cfg["comms"], ("max_read_chars",)),
        (cfg["archiving"], ("hash_workers",)),
    ):
        for key in keys:
            if type(settings[key]) is not int or settings[key] < 1:
                raise ValueError(f"{key} must be a positive integer")
    for key in ("cohort_seconds", "command_timeout_seconds", "request_timeout_seconds"):
        value = cfg[key]
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be finite and positive")
    if type(cfg["max_identical_tool_turns"]) is not int or cfg["max_identical_tool_turns"] < 0:
        raise ValueError("max_identical_tool_turns must be a non-negative integer")
    for section, keys in (("archiving", ("enabled", "remove_source")),
                          ("comms", ("allow_broadcast", "allow_channels", "unread_badge"))):
        for key in keys:
            if not isinstance(cfg[section][key], bool):
                raise ValueError(f"{section}.{key} must be a boolean")
    url = urlparse(cfg["api_base"])
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("Expected an HTTP(S) API base URL without credentials, query or fragment")
    if url.port == 0:
        raise ValueError("Invalid API port")
    _budget(cfg)
    return min(sched["max_concurrent_agents"], sched["max_agents_per_model"])


def build_suite_plan(*, suite: str, models: list[dict[str, Any]], tasks: list[str] | None, populations: list[int] | None, cfg: dict[str, Any], repeats: int = 1) -> list[dict[str, Any]]:
    if suite not in {"main", "solo", "all", "focused", "ablations"}:
        raise ValueError(f"Unknown suite: {suite}")
    if type(repeats) is not int or repeats < 1:
        raise ValueError("repeats must be positive")
    for model in models:
        if not isinstance(model.get("model_id"), str) or not model["model_id"].strip():
            raise ValueError("Expected nonempty model IDs")
        if type(model.get("max_inflight", 1)) is not int or model.get("max_inflight", 1) < 1:
            raise ValueError("max_inflight must be a positive integer")
        if type(model.get("tpm_limit", 0)) is not int or model.get("tpm_limit", 0) < 0:
            raise ValueError("tpm_limit must be a non-negative integer")
        if type(model.get("rpm_limit", 0)) is not int or model.get("rpm_limit", 0) < 0:
            raise ValueError("rpm_limit must be a non-negative integer")
    if not models or len({m["model_id"] for m in models}) != len(models):
        raise ValueError("Select distinct model IDs")
    if len({m["alias"] for m in models}) != len(models) or any(
        not re.fullmatch(r"[\w-][\w.-]*", m["alias"]) for m in models
    ):
        raise ValueError("Invalid or duplicate model alias")
    cap = _validate_limits(cfg)
    if populations and any(type(n) is not int or n < 1 for n in populations):
        raise ValueError("Populations must be positive")
    if tasks and set(tasks).difference(TASKS):
        raise ValueError("Unknown task in selection")
    mode = cfg["comms"]["mode"]
    if mode not in ("native", "blackboard_only", "no_broadcast"):
        raise ValueError(f"Unknown communication mode: {mode}")
    if suite in ("ablations", "all") and mode != "native":
        raise ValueError("Select a suite or override the communication mode, not both")
    rows = []

    def add(sizes, problems, comms, repeat: int):
        for n in dict.fromkeys(sizes):
            if populations is not None and n not in populations:
                continue
            if type(n) is not int or not 1 <= n <= cap:
                raise ValueError(f"N={n} outside the configured agent budget (1..{cap})")
            effective = "solo" if n == 1 else comms
            for task in dict.fromkeys(problems):
                if tasks is not None and task not in tasks:
                    continue
                for model in models:
                    rows.append({
                        "suite": "main" if effective == "native" else effective,
                        "comms_mode": effective, "alias": model["alias"], "model_cfg": model,
                        "task": task, "population": n, "repeat": repeat,
                        "cohort_id": _cohort_id(cfg, model["model_id"], task, n, effective, repeat),
                    })

    for repeat in range(1, repeats + 1):
        if suite in ("solo", "all"):
            add([1], TASKS, "solo", repeat)
        if suite in ("main", "all"):
            add(populations if suite == "main" and populations else cfg["populations"], TASKS, mode, repeat)
        if suite == "focused":
            focused = cfg["focused"]
            add(focused["populations"], TASKS, mode, repeat)
            add([focused["stress_population"]], focused["stress_tasks"], mode, repeat)
        if suite in ("ablations", "all"):
            for restriction in ("no_broadcast", "blackboard_only"):
                add(cfg["ablations"]["populations"], cfg["ablations"]["tasks"], restriction, repeat)
    if not rows:
        raise ValueError("No matching cohorts; check --suite, --tasks and --populations")
    if len({r["cohort_id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate cohorts in suite")
    return rows


def _bound(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "\n...[truncated]...\n"
    if limit <= len(marker):
        return text[:limit]
    keep = limit - len(marker)
    return text[:keep // 2] + marker + text[-(keep - keep // 2):]


def _sha256(p: Path) -> str:
    with p.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _write_json(path: Path, data: Any):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def archive_cohort(src: Path, dest: Path, *, hash_workers: int = 16, remove_source: bool = True) -> dict[str, Any]:
    src, dest = src.resolve(), dest.resolve()
    if dest.is_relative_to(src):
        raise ValueError("Archive destination must be outside the source directory")
    dest.mkdir(parents=True, exist_ok=True)
    arc, man = dest / f"{src.name}.tar.gz", dest / f"{src.name}.archive.json"
    if arc.exists() or man.exists():
        raise FileExistsError(f"Refusing to replace archive or manifest for {src.name}")
    files = sorted(p for p in src.rglob("*") if p.is_file() and not p.is_symlink())
    with ThreadPoolExecutor(max_workers=max(1, min(hash_workers, len(files) or 1))) as pool:
        inv = {p.relative_to(src).as_posix(): d for p, d in zip(files, pool.map(_sha256, files))}
    # A previous compressor may have left a partial file. Never truncate it.
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f".{src.name}.tar.gz.", suffix=".partial", delete=False) as f:
        tmp = Path(f.name)
    if comp := (shutil.which("pigz") or shutil.which("gzip")):
        subprocess.run(["tar", "-C", str(src), "-I", f"{comp} -1", "-cf", str(tmp), "."], check=True)
    else:
        with tarfile.open(tmp, "w:gz", compresslevel=1) as tf:
            for p in files: tf.add(p, arcname=p.relative_to(src).as_posix())
    manifest = {"schema": "swarmorg-archive-v1", "archive": arc.name, "archive_bytes": tmp.stat().st_size,
                "archive_sha256": _sha256(tmp), "files": inv}
    if "registration.json" in inv:
        manifest["protocol"] = json.loads((src / "registration.json").read_bytes()).get("schema")
    # Write both files before publishing either. An out-of-space error must not
    # leave an unpaired final archive that blocks recovery of the complete source.
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f".{src.name}.archive.", suffix=".tmp", delete=False) as f:
        f.write(json.dumps(manifest, indent=2).encode() + b"\n")
    os.link(tmp, arc)
    os.link(f.name, man)
    tmp.unlink()
    os.unlink(f.name)
    if remove_source:
        shutil.rmtree(src, ignore_errors=True)
    return manifest


def _budget(cfg: dict) -> RunBudget:
    tokens = cfg.get("max_run_tokens", 0)
    cost = cfg.get("max_run_cost_usd", 0)
    if type(tokens) is not int or type(cost) not in (int, float):
        raise ValueError("Expected an integer token limit and a numeric USD limit")
    return RunBudget(tokens, cost)


def _client(cfg: dict, model: dict, key: str, budget: RunBudget) -> ChatClient:
    return ChatClient(
        api_base=cfg["api_base"], api_key=key, model_id=model["model_id"],
        tpm_limit=model.get("tpm_limit", 0), rpm_limit=model.get("rpm_limit", 0),
        max_inflight=model.get("max_inflight", 128),
        max_retries=cfg["max_retries"], request_timeout=cfg["request_timeout_seconds"], budget=budget,
    )


def _save_gzip(path: Path, data: Any):
    with gzip.open(path, "xt", compresslevel=1, encoding="utf-8") as gz:
        gz.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


async def _finish_io(awaitable):
    """Don't tear down a sandbox or release the output lock while a worker still writes."""
    worker = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await asyncio.gather(worker, return_exceptions=True)
        raise


async def run_cohort(*, task_id: str, population: int, model_cfg: dict[str, Any], cfg: dict[str, Any], api_key: str, out_dir: Path, client: ChatClient | None = None, repeat: int = 1) -> dict[str, Any]:
    if cfg["max_turns_per_agent"] <= 0 or cfg["cohort_seconds"] <= 0:
        raise ValueError("Turn and time limits must be positive")
    inputs = build_cohort_inputs(
        task_id, population, comms_mode=cfg["comms"]["mode"],
        max_turns=int(cfg["max_turns_per_agent"]),
        command_timeout=cfg["command_timeout_seconds"],
    )
    out_dir.mkdir(parents=True, exist_ok=False)
    async with AsyncExitStack() as cleanup:
        if client is None:
            client = _client(cfg, model_cfg, api_key, _budget(cfg))
            cleanup.push_async_callback(client.close)
        sandbox = await asyncio.to_thread(SwarmOrgSandbox, inputs, cfg)
        cleanup.push_async_callback(asyncio.to_thread, sandbox.close)
        sb_info = await _finish_io(asyncio.to_thread(sandbox.start))
        return await _run_agents(inputs, cfg, model_cfg, sandbox, sb_info, client, out_dir, repeat=repeat)


async def _run_agents(inputs, cfg, model_cfg, sandbox, sb_info, client, out_dir, *, repeat: int = 1):
    ccfg = cfg["comms"]
    mode, population = inputs["comms_mode"], inputs["population"]
    allow_bc = mode not in ("no_broadcast", "blackboard_only", "solo") and bool(ccfg.get("allow_broadcast", True))
    allow_ch = mode not in ("blackboard_only", "solo") and bool(ccfg.get("allow_channels", True))
    bus = MessageBus(inputs["actors"], allow_broadcast=allow_bc, allow_channels=allow_ch, max_read_chars=int(ccfg.get("max_read_chars", 24000))) if mode not in ("blackboard_only", "solo") else None
    tools = [{"type": "function", "function": t} for t in ([BASH_TOOL] + (comms_tools(allow_broadcast=allow_bc, allow_channels=allow_ch) if bus else []))]

    repeat_limit = int(cfg.get("max_identical_tool_turns", 3))
    registration = {
        "schema": PROTOCOL, "task": inputs["task_id"], "domain": inputs["domain"],
        "population": population, "repeat": int(repeat), "model_alias": model_cfg["alias"], "model": model_cfg["model_id"],
        "api_base_sha256": hashlib.sha256(cfg["api_base"].rstrip("/").encode()).hexdigest(),
        "prompt_sha256": hashlib.sha256(json.dumps(inputs["prompts"], sort_keys=True).encode()).hexdigest(),
        "tools_sha256": hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest(),
        "command_timeout_seconds": cfg["command_timeout_seconds"],
        "request_timeout_seconds": cfg["request_timeout_seconds"], "max_retries": cfg["max_retries"],
        "comms": {**ccfg, "mode": mode, "allow_broadcast": allow_bc, "allow_channels": allow_ch},
        "thinking_level": cfg["thinking_level"], "cohort_seconds": cfg["cohort_seconds"],
        "max_turns_per_agent": cfg["max_turns_per_agent"], "max_output_tokens": cfg["max_output_tokens"],
        "max_identical_tool_turns": repeat_limit, "max_tool_output_chars": cfg["max_tool_output_chars"],
        "sandbox": sb_info, "opening_sha256": inputs["opening_sha256"],
        "initial_project_sha256": inputs["initial_project_sha256"], "started_unix": time.time(),
    }
    (out_dir / "registration.json").write_text(json.dumps(registration, indent=2) + "\n")

    t0, horizon = time.monotonic(), float(cfg["cohort_seconds"])
    max_turns, cmd_to, max_chars = int(cfg["max_turns_per_agent"]), float(cfg["command_timeout_seconds"]), int(cfg["max_tool_output_chars"])
    reason = "all_finished"
    usage = {a: {"responses": 0, "tools": 0, **usage_counts({})} for a in inputs["actors"]}
    finished, errors = {}, {}
    tr_dir = out_dir / "transcripts"
    tr_dir.mkdir(exist_ok=True)
    effort = None if str(cfg.get("thinking_level") or "").lower() in ("", "none", "off") else cfg["thinking_level"]

    async def _dispatch(actor: str, name: str, args: dict[str, Any]) -> dict:
        if name == "bash":
            cmd = args.get("command")
            if not isinstance(cmd, str):
                return {"exit_code": 2, "stderr": "Expected bash `command` string"}
            res = await sandbox.exec_command(actor, cmd, timeout=cmd_to)
            if not res.get("ok", True):
                raise RuntimeError(res.get("error", "Sandbox execution failed"))
            pay = {"exit_code": res["exit_code"]}
            for field in ("stdout", "stderr"):
                if text := res.get(field):
                    pay[field] = _bound(text, max_chars)
                    if len(text) > max_chars:
                        pay["output_truncated"] = True
            if res.get("output_truncated"):
                pay["output_truncated"] = True
            if bus and ccfg.get("unread_badge", True) and (b := bus.unread_badge(actor)):
                pay["notifications"] = b
            return pay
        if bus and name == "send_message":
            return bus.send_message(actor, args.get("to"), args.get("body"), args.get("subject"))
        if bus and name == "read_messages":
            try:
                return bus.read_messages(actor, unread_only=bool(args.get("unread_only", True)), scope=str(args.get("scope", "all")), limit=int(args.get("limit") or 30), after_seq=args.get("after_seq"))
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": "Expected integer limit and after_seq"}
        if bus and allow_ch and name == "list_channels":
            return bus.list_channels(actor)
        return {"ok": False, "error": f"Unknown tool: {name}"}

    async def _one(actor, tc, turn_label: str):
        usage[actor]["tools"] += 1
        fn = tc["function"]
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except (ValueError, TypeError):
            args = None
        result = (await _dispatch(actor, fn["name"], args) if isinstance(args, dict)
                  else {"ok": False, "error": "Expected a JSON object"})
        output = json.dumps({**result, "turn": turn_label}, ensure_ascii=False, separators=(",", ":"))
        return result, {"role": "tool", "tool_call_id": tc["id"], "content": output}

    saves = {}

    async def _run_actor(actor: str) -> None:
        msgs = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        req = {"model": model_cfg["model_id"], "messages": msgs, "tools": tools,
               "stream": True, "stream_options": {"include_usage": True}, "max_tokens": int(cfg["max_output_tokens"])}
        if effort:
            req.update(reasoning_effort=effort, reasoning={"effort": effort, "summary": "auto"})
        previous, streak = None, 0
        counts = usage[actor]
        try:
            while counts["responses"] < max_turns:
                data = await client.chat_completion(req)
                choice = data["choices"][0]
                msg = choice["message"]
                msgs.append(msg)
                counts["responses"] += 1
                for key, value in usage_counts(data.get("usage") or {}).items():
                    counts[key] += value
                calls = msg.get("tool_calls") or []
                if choice.get("finish_reason") in ("length", "content_filter"):
                    finished[actor] = choice["finish_reason"]
                    return
                if not calls:
                    if not msg.get("content") and not msg.get("refusal"):
                        raise RequestRejected("Empty assistant response")
                    finished[actor] = "refusal" if msg.get("refusal") else "final_answer"
                    return
                # Do not retry a partially executed turn: a sibling may already have
                # written a file or delivered a message. Keep replies in call order.
                turn_label = f"{counts['responses']}/{max_turns}"
                if len(calls) == 1:
                    paired = [await _one(actor, calls[0], turn_label)]
                else:
                    async with asyncio.TaskGroup() as group:
                        pending = [group.create_task(_one(actor, call, turn_label)) for call in calls]
                    paired = [task.result() for task in pending]
                msgs.extend(reply for _, reply in paired)
                if repeat_limit:
                    signature = [(c["function"], raw) for c, (raw, _) in zip(calls, paired)]
                    streak = streak + 1 if signature == previous else 1
                    previous = signature
                    if streak >= repeat_limit:
                        finished[actor] = "repeated_tools"
                        return
            finished[actor] = "turn_limit"
        except ContextLengthError:
            finished[actor] = "context_limit"
        except asyncio.CancelledError:
            finished[actor] = "cancelled"
            raise
        except Exception as exc:
            errors[actor] = repr(exc)
            raise
        finally:
            # Save each transcript as soon as its actor stops, even on cancellation.
            saves[actor] = asyncio.create_task(asyncio.to_thread(_save_gzip, tr_dir / f"{actor}.json.gz", msgs))
            if actor in finished and finished[actor] != "cancelled":
                await sandbox.kill_actor(actor)

    try:
        # One wall clock for the entire group, including provider queues and backoff.
        async with asyncio.timeout(horizon), asyncio.TaskGroup() as group:
            for actor in inputs["actors"]:
                group.create_task(_run_actor(actor))
    except TimeoutError:
        reason = "time_limit"
    except asyncio.CancelledError:
        # Record the partial attempt before propagating the operator's cancellation.
        reason = "cancelled"
    except ExceptionGroup as exc:
        if exc.subgroup(FatalProviderError):
            reason = "provider_rejected"
        elif exc.subgroup(RequestRejected):
            reason = "request_rejected"
        else:
            reason = "participant_error"
        if not errors:
            errors["runner"] = repr(exc)
    finally:
        if bus:
            saves["comms"] = asyncio.to_thread(_save_gzip, out_dir / "comms.json.gz", bus.export())
        final_meta, *saved = await _finish_io(asyncio.gather(
            asyncio.to_thread(sandbox.export_final, out_dir), *saves.values(), return_exceptions=True))
        if isinstance(final_meta, Exception):
            errors["export_final"] = str(final_meta)
            final_meta = {}
        for name, result in zip(saves, saved):
            if isinstance(result, BaseException):
                errors[f"save_{name}"] = repr(result)

    if reason == "all_finished":
        if errors:
            reason = "export_error"
        elif any(v in ("length", "context_limit", "cancelled") for v in finished.values()):
            reason = "incomplete_response"
    summary = {
        "complete": not errors and reason == "all_finished" and len(finished) == population,
        "reason": reason, "elapsed_seconds": round(time.monotonic() - t0, 2),
        "population": population, "usage": usage, "finished": finished, "errors": errors,
        "messages": bus.total_messages if bus else 0, "final": final_meta,
    }
    _write_json(out_dir / "summary.json", summary)
    if reason == "cancelled":
        raise asyncio.CancelledError
    return summary


def _scratch_root(root: Path, cfg: dict) -> Path:
    scratch = cfg["archiving"].get("scratch_dir")
    if scratch and cfg["archiving"]["enabled"]:
        # Separate independent runs even when TMPDIR is shared.
        scope = hashlib.sha256(str(root).encode()).hexdigest()[:16]
        return Path(scratch).expanduser().resolve() / scope
    return root


def _paths(root: Path, cfg: dict, row: dict) -> tuple[Path, Path]:
    prefix = Path() if row["suite"] in ("main", "solo") else Path("ablations") / row["suite"]
    rel = prefix / row["alias"] / f"n{row['population']}"
    return root / rel, _scratch_root(root, cfg) / rel


_ATTEMPT = re.compile(
    r"\.?((.+-n\d+-[a-f0-9]{12}(?:-r\d+)?)(?:-attempt-\d+)?)"
    r"(?:\.tar\.gz(?:\.(?:\w+\.)?partial)?|\.archive\.(?:json|(?:\w+\.)?tmp))?"
)


def _check_protocol(path, name):
    if path.name.endswith(".archive.json"):
        protocol = json.loads(path.read_bytes()).get("protocol")
        if not protocol:
            # Manifests predating protocol metadata require the sealed registration.
            arc = path.with_name(f"{name}.tar.gz")
            if not arc.is_file():
                return
            with tarfile.open(arc, "r|gz") as tf:
                for member in tf:
                    if member.name.removeprefix("./") == "registration.json":
                        protocol = json.load(tf.extractfile(member)).get("schema")
                        break
    elif path.name == name and (reg := path / "registration.json").is_file():
        protocol = json.loads(reg.read_bytes()).get("schema")
    else:
        return
    if protocol != PROTOCOL:
        raise ValueError(f"Earlier or unknown protocol found in {path}; use a separate --out for {PROTOCOL}")


def _inventory(roots):
    """Index each run directory once, including retries and orphaned files."""
    attempts = defaultdict(set)
    for root in roots:
        for pattern in ("*/n[0-9]*", "ablations/*/*/n[0-9]*"):
            for folder in root.glob(pattern):
                if not folder.is_dir():
                    continue
                for path in folder.iterdir():
                    if not (match := _ATTEMPT.fullmatch(path.name)):
                        continue
                    attempts[match[2]].add(folder / match[1])
                    _check_protocol(path, match[1])
    return attempts


def _resume_state(dest: Path, work: Path, cid: str, names: set[str]) -> tuple[str, Path]:
    """Recognize successful retries even after scratch cleanup. Never reuse a partial name."""
    for name in sorted(names):
        arc, man = dest / f"{name}.tar.gz", dest / f"{name}.archive.json"
        if arc.is_file() and man.is_file():
            verified_archive_digest(arc)
            return "skipped_archived", arc
    for name in sorted(names):
        for folder in (dest, work):
            summary = folder / name / "summary.json"
            if summary.is_file() and json.loads(summary.read_bytes()).get("complete") is True:
                if not (summary.parent / "registration.json").is_file():
                    raise ValueError(f"Missing registration for completed attempt: {summary.parent}")
                return "complete", summary.parent
    attempt = 1
    name = cid
    while name in names:
        attempt += 1
        name = f"{cid}-attempt-{attempt:02d}"
    return "pending", work / name


def _preflight(rows, cfg, out_root):
    cap = _validate_limits(cfg)
    roots = {out_root, _scratch_root(out_root, cfg)}
    if any(root.is_relative_to(REPO) for root in roots):
        raise ValueError("Outputs and scratch must be outside the repository")
    attempts = _inventory(roots)
    for row in rows:
        dest, work = _paths(out_root, cfg, row)
        if not 1 <= row["population"] <= cap:
            raise ValueError("Cohort exceeds configured concurrency")
        cid = row["cohort_id"]
        model = row["model_cfg"]["model_id"]
        if row["alias"] != row["model_cfg"]["alias"]:
            raise ValueError(f"Model alias changed after planning {cid}")
        if cid != _cohort_id(cfg, model, row["task"], row["population"], row["comms_mode"], row["repeat"]):
            raise ValueError(f"Settings changed after planning {cid}; rebuild the plan")
        # Also recognize abandoned legacy attempts without any registration.
        tag = "" if row["comms_mode"] in ("native", "solo") else "|" + row["comms_mode"]
        key = f"{model}|{row['task']}|{row['population']}|{cfg['thinking_level']}|{cfg['max_turns_per_agent']}{tag}"
        old_v2 = f"{row['task']}-n{row['population']}-{hashlib.sha256(key.encode()).hexdigest()[:12]}"
        old_v3 = _cohort_id(cfg, model, row["task"], row["population"], row["comms_mode"], schema="swarmorg-v3")
        if old_v2 in attempts or old_v3 in attempts:
            raise ValueError(f"Earlier protocol found in {dest}; use a separate --out for v4")
        paths = attempts.get(cid, ())
        if any(path.parent not in (dest, work) for path in paths):
            raise ValueError(f"{cid} already exists under another alias; resume with the original alias")
        yield _resume_state(dest, work, cid, {path.name for path in paths})


def _analyze_archives(root: Path):
    """Reuse scores only for unchanged archives evaluated by this analyzer."""
    output = root / "analysis.json"
    version = _sha256(Path(__file__).with_name("analyze.py"))
    previous = json.loads(output.read_text()) if output.exists() else []
    cached = {r["archive_sha256"]: r for r in previous if r.get("analyzer_sha256") == version}
    rows = []
    for path in sorted(root.rglob("*.archive.json")):
        arc = path.with_name(path.name.removesuffix(".archive.json") + ".tar.gz")
        if not arc.is_file():
            continue
        digest = verified_archive_digest(arc)
        if digest not in cached:
            cached[digest] = {**analyze_cohort(arc, include_scores=True),
                              "archive_sha256": digest, "analyzer_sha256": version}
        rows.append(cached[digest])
    if rows != previous:
        _write_json(output, rows)


async def execute_matrix(*, rows: list[dict[str, Any]], cfg: dict[str, Any], api_key: str, out_root: Path,
                         analyze: bool = False) -> dict[str, Any]:
    out_root = out_root.expanduser().resolve()
    if out_root.is_relative_to(REPO):
        raise ValueError("Output must be outside the repository")
    out_root.mkdir(parents=True, exist_ok=True)
    if not rows or len({r["cohort_id"] for r in rows}) != len(rows):
        raise ValueError("Expected a nonempty matrix of distinct cohorts")
    fd = os.open(out_root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        states = await _finish_io(asyncio.to_thread(lambda: list(_preflight(rows, cfg, out_root))))
        result = await _execute(rows, states, cfg, api_key, out_root)
        if analyze:
            await _finish_io(asyncio.to_thread(_analyze_archives, out_root))
        return result
    finally:
        os.close(fd)


async def _execute(rows, states, cfg, api_key, out_root):
    sched, arch = cfg["scheduler"], cfg["archiving"]
    budget = _budget(cfg)
    clients: dict[str, ChatClient] = {}
    queues = defaultdict(deque)
    results = []
    for row, (status, path) in zip(rows, states, strict=True):
        if status == "pending" or (status == "complete" and arch["enabled"]):
            queues[row["alias"]].append((row, status, path))
        else:
            results.append({"cohort_id": row["cohort_id"], "status": status, "path": str(path)})

    index = {"total": len(rows), "completed": len(results), "runs": results, "usage": {}, "stop": ""}
    if not queues:
        return index
    index_path = out_root / "index.json"
    if index_path.is_file():
        # Each invocation has its own spend ledger. Atomic replacements leave this snapshot intact.
        history = out_root / "invocations"
        history.mkdir(exist_ok=True)
        snapshot = history / f"{_sha256(index_path)}.json"
        if not snapshot.exists():
            os.link(index_path, snapshot)

    async def _run_row(r, status, rdir):
        al, pop, cid = r["alias"], r["population"], r["cohort_id"]
        fdir, _ = _paths(out_root, cfg, r)
        if status == "pending":
            if al not in clients:
                clients[al] = _client(cfg, r["model_cfg"], api_key, budget)
                index["usage"][al] = clients[al].stats
            rcfg = {**cfg, "comms": {**cfg["comms"], "mode": r["comms_mode"]}}
            for ti in range(1, cfg["max_attempts"] + 1):
                print(f"START {al} {rdir.name}", flush=True)
                try:
                    last = await run_cohort(task_id=r["task"], population=pop, model_cfg=r["model_cfg"], cfg=rcfg, api_key=api_key, out_dir=rdir, client=clients[al], repeat=r.get("repeat", 1))
                except Exception as exc:
                    last = {"complete": False, "reason": "runner_exception", "errors": {"runner": str(exc)}}
                    if rdir.is_dir() and not (rdir / "summary.json").exists():
                        _write_json(rdir / "summary.json", last)
                if last.get("complete"):
                    break
                # Retry startup only. A registered attempt may already have spent tokens.
                if (budget.stopped or ti == cfg["max_attempts"] or last["reason"] != "runner_exception"
                        or (rdir / "registration.json").exists()):
                    return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
                await asyncio.sleep(min(60.0, 15.0 * ti))
                if budget.stopped:
                    return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
                status, rdir = await asyncio.to_thread(next, _preflight([r], cfg, out_root))
                if status != "pending":
                    return {"cohort_id": cid, "status": status, "path": str(rdir)}

        if not arch["enabled"]:
            return {"cohort_id": cid, "status": "complete", "path": str(rdir)}
        # A crash between summary and archive creation only needs sealing, never inference.
        try:
            man = await _finish_io(asyncio.to_thread(
                archive_cohort, rdir, fdir, hash_workers=arch["hash_workers"],
                remove_source=arch["remove_source"] and status == "pending"))
        except (OSError, subprocess.SubprocessError, tarfile.TarError) as exc:
            budget.stop(f"Archive failed: {exc}")
            return {"cohort_id": cid, "status": "archive_error", "path": str(rdir), "reason": str(exc)}
        print(f"DONE  {al} {rdir.name} ({man['archive_bytes']/1e6:.1f} MB)", flush=True)
        return {"cohort_id": cid, "status": "archived", "path": str(fdir / man["archive"])}

    # Only admitted cohorts get tasks. FIFO per model prevents small later repeats
    # from continually jumping ahead of a large cohort waiting for capacity.
    active = {}
    agents, cohorts = Counter(), Counter()
    total_agents = 0

    def record(result):
        results.append(result)
        if result["status"] in ("archived", "complete", "skipped_archived"):
            index["completed"] += 1

    try:
        while queues or active:
            while queues and not budget.stopped:
                admitted = False
                for al in list(queues):
                    row, status, path = queues[al][0]
                    pop = row["population"]
                    if (total_agents + pop > sched["max_concurrent_agents"]
                            or agents[al] + pop > sched["max_agents_per_model"]
                            or cohorts[al] >= sched["cohort_concurrency"]):
                        continue
                    queue = queues.pop(al)
                    queue.popleft()
                    if queue:
                        queues[al] = queue  # Next round starts with models that could not run.
                    active[asyncio.create_task(_run_row(row, status, path))] = row
                    total_agents += pop
                    agents[al] += pop
                    cohorts[al] += 1
                    admitted = True
                if not admitted:
                    break
            if not active:
                break
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                record(task.result())
                row = active.pop(task)
                total_agents -= row["population"]
                agents[row["alias"]] -= row["population"]
                cohorts[row["alias"]] -= 1
            index["stop"] = budget.stopped
            if not budget.stopped and (active or queues):
                _write_json(index_path, index)
    finally:
        for task in active:
            task.cancel()
        remaining = await asyncio.gather(*active, return_exceptions=True)
        for row, result in zip(active.values(), remaining):
            if isinstance(result, BaseException):
                result = {"cohort_id": row["cohort_id"], "status": "incomplete", "reason": repr(result)}
            record(result)
        index["stop"] = budget.stopped or ("interrupted" if active or queues else "")
        for queue in queues.values():
            for row, _, _ in queue:
                record({"cohort_id": row["cohort_id"], "status": "not_started", "reason": index["stop"]})
        await asyncio.gather(*(c.close() for c in clients.values()), return_exceptions=True)
        _write_json(index_path, index)
    return index


def main() -> int:
    ap = argparse.ArgumentParser(description="Run SwarmOrg agent swarm sweeps against any OpenAI-compatible API.")
    ap.add_argument("--config", type=Path, default=None, help="Config JSON path (default: config.json)")
    ap.add_argument("--base-url", default=None, help="Any OpenAI-compatible API base URL")
    selection = ap.add_mutually_exclusive_group()
    selection.add_argument("--model", nargs="+", help="Served model ID(s) (also reads OPENAI_MODEL)")
    selection.add_argument("--models", nargs="+", help="Catalog model aliases from config.json")
    ap.add_argument("--model-map", type=Path, default=None, help="JSON mapping catalog aliases to served model IDs")
    ap.add_argument("--suite", choices=("main", "solo", "ablations", "all", "focused"), default="main")
    ap.add_argument("--tasks", nargs="+", choices=TASKS, default=None)
    ap.add_argument("--populations", nargs="+", type=int, default=None)
    ap.add_argument("--repeats", type=int, default=1, help="Independent repeats per cohort cell (repeat 1 keeps unsuffixed archive name)")
    ap.add_argument("--max-turns", type=int, default=None)
    ap.add_argument("--cohort-seconds", type=int, default=None)
    ap.add_argument("--thinking-level", choices=("none", "low", "medium", "high"), default=None)
    ap.add_argument("--comms-mode", choices=("native", "no_broadcast", "blackboard_only"), default=None)
    ap.add_argument("--max-run-cost-usd", type=float, default=None)
    ap.add_argument("--max-run-tokens", type=int, help="Stop new requests after this many reported tokens across all models")
    ap.add_argument("--rpm-limit", type=int, default=None, help="Override per-model requests-per-minute pacing cap")
    ap.add_argument("--max-inflight", type=int, default=None, help="Override per-model concurrent HTTP request cap")
    ap.add_argument("--allow-paid", action="store_true", help="Allow remote models not marked free_oss in config.json")
    ap.add_argument("--key-file", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=Path("../swarmorg-runs"))
    ap.add_argument("--no-analyze", action="store_true")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.base_url: cfg["api_base"] = args.base_url.strip()
    if args.max_turns is not None: cfg["max_turns_per_agent"] = args.max_turns
    if args.cohort_seconds is not None: cfg["cohort_seconds"] = args.cohort_seconds
    if args.thinking_level is not None: cfg["thinking_level"] = args.thinking_level
    if args.comms_mode is not None: cfg["comms"]["mode"] = args.comms_mode
    if args.max_run_cost_usd is not None: cfg["max_run_cost_usd"] = args.max_run_cost_usd
    if args.max_run_tokens is not None: cfg["max_run_tokens"] = args.max_run_tokens

    mmap = json.loads(args.model_map.expanduser().read_text()) if args.model_map else None
    custom = args.model or ([x.strip() for x in os.environ.get("OPENAI_MODEL", "").split(",") if x.strip()] if not args.models else None)
    out = args.out.expanduser().resolve()
    if out.is_relative_to(REPO):
        ap.error("--out must be outside the repository")
    try:
        models = select_models(cfg, args.models, oss_only=False, custom_models=custom, model_map=mmap)
        for m in models:
            if args.rpm_limit is not None:
                m["rpm_limit"] = args.rpm_limit
            if args.max_inflight is not None:
                m["max_inflight"] = args.max_inflight
        rows = build_suite_plan(suite=args.suite, models=models, tasks=args.tasks, populations=args.populations, cfg=cfg, repeats=args.repeats)
        free = _free_models(cfg)
        remote = urlparse(cfg["api_base"]).hostname not in _LOCAL_HOSTS
        requires_opt_in = remote and any(m["model_id"] not in free for m in models)
        if not args.execute:
            states = list(_preflight(rows, cfg, out))
    except ValueError as exc:
        ap.error(str(exc))

    if not args.execute:
        pending = [r for r, (status, _) in zip(rows, states) if status == "pending"]
        print(json.dumps({
            "protocol": PROTOCOL, "api_base": cfg["api_base"], "suite": args.suite, "total_cohorts": len(rows),
            "pending_cohorts": len(pending),
            "max_agent_turns": sum(r["population"] for r in pending) * cfg["max_turns_per_agent"],
            "max_run_tokens": cfg["max_run_tokens"], "max_run_cost_usd": cfg["max_run_cost_usd"],
            "requires_allow_paid": requires_opt_in,
            "models": [{"alias": m["alias"], "model_id": m["model_id"]} for m in models],
            "rows": [{**{k: v for k, v in r.items() if k != "model_cfg"}, "status": status}
                     for r, (status, _) in zip(rows, states)],
        }, indent=2))
        return 0

    if requires_opt_in and not args.allow_paid:
        ap.error("Remote model not marked free_oss; explicitly pass --allow-paid to execute")
    try:
        api_key = resolve_api_key(args.key_file, api_base=cfg["api_base"])
        res = asyncio.run(execute_matrix(rows=rows, cfg=cfg, api_key=api_key, out_root=out, analyze=not args.no_analyze))
    except BlockingIOError:
        ap.error(f"Output directory is already in use: {out}")
    except (ValueError, RuntimeError) as exc:
        ap.error(str(exc))
    bad = res["total"] - res["completed"]
    print(f"Completed or reused {res['total'] - bad}/{res['total']} cohorts ({bad} incomplete)", flush=True)
    if res["stop"]:
        print(res["stop"], flush=True)
    for alias, stats in res["usage"].items():
        print(f"{alias}: {stats['requests']} requests, {stats['tokens']} tokens ({stats['cached_tokens']} cached)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
