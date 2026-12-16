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

from swarmorg import prompt_cache
from swarmorg.analyze import analyze_cohort, verified_archive_digest
from swarmorg.client import (
    ActorRequest, ChatClient, ContentFilterError, ContextLengthError, FatalProviderError, RequestRejected,
    RequestWindow, RetryExhausted, RunBudget,
)
from swarmorg.comms import MessageBus, comms_tools
from swarmorg.identity import (
    ModelIdentityError, check_model_report, model_report, response_ids, validate_deployments,
)
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import JOURNAL, PROTOCOL, ProgressLog, checked_outcome
from swarmorg.sandbox import SwarmOrgSandbox, compute_container_memory_mb, sandbox_budget_mb
from swarmorg.scoring import unique_fields
from swarmorg.tasks import TASKS, build_cohort_inputs
from swarmorg.telemetry import actor_counts, performance, response_metrics, timing_counts, usage_counts

REPO = Path(__file__).resolve().parents[1]
BASH_TOOL = {"name": "bash", "description": "Run a bash command inside your Linux workspace.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}
_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def _expand(obj: Any) -> Any:
    if isinstance(obj, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), obj)
    if isinstance(obj, list):
        return [_expand(x) for x in obj]
    return {k: _expand(v) for k, v in obj.items()} if isinstance(obj, dict) else obj


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg = json.loads(Path(__file__).with_name("config.json").read_bytes())
    if path is not None:
        overrides = json.loads(Path(path).expanduser().read_text())
        if not isinstance(overrides, dict) or overrides.keys() - cfg.keys():
            raise ValueError("Expected a JSON object with settings from config.json")
        for key, value in overrides.items():
            if key == "models":
                if not isinstance(value, dict) or value.keys() - cfg["models"].keys():
                    raise ValueError("Per-model settings must use catalog aliases")
                for alias, settings in value.items():
                    entry = cfg["models"][alias]
                    if (not isinstance(settings, dict) or settings.keys() - {"model_id", "tpm_limit", "rpm_limit", "max_inflight"}
                            or settings.get("model_id", entry["model_id"]) != entry["model_id"]):
                        raise ValueError("Only pacing can be overridden per model; use --model-map for deployment IDs")
                    entry.update(settings)
            elif key in ("default_suite", "focused", "repeats", "oss_only", "comms"):
                if value != cfg[key]:
                    raise ValueError(f"Cannot override {key} in the focused matrix")
            elif isinstance(cfg[key], dict):
                if not isinstance(value, dict) or value.keys() - cfg[key].keys():
                    raise ValueError(f"Invalid {key} settings")
                cfg[key].update(value)
            else:
                cfg[key] = value
    cfg = _expand(cfg)
    if os.environ.get("OPENAI_BASE_URL"):
        cfg["api_base"] = os.environ["OPENAI_BASE_URL"].strip()
    if os.environ.get("SWARMORG_DOCKER_IMAGE"):
        cfg["sandbox"]["image"] = os.environ["SWARMORG_DOCKER_IMAGE"]
    return cfg


def resolve_api_key(key_file: Path | None = None, *, api_base: str = "") -> str:
    """Use one credential for the supplied gateway, regardless of model family."""
    if key_file is None and prompt_cache.is_openrouter(api_base):
        if key := os.getenv("OPENROUTER_API_KEY", "").strip():
            return key
    if key_file is None and (filename := os.getenv("OPENAI_API_KEY_FILE")):
        key_file = Path(filename)
    if key_file:
        key = key_file.expanduser().read_text().strip()
        if not key:
            raise ValueError("Empty gateway key file")
        return key
    if key := os.getenv("OPENAI_API_KEY", "").strip():
        return key
    if urlparse(api_base).hostname in _LOCAL_HOSTS:
        return "not-required"
    if prompt_cache.is_openrouter(api_base):
        raise RuntimeError("Set OPENROUTER_API_KEY for OpenRouter or pass --key-file.")
    raise RuntimeError("Set OPENAI_API_KEY, OPENAI_API_KEY_FILE or --key-file for the gateway.")


def select_models(cfg: dict, aliases: list[str] | None = None) -> list[dict]:
    """The catalog is the roster. CLI filters cannot add or silently substitute models."""
    catalog = cfg["models"]
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError("Expected a nonempty model catalog")
    by_id = {entry["model_id"]: name for name, entry in catalog.items()}
    if len(by_id) != len(catalog):
        raise ValueError("Duplicate model IDs in config.json")
    model_map = cfg.get("model_map", {})
    if not isinstance(model_map, dict) or model_map.keys() - catalog.keys():
        raise ValueError("--model-map must map known catalog aliases to gateway IDs")
    deployments = {name: model_map.get(name, m["model_id"]) for name, m in catalog.items()}
    validate_deployments(catalog, deployments)
    chosen = dict.fromkeys(by_id.get(name, name) for name in (catalog if aliases is None else aliases))
    if not chosen or chosen.keys() - catalog.keys():
        raise ValueError("Select aliases or model IDs from config.json")
    return [
        {**catalog[name], "alias": name, "catalog_id": catalog[name]["model_id"], "model_id": deployments[name]}
        for name in chosen
    ]


def _requires_opt_in(cfg, models):
    # Open weights do not imply free inference on a collaborator's gateway.
    free = {m["model_id"] for m in cfg["models"].values() if m.get("free_oss") is True}
    return cfg["oss_only"] and any(m["model_id"] not in free for m in models)


def _matrix_digest(cfg):
    """Bind every subset to the same inputs and deployments, independent of pacing and run caps."""
    settings = {k: cfg[k] for k in (
        "default_suite", "focused", "repeats", "comms", "prompt_cache",
        "thinking_level", "max_turns_per_agent", "max_output_tokens", "cohort_seconds",
        "max_tool_output_chars", "command_timeout_seconds", "max_identical_tool_turns", "sandbox",
    )}
    catalog = {m["alias"]: [m["catalog_id"], m["model_id"]] for m in select_models(cfg)}
    inputs = [_sha256(Path(__file__).with_name(f)) for f in ("tasks.py", "objectives.py", "sandbox.py", "prompt_cache.py")]
    identity = [PROTOCOL, cfg["api_base"].rstrip("/"), catalog, settings, inputs, BASH_TOOL, comms_tools()]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _cohort_id(matrix_digest, model_id, task, pop, repeat):
    identity = [matrix_digest, model_id, task, pop]
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12]
    return f"{task}-n{pop}-{digest}" if repeat == 1 else f"{task}-n{pop}-{digest}-r{repeat}"


