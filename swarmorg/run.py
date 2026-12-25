"""Plan and schedule SwarmOrg rollouts on a single gateway (`python3.12 -m swarmorg.run`)."""
import argparse
import asyncio
from collections import Counter, defaultdict, deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
from typing import Any

from swarmorg import evidence, portfolio, prompt_cache, settings
from swarmorg.evaluation_queue import queue_tools
from swarmorg.analyze import analyze_cohort
from swarmorg.client import ChatClient, FatalProviderError, RequestWindow, RunBudget
from swarmorg.cohort import finish_io, run_agents
from swarmorg.comms import comms_tools
from swarmorg.evidence import archive_cohort, file_sha256, verified_archive_digest, write_json as _write_json
from swarmorg.identity import response_ids
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import JOURNAL, PROTOCOL
from swarmorg.sandbox import SwarmOrgSandbox, compute_container_memory_mb, sandbox_budget_mb
from swarmorg.scoring import unique_fields
from swarmorg.settings import load_config, resolve_api_key, select_models
from swarmorg.tasks import TASKS, build_cohort_inputs
from swarmorg.telemetry import performance
from swarmorg.timeline import CLOCK, TIMELINE, Timeline


REPO = Path(__file__).resolve().parents[1]
BASH_TOOL = {
    "name": "bash",
    "description": ("Run a bash command inside your Linux workspace. The time limit is {timeout:g} seconds. "
                    "Save progress to files. Background jobs do not persist between turns."),
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
}


def _interaction_arm(cfg):
    arm = cfg.get("interaction_arm")
    mode = cfg["comms"]["mode"]
    if arm is None:
        if mode != "native":
            raise ValueError("The focused matrix requires native messaging")
    elif (arm not in ("interactive", "independent", "artifacts", "solo")
          or cfg.get("pilot_stage") or cfg.get("ablation_mode")
          or (arm in ("artifacts", "solo") and "portfolio_tasks" not in cfg)
          or mode != {"interactive": "native", "solo": "independent"}.get(arm, arm)
          or (arm != "interactive" and cfg["comms"]["unread_badge"])):
        raise ValueError("Inconsistent interaction study condition")
    return arm


def _portfolio(cfg):
    if "portfolio_tasks" not in cfg:
        if "response_bash_seconds" in cfg:
            raise ValueError("response_bash_seconds requires a portfolio with sequential tool calls")
        return None
    _interaction_arm(cfg)
    if cfg.get("pilot_stage") or cfg.get("ablation_mode"):
        raise ValueError("A portfolio requires a separate study")
    joint = portfolio.manifest(cfg["portfolio_tasks"], cfg["portfolio"])
    if cfg["comms"]["mode"] == "independent" and joint["settings"].get("history_trigger") == "shared_open":
        raise ValueError("shared_open requires shared project storage")
    if any(p["release_seconds"] >= cfg["cohort_seconds"] for p in joint["projects"].values()):
        raise ValueError("All projects must open before the deadline")
    return joint


def portfolio_inputs(cfg, joint, population):
    """Build exactly the same opening for the preview and the live cohort."""
    if (population == 1) != (cfg.get("interaction_arm") == "solo"):
        raise ValueError("Only the solo portfolio baseline has one participant")
    return portfolio.build_inputs(joint, population, comms_mode=cfg["comms"]["mode"],
                                  minimal_comms=settings.minimal_comms(cfg),
                                  turns=cfg["max_turns_per_agent"], timeout=cfg["command_timeout_seconds"],
                                  seconds=cfg["cohort_seconds"], inline_brief=cfg.get("portfolio_inline_brief", False),
                                  **settings.response_bash_override(cfg))


