"""SwarmOrg cohort runner, multi-model matrix scheduler, lossless archiver, and CLI (`python3.12 -m swarmorg.run`)."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time
from typing import Any
from urllib.parse import urlparse

from swarmorg.analyze import analyze_cohort
from swarmorg.client import ChatClient, ContextLengthError, FatalProviderError, RequestRejected, RunBudget, usage_counts
from swarmorg.comms import MessageBus, comms_tools
from swarmorg.sandbox import SwarmOrgSandbox
from swarmorg.tasks import PROBLEMS, TASKS, build_cohort_inputs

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
    if key_file:
        key = key_file.expanduser().read_text().strip()
        if not key:
            raise ValueError("Empty --key-file")
        return key
    if api_base and (urlparse(api_base).hostname or "").lower() in _LOCAL_HOSTS:
        return "not-required"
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
            out.append({"alias": al, "model_id": mid, "free_oss": False,
                        "tpm_limit": 0, "max_inflight": cfg["scheduler"]["max_agents_per_model"]})
        return out
    enforce = cfg.get("oss_only", True) if oss_only is None else oss_only
    chosen = list(dict.fromkeys(aliases or cfg["default_models"]))
    if bad := [n for n in chosen if n not in cfg["models"]]:
        raise ValueError(f"Unknown model alias(es): {bad}. Pass --model <served-id> for arbitrary models.")
    if enforce and (blocked := [n for n in chosen if not cfg["models"][n].get("free_oss")]):
        raise ValueError(f"Non-OSS models blocked under oss_only: {blocked}")
    return [{"alias": n, **cfg["models"][n], **({"model_id": model_map[n]} if model_map and n in model_map else {})} for n in chosen]


def _cohort_id(cfg, model_id, task, pop, mode, repeat: int = 1, *, schema: str = "swarmorg-v4"):
    # Suite names, concurrency and run-wide spend limits do not change a cell.
    settings = {k: cfg[k] for k in (
        "thinking_level", "max_turns_per_agent", "max_output_tokens", "cohort_seconds",
        "max_tool_output_chars", "command_timeout_seconds", "max_identical_tool_turns", "sandbox",
    )}
    identity = [schema, cfg["api_base"].rstrip("/"), model_id, task, PROBLEMS[task],
                pop, {**cfg["comms"], "mode": mode}, settings]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:12]
    return f"{task}-n{pop}-{digest}" if repeat == 1 else f"{task}-n{pop}-{digest}-r{repeat}"


def build_suite_plan(*, suite: str, models: list[dict[str, Any]], tasks: list[str] | None, populations: list[int] | None, cfg: dict[str, Any], repeats: int = 1) -> list[dict[str, Any]]:
    if suite not in {"main", "solo", "all", "focused", "ablations"}:
        raise ValueError(f"Unknown suite: {suite}")
    if repeats < 1:
        raise ValueError("repeats must be positive")
    if not models or len({m["model_id"] for m in models}) != len(models):
        raise ValueError("Select distinct model IDs")
    if len({m["alias"] for m in models}) != len(models) or any(
        not re.fullmatch(r"[\w-][\w.-]*", m["alias"]) for m in models
    ):
        raise ValueError("Invalid or duplicate model alias")
    sched = cfg["scheduler"]
    cap = min(sched["max_concurrent_agents"], sched["max_agents_per_model"])
    for key in ("max_turns_per_agent", "max_output_tokens", "max_tool_output_chars", "cohort_seconds",
                "command_timeout_seconds", "request_timeout_seconds", "max_retries", "max_attempts"):
        if cfg[key] <= 0:
            raise ValueError(f"{key} must be positive")
    if sched["cohort_concurrency"] < 1 or cfg["max_identical_tool_turns"] < 0:
        raise ValueError("Invalid concurrency or repeated tool limit")
    if populations and any(n < 1 for n in populations):
        raise ValueError("Populations must be positive")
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
            if not 1 <= n <= cap:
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
    dest.mkdir(parents=True, exist_ok=True)
    arc, man = dest / f"{src.name}.tar.gz", dest / f"{src.name}.archive.json"
    if arc.exists() or man.exists():
        raise FileExistsError(f"Refusing to replace archive or manifest for {src.name}")
    files = sorted(p for p in src.rglob("*") if p.is_file() and not p.is_symlink())
    with ThreadPoolExecutor(max_workers=max(1, min(hash_workers, len(files) or 1))) as pool:
        inv = {p.relative_to(src).as_posix(): d for p, d in zip(files, pool.map(_sha256, files))}
    tmp = dest / f".{src.name}.tar.gz.partial"
    tmp.touch(exist_ok=False)
    if comp := (shutil.which("pigz") or shutil.which("gzip")):
        subprocess.run(["tar", "-C", str(src), "-I", f"{comp} -1", "-cf", str(tmp), "."], check=True)
    else:
        with tarfile.open(tmp, "w:gz", compresslevel=1) as tf:
            for p in files: tf.add(p, arcname=p.relative_to(src).as_posix())
    sha = _sha256(tmp)
    os.link(tmp, arc)
    tmp.unlink()
    manifest = {"schema": "swarmorg-archive-v1", "archive": arc.name, "archive_bytes": arc.stat().st_size, "archive_sha256": sha, "files": inv}
    _write_json(man, manifest)
    if remove_source:
        shutil.rmtree(src, ignore_errors=True)
    return manifest


def _budget(cfg: dict) -> RunBudget:
    return RunBudget(int(cfg.get("max_run_tokens", 0)), float(cfg.get("max_run_cost_usd", 0)))


def _client(cfg: dict, model: dict, key: str, budget: RunBudget) -> ChatClient:
    return ChatClient(
        api_base=cfg["api_base"], api_key=key, model_id=model["model_id"],
        tpm_limit=model.get("tpm_limit", 0), max_inflight=model.get("max_inflight", 128),
        max_retries=cfg["max_retries"], request_timeout=cfg["request_timeout_seconds"], budget=budget,
    )


def _save_gzip(path: Path, data: Any):
    with gzip.open(path, "xt", compresslevel=1, encoding="utf-8") as gz:
        gz.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


async def run_cohort(*, task_id: str, population: int, model_cfg: dict[str, Any], cfg: dict[str, Any], api_key: str, out_dir: Path, client: ChatClient | None = None, repeat: int = 1) -> dict[str, Any]:
    if cfg["max_turns_per_agent"] <= 0 or cfg["cohort_seconds"] <= 0:
        raise ValueError("Turn and time limits must be positive")
    inputs = build_cohort_inputs(task_id, population, comms_mode=cfg["comms"]["mode"], max_turns=int(cfg["max_turns_per_agent"]))
    out_dir.mkdir(parents=True, exist_ok=False)
    async with AsyncExitStack() as cleanup:
        if client is None:
            client = _client(cfg, model_cfg, api_key, _budget(cfg))
            cleanup.push_async_callback(client.close)
        sandbox = await asyncio.to_thread(SwarmOrgSandbox, inputs, cfg)
        cleanup.push_async_callback(asyncio.to_thread, sandbox.close)
        sb_info = await asyncio.to_thread(sandbox.start)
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
        "schema": "swarmorg-v4", "task": inputs["task_id"], "domain": inputs["domain"],
        "population": population, "repeat": int(repeat), "model_alias": model_cfg["alias"], "model": model_cfg["model_id"],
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
        raw_output = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        output = json.dumps({**result, "turn": turn_label}, ensure_ascii=False, separators=(",", ":"))
        return raw_output, {"role": "tool", "tool_call_id": tc["id"], "content": output}

    saves = {}

    async def _run_actor(actor: str) -> None:
        msgs = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        req = {"model": model_cfg["model_id"], "messages": msgs, "tools": tools,
               "stream": False, "max_tokens": int(cfg["max_output_tokens"])}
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
        final_meta, *saved = await asyncio.gather(
            asyncio.to_thread(sandbox.export_final, out_dir), *saves.values(), return_exceptions=True)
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
    return summary


def _paths(root: Path, cfg: dict, row: dict) -> tuple[Path, Path]:
    prefix = Path() if row["suite"] in ("main", "solo") else Path("ablations") / row["suite"]
    rel = prefix / row["alias"] / f"n{row['population']}"
    scratch = cfg["archiving"].get("scratch_dir")
    if scratch and cfg["archiving"]["enabled"]:
        # Separate independent runs even when TMPDIR is shared.
        scope = hashlib.sha256(str(root).encode()).hexdigest()[:16]
        return root / rel, Path(scratch).expanduser().resolve() / scope / rel
    return root / rel, root / rel


def _resume_state(dest: Path, work: Path, cid: str) -> tuple[str, Path]:
    """Recognize successful retries even after scratch cleanup. Never reuse a partial name."""
    pattern = re.compile(rf"^\.?({re.escape(cid)}(?:-attempt-\d+)?)(?:\.tar\.gz(?:\.partial)?|\.archive\.(?:json|tmp))?$")
    names = {match[1] for folder in {dest, work} if folder.is_dir()
             for p in folder.iterdir() if (match := pattern.fullmatch(p.name))}
    for name in sorted(names):
        arc, man = dest / f"{name}.tar.gz", dest / f"{name}.archive.json"
        if arc.is_file() and man.is_file():
            meta = json.loads(man.read_text())
            if meta["archive"] != arc.name or meta["archive_sha256"] != _sha256(arc):
                raise ValueError(f"Archive checksum mismatch: {arc}")
            return "skipped_archived", arc
    for name in sorted(names):
        for folder in (dest, work):
            summary = folder / name / "summary.json"
            if summary.is_file() and json.loads(summary.read_text()).get("complete"):
                return "complete", summary.parent
    attempt = 1
    name = cid
    while name in names:
        attempt += 1
        name = f"{cid}-attempt-{attempt:02d}"
    return "pending", work / name


def _preflight(rows, cfg, out_root):
    _budget(cfg)
    sched = cfg["scheduler"]
    cap = min(sched["max_concurrent_agents"], sched["max_agents_per_model"])
    for row in rows:
        dest, work = _paths(out_root, cfg, row)
        if dest.is_relative_to(REPO) or work.is_relative_to(REPO):
            raise ValueError("Outputs and scratch must be outside the repository")
        if not 1 <= row["population"] <= cap or sched["cohort_concurrency"] < 1:
            raise ValueError("Cohort exceeds configured concurrency")
        # Don't silently bill for a replay or mix earlier protocol archives into a v4 output root.
        tag = "" if row["comms_mode"] in ("native", "solo") else "|" + row["comms_mode"]
        key = f"{row['model_cfg']['model_id']}|{row['task']}|{row['population']}|{cfg['thinking_level']}|{cfg['max_turns_per_agent']}{tag}"
        old_v2 = f"{row['task']}-n{row['population']}-{hashlib.sha256(key.encode()).hexdigest()[:12]}"
        old_v3 = _cohort_id(cfg, row["model_cfg"]["model_id"], row["task"], row["population"], row["comms_mode"], schema="swarmorg-v3")
        if any(dest.glob(old_v2 + "*")) or any(dest.glob(old_v3 + "*")):
            raise ValueError(f"Earlier protocol found in {dest}; use a separate --out for v4")
        yield _resume_state(dest, work, row["cohort_id"])


def _analyze_archives(root: Path):
    """Reuse scores only for unchanged archives evaluated by this analyzer."""
    output = root / "analysis.json"
    version = _sha256(Path(__file__).with_name("analyze.py"))
    previous = json.loads(output.read_text()) if output.exists() else []
    cached = {r["archive_sha256"]: r for r in previous if r.get("analyzer_sha256") == version}
    rows = []
    for path in sorted(root.rglob("*.archive.json")):
        manifest = json.loads(path.read_text())
        arc = path.with_name(path.name.removesuffix(".archive.json") + ".tar.gz")
        if not arc.is_file():
            continue
        digest = manifest["archive_sha256"]
        if digest != _sha256(arc):
            raise ValueError(f"Archive checksum mismatch: {arc}")
        if digest not in cached:
            cached[digest] = {**analyze_cohort(arc, include_scores=True),
                              "archive_sha256": digest, "analyzer_sha256": version}
        rows.append(cached[digest])
    if rows and rows != previous:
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
        states = await asyncio.to_thread(lambda: list(_preflight(rows, cfg, out_root)))
        result = await _execute(rows, states, cfg, api_key, out_root)
        if analyze:
            await asyncio.to_thread(_analyze_archives, out_root)
        return result
    finally:
        os.close(fd)


async def _execute(rows, states, cfg, api_key, out_root):
    sched, arch = cfg["scheduler"], cfg["archiving"]
    budget = _budget(cfg)
    clients: dict[str, ChatClient] = {}
    cond, active_all, active_m, cohorts_m, results = asyncio.Condition(), 0, {}, {}, []

    async def _run_row(r, state):
        nonlocal active_all
        al, pop, cid = r["alias"], r["population"], r["cohort_id"]
        fdir, work = _paths(out_root, cfg, r)
        status, rdir = state
        if status != "pending":
            return {"cohort_id": cid, "status": status, "path": str(rdir)}
        async with cond:
            while not budget.stopped and (
                active_all + pop > sched["max_concurrent_agents"]
                or active_m.get(al, 0) + pop > sched["max_agents_per_model"]
                or cohorts_m.get(al, 0) >= sched["cohort_concurrency"]
            ):
                await cond.wait()
            if budget.stopped:
                return {"cohort_id": cid, "status": "not_started", "reason": budget.stopped}
            active_all += pop
            active_m[al] = active_m.get(al, 0) + pop
            cohorts_m[al] = cohorts_m.get(al, 0) + 1
        try:
            if al not in clients:
                clients[al] = _client(cfg, r["model_cfg"], api_key, budget)
            rcfg = {**cfg, "comms": {**cfg["comms"], "mode": r["comms_mode"]}}
            last = {}
            for ti in range(1, cfg["max_attempts"] + 1):
                print(f"START {al} {rdir.name}", flush=True)
                try:
                    last = await run_cohort(task_id=r["task"], population=pop, model_cfg=r["model_cfg"], cfg=rcfg, api_key=api_key, out_dir=rdir, client=clients[al], repeat=r.get("repeat", 1))
                except Exception as exc:
                    last = {"complete": False, "reason": "runner_exception", "errors": {"runner": str(exc)}}
                if last.get("complete"):
                    if arch.get("enabled", True):
                        man = await asyncio.to_thread(archive_cohort, rdir, fdir, hash_workers=arch["hash_workers"], remove_source=arch["remove_source"])
                        print(f"DONE  {al} {rdir.name} ({man['archive_bytes']/1e6:.1f} MB)", flush=True)
                        return {"cohort_id": cid, "status": "archived", "path": str(fdir / man["archive"])}
                    return {"cohort_id": cid, "status": "complete", "path": str(rdir)}
                # A startup failure can be retried, but never replay a paid partial cohort.
                if budget.stopped or last["reason"] != "runner_exception" or (rdir / "registration.json").exists():
                    break
                if ti < cfg["max_attempts"]:
                    await asyncio.sleep(min(60.0, 15.0 * ti))
                    if budget.stopped:
                        break
                    _, rdir = _resume_state(fdir, work, cid)
            return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
        finally:
            async with cond:
                active_all -= pop
                active_m[al] -= pop
                cohorts_m[al] -= 1
                cond.notify_all()

    tasks = [asyncio.create_task(_run_row(r, s)) for r, s in zip(rows, states)]
    try:
        for fut in asyncio.as_completed(tasks):
            results.append(await fut)
            completed = sum(r["status"] in ("archived", "complete", "skipped_archived") for r in results)
            index = {"total": len(rows), "completed": completed, "runs": results,
                     "usage": {alias: c.stats for alias, c in clients.items()}, "stop": budget.stopped}
            if clients:
                _write_json(out_root / "index.json", index)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(c.close() for c in clients.values()), return_exceptions=True)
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
        rows = build_suite_plan(suite=args.suite, models=models, tasks=args.tasks, populations=args.populations, cfg=cfg, repeats=args.repeats)
        free = {m["model_id"] for m in cfg["models"].values() if m.get("free_oss")}
        remote = urlparse(cfg["api_base"]).hostname not in _LOCAL_HOSTS
        requires_opt_in = remote and any(m["model_id"] not in free for m in models)
        _budget(cfg)
    except ValueError as exc:
        ap.error(str(exc))

    if not args.execute:
        states = list(_preflight(rows, cfg, out))
        pending = [r for r, (status, _) in zip(rows, states) if status == "pending"]
        print(json.dumps({
            "api_base": cfg["api_base"], "suite": args.suite, "total_cohorts": len(rows),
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
    api_key = resolve_api_key(args.key_file, api_base=cfg["api_base"])
    res = asyncio.run(execute_matrix(rows=rows, cfg=cfg, api_key=api_key, out_root=out, analyze=not args.no_analyze))
    bad = res["total"] - res["completed"]
    print(f"Completed or reused {res['total'] - bad}/{res['total']} cohorts ({bad} incomplete)", flush=True)
    if res["stop"]:
        print(res["stop"], flush=True)
    for alias, stats in res["usage"].items():
        print(f"{alias}: {stats['requests']} requests, {stats['tokens']} tokens ({stats['cached_tokens']} cached)")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