def _validate_limits(cfg):
    sched = cfg["scheduler"]
    if cfg["prompt_cache"] not in prompt_cache.MODES:
        raise ValueError(f"Expected prompt_cache in {prompt_cache.MODES}")
    for settings, keys in (
        (cfg, ("max_turns_per_agent", "max_output_tokens", "max_tool_output_chars", "max_retries", "max_attempts")),
        (sched, ("cohort_concurrency", "max_agents_per_model", "max_concurrent_agents")),
        (cfg["sandbox"], ("account_memory_default_mb", "account_memory_min_mb", "command_memory_limit_mb")),
        (cfg["comms"], ("max_read_chars",)),
        (cfg["archiving"], ("hash_workers", "concurrency")),
    ):
        for key in keys:
            if type(settings[key]) is not int or settings[key] < 1:
                raise ValueError(f"{key} must be a positive integer")
    fraction = cfg["sandbox"]["host_memory_fraction"]
    if type(fraction) not in (float, int) or not 0 < fraction <= 1:
        raise ValueError("host_memory_fraction must be in (0, 1]")
    for key in ("cohort_seconds", "command_timeout_seconds", "request_timeout_seconds", "status_interval_seconds"):
        value = sched[key] if key == "status_interval_seconds" else cfg[key]
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be finite and positive")
    if type(cfg["max_identical_tool_turns"]) is not int or cfg["max_identical_tool_turns"] < 0:
        raise ValueError("max_identical_tool_turns must be a non-negative integer")
    for section, keys in (("archiving", ("enabled", "remove_source")), ("comms", ("unread_badge",))):
        for key in keys:
            if not isinstance(cfg[section][key], bool):
                raise ValueError(f"{section}.{key} must be a boolean")
    if not isinstance(cfg["api_base"], str):
        raise ValueError("Expected a gateway URL string")
    if cfg["api_base"]:
        url = urlparse(cfg["api_base"])
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("Expected an HTTP(S) API base URL without credentials, query or fragment")
        if url.port == 0:
            raise ValueError("Invalid API port")
    _budget(cfg)
    return min(sched["max_concurrent_agents"], sched["max_agents_per_model"])


def build_suite_plan(*, cfg: dict, models: list[dict], suite: str | None = None,
                     tasks: list[str] | None = None, populations: list[int] | None = None,
                     repeats: int | None = None) -> list[dict]:
    suite = cfg["default_suite"] if suite is None else suite
    repeats = cfg["repeats"] if repeats is None else repeats
    if suite != "focused":
        raise ValueError(f"Unknown suite: {suite}")
    if type(repeats) is not int or not 1 <= repeats <= cfg["repeats"]:
        raise ValueError(f"Select between 1 and {cfg['repeats']} repetitions")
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
    focused = cfg["focused"]
    sizes = [*focused["populations"], focused["stress_population"]]
    if any(type(n) is not int or n < 2 for n in sizes) or len(set(sizes)) != len(sizes):
        raise ValueError("Expected distinct swarm sizes of at least two agents")
    if populations is not None and set(populations).difference(sizes):
        raise ValueError(f"Select populations from {sizes}")
    if not focused["stress_tasks"] or set(focused["stress_tasks"]).difference(TASKS):
        raise ValueError("Invalid stress tasks in config.json")
    if tasks and set(tasks).difference(TASKS):
        raise ValueError("Unknown task in selection")
    mode = cfg["comms"]["mode"]
    if mode != "native":
        raise ValueError("The focused matrix requires native messaging")
    matrix_digest = _matrix_digest(cfg)
    rows = []
    for repeat in range(1, repeats + 1):
        for n in sizes:
            if populations is not None and n not in populations:
                continue
            if n > cap:
                raise ValueError(f"N={n} outside the configured agent budget (1..{cap})")
            problems = focused["stress_tasks"] if n == focused["stress_population"] else TASKS
            for task in problems:
                if tasks is not None and task not in tasks:
                    continue
                for model in models:
                    rows.append({
                        "suite": suite, "comms_mode": mode, "alias": model["alias"], "model_cfg": model,
                        "task": task, "population": n, "repeat": repeat,
                        "cohort_id": _cohort_id(matrix_digest, model["model_id"], task, n, repeat),
                    })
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


def _require_complete_source(folder: Path, summary: dict, expected_model: dict | None = None):
    """A completion flag on its own is not a recoverable experiment."""
    outcome = checked_outcome(summary)
    if outcome.get("reason") == "all_participants_limited":
        raise ValueError(f"All participants were limited in {folder}; preserve it and use a fresh --out")
    stops = outcome.get("finished")
    if (outcome.get("complete") is not True or not stops or len(stops) != outcome.get("population")
            or set(stops) != set(outcome.get("usage", {}))):
        raise ValueError(f"Incomplete participant evidence in {folder}; restore before resuming")
    required = ["registration.json", JOURNAL, "comms.json.gz", "final_state.json.gz", "project.tar.gz"]
    required.extend(f"transcripts/{actor}.json.gz" for actor in stops)
    for name in required:
        path = folder / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError(f"Missing evidence for completed attempt: {path}; restore before resuming")
    registration = json.loads((folder / "registration.json").read_bytes())
    check_model_report(model_report(registration, outcome), expected_model)


def archive_cohort(src: Path, dest: Path, *, archive_name: str | None = None, hash_workers: int = 16,
                   remove_source: bool = True, require_complete: bool = False) -> dict[str, Any]:
    src, dest = src.resolve(), dest.resolve()
    if dest.is_relative_to(src):
        raise ValueError("Archive destination must be outside the source directory")
    dest.mkdir(parents=True, exist_ok=True)
    stem = archive_name or src.name
    arc, man = dest / f"{stem}.tar.gz", dest / f"{stem}.archive.json"
    if arc.exists() or man.exists():
        raise FileExistsError(f"Refusing to replace archive or manifest for {stem}")
    if require_complete:
        # Automatic seals must have a complete export, including after a scratch remount.
        _require_complete_source(src, json.loads((src / "summary.json").read_bytes()))
    files = sorted(p for p in src.rglob("*") if p.is_file() and not p.is_symlink())
    with ThreadPoolExecutor(max_workers=max(1, min(hash_workers, len(files) or 1))) as pool:
        inv = {p.relative_to(src).as_posix(): d for p, d in zip(files, pool.map(_sha256, files))}
    # Pack small metadata members first so streaming analyzers can stop before large project/transcript payloads.
    head = ("registration.json", "summary.json", "final_state.json.gz", "comms.json.gz", JOURNAL)
    rank = {name: i for i, name in enumerate(head)}
    ordered = sorted(files, key=lambda p: (rank.get(p.relative_to(src).as_posix(), len(head)), p.relative_to(src).as_posix()))
    # A previous compressor may have left a partial file. Never truncate it.
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f".{stem}.tar.gz.", suffix=".partial", delete=False) as f:
        tmp = Path(f.name)
    if ordered and (comp := (shutil.which("pigz") or shutil.which("gzip"))):
        listing = b"\0".join(p.relative_to(src).as_posix().encode("utf-8") for p in ordered)
        subprocess.run(["tar", "-C", str(src), "-I", f"{comp} -1", "-cf", str(tmp), "--null", "-T", "-"],
                       input=listing, check=True)
    else:
        with tarfile.open(tmp, "w:gz", compresslevel=1) as tf:
            for p in ordered: tf.add(p, arcname=p.relative_to(src).as_posix())
    manifest = {"schema": "swarmorg-archive-v1", "archive": arc.name, "archive_bytes": tmp.stat().st_size,
                "archive_sha256": _sha256(tmp), "files": inv}
    if "registration.json" in inv:
        registration = json.loads((src / "registration.json").read_bytes())
        manifest["protocol"] = registration.get("schema")
        manifest["matrix_sha256"] = registration.get("matrix_sha256")
        if image_id := (registration.get("sandbox") or {}).get("image_id"):
            manifest["sandbox_image_id"] = image_id
        if manifest["protocol"] == PROTOCOL and "summary.json" in inv:
            summary = checked_outcome(json.loads((src / "summary.json").read_bytes()))
            manifest["cohort_complete"] = summary.get("complete") is True
            manifest["model_report"] = model_report(registration, summary)
    # Write both files before publishing either, and roll back the archive link
    # if publishing the manifest fails (e.g. ENOSPC).
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f".{stem}.archive.", suffix=".tmp", delete=False) as f:
        f.write(json.dumps(manifest, indent=2).encode() + b"\n")
        f.flush()
        os.fsync(f.fileno())
        man_tmp = Path(f.name)
    os.link(tmp, arc)
    try:
        os.link(man_tmp, man)
    except OSError:
        arc.unlink(missing_ok=True)
        raise
    tmp.unlink()
    man_tmp.unlink()
    if remove_source:
        shutil.rmtree(src, ignore_errors=True)
    return manifest