def _matrix_digest(cfg):
    """Bind every subset to the same inputs and deployments, independent of pacing and run caps."""
    study_settings = {k: cfg[k] for k in (
        "default_suite", "focused", "repeats", "comms", "prompt_cache",
        "thinking_level", "max_turns_per_agent", "max_output_tokens", "cohort_seconds",
        "cohort_idle_seconds", "max_tool_output_chars", "command_timeout_seconds", "request_timeout_seconds",
        "max_identical_tool_turns", "sandbox",
    )}
    if arm := _interaction_arm(cfg):
        study_settings["interaction_arm"] = arm
    if cfg.get("pilot_stage"):
        # Both pilot stages reuse the first checks, never formal-study cells.
        study_settings["pilot"] = cfg["pilot"]
    if cfg.get("ablation_mode"):
        study_settings["turn_ablation"] = [cfg["ablation_mode"], cfg["turn_ablation"]["arms"]]
    catalog = {m["alias"]: [m["catalog_id"], m["model_id"]] for m in select_models(cfg)}
    inputs = [file_sha256(Path(__file__).with_name(f)) for f in (
        "tasks.py", "objectives.py", "sandbox.py", "prompt_cache.py", "cohort.py", "comms.py", "timeline.py", "client.py",
    )]
    if objective := _portfolio(cfg):
        if cfg.get("portfolio_inline_brief"):
            study_settings["portfolio_inline_brief"] = True
        if override := settings.response_bash_override(cfg):
            study_settings.update(override)
            inputs.append(file_sha256(Path(__file__)))
        # The order is an experimental treatment. JSON sort_keys otherwise
        # canonicalizes the project mapping independently of its presentation.
        study_settings["project_order"] = list(objective["projects"])
        study_settings["portfolio"] = objective
        if objective["settings"].get("async_shell"):
            inputs.append(file_sha256(Path(__file__).with_name("async_shell.py")))
            study_settings["bash_tool"] = cohort_tools(cfg)[0]
        if cfg.get("external_agent"):
            study_settings["external_agent"] = True
            inputs.append(file_sha256(Path(__file__).with_name("environment.py")))
        else:
            study_settings["service_tier"] = "default"
        study_settings["queue_tools"] = queue_tools(objective, messaging=cfg["comms"]["mode"] == "native")
        inputs.extend(file_sha256(Path(__file__).with_name(f)) for f in (
            "portfolio.py", "evaluation_queue.py", "progress.py", "scoring.py", "eval_worker.py",
        ))
    identity = [PROTOCOL, cfg["api_base"].rstrip("/"), catalog, study_settings, inputs, BASH_TOOL,
                comms_tools(minimal=settings.minimal_comms(cfg))]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _cohort_id(matrix_digest, model_id, task, pop, repeat):
    identity = [matrix_digest, model_id, task, pop]
    digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:12]
    return f"{task}-n{pop}-{digest}" if repeat == 1 else f"{task}-n{pop}-{digest}-r{repeat}"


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
    cap = settings.validate_limits(cfg)
    focused = cfg["focused"]
    sizes = [*focused["populations"], focused["stress_population"]]
    if _interaction_arm(cfg) == "solo":
        if focused["populations"] != [1] or populations != [1] or type(sizes[0]) is not int:
            raise ValueError("Select exactly one participant for the portfolio baseline")
        sizes = [1]
    elif any(type(n) is not int or n < 2 for n in sizes) or len(set(sizes)) != len(sizes):
        raise ValueError("Expected distinct swarm sizes of at least two agents")
    if populations is not None and set(populations).difference(sizes):
        raise ValueError(f"Select populations from {sizes}")
    if not focused["stress_tasks"] or set(focused["stress_tasks"]).difference(TASKS):
        raise ValueError("Invalid stress tasks in config.json")
    if (cfg.get("pilot_stage") and focused["stress_population"] in cfg["pilot"]["populations"]
            and not set(cfg["pilot"]["tasks"]).issubset(focused["stress_tasks"])):
        raise ValueError("Every pilot task must be available at both swarm sizes")
    if tasks and set(tasks).difference(TASKS):
        raise ValueError("Unknown task in selection")
    joint = _portfolio(cfg)
    if joint and tasks is not None and list(joint["projects"]) != tasks:
        raise ValueError("Task selection differs from the registered portfolio")
    mode = cfg["comms"]["mode"]
    matrix_digest = _matrix_digest(cfg)
    rows = []
    for repeat in range(1, repeats + 1):
        for n in sizes:
            if populations is not None and n not in populations:
                continue
            if n > cap:
                raise ValueError(f"N={n} outside the configured agent budget (1..{cap})")
            problems = focused["stress_tasks"] if n == focused["stress_population"] else TASKS
            if joint:
                if set(joint["projects"]).difference(problems):
                    if populations is None:
                        continue
                    raise ValueError("The full portfolio must be available at each selected population")
                problems = [portfolio.KEY]
            for task in problems:
                if not joint and tasks is not None and task not in tasks:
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


def _registration(inputs, cfg, model_cfg, sb_info, tools, repeat):
    """Freeze the inputs and settings that govern this attempt before any turn."""
    catalog_id = model_cfg.get("catalog_id", model_cfg["model_id"])
    cache_fields = prompt_cache.hint_fields(cfg["prompt_cache"], cfg["api_base"], catalog_id)
    return {
        "schema": PROTOCOL, "clock": CLOCK, "task": inputs["task_id"], "domain": inputs["domain"],
        "pilot_stage": cfg.get("pilot_stage"),
        **({"ablation_mode": cfg["ablation_mode"]} if cfg.get("ablation_mode") else {}),
        **({"interaction_arm": cfg["interaction_arm"]} if cfg.get("interaction_arm") else {}),
        **({"external_agent": True} if cfg.get("external_agent") else
           {"service_tier": "default"} if inputs["task_id"] == portfolio.KEY else {}),
        **({"portfolio_inline_brief": True} if cfg.get("portfolio_inline_brief") else {}),
        "objective": inputs["objective"],
        "matrix_sha256": _matrix_digest(cfg), "suite": cfg["default_suite"],
        "pacing": settings.pacing(cfg, model_cfg), "scheduler": cfg["scheduler"], "gateway_limits": cfg["gateway_limits"],
        "population": inputs["population"], "repeat": int(repeat), "model_alias": model_cfg["alias"], "model": model_cfg["model_id"],
        "catalog_id": catalog_id,
        "prompt_cache": cfg["prompt_cache"], "cache_hints": cache_fields,
        "api_base_sha256": hashlib.sha256(cfg["api_base"].rstrip("/").encode()).hexdigest(),
        "prompt_sha256": hashlib.sha256(json.dumps(inputs["prompts"], sort_keys=True).encode()).hexdigest(),
        "tools_sha256": hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest(),
        "command_timeout_seconds": cfg["command_timeout_seconds"],
        **settings.response_bash_override(cfg),
        "request_timeout_seconds": cfg["request_timeout_seconds"], "max_retries": cfg["max_retries"],
        "max_attempts": cfg["max_attempts"],
        "comms": cfg["comms"],
        "thinking_level": cfg["thinking_level"], "cohort_seconds": cfg["cohort_seconds"],
        "cohort_idle_seconds": cfg["cohort_idle_seconds"],
        "max_turns_per_agent": cfg["max_turns_per_agent"], "max_output_tokens": cfg["max_output_tokens"],
        "max_identical_tool_turns": cfg["max_identical_tool_turns"], "max_tool_output_chars": cfg["max_tool_output_chars"],
        "sandbox": sb_info, "opening_sha256": inputs["opening_sha256"],
        "initial_project_sha256": inputs["initial_project_sha256"], "started_unix": time.time(),
    }


def cohort_tools(cfg):
    _interaction_arm(cfg)
    joint = _portfolio(cfg)
    bash = {**BASH_TOOL, "description": BASH_TOOL["description"].format(timeout=cfg["command_timeout_seconds"])}
    if joint:
        bash["description"] = (f"Run bash for up to {cfg['command_timeout_seconds']:g} seconds in a separate /workspace. "
                               f"{portfolio.SHELL_INFO}")
        if cfg["comms"]["mode"] != "independent":
            bash["description"] += f" Shared directory {portfolio.PROJECT} contains the Git remote shared.git."
    if settings.response_bash_override(cfg):
        bash["description"] += (
            f" Bash calls per response run in order and share {cfg['response_bash_seconds']:g} seconds."
            " Excess bash calls are skipped.")
    if joint and joint["settings"].get("async_shell"):
        bash["description"] += " " + portfolio.ASYNC_SHELL_INFO
    minimal = settings.minimal_comms(cfg)
    messaging = comms_tools(minimal=minimal) if cfg["comms"]["mode"] == "native" else []
    extra = queue_tools(joint, messaging=bool(messaging)) if joint else []
    return [{"type": "function", "function": t} for t in [bash, *messaging, *extra]]


def _limit_response_bash(execute, seconds):
    """Portfolio dispatch is sequential per actor. Charge only time inside each bash call."""
    balances = {}
    exhausted = f"The {seconds:g}s bash budget for this response is exhausted."

    async def limited(actor, command, *, turn, timeout, **kwargs):
        previous, remaining = balances.get(actor, (turn, seconds))
        if previous != turn:
            remaining = seconds
        if remaining <= 0:
            return {"exit_code": 125, "stderr": f"Command skipped. {exhausted}"}
        allowed = min(timeout, remaining)
        start = time.monotonic()
        result = await execute(actor, command, turn=turn, timeout=allowed, **kwargs)
        elapsed = time.monotonic() - start
        if result.get("timed_out"):
            elapsed = max(elapsed, allowed)
            if remaining <= timeout:
                # The daemon renders fractional deadlines as whole seconds.
                stderr = result.get("stderr", "").removesuffix(f"\n[command timed out after {int(allowed)}s]")
                result = {**result, "stderr": f"{stderr}\n[Command timed out. {exhausted}]"}
        balances[actor] = (turn, remaining - elapsed)
        return result

    return limited