def _budget(cfg: dict) -> RunBudget:
    tokens = cfg.get("max_run_tokens", 0)
    cost = cfg.get("max_run_cost_usd", 0)
    if type(tokens) is not int or type(cost) not in (int, float):
        raise ValueError("Expected an integer token limit and a numeric USD limit")
    return RunBudget(tokens, cost, gateway=RequestWindow(**cfg["gateway_limits"]))


def _pacing(cfg: dict, model: dict) -> dict:
    return {
        "tpm_limit": model.get("tpm_limit", 0),
        "rpm_limit": model.get("rpm_limit", 0),
        "max_inflight": model.get("max_inflight", cfg["scheduler"]["max_agents_per_model"]),
    }


def _client(cfg: dict, model: dict, key: str, budget: RunBudget) -> ChatClient:
    return ChatClient(
        api_base=cfg["api_base"], api_key=key, model_id=model["model_id"],
        max_retries=cfg["max_retries"], request_timeout=cfg["request_timeout_seconds"], budget=budget,
        cache_mode=cfg["prompt_cache"],
        **_pacing(cfg, model),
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


async def run_cohort(*, task_id: str, population: int, model_cfg: dict[str, Any], cfg: dict[str, Any],
                     api_key: str, out_dir: Path, client: ChatClient | None = None, repeat: int = 1,
                     sandbox_budget: int | None = None) -> dict[str, Any]:
    if cfg["max_turns_per_agent"] <= 0 or cfg["cohort_seconds"] <= 0:
        raise ValueError("Turn and time limits must be positive")
    inputs = build_cohort_inputs(
        task_id, population,
        max_turns=int(cfg["max_turns_per_agent"]),
        command_timeout=cfg["command_timeout_seconds"],
    )
    out_dir.mkdir(parents=True, exist_ok=False)
    async with AsyncExitStack() as cleanup:
        if client is None:
            client = _client(cfg, model_cfg, api_key, _budget(cfg))
            cleanup.push_async_callback(client.close)
        sandbox = await asyncio.to_thread(SwarmOrgSandbox, inputs, cfg, budget_mb=sandbox_budget)
        cleanup.push_async_callback(asyncio.to_thread, sandbox.close)
        sb_info = await _finish_io(asyncio.to_thread(sandbox.start))
        with (out_dir / JOURNAL).open("xb") as journal:
            return await _run_agents(inputs, cfg, model_cfg, sandbox, sb_info, client, out_dir, journal, repeat=repeat)


async def _run_agents(inputs, cfg, model_cfg, sandbox, sb_info, client, out_dir, journal, *, repeat: int = 1):
    ccfg = cfg["comms"]
    population = inputs["population"]
    bus = MessageBus(inputs["actors"], max_read_chars=ccfg["max_read_chars"])
    tools = [{"type": "function", "function": t} for t in [BASH_TOOL, *comms_tools()]]

    repeat_limit = int(cfg.get("max_identical_tool_turns", 3))
    catalog_id = model_cfg.get("catalog_id", model_cfg["model_id"])
    cache_fields = prompt_cache.hint_fields(cfg["prompt_cache"], cfg["api_base"], catalog_id)
    registration = {
        "schema": PROTOCOL, "task": inputs["task_id"], "domain": inputs["domain"],
        "objective": inputs["objective"],
        "matrix_sha256": _matrix_digest(cfg), "suite": cfg["default_suite"],
        "pacing": _pacing(cfg, model_cfg), "scheduler": cfg["scheduler"], "gateway_limits": cfg["gateway_limits"],
        "population": population, "repeat": int(repeat), "model_alias": model_cfg["alias"], "model": model_cfg["model_id"],
        "catalog_id": catalog_id,
        "prompt_cache": cfg["prompt_cache"], "cache_hints": cache_fields,
        "api_base_sha256": hashlib.sha256(cfg["api_base"].rstrip("/").encode()).hexdigest(),
        "prompt_sha256": hashlib.sha256(json.dumps(inputs["prompts"], sort_keys=True).encode()).hexdigest(),
        "tools_sha256": hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest(),
        "command_timeout_seconds": cfg["command_timeout_seconds"],
        "request_timeout_seconds": cfg["request_timeout_seconds"], "max_retries": cfg["max_retries"],
        "max_attempts": cfg["max_attempts"],
        "comms": ccfg,
        "thinking_level": cfg["thinking_level"], "cohort_seconds": cfg["cohort_seconds"],
        "max_turns_per_agent": cfg["max_turns_per_agent"], "max_output_tokens": cfg["max_output_tokens"],
        "max_identical_tool_turns": repeat_limit, "max_tool_output_chars": cfg["max_tool_output_chars"],
        "sandbox": sb_info, "opening_sha256": inputs["opening_sha256"],
        "initial_project_sha256": inputs["initial_project_sha256"], "started_unix": time.time(),
    }
    (out_dir / "registration.json").write_text(json.dumps(registration, indent=2) + "\n")

    t0, horizon = time.monotonic(), float(cfg["cohort_seconds"])
    progress = ProgressLog(journal, inputs["task_id"], t0)
    max_turns, cmd_to, max_chars = int(cfg["max_turns_per_agent"]), float(cfg["command_timeout_seconds"]), int(cfg["max_tool_output_chars"])
    reason = "all_finished"
    usage = {a: actor_counts() for a in inputs["actors"]}
    served_models: Counter[str] = Counter()
    expected_ids = response_ids(registration["catalog_id"])
    finished, errors = {}, {}
    retry_after = 0.0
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
            # A program can itself exit 124. Count the daemon's actual timeout
            # flag and keep timing out of tool replies and repeated-tool checks.
            stats = usage[actor]
            stats["bash_calls"] += 1
            stats["bash_timeouts"] += int(bool(res.get("timed_out")))
            stats["bash_output_floods"] += int(bool(res.get("output_flood")))
            if "elapsed_ms" in res:
                stats["bash_ms_sum"] += res["elapsed_ms"]
                stats["bash_timed_calls"] += 1
            # The snapshot is private evidence, not part of the tool result or a shared board.
            progress.observe(actor, usage[actor]["responses"], res)
            pay = {"exit_code": res["exit_code"]}
            for field in ("stdout", "stderr"):
                if text := res.get(field):
                    pay[field] = _bound(text, max_chars)
                    if len(text) > max_chars:
                        pay["output_truncated"] = True
            if res.get("output_truncated"):
                pay["output_truncated"] = True
            if ccfg["unread_badge"] and (b := bus.unread_badge(actor)):
                pay["notifications"] = b
            return pay
        if name == "send_message":
            return bus.send_message(actor, args.get("to"), args.get("body"), args.get("subject"))
        if name == "read_messages":
            try:
                return bus.read_messages(actor, unread_only=bool(args.get("unread_only", True)), scope=str(args.get("scope", "all")), limit=int(args.get("limit") or 30), after_seq=args.get("after_seq"))
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": "Expected integer limit and after_seq"}
        if name == "list_channels":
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
        nonlocal retry_after
        msgs = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        req = ActorRequest(model=model_cfg["model_id"], tools=tools, messages=msgs, stream=True,
                           stream_options={"include_usage": True}, max_tokens=int(cfg["max_output_tokens"]),
                           **prompt_cache.new_conversation(cache_fields))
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
                delta = usage_counts(data.get("usage") or {})
                timing = data.get("_timing")
                if not delta["tokens"]:
                    counts["missing_usage_responses"] += 1
                progress.response(actor, counts["responses"], delta["tokens"], metrics=response_metrics(delta, timing))
                delta.update(timing_counts(timing))
                for key, value in delta.items():
                    counts[key] += value
                # Keep the reply and its usage as evidence, but never dispatch
                # tools from a missing, unexpected or changing model identity.
                reported = data.get("model")
                if isinstance(reported, str) and reported:
                    served_models[reported] += 1
                if reported not in expected_ids or len(served_models) != 1:
                    raise ModelIdentityError(
                        f"Expected a consistent {registration['catalog_id']} response; "
                        f"got {reported!r} for {registration['model']}"
                    )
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
                    # A silent optimizer may produce a different candidate on every invocation.
                    signature = ([(c["function"], raw) for c, (raw, _) in zip(calls, paired)],
                                 progress.last.get(actor))
                    streak = streak + 1 if signature == previous else 1
                    previous = signature
                    if streak >= repeat_limit:
                        finished[actor] = "repeated_tools"
                        return
            finished[actor] = "turn_limit"
        except ContextLengthError:
            finished[actor] = "context_limit"
        except ContentFilterError:
            finished[actor] = "content_filter"
        except ModelIdentityError as exc:
            finished[actor] = "model_identity_error"
            errors[actor] = str(exc)
            client.budget.stop(f"Model identity error for {registration['model_alias']}: {exc}")
            raise
        except asyncio.CancelledError:
            finished[actor] = "cancelled"
            raise
        except Exception as exc:
            if isinstance(exc, RetryExhausted):
                retry_after = max(retry_after, exc.retry_after)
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
        # A peer can observe the shared stop while the first actor is still
        # awaiting sandbox cleanup. TaskGroup then cancels that actor, masking
        # the originating exception but not its recorded stop reason.
        if "model_identity_error" in finished.values():
            reason = "model_identity_error"
        elif exc.subgroup(FatalProviderError):
            reason = "provider_rejected"
        elif exc.split((RetryExhausted, TimeoutError))[1] is None:
            # Only if every failure was transient. A command reaching its own
            # deadline returns exit 124, not an RPC TimeoutError.
            reason = "transient_error"
        elif exc.subgroup(RequestRejected):
            reason = "request_rejected"
        else:
            reason = "participant_error"
        if not errors:
            errors["runner"] = repr(exc)
    finally:
        saves["progress"] = asyncio.to_thread(journal.flush)
        saves["comms"] = asyncio.to_thread(_save_gzip, out_dir / "comms.json.gz", bus.export())
        final_meta, *saved = await _finish_io(asyncio.gather(
            asyncio.to_thread(sandbox.export_final, out_dir), *saves.values(), return_exceptions=True))
        if isinstance(final_meta, Exception):
            errors["export_final"] = str(final_meta)
            final_meta = {}
        for name, result in zip(saves, saved):
            if isinstance(result, BaseException):
                errors[f"save_{name}"] = repr(result)

    if reason == "transient_error" and any(k == "export_final" or k.startswith("save_") for k in errors):
        reason = "export_error"
    if reason == "all_finished":
        if errors:
            reason = "export_error"
        elif any(v == "cancelled" for v in finished.values()):
            reason = "incomplete_response"
    summary = checked_outcome({
        "complete": not errors and reason == "all_finished" and len(finished) == population,
        "reason": reason, "elapsed_seconds": round(time.monotonic() - t0, 2),
        **({"retry_after_seconds": retry_after} if reason == "transient_error" else {}),
        "population": population, "usage": usage, "finished": finished, "errors": errors,
        "served_models": dict(served_models),
        "messages": bus.total_messages, "final": final_meta,
    })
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
    rel = Path(row["alias"]) / f"n{row['population']}"
    return root / rel, _scratch_root(root, cfg) / rel


_ATTEMPT = re.compile(
    r"\.?((.+-n\d+-[a-f0-9]{12}(?:-r\d+)?)(?:-attempt-\d+)?)"
    r"(?:\.tar\.gz(?:\.(?:\w+\.)?partial)?|\.archive\.(?:json|(?:\w+\.)?tmp))?"
)


_SCRATCH_LEDGER = ".swarmorg-scratch.json"


class _RunHistory:
    """Receipts survive scratch loss and later invocations on other subsets."""

    def __init__(self, root: Path):
        ledger = root / _SCRATCH_LEDGER
        found = json.loads(ledger.read_bytes()) if ledger.is_file() else []
        self.completed = {}
        self.started = defaultdict(set)
        indexes = [root / "index.json", *(root / "invocations").glob("*.json")]
        seen_index = interrupted_legacy = False
        for path in indexes:
            if not path.is_file():
                continue
            seen_index = True
            index = json.loads(path.read_bytes())
            found.extend(index.get("scratch_roots") or ())
            runs = index.get("runs", [])
            if "in_progress" not in index and index.get("total") != len(runs):
                interrupted_legacy = True
            for entry in (*runs, *index.get("in_progress", {}).values(), *index.get("retry_history", [])):
                status = entry["status"]
                cid = entry["cohort_id"]
                if status in ("archived", "skipped_archived", "complete", "pending_archive", "archive_error"):
                    self.completed[cid] = entry.get("path") or status
                elif status in ("running", "retry_wait"):
                    self.started[cid].add(Path(entry["path"]).name)
        self.scratch = [Path(p) for p in dict.fromkeys(found) if isinstance(p, str) and p]
        # Older invocations could die before indexing any individual attempts.
        self.unknown = (not seen_index or interrupted_legacy) and any(
            not p.is_dir() or not any(p.iterdir()) for p in self.scratch
        )

    def check_pending(self, cid: str, folders: list[Path]):
        # Only a verified pair or a complete source can discharge a completion
        # receipt. An empty remount is just as inconclusive as a missing disk.
        if cid in self.completed:
            raise ValueError(f"Missing archive or missing unarchived cohort {cid}: {self.completed[cid]}. "
                             "Restore the recorded evidence before resuming")
        for stem in self.started.get(cid, ()):
            if not any((folder / stem / filename).is_file() for folder in folders
                       for filename in ("registration.json", "summary.json")):
                raise ValueError(f"Missing started attempt {stem}; restore its working directory before resuming")
        if self.unknown:
            raise ValueError("Recorded scratch is missing or empty after an interrupted run; restore it before resuming")


def _remember_scratch_root(out_root: Path, scratch_root: Path) -> list[str]:
    recorded = [str(p) for p in _RunHistory(out_root).scratch]
    if scratch_root != out_root and str(scratch_root) not in recorded:
        recorded.append(str(scratch_root))
        _write_json(out_root / _SCRATCH_LEDGER, recorded)
    return recorded


def _check_protocol(path, matrix_digest, *, image_id: str | None = None) -> str | None:
    meta = json.loads(path.read_bytes())
    protocol = meta.get("schema") if path.name == "registration.json" else meta.get("protocol")
    if protocol != PROTOCOL or meta.get("matrix_sha256") != matrix_digest:
        raise ValueError(f"Different or unverified experiment in {path}; use a separate --out")
    recorded = (meta.get("sandbox") or {}).get("image_id") if path.name == "registration.json" else meta.get("sandbox_image_id")
    recorded = recorded if isinstance(recorded, str) and recorded else None
    if image_id and recorded and recorded != image_id:
        raise ValueError(f"Sandbox image changed in {path} ({recorded} != {image_id}); use a separate --out")
    return recorded


def _inventory(roots, matrix_digest, *, image_id: str | None = None):
    """Index each run directory once, including retries and orphaned files."""
    attempts = defaultdict(set)
    seen_image = image_id
    for root in roots:
        if not root.exists():
            continue
        if (root / "index.json").is_file():
            if img := _check_protocol(root / "index.json", matrix_digest, image_id=seen_image):
                seen_image = img
        for folder, dirs, files in root.walk():
            # Analysis discovers seals recursively, even outside selected models.
            for name in files:
                if name == "registration.json" or name.endswith(".archive.json"):
                    if img := _check_protocol(folder / name, matrix_digest, image_id=seen_image):
                        seen_image = img
            if not re.fullmatch(r"n\d+", folder.name):
                continue
            for name in (*dirs, *files):
                if match := _ATTEMPT.fullmatch(name):
                    attempts[match[2]].add(folder / match[1])
    return attempts


def _resume_state(dest: Path, work: Path, cid: str, names: set[str], *,
                  expected_model: dict, search_dirs: list[Path] | None = None) -> tuple[str, Path]:
    """Recognize successful retries even after scratch cleanup. Never reuse a partial name."""
    folders = list(dict.fromkeys(search_dirs or [dest, work]))
    orphan = None
    for name in sorted(names):
        arc, man = dest / f"{name}.tar.gz", dest / f"{name}.archive.json"
        if arc.is_file() and man.is_file():
            verified_archive_digest(arc, require_complete=True, expected_model=expected_model)
            return "skipped_archived", arc
        if arc.exists() or man.exists():
            orphan = arc if arc.exists() else man
    for name in sorted(names):
        for folder in folders:
            summary = folder / name / "summary.json"
            if not summary.is_file():
                continue
            outcome = json.loads(summary.read_bytes())
            if outcome.get("complete") is True:
                _require_complete_source(summary.parent, outcome, expected_model)
                return "complete", summary.parent
    if orphan is not None:
        raise ValueError(f"Unpaired archive evidence: {orphan}. Restore the missing file or complete source before resuming")
    attempt = 1
    name = cid
    while name in names:
        attempt += 1
        name = f"{cid}-attempt-{attempt:02d}"
    return "pending", work / name


def _free_archive_stem(dest: Path, cid: str, preferred: str, extra_dirs: tuple[Path, ...] = ()) -> str:
    if not (dest / f"{preferred}.tar.gz").exists() and not (dest / f"{preferred}.archive.json").exists():
        return preferred
    existing = {
        m[1] for folder in {dest, *extra_dirs} if folder.is_dir() for item in folder.iterdir()
        if (m := _ATTEMPT.fullmatch(item.name)) and m[2] == cid
    }
    attempt = 2
    while (stem := f"{cid}-attempt-{attempt:02d}") in existing or (
        (dest / f"{stem}.tar.gz").exists() or (dest / f"{stem}.archive.json").exists()
    ):
        attempt += 1
    return stem


def _preflight(rows, cfg, out_root, *, image_id: str | None = None):
    cap = _validate_limits(cfg)
    history = _RunHistory(out_root)
    current_scratch = _scratch_root(out_root, cfg)
    roots = list(dict.fromkeys([out_root, current_scratch, *(p for p in history.scratch if p.exists())]))
    if any(root.is_relative_to(REPO) for root in roots):
        raise ValueError("Outputs and scratch must be outside the repository")
    matrix_digest = _matrix_digest(cfg)
    attempts = _inventory(roots, matrix_digest, image_id=image_id)
    deployments = {m["alias"]: m for m in select_models(cfg)}
    for row in rows:
        dest, work = _paths(out_root, cfg, row)
        if not 2 <= row["population"] <= cap:
            raise ValueError("Cohort exceeds configured concurrency")
        cid = row["cohort_id"]
        model = row["model_cfg"]["model_id"]
        expected = deployments.get(row["alias"])
        if not expected or any(row["model_cfg"].get(k) != expected[k] for k in ("alias", "model_id", "catalog_id")):
            raise ValueError(f"Model deployment changed after planning {cid}")
        if (row["suite"] != cfg["default_suite"] or row["comms_mode"] != cfg["comms"]["mode"]
                or cid != _cohort_id(matrix_digest, model, row["task"], row["population"], row["repeat"])):
            raise ValueError(f"Settings changed after planning {cid}; rebuild the plan")
        rel = Path(row["alias"]) / f"n{row['population']}"
        search_dirs = [root / rel for root in roots]
        paths = attempts.get(cid, ())
        if any(path.parent not in search_dirs for path in paths):
            raise ValueError(f"{cid} already exists under another alias; resume with the original alias")
        state = _resume_state(dest, work, cid, {path.name for path in paths},
                              expected_model=expected, search_dirs=search_dirs)
        if state[0] == "pending":
            history.check_pending(cid, search_dirs)
        yield state


def _retry_state(root, cfg, row):
    """The root is already locked and preflighted. Other cohorts may be sealing concurrently."""
    dest, work = _paths(root, cfg, row)
    rel = Path(row["alias"]) / f"n{row['population']}"
    search_dirs = list(dict.fromkeys([dest, work, *(p / rel for p in _RunHistory(root).scratch if p.exists())]))
    cid = row["cohort_id"]
    names = {
        match[1] for folder in search_dirs if folder.is_dir() for item in folder.iterdir()
        if (match := _ATTEMPT.fullmatch(item.name)) and match[2] == cid
    }
    return _resume_state(dest, work, cid, names, expected_model=row["model_cfg"], search_dirs=search_dirs)


def _analyze_archives(root: Path):
    """Reuse scores only for unchanged archives evaluated by this analyzer."""
    output = root / "analysis.json"
    components = ("analyze.py", "progress.py", "scoring.py", "objectives.py", "identity.py", "telemetry.py")
    version = hashlib.sha256("".join(_sha256(Path(__file__).with_name(f)) for f in components).encode()).hexdigest()
    previous = json.loads(output.read_text()) if output.exists() else []
    cached = {r["archive_sha256"]: r for r in previous if r.get("analyzer_sha256") == version}
    rows = []
    for path in sorted(root.rglob("*.archive.json")):
        arc = path.with_name(path.name.removesuffix(".archive.json") + ".tar.gz")
        if not arc.is_file():
            continue
        digest = json.loads(path.read_bytes())["archive_sha256"]
        if digest in cached:
            rows.append(cached[verified_archive_digest(arc)])
        else:
            # analyze_cohort verifies the archive before reading any of its evidence.
            row = {**analyze_cohort(arc, include_scores=True), "analyzer_sha256": version}
            cached[row["archive_sha256"]] = row
            rows.append(row)
    if rows != previous:
        _write_json(output, rows)


async def execute_matrix(*, rows: list[dict[str, Any]], cfg: dict[str, Any], api_key: str, out_root: Path,
                         analyze: bool = False, allow_paid: bool = False) -> dict[str, Any]:
    if not cfg["api_base"]:
        raise ValueError("Set OPENAI_BASE_URL or pass --base-url before execution")
    if not allow_paid and _requires_opt_in(cfg, (row["model_cfg"] for row in rows)):
        raise ValueError("Execution requires explicit --allow-paid consent")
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
        image_id = None
        if any(status == "pending" for status, _ in states):
            resolved = await asyncio.to_thread(SwarmOrgSandbox.resolve_image, cfg)
            if isinstance(resolved, str) and resolved:
                image_id = resolved
                states = await _finish_io(asyncio.to_thread(lambda: list(_preflight(rows, cfg, out_root, image_id=image_id))))
        result = await _execute(rows, states, cfg, api_key, out_root, image_id=image_id)
        if analyze:
            await _finish_io(asyncio.to_thread(_analyze_archives, out_root))
        return result
    finally:
        os.close(fd)


def _memory_plan(cfg, populations, *, docker=False):
    """Reserve the same limits that Docker will enforce, including both memory floors."""
    sizes = sorted(set(populations))
    budget_mb = sandbox_budget_mb(cfg, docker=docker) if sizes else 0
    per_cohort = {n: compute_container_memory_mb(cfg, n, budget_mb=budget_mb) for n in sizes}
    for n, need in per_cohort.items():
        if docker and need > budget_mb:
            raise ValueError(f"N={n} needs {need} MiB per container, but the sandbox budget is {budget_mb} MiB. "
                             "Use a larger host or select smaller --populations.")
    return {"budget_mb": budget_mb, "per_cohort_mb": per_cohort}


async def _execute(rows, states, cfg, api_key, out_root, *, image_id: str | None = None):
    sched, arch = cfg["scheduler"], cfg["archiving"]
    budget = _budget(cfg)
    clients: dict[str, ChatClient] = {}
    queues = defaultdict(deque)
    to_seal = deque()
    in_progress = {}
    results = []

    def track(row, path, status):
        cid = row["cohort_id"]
        in_progress[cid] = {"cohort_id": cid, "path": str(path), "status": status}

    def queue_seal(row, path, remove_source):
        track(row, path, "pending_archive")
        to_seal.append((row, path, remove_source))

    for row, (status, path) in zip(rows, states, strict=True):
        if status == "pending":
            queues[row["alias"]].append((row, path, 1))
        elif status == "complete" and arch["enabled"]:
            queue_seal(row, path, False)  # recovery never deletes the existing source
        else:
            results.append({"cohort_id": row["cohort_id"], "status": status, "path": str(path)})

    pending_sizes = {r["population"] for queue in queues.values() for r, _, _ in queue}
    memory = await asyncio.to_thread(_memory_plan, cfg, pending_sizes, docker=True)
    memory.update(reserved_mb=0, peak_reserved_mb=0)
    scratch_roots = _remember_scratch_root(out_root, _scratch_root(out_root, cfg)) if queues else [
        str(p) for p in _RunHistory(out_root).scratch
    ]
    index = {"protocol": PROTOCOL, "matrix_sha256": _matrix_digest(cfg), "suite": cfg["default_suite"],
             "prompt_cache": cfg["prompt_cache"],
             **({"sandbox_image_id": image_id} if image_id else {}),
             **({"scratch_roots": scratch_roots} if scratch_roots else {}),
             "gateway_limits": cfg["gateway_limits"], "gateway_concurrency": budget.gateway.stats,
             "scheduler": sched, "sandbox_memory": memory, "peak_active_agents": 0, "in_progress": in_progress,
             "max_attempts": cfg["max_attempts"], "max_retries": cfg["max_retries"], "retry_history": [],
             "total": len(rows), "completed": len(results), "runs": results, "usage": {}, "stop": ""}
    if not queues and not to_seal:
        return index
    index_path = out_root / "index.json"
    if index_path.is_file():
        # Each invocation has its own spend ledger. Atomic replacements leave this snapshot intact.
        history = out_root / "invocations"
        history.mkdir(exist_ok=True)
        snapshot = history / f"{_sha256(index_path)}.json"
        if not snapshot.exists():
            os.link(index_path, snapshot)

    async def _run_row(r, rdir, attempt):
        al, pop, cid = r["alias"], r["population"], r["cohort_id"]
        if al not in clients:
            clients[al] = _client(cfg, r["model_cfg"], api_key, budget)
            index["usage"][al] = clients[al].stats
        print(f"START {al} {rdir.name}", flush=True)
        try:
            last = await run_cohort(task_id=r["task"], population=pop, model_cfg=r["model_cfg"], cfg=cfg,
                                    api_key=api_key, out_dir=rdir, client=clients[al], repeat=r["repeat"],
                                    sandbox_budget=memory["budget_mb"])
        except Exception as exc:
            last = {"complete": False, "reason": "runner_exception", "errors": {"runner": str(exc)}}
            if rdir.is_dir() and not (rdir / "summary.json").exists():
                _write_json(rdir / "summary.json", last)
        if last.get("complete"):
            return {"cohort_id": cid, "status": "complete", "path": str(rdir)}
        startup_failed = last["reason"] == "runner_exception" and not (rdir / "registration.json").exists()
        if (not budget.stopped and attempt < cfg["max_attempts"]
                and (startup_failed or last["reason"] == "transient_error")):
            return {"cohort_id": cid, "status": "retry", "path": str(rdir), "attempt": attempt, "summary": last}
        return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}

    async def _backoff(r, rdir, attempt, last, delay):
        cid = r["cohort_id"]
        try:
            await budget._wait(delay)
        except FatalProviderError:
            return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
        if last["reason"] == "transient_error" and not all(
                (rdir / name).is_file() for name in ("registration.json", "summary.json")):
            budget.stop(f"Missing failed attempt at {rdir}; restore its evidence before retrying")
            return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
        status, next_dir = await asyncio.to_thread(_retry_state, out_root, cfg, r)
        if status != "pending":
            return {"cohort_id": cid, "status": status, "path": str(next_dir)}
        if budget.stopped:
            return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
        return {"cohort_id": cid, "status": "requeue", "path": str(next_dir), "attempt": attempt + 1, "summary": last}

    async def _seal(r, rdir, remove_source):
        al, cid = r["alias"], r["cohort_id"]
        fdir, wdir = _paths(out_root, cfg, r)
        stem = _free_archive_stem(fdir, cid, rdir.name, (wdir, rdir.parent))
        try:
            man = await _finish_io(asyncio.to_thread(
                archive_cohort, rdir, fdir, archive_name=stem, require_complete=True,
                hash_workers=arch["hash_workers"], remove_source=remove_source))
        except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
            budget.stop(f"Archive failed: {exc}")
            return {"cohort_id": cid, "status": "archive_error", "path": str(rdir), "reason": str(exc)}
        print(f"DONE  {al} {stem} ({man['archive_bytes']/1e6:.1f} MB)", flush=True)
        return {"cohort_id": cid, "status": "archived", "path": str(fdir / man["archive"])}

    # Compression uses a separate bounded queue. Free all agent slots as soon
    # as a sandbox closes, without letting a disk backlog grow unchecked.
    active, sealing, retrying = {}, {}, {}
    archive_failed = False
    max_pending_seals = max(arch["concurrency"] * 4, 8)
    agents, cohorts = Counter(), Counter()
    total_agents = 0
    started = time.monotonic()

    def publish(active_agents):
        elapsed = time.monotonic() - started
        delivered = 0
        for stats in index["usage"].values():
            stats["performance"] = performance(stats)
            delivered += stats["timed_responses"]
        index.update(updated_unix=time.time(), active_agents=active_agents, elapsed_seconds=round(elapsed, 3),
                     responses_per_second=round(delivered / elapsed, 3) if elapsed else None)
        _write_json(index_path, index)

    def record(result):
        in_progress.pop(result["cohort_id"], None)
        results.append(result)
        if result["status"] in ("archived", "complete", "skipped_archived"):
            index["completed"] += 1

    try:
        while queues or active or retrying or to_seal or sealing:
            while to_seal and not archive_failed and len(sealing) < arch["concurrency"]:
                row, path, remove = to_seal.popleft()
                sealing[asyncio.create_task(_seal(row, path, remove))] = row
            wake_at = None
            while queues and not budget.stopped and len(to_seal) < max_pending_seals:
                admitted = False
                # Keep each model FIFO, fit larger ready swarms first, rotate ties.
                for al in sorted(queues, key=lambda a: -queues[a][0][0]["population"]):
                    row, path, attempt = queues[al][0]
                    pop = row["population"]
                    reserved = memory["reserved_mb"] + memory["per_cohort_mb"][pop]
                    if (total_agents + pop > sched["max_concurrent_agents"]
                            or reserved > memory["budget_mb"]
                            or agents[al] + pop > sched["max_agents_per_model"]
                            or cohorts[al] >= sched["cohort_concurrency"]):
                        continue
                    # Keep memory and agent slots available for healthy models.
                    resume = max(budget.gateway.cooldown, clients[al].pacing.cooldown if al in clients else 0)
                    if resume > time.monotonic():
                        wake_at = min(wake_at, resume) if wake_at is not None else resume
                        continue
                    queue = queues.pop(al)
                    queue.popleft()
                    if queue:
                        queues[al] = queue  # Next round starts with models that could not run.
                    track(row, path, "running")
                    active[asyncio.create_task(_run_row(row, path, attempt))] = row
                    total_agents += pop
                    memory["reserved_mb"] = reserved
                    memory["peak_reserved_mb"] = max(memory["peak_reserved_mb"], reserved)
                    index["peak_active_agents"] = max(index["peak_active_agents"], total_agents)
                    agents[al] += pop
                    cohorts[al] += 1
                    admitted = True
                if not admitted:
                    break
            workers = (*active, *sealing, *retrying)
            if not workers and wake_at is None:
                break
            # Publish admission and pending seals before yielding to the workers.
            # A hard stop must leave evidence even before the first archive exists.
            publish(total_agents)
            interval = sched["status_interval_seconds"]
            if wake_at is not None:
                interval = min(interval, max(0, wake_at - time.monotonic()))
            if not workers:
                await budget._wait(interval)
                continue
            done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED, timeout=interval)
            for task in done:
                result = task.result()
                if task in sealing:
                    sealing.pop(task)
                    archive_failed |= result["status"] == "archive_error"
                    record(result)
                    continue
                if task in retrying:
                    row = retrying.pop(task)
                    if result["status"] == "requeue" and not budget.stopped:
                        queues[row["alias"]].appendleft((row, Path(result["path"]), result["attempt"]))
                    elif result["status"] == "requeue":
                        record({"cohort_id": row["cohort_id"], "status": "incomplete",
                                "path": result["path"], "summary": result["summary"]})
                    elif result["status"] == "complete" and arch["enabled"]:
                        queue_seal(row, Path(result["path"]), False)
                    else:
                        record(result)
                    continue
                row = active.pop(task)
                total_agents -= row["population"]
                memory["reserved_mb"] -= memory["per_cohort_mb"][row["population"]]
                agents[row["alias"]] -= row["population"]
                cohorts[row["alias"]] -= 1
                if result["status"] == "retry":
                    # The failed sandbox has closed. Wait without reserving agent
                    # or memory slots and never replay tools into the old attempt.
                    cid, path = row["cohort_id"], Path(result["path"])
                    attempt, last = result["attempt"], result["summary"]
                    delay = max(min(60.0, 15.0 * attempt), last.get("retry_after_seconds", 0))
                    track(row, path, "retry_wait")
                    in_progress[cid].update(attempt=attempt, reason=last["reason"], retry_after_seconds=delay)
                    index["retry_history"].append(in_progress[cid].copy())
                    print(f"RETRY {row['alias']} {path.name} after {delay:.1f}s ({last['reason']})", flush=True)
                    retrying[asyncio.create_task(_backoff(row, path, attempt, last, delay))] = row
                elif result["status"] == "complete" and arch["enabled"]:
                    queue_seal(row, Path(result["path"]), arch["remove_source"])
                else:
                    record(result)
            index["stop"] = budget.stopped
    finally:
        for task in (*active, *retrying):
            task.cancel()
        # Let already-started archive writers finish before releasing the output lock.
        remaining = await asyncio.gather(*active, *retrying, *sealing, return_exceptions=True)
        for row, result in zip((*active.values(), *retrying.values(), *sealing.values()), remaining):
            if isinstance(result, BaseException):
                result = {"cohort_id": row["cohort_id"], "status": "incomplete", "reason": repr(result)}
            elif result["status"] == "complete" and arch["enabled"]:
                result["status"] = "pending_archive"
            elif result["status"] in ("retry", "requeue"):
                result = {"cohort_id": row["cohort_id"], "status": "incomplete",
                          "path": result["path"], "summary": result["summary"]}
            record(result)
        index["stop"] = budget.stopped or ("interrupted" if active or retrying or queues or to_seal or sealing else "")
        for row, path, _ in to_seal:
            record({"cohort_id": row["cohort_id"], "status": "pending_archive", "path": str(path)})
        for queue in queues.values():
            for row, _, _ in queue:
                record({"cohort_id": row["cohort_id"], "status": "not_started", "reason": index["stop"]})
        await asyncio.gather(*(c.close() for c in clients.values()), return_exceptions=True)
        memory["reserved_mb"] = 0
        publish(0)
    return index