async def run_cohort(*, task_id: str, population: int, model_cfg: dict[str, Any], cfg: dict[str, Any],
                     api_key: str, out_dir: Path, client: ChatClient | None = None, repeat: int = 1,
                     sandbox_budget: int | None = None) -> dict[str, Any]:
    if cfg["max_turns_per_agent"] <= 0 or cfg["cohort_seconds"] <= 0 or cfg["cohort_idle_seconds"] <= 0:
        raise ValueError("Turn and time limits must be positive")
    tools = cohort_tools(cfg)
    joint = _portfolio(cfg)
    if (task_id == portfolio.KEY) != bool(joint):
        raise ValueError("Cohort does not match portfolio configuration")
    if joint:
        inputs = portfolio_inputs(cfg, joint, population)
    else:
        inputs = build_cohort_inputs(
            task_id, population, max_turns=int(cfg["max_turns_per_agent"]),
            command_timeout=cfg["command_timeout_seconds"], comms_mode=cfg["comms"]["mode"],
            minimal_comms=settings.minimal_comms(cfg),
        )
    out_dir.mkdir(parents=True, exist_ok=False)
    async with AsyncExitStack() as cleanup:
        if client is None:
            client = settings.make_client(cfg, model_cfg, api_key, settings.make_budget(cfg))
            cleanup.push_async_callback(client.close)
        sandbox = await asyncio.to_thread(SwarmOrgSandbox, inputs, cfg, budget_mb=sandbox_budget)
        cleanup.push_async_callback(asyncio.to_thread, sandbox.close)
        sb_info = await finish_io(asyncio.to_thread(sandbox.start))
        with (out_dir / JOURNAL).open("xb") as journal, (out_dir / TIMELINE).open("xb") as events:
            registration = _registration(inputs, cfg, model_cfg, sb_info, tools, repeat)
            if "response_bash_seconds" in registration:
                sandbox.exec_command = _limit_response_bash(sandbox.exec_command, registration["response_bash_seconds"])
            return await run_agents(inputs, registration, tools, sandbox, client, out_dir, journal, Timeline(events))


@dataclass(frozen=True)
class _Plan:
    states: list[tuple[str, Path]]
    matrix_digest: str
    recorded_image: str | None
    scratch: list[Path]


def _prepare(rows, cfg, out_root, *, image_id: str | None = None) -> _Plan:
    cap = settings.validate_limits(cfg)
    history = evidence.RunHistory(out_root)
    current_scratch = evidence.scratch_root(out_root, cfg)
    roots = list(dict.fromkeys([out_root, current_scratch, *(p for p in history.scratch if p.exists())]))
    if any(root.is_relative_to(REPO) for root in roots):
        raise ValueError("Outputs and scratch must be outside the repository")
    matrix_digest = _matrix_digest(cfg)
    attempts, recorded_image = evidence.inventory(roots, matrix_digest, image_id=image_id)
    deployments = {m["alias"]: m for m in select_models(cfg)}
    states = []
    for row in rows:
        n = row["population"]
        solo = cfg.get("interaction_arm") == "solo"
        if (type(n) is not int or not 1 <= n <= cap or (n == 1) != solo
                or (solo and row["task"] != portfolio.KEY)):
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
        state = evidence.resume_state(out_root / rel, current_scratch / rel, cid, {path.name for path in paths},
                                      expected_model=expected, search_dirs=search_dirs)
        if state[0] == "pending":
            history.check_pending(cid, search_dirs)
        elif ((state[0] in evidence.DEADLINES and cid in history.completed)
              or (state[0] not in evidence.DEADLINES and cid in history.deadlines)):
            raise ValueError(f"Conflicting timeout and completion for {cid}. Preserve both attempts for review")
        states.append(state)
    return _Plan(states, matrix_digest, recorded_image, history.scratch)


def _preflight(rows, cfg, out_root, *, image_id: str | None = None):
    """Read-only state iterator for callers previewing filtered plans."""
    return iter(_prepare(rows, cfg, out_root, image_id=image_id).states)


def _analyze_archives(root: Path, *, audit_turns: bool = False):
    """Reuse scores only for unchanged archives evaluated by this analyzer."""
    output = root / "analysis.json"
    components = ("analyze.py", "progress.py", "scoring.py", "objectives.py", "benchmarks.py", "eval_worker.py",
                  "identity.py", "telemetry.py", "evidence.py", "turns.py", "timeline.py",
                  "portfolio.py", "increments.py", "baselines.json", "ownership.py", "episodes.py", "script_context.py")
    version = hashlib.sha256("".join(file_sha256(Path(__file__).with_name(f)) for f in components).encode()).hexdigest()
    if audit_turns:
        version += "-turns"
    previous = json.loads(output.read_text()) if output.exists() else []
    cached = {r["archive_sha256"]: r for r in previous if r.get("analyzer_sha256") == version}
    rows = []
    for arc in evidence.archive_targets(root):
        manifest = arc.with_name(arc.name.removesuffix(".tar.gz") + ".archive.json")
        digest = json.loads(manifest.read_bytes())["archive_sha256"] if cached else None
        if digest in cached:
            rows.append(cached[verified_archive_digest(arc)])
        else:
            # analyze_cohort verifies the archive before reading any of its evidence.
            rows.append({**analyze_cohort(arc, include_scores=True, audit_turns=audit_turns), "analyzer_sha256": version})
    evidence.validate_report(rows)
    if rows != previous:
        _write_json(output, rows)


def _require_pilot_checks(rows, plan: _Plan, cfg: dict, root: Path):
    """Do not start the second paid stage with a missing or unverifiable first stage."""
    task = cfg["pilot"]["tasks"][0]
    expected = {(alias, n) for alias in cfg["models"] for n in cfg["pilot"]["populations"]}
    checks = {(r["alias"], r["population"]): state for r, state in zip(rows, plan.states, strict=True)
              if r["task"] == task and r["repeat"] == 1}
    blocked = [f"{alias} N={n} {state}" for (alias, n), (state, _) in checks.items() if state in evidence.DEADLINES]
    if blocked:
        raise ValueError("Pilot expansion blocked by recorded deadlines: " + ", ".join(blocked))
    if checks.keys() != expected or any(state != "skipped_archived" for state, _ in checks.values()):
        raise ValueError("Complete --pilot check for every model at both sizes before --pilot complete")
    responses = Counter()
    for (alias, n), (_, path) in checks.items():
        row = analyze_cohort(path, audit_turns=True, include_scores=True)
        if (row.get("pilot_stage") != "check" or row["model"] != alias or not row["complete"]
                or row["task"] != task or row["repeat"] != 1
                or row["N"] != n or row["matrix_sha256"] != plan.matrix_digest
                or row.get("sandbox_image_id") != plan.recorded_image or not plan.recorded_image
                or row.get("model_identity") != "matched" or not row.get("timeline")
                or row["usage"].get("missing_usage_responses") != 0):
            raise ValueError(f"Invalid pilot check for {alias} N={n}; inspect the evidence before expanding")
        responses[alias] += row["usage"]["responses"]
    passed = False
    metered = Counter()
    for ledger in (root / "index.json", *(root / "invocations").glob("*.json")):
        if ledger.is_file():
            entry = json.loads(ledger.read_bytes())
            usage = entry.get("usage", {})
            for u in usage.values():
                missing = u.get("missing_usage_responses")
                causes = u.get("missing_usage_causes")
                records = u.get("usage_records")
                if (type(missing) is not int or missing < 0
                        or type(records) is not int or records < missing
                        or (missing and (not isinstance(causes, dict)
                                         or any(type(v) is not int or v < 0 for v in causes.values())
                                         or sum(causes.values()) != missing
                                         or causes.get("response", 0) != 0))):
                    raise ValueError("Missing pilot usage; stop and report before expanding")
            if entry.get("pilot_stage") == "check" and entry.get("matrix_sha256") == plan.matrix_digest:
                # Resumed checks can span ledgers; only metered records discharge delivered responses.
                metered.update({alias: u["usage_records"] - u["missing_usage_responses"] for alias, u in usage.items()})
                if (entry.get("completed") == entry.get("total") == len(checks)
                        and not entry.get("stop") and not entry.get("in_progress")):
                    passed = True
    if not passed or responses - metered:
        raise ValueError("Missing successful --pilot check ledger; restore it before expanding")


@dataclass
class Invocation:
    """Pacing and spend persist across matrices. Model histories and usage reports stay separate."""
    budget: RunBudget
    windows: dict[str, RequestWindow] = field(default_factory=dict)

    def client(self, cfg, model, api_key):
        client = settings.make_client(cfg, model, api_key, self.budget)
        client.pacing = self.windows.setdefault(model["alias"], client.pacing)
        client.stats["concurrency"] = client.pacing.stats
        return client


async def execute_matrix(*, rows: list[dict[str, Any]], cfg: dict[str, Any], api_key: str, out_root: Path,
                         analyze: bool = False, allow_paid: bool = False, invocation: Invocation | None = None) -> dict[str, Any]:
    if not cfg["api_base"]:
        raise ValueError("Set OPENAI_BASE_URL or pass --base-url before execution")
    if not allow_paid and settings.requires_opt_in(cfg, (row["model_cfg"] for row in rows)):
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
        # Inventory and checksum the locked root once. Only pending work needs
        # a local Docker image; compare it with the digest found in that pass.
        plan = await finish_io(asyncio.to_thread(_prepare, rows, cfg, out_root))
        if cfg.get("pilot_stage") == "complete":
            await finish_io(asyncio.to_thread(_require_pilot_checks, rows, plan, cfg, out_root))
        elif cfg.get("pilot_stage") == "check":
            for row, (status, path) in zip(rows, plan.states, strict=True):
                if status in evidence.DEADLINES:
                    raise ValueError(f"Pilot check stopped at {row['alias']} N={row['population']} "
                                     f"with {status}. Review the evidence at {path}")
        image_id = plan.recorded_image
        if any(status == "pending" for status, _ in plan.states):
            resolved = await asyncio.to_thread(SwarmOrgSandbox.resolve_image, cfg)
            if isinstance(resolved, str) and resolved:
                if image_id and image_id != resolved:
                    raise ValueError(f"Sandbox image changed ({image_id} != {resolved}); use a separate --out")
                image_id = resolved
        result = await _execute(rows, plan, cfg, api_key, out_root, image_id=image_id, invocation=invocation)
        if analyze:
            await finish_io(asyncio.to_thread(_analyze_archives, out_root, audit_turns=bool(cfg.get("ablation_mode"))))
        return result
    finally:
        os.close(fd)