def main() -> int:
    ap = argparse.ArgumentParser(description="Preview or run the SwarmOrg focused matrix on one OpenAI-compatible gateway.",
                                 allow_abbrev=False)
    ap.add_argument("--config", type=Path, help="JSON overrides for config.json")
    ap.add_argument("--base-url", help="Gateway API base URL (or OPENAI_BASE_URL); required to execute")
    ap.add_argument("--prompt-cache", choices=prompt_cache.MODES,
                    help="Prefix routing hints (auto by default); never reuse a sampled response")
    ap.add_argument("--models", "--model", nargs="+", help="Filter by catalog aliases or IDs (default: full catalog)")
    ap.add_argument("--model-map", type=Path, help="Map aliases to request deployments; response IDs must identify catalog models")
    ap.add_argument("--suite", choices=("focused",), help="Study suite from config.json")
    ap.add_argument("--tasks", nargs="+", metavar="TASK", choices=TASKS, help="Filter by task ID")
    ap.add_argument("--populations", nargs="+", type=int, metavar="N", help="Filter the configured sizes")
    ap.add_argument("--repeats", type=int, help="Select the first K repetitions (default: all configured repetitions)")
    ap.add_argument("--max-turns", type=int, default=None)
    ap.add_argument("--cohort-seconds", type=int, default=None)
    ap.add_argument("--thinking-level", choices=("none", "low", "medium", "high"), default=None)
    ap.add_argument("--max-run-cost-usd", type=float, default=None)
    ap.add_argument("--max-run-tokens", type=int, help="Stop new requests after this many reported tokens across all models")
    ap.add_argument("--max-retries", type=int, help="HTTP attempts per turn, including the first send")
    ap.add_argument("--max-attempts", type=int, help="Fresh attempts per cell in this invocation, including the first")
    ap.add_argument("--rpm-limit", type=int, default=None, help="Override per-model requests-per-minute pacing cap")
    ap.add_argument("--tpm-limit", type=int, help="Override per-model token pacing target")
    ap.add_argument("--max-inflight", type=int, default=None, help="Override per-model concurrent HTTP request cap")
    ap.add_argument("--gateway-rpm-limit", type=int, help="Shared requests per minute for this invocation")
    ap.add_argument("--gateway-tpm-limit", type=int, help="Shared token pacing target for this invocation")
    ap.add_argument("--gateway-max-inflight", type=int, help="Shared concurrent HTTP request cap across all models")
    ap.add_argument("--gateway-initial-inflight", type=int, help="First gateway window, capped at --gateway-max-inflight")
    ap.add_argument("--allow-paid", action="store_true", help="Acknowledge that gateway inference may be billed")
    ap.add_argument("--key-file", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=Path(f"../{PROTOCOL}"))
    ap.add_argument("--no-analyze", action="store_true")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    try:
        cfg = load_config(args.config)
        if args.model_map:
            cfg["model_map"] = json.loads(args.model_map.expanduser().read_bytes(), object_pairs_hook=unique_fields)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    if args.base_url is not None: cfg["api_base"] = args.base_url.strip()
    if args.prompt_cache is not None: cfg["prompt_cache"] = args.prompt_cache
    if args.suite is not None: cfg["default_suite"] = args.suite
    if args.max_turns is not None: cfg["max_turns_per_agent"] = args.max_turns
    if args.cohort_seconds is not None: cfg["cohort_seconds"] = args.cohort_seconds
    if args.thinking_level is not None: cfg["thinking_level"] = args.thinking_level
    if args.max_run_cost_usd is not None: cfg["max_run_cost_usd"] = args.max_run_cost_usd
    if args.max_run_tokens is not None: cfg["max_run_tokens"] = args.max_run_tokens
    if args.max_retries is not None: cfg["max_retries"] = args.max_retries
    if args.max_attempts is not None: cfg["max_attempts"] = args.max_attempts
    for key in cfg["gateway_limits"]:
        if (value := getattr(args, f"gateway_{key}")) is not None:
            cfg["gateway_limits"][key] = value

    out = args.out.expanduser().resolve()
    if out.is_relative_to(REPO):
        ap.error("--out must be outside the repository")
    try:
        models = select_models(cfg, args.models)
        for m in models:
            for key in ("rpm_limit", "tpm_limit", "max_inflight"):
                if (value := getattr(args, key)) is not None:
                    m[key] = value
        rows = build_suite_plan(models=models, tasks=args.tasks, populations=args.populations, cfg=cfg, repeats=args.repeats)
        requires_opt_in = _requires_opt_in(cfg, models)
        if not args.execute:
            states = list(_preflight(rows, cfg, out))
    except ValueError as exc:
        ap.error(str(exc))

    if not args.execute:
        pending = [r for r, (status, _) in zip(rows, states) if status == "pending"]
        print(json.dumps({
            "protocol": PROTOCOL, "matrix_sha256": _matrix_digest(cfg),
            "api_base": cfg["api_base"] or None, "suite": cfg["default_suite"], "prompt_cache": cfg["prompt_cache"],
            "repeats": args.repeats if args.repeats is not None else cfg["repeats"], "total_cohorts": len(rows),
            "pending_cohorts": len(pending),
            "max_agent_turns": sum(r["population"] for r in pending) * cfg["max_turns_per_agent"],
            "max_run_tokens": cfg["max_run_tokens"], "max_run_cost_usd": cfg["max_run_cost_usd"],
            "scheduler": cfg["scheduler"], "gateway_limits": cfg["gateway_limits"],
            "sandbox_memory": _memory_plan(cfg, (r["population"] for r in pending)),
            "archive_concurrency": cfg["archiving"]["concurrency"],
            "max_retries": cfg["max_retries"], "max_attempts": cfg["max_attempts"],
            "requires_allow_paid": requires_opt_in,
            "objectives": {task: OBJECTIVES[task].metadata() for task in dict.fromkeys(r["task"] for r in rows)},
            "models": [{"alias": m["alias"], "catalog_id": m["catalog_id"], "model_id": m["model_id"],
                        "expected_response_ids": response_ids(m["catalog_id"]),
                        "cache_hints": prompt_cache.hint_fields(cfg["prompt_cache"], cfg["api_base"], m["catalog_id"]),
                        "pacing": _pacing(cfg, m)} for m in models],
            "rows": [{**{k: v for k, v in r.items() if k != "model_cfg"}, "status": status}
                     for r, (status, _) in zip(rows, states)],
        }, indent=2))
        return 0

    if not cfg["api_base"]:
        ap.error("Set OPENAI_BASE_URL or pass --base-url before execution")
    if requires_opt_in and not args.allow_paid:
        ap.error("Gateway inference may be billed; explicitly pass --allow-paid to execute")
    try:
        api_key = resolve_api_key(args.key_file, api_base=cfg["api_base"])
        res = asyncio.run(execute_matrix(rows=rows, cfg=cfg, api_key=api_key, out_root=out,
                                         analyze=not args.no_analyze, allow_paid=args.allow_paid))
    except BlockingIOError:
        ap.error(f"Output directory is already in use: {out}")
    except (OSError, ValueError, RuntimeError) as exc:
        ap.error(str(exc))
    bad = res["total"] - res["completed"]
    print(f"Completed or reused {res['total'] - bad}/{res['total']} cohorts ({bad} incomplete)", flush=True)
    if res["stop"]:
        print(res["stop"], flush=True)
    for alias, stats in res["usage"].items():
        perf = stats["performance"]
        share = perf["cache_read_fraction"]
        cache = f"{share:.1%}" if share is not None else "n/a"
        first = f"{perf['mean_ttft_ms']:.0f}ms" if perf["mean_ttft_ms"] is not None else "n/a"
        cost = f"${perf['cost_usd']:.6f}" if perf["cost_usd"] is not None else "n/a"
        print(f"{alias}: {stats['requests']} HTTP attempts ({stats['retries']} retries, "
              f"{stats['cancelled_requests']} cancelled), "
              f"peak {stats['concurrency']['peak_inflight']} in flight, "
              f"{stats['tokens']} tokens, cache read {cache} ({stats['cache_read_reports']}/{stats['usage_records']} reports), "
              f"mean TTFT {first}, reported cost {cost} ({stats['cost_reports']}/{stats['requests']} reports)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