def _memory_plan(cfg, populations, *, docker=False):
    """Reserve the same limits that Docker will enforce, including both memory floors."""
    sizes = sorted(set(populations))
    budget_mb = sandbox_budget_mb(cfg, docker=docker) if sizes else 0
    per_cohort = {n: compute_container_memory_mb(cfg, n, budget_mb=budget_mb) for n in sizes}
    if (joint := _portfolio(cfg)) and any(OBJECTIVES[t].verification == "docker_eval" for t in joint["projects"]):
        extra = portfolio.WORKER_MB * joint["settings"]["workers"]
        per_cohort = {n: mb + extra for n, mb in per_cohort.items()}
    for n, need in per_cohort.items():
        if docker and need > budget_mb:
            raise ValueError(f"N={n} needs {need} MiB per container, but the sandbox budget is {budget_mb} MiB. "
                             "Use a larger host or select smaller --populations.")
    return {"budget_mb": budget_mb, "per_cohort_mb": per_cohort}


async def _execute(rows, plan: _Plan, cfg, api_key, out_root, *, image_id: str | None = None, invocation=None):
    sched, arch = cfg["scheduler"], cfg["archiving"]
    invocation = invocation or Invocation(settings.make_budget(cfg))
    budget = invocation.budget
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

    for row, (status, path) in zip(rows, plan.states, strict=True):
        if status == "pending":
            queues[row["alias"]].append((row, path, 1))
        elif status == "complete" and arch["enabled"]:
            queue_seal(row, path, False)  # recovery never deletes the existing source
        else:
            results.append({"cohort_id": row["cohort_id"], "status": status, "path": str(path)})

    pending_sizes = {r["population"] for queue in queues.values() for r, _, _ in queue}
    memory = await asyncio.to_thread(_memory_plan, cfg, pending_sizes, docker=True)
    memory.update(reserved_mb=0, peak_reserved_mb=0)
    scratch_roots = (evidence.remember_scratch_root(out_root, evidence.scratch_root(out_root, cfg), plan.scratch)
                     if queues else [str(p) for p in plan.scratch])
    index = {"protocol": PROTOCOL, "matrix_sha256": plan.matrix_digest, "suite": cfg["default_suite"],
             "pilot_stage": cfg.get("pilot_stage"),
             "prompt_cache": cfg["prompt_cache"],
             **({"sandbox_image_id": image_id} if image_id else {}),
             **({"scratch_roots": scratch_roots} if scratch_roots else {}),
             "gateway_limits": cfg["gateway_limits"], "gateway_concurrency": budget.gateway.stats,
             "scheduler": sched, "sandbox_memory": memory, "peak_active_agents": 0, "in_progress": in_progress,
             "max_attempts": cfg["max_attempts"], "max_retries": cfg["max_retries"], "retry_history": [],
             "total": len(rows), "completed": sum(r["status"] in ("complete", "skipped_archived") for r in results),
             "runs": results, "usage": {}, "stop": ""}
    if not queues and not to_seal:
        return index
    index_path = out_root / "index.json"
    if index_path.is_file():
        # Each invocation has its own spend ledger. Atomic replacements leave this snapshot intact.
        history = out_root / "invocations"
        history.mkdir(exist_ok=True)
        snapshot = history / f"{file_sha256(index_path)}.json"
        if not snapshot.exists():
            os.link(index_path, snapshot)

    async def _run_row(r, rdir, attempt):
        al, pop, cid = r["alias"], r["population"], r["cohort_id"]
        if al not in clients:
            clients[al] = invocation.client(cfg, r["model_cfg"], api_key)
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
        status = last["reason"] if last["reason"] in evidence.DEADLINES else "incomplete"
        return {"cohort_id": cid, "status": status, "path": str(rdir), "summary": last}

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
        status, next_dir = await asyncio.to_thread(evidence.retry_state, out_root, cfg, r, plan.scratch)
        if status != "pending":
            return {"cohort_id": cid, "status": status, "path": str(next_dir)}
        if budget.stopped:
            return {"cohort_id": cid, "status": "incomplete", "path": str(rdir), "summary": last}
        return {"cohort_id": cid, "status": "requeue", "path": str(next_dir), "attempt": attempt + 1, "summary": last}

    async def _seal(r, rdir, remove_source):
        al, cid = r["alias"], r["cohort_id"]
        fdir, wdir = evidence.attempt_paths(out_root, cfg, r)
        stem = evidence.free_archive_stem(fdir, cid, rdir.name, (wdir, rdir.parent))
        try:
            man = await finish_io(asyncio.to_thread(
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
        elif cfg.get("pilot_stage") == "check" and result["status"] in evidence.DEADLINES:
            # Stop admissions without cancelling other swarms already in flight.
            index["stop"] = f"Pilot check stopped at {result['path']} with {result['status']}"

    try:
        while queues or active or retrying or to_seal or sealing:
            while to_seal and not archive_failed and len(sealing) < arch["concurrency"]:
                row, path, remove = to_seal.popleft()
                sealing[asyncio.create_task(_seal(row, path, remove))] = row
            wake_at = None
            while queues and not (budget.stopped or index["stop"]) and len(to_seal) < max_pending_seals:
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
                    # Don't start a swarm's clock or occupy a sandbox when even
                    # a one-token request is blocked by a known RPM/TPM reset.
                    window = invocation.windows.get(al)
                    delay = max(budget.gateway.delay(1), window.delay(1) if window else 0)
                    if delay:
                        resume = time.monotonic() + delay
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
            index["stop"] = budget.stopped or index["stop"]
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
        index["stop"] = budget.stopped or index["stop"] or (
            "interrupted" if active or retrying or queues or to_seal or sealing else "")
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
    scope = ap.add_mutually_exclusive_group()
    scope.add_argument("--pilot", choices=("check", "complete"),
                       help="All models at both sizes: check the gateway, then complete the paired pilot")
    scope.add_argument("--formal", action="store_true", help="Explicitly select approved formal collection")
    ap.add_argument("--base-url", dest="api_base", type=str.strip, metavar="BASE_URL",
                    help="Gateway API base URL (or OPENAI_BASE_URL); required to execute")
    ap.add_argument("--prompt-cache", choices=prompt_cache.MODES,
                    help="Prefix routing hints (auto by default); never reuse a sampled response")
    ap.add_argument("--models", "--model", nargs="+", help="Filter by catalog aliases or IDs (default: full catalog)")
    ap.add_argument("--model-map", type=Path, help="Map aliases to request deployments; response IDs must identify catalog models")
    ap.add_argument("--suite", dest="default_suite", choices=("focused",), help="Study suite from config.json")
    ap.add_argument("--tasks", nargs="+", metavar="TASK", choices=TASKS, help="Filter by task ID")
    ap.add_argument("--portfolio", action="store_true",
                    help="Run the listed --tasks together in one persistent shared environment per cohort")
    ap.add_argument("--populations", nargs="+", type=int, metavar="N", help="Filter the configured sizes")
    ap.add_argument("--repeats", type=int, help="Select the first K repetitions (default: all configured repetitions)")
    ap.add_argument("--max-turns", dest="max_turns_per_agent", type=int, metavar="MAX_TURNS")
    ap.add_argument("--cohort-seconds", type=int, default=None)
    ap.add_argument("--cohort-idle-seconds", type=int, default=None)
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
    ap.add_argument("--out", type=Path)
    ap.add_argument("--no-analyze", action="store_true")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    try:
        cfg = load_config(args.config, for_portfolio=args.portfolio)
        if args.model_map:
            cfg["model_map"] = json.loads(args.model_map.expanduser().read_bytes(), object_pairs_hook=unique_fields)
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    # Filters (including --repeats) narrow the plan without changing its identity.
    for key in ("api_base", "prompt_cache", "default_suite", "max_turns_per_agent", "cohort_seconds",
                "cohort_idle_seconds", "thinking_level", "max_run_cost_usd", "max_run_tokens",
                "max_retries", "max_attempts"):
        if (value := getattr(args, key)) is not None:
            cfg[key] = value
    for key in cfg["gateway_limits"]:
        if (value := getattr(args, f"gateway_{key}")) is not None:
            cfg["gateway_limits"][key] = value

    if args.execute and not (args.pilot or args.formal):
        ap.error("Select --pilot check or --pilot complete; formal collection requires explicit --formal")
    if args.execute and args.formal and not args.populations:
        ap.error("Specify the approved --populations for formal collection; the stress size is optional")
    default_root = PROTOCOL
    if args.portfolio:
        if args.pilot or not args.tasks:
            ap.error("--portfolio requires --tasks and runs separately from --pilot")
        cfg["portfolio_tasks"] = args.tasks
        default_root += "-portfolio"
    if args.pilot:
        if any((args.models, args.tasks, args.populations, args.repeats is not None, args.no_analyze)):
            ap.error("--pilot includes all models and fixes the tasks, populations, repeats and analysis")
        defaults = load_config()
        if (not cfg["archiving"]["enabled"] or any(cfg[k] != defaults[k] for k in (
                "thinking_level", "cohort_seconds", "cohort_idle_seconds", "max_turns_per_agent",
                "max_identical_tool_turns", "command_timeout_seconds", "max_output_tokens",
                "max_tool_output_chars", "request_timeout_seconds"))):
            ap.error("--pilot requires archiving and the registered study budgets")
        cfg["pilot_stage"] = args.pilot
        args.populations = cfg["pilot"]["populations"]
        sizes = "-".join(f"n{n}" for n in args.populations)
        default_root = f"swarmorg-pilot-{sizes}-t{cfg['max_turns_per_agent']}"
        args.tasks = cfg["pilot"]["tasks"]
        if args.pilot == "check":
            args.tasks = args.tasks[:1]
            args.repeats = 1
    out = (args.out or Path("..") / default_root).expanduser().resolve()
    if not args.pilot and out.name.startswith("swarmorg-pilot-"):
        ap.error("The pilot directory requires --pilot check or --pilot complete")
    if args.pilot and out.name == PROTOCOL:
        ap.error("Use a separate pilot directory, not the formal study directory")
    if out.is_relative_to(REPO):
        ap.error("--out must be outside the repository")
    try:
        if args.portfolio:
            cfg, models = settings.select_portfolio_models(cfg, args.models)
        else:
            models = select_models(cfg, args.models)
        for m in models:
            for key in ("rpm_limit", "tpm_limit", "max_inflight"):
                if (value := getattr(args, key)) is not None:
                    m[key] = value
        rows = build_suite_plan(models=models, tasks=args.tasks, populations=args.populations, cfg=cfg, repeats=args.repeats)
        requires_opt_in = settings.requires_opt_in(cfg, models)
        if not args.execute:
            plan = _prepare(rows, cfg, out)
    except ValueError as exc:
        ap.error(str(exc))

    if not args.execute:
        pending = [r for r, (status, _) in zip(rows, plan.states, strict=True) if status == "pending"]
        print(json.dumps({
            "protocol": PROTOCOL, "matrix_sha256": plan.matrix_digest,
            "minimal_comms": settings.minimal_comms(cfg),
            "pilot_stage": args.pilot,
            "api_base": cfg["api_base"] or None, "suite": cfg["default_suite"], "prompt_cache": cfg["prompt_cache"],
            "repeats": args.repeats if args.repeats is not None else cfg["repeats"], "total_cohorts": len(rows),
            "pending_cohorts": len(pending),
            "terminal_deadlines": Counter(s for s, _ in plan.states if s in evidence.DEADLINES),
            "pending_by_population": Counter(r["population"] for r in pending),
            "max_turns_per_agent": cfg["max_turns_per_agent"], "cohort_seconds": cfg["cohort_seconds"],
            "cohort_idle_seconds": cfg["cohort_idle_seconds"],
            "request_timeout_seconds": cfg["request_timeout_seconds"],
            "command_timeout_seconds": cfg["command_timeout_seconds"],
            **settings.response_bash_override(cfg),
            "max_identical_tool_turns": cfg["max_identical_tool_turns"], "clock": CLOCK,
            "max_agent_turns": sum(r["population"] for r in pending) * cfg["max_turns_per_agent"],
            "max_run_tokens": cfg["max_run_tokens"], "max_run_cost_usd": cfg["max_run_cost_usd"],
            "scheduler": cfg["scheduler"], "gateway_limits": cfg["gateway_limits"],
            "sandbox_memory": _memory_plan(cfg, (r["population"] for r in pending)),
            "archive_concurrency": cfg["archiving"]["concurrency"],
            "max_retries": cfg["max_retries"], "max_attempts": cfg["max_attempts"],
            "requires_allow_paid": requires_opt_in,
            "objectives": ({portfolio.KEY: _portfolio(cfg)} if args.portfolio else
                           {task: OBJECTIVES[task].metadata() for task in dict.fromkeys(r["task"] for r in rows)}),
            "models": [{"alias": m["alias"], "catalog_id": m["catalog_id"], "model_id": m["model_id"],
                        "expected_response_ids": response_ids(m["catalog_id"]),
                        "cache_hints": prompt_cache.hint_fields(cfg["prompt_cache"], cfg["api_base"], m["catalog_id"]),
                        "pacing": settings.pacing(cfg, m)} for m in models],
            "rows": [{**{k: v for k, v in r.items() if k != "model_cfg"}, "status": status}
                     for r, (status, _) in zip(rows, plan.states, strict=True)],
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
    for entry in res["runs"]:
        if entry["status"] in evidence.DEADLINES:
            print(f"{entry['cohort_id']}: {entry['status']} (terminal, evidence at {entry['path']})", flush=True)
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
