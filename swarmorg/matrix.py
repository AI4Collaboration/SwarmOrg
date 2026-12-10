"""Multi-model / multi-cohort SwarmOrg matrix scheduler with NVMe scratch staging & parallel pigz archiving."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import time
from typing import Any

from swarmorg.gateway import SharedGateway
from swarmorg.open_research import TASKS
from swarmorg.runner import run_cohort


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1048576):
            h.update(chunk)
    return h.hexdigest()


def archive_cohort(source_dir: Path, dest_dir: Path, *, compressor: str = "pigz", level: int = 1, hash_workers: int = 8, remove_source: bool = True) -> dict[str, Any]:
    """Fast parallel SHA-256 manifest + multi-core pigz tar compression (<2s for N=128)."""
    source_dir = source_dir.resolve()
    dest_dir = dest_dir.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    archive_path = dest_dir / f"{source_dir.name}.tar.gz"
    manifest_path = dest_dir / f"{source_dir.name}.archive.json"
    if archive_path.exists() and manifest_path.exists():
        return json.loads(manifest_path.read_text())

    files = sorted(p for p in source_dir.rglob("*") if p.is_file() and not p.is_symlink())
    with ThreadPoolExecutor(max_workers=max(1, min(hash_workers, len(files) or 1))) as pool:
        digests = list(pool.map(_sha256_file, files))
    inventory = {p.relative_to(source_dir).as_posix(): d for p, d in zip(files, digests)}

    tmp_arc = dest_dir / f".{source_dir.name}.tar.gz.partial"
    use_pigz = compressor == "pigz" and shutil.which("pigz") is not None
    if use_pigz:
        cmd = ["tar", "-C", str(source_dir), "-I", f"pigz -{level}", "-cf", str(tmp_arc), "."]
        subprocess.run(cmd, check=True)
    elif shutil.which("gzip") is not None:
        cmd = ["tar", "-C", str(source_dir), "-I", f"gzip -{level}", "-cf", str(tmp_arc), "."]
        subprocess.run(cmd, check=True)
    else:
        with tarfile.open(tmp_arc, "w:gz", compresslevel=level) as tf:
            for p in files:
                tf.add(p, arcname=p.relative_to(source_dir).as_posix())

    arc_sha = _sha256_file(tmp_arc)
    tmp_arc.replace(archive_path)
    manifest = {
        "schema": "swarmorg-archive-v1",
        "archive": archive_path.name,
        "archive_bytes": archive_path.stat().st_size,
        "archive_sha256": arc_sha,
        "files": inventory,
    }
    tmp_man = dest_dir / f".{source_dir.name}.archive.json.partial"
    tmp_man.write_text(json.dumps(manifest, indent=2) + "\n")
    tmp_man.replace(manifest_path)
    if remove_source:
        shutil.rmtree(source_dir, ignore_errors=True)
    return manifest


ABLATION_FLAGSHIP_TASKS = (
    "open-circle-packing",
    "open-ramsey-r55",
    "navier-stokes-3d-possible",
)


def build_plan(
    *,
    models: list[dict[str, Any]],
    tasks: list[str] | None,
    populations: list[int],
    env_cfg: dict[str, Any],
    comms_mode_override: str | None = None,
    suite_label: str = "main",
) -> list[dict[str, Any]]:
    selected_tasks = list(tasks) if tasks else list(TASKS)
    unknown = [t for t in selected_tasks if t not in TASKS]
    if unknown:
        raise ValueError(f"Unknown task(s): {unknown}")
    comms_mode = str(comms_mode_override or (env_cfg.get("comms") or {}).get("mode", "native"))
    rows = []
    # Interleave models round-robin per task so independent model TPM buckets saturate immediately!
    for pop in populations:
        eff_comms = "solo" if int(pop) == 1 else comms_mode
        for task in selected_tasks:
            for m in models:
                comms_tag = "" if eff_comms in ("native", "solo") else f"|{eff_comms}"
                key_hash = hashlib.sha256(f"{m['model_id']}|{task}|{pop}|{env_cfg['harness']}|{env_cfg['thinking_level']}|{env_cfg.get('max_context_tokens', 0)}|{env_cfg.get('max_turns_per_agent', 0)}{comms_tag}".encode()).hexdigest()[:12]
                rows.append({
                    "suite": suite_label,
                    "comms_mode": eff_comms,
                    "alias": m["alias"],
                    "model_cfg": m,
                    "task": task,
                    "population": int(pop),
                    "cohort_id": f"{task}-n{pop}-{key_hash}",
                })
    return rows


def build_suite_plan(
    *,
    suite: str,
    models: list[dict[str, Any]],
    tasks: list[str] | None,
    populations: list[int] | None,
    env_cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    """Build single-command plans for 'main' (16/64/128), 'solo' (N=1), 'ablations' (no_broadcast + blackboard_only), or 'all'."""
    main_pops = list(populations) if populations is not None else list(env_cfg["populations"])
    if suite == "main":
        return build_plan(models=models, tasks=tasks, populations=main_pops, env_cfg=env_cfg, suite_label="main")
    if suite == "solo":
        return build_plan(models=models, tasks=tasks, populations=[1], env_cfg=env_cfg, comms_mode_override="solo", suite_label="solo")
    ab_tasks = list(tasks) if tasks is not None else list(ABLATION_FLAGSHIP_TASKS)
    ab_pops = [p for p in main_pops if p >= 16] or [64, 128]
    if suite == "ablations":
        return (
            build_plan(models=models, tasks=ab_tasks, populations=ab_pops, env_cfg=env_cfg, comms_mode_override="no_broadcast", suite_label="no_broadcast")
            + build_plan(models=models, tasks=ab_tasks, populations=ab_pops, env_cfg=env_cfg, comms_mode_override="blackboard_only", suite_label="blackboard_only")
        )
    if suite == "all":
        all_main_pops = [1, *[p for p in main_pops if p != 1]]
        ab_pops_all = [p for p in main_pops if p >= 64] or [64, 128]
        return (
            build_plan(models=models, tasks=tasks, populations=all_main_pops, env_cfg=env_cfg, suite_label="main")
            + build_plan(models=models, tasks=ab_tasks, populations=ab_pops_all, env_cfg=env_cfg, comms_mode_override="no_broadcast", suite_label="no_broadcast")
            + build_plan(models=models, tasks=ab_tasks, populations=ab_pops_all, env_cfg=env_cfg, comms_mode_override="blackboard_only", suite_label="blackboard_only")
        )
    raise ValueError(f"Unknown suite: {suite!r} (expected: main, solo, ablations, all)")


def _next_free_attempt_dir(work_parent: Path, cid: str) -> tuple[int, Path]:
    """Never overwrite existing failed attempts; always allocate the next free attempt number on resume."""
    attempt = 1
    while True:
        suffix = "" if attempt == 1 else f"-attempt-{attempt:02d}"
        candidate = work_parent / f"{cid}{suffix}"
        if not candidate.exists():
            return attempt, candidate
        attempt += 1


async def execute_matrix(
    *,
    rows: list[dict[str, Any]],
    env_cfg: dict[str, Any],
    api_key: str,
    out_root: Path,
    execute: bool = False,
) -> dict[str, Any]:
    """Execute planned cohorts with per-model & host agent-budget scheduling, shared per-model HTTP/2 gateways, automatic resume, and fast archiving."""
    out_root = out_root.expanduser().resolve()
    if not execute:
        return {"planned": len(rows), "rows": [{k: v for k, v in r.items() if k != "model_cfg"} for r in rows]}

    out_root.mkdir(parents=True, exist_ok=True)
    sched = env_cfg["scheduler"]
    arch = env_cfg["archiving"]
    gw_cfg = env_cfg["gateway"]
    max_agents = int(sched.get("max_concurrent_agents", 256))
    max_agents_per_model = int(sched.get("max_agents_per_model", 128))
    per_model_cohort_cap = max(1, int(sched.get("cohort_concurrency", 8)))
    max_attempts = int(env_cfg.get("max_attempts", 3))
    backoff_s = float(env_cfg.get("retry_backoff_seconds", 15))
    scratch_root = Path(arch["scratch_dir"]).expanduser().resolve() if arch.get("scratch_dir") else None
    if scratch_root:
        scratch_root.mkdir(parents=True, exist_ok=True)

    # Share ONE SharedGateway (HTTP/2 pool + global TPM pacer) per model across all concurrent cohorts of that model!
    shared_gateways: dict[str, SharedGateway] = {}
    for r in rows:
        alias = r["alias"]
        if alias not in shared_gateways:
            mcfg = r["model_cfg"]
            shared_gateways[alias] = SharedGateway(
                api_base=env_cfg["api_base"],
                api_key=api_key,
                model_id=mcfg["model_id"],
                tpm_limit=int(mcfg.get("tpm_limit", 0)),
                max_inflight=int(mcfg.get("max_inflight", 128)),
                max_retries=int(gw_cfg.get("max_retries", 15)),
                retry_backoff=float(gw_cfg.get("retry_backoff_seconds", 1.5)),
                request_timeout=float(env_cfg.get("request_timeout_seconds", 300)),
                keepalive_connections=int(gw_cfg.get("keepalive_connections", 256)),
                http2=bool(gw_cfg.get("http2", True)),
                adaptive_header_pacing=bool(gw_cfg.get("adaptive_header_pacing", True)),
                context_window=int(env_cfg.get("context_window", 1_000_000)),
                max_context_tokens=int(env_cfg.get("max_context_tokens", 0) or 0),
                max_run_cost_usd=float(env_cfg.get("max_run_cost_usd", 0.0) or 0.0),
            )

    # Track per-model & host-wide active agents cleanly
    cond = asyncio.Condition()
    active_agents = 0
    active_agents_by_model: dict[str, int] = {}
    active_cohorts_by_model: dict[str, int] = {}
    results: list[dict[str, Any]] = []

    async def _run_row(row: dict[str, Any]) -> dict[str, Any]:
        nonlocal active_agents
        alias = row["alias"]
        pop = row["population"]
        cid = row["cohort_id"]
        suite_lbl = row.get("suite", "main")
        row_comms = row.get("comms_mode")
        sub_root = out_root if suite_lbl in ("main", "solo") else (out_root / "ablations" / suite_lbl)
        final_dir = sub_root / alias / f"n{pop}"
        final_dir.mkdir(parents=True, exist_ok=True)
        arc_path = final_dir / f"{cid}.tar.gz"
        man_path = final_dir / f"{cid}.archive.json"
        if arc_path.is_file() and man_path.is_file():
            return {"cohort_id": cid, "suite": suite_lbl, "alias": alias, "task": row["task"], "population": pop, "status": "skipped_archived"}

        async with cond:
            while (
                (active_agents > 0 and active_agents + pop > max_agents)
                or (active_agents_by_model.get(alias, 0) > 0 and active_agents_by_model.get(alias, 0) + pop > max_agents_per_model)
                or active_cohorts_by_model.get(alias, 0) >= per_model_cohort_cap
            ):
                await cond.wait()
            active_agents += pop
            active_agents_by_model[alias] = active_agents_by_model.get(alias, 0) + pop
            active_cohorts_by_model[alias] = active_cohorts_by_model.get(alias, 0) + 1

        try:
            row_env = env_cfg
            if row_comms and row_comms != (env_cfg.get("comms") or {}).get("mode"):
                row_env = {**env_cfg, "comms": {**(env_cfg.get("comms") or {}), "mode": row_comms}}
            last_summary: dict[str, Any] = {}
            work_parent = (
                ((scratch_root / suite_lbl / alias / f"n{pop}") if suite_lbl not in ("main", "solo") else (scratch_root / alias / f"n{pop}"))
                if scratch_root
                else final_dir
            )
            work_parent.mkdir(parents=True, exist_ok=True)
            for try_idx in range(1, max_attempts + 1):
                attempt_num, run_dir = _next_free_attempt_dir(work_parent, cid)
                tag = f"[{suite_lbl}] " if suite_lbl not in ("main", "solo") else ""
                print(f"[{time.strftime('%H:%M:%S')}] START {tag}{alias} {row['task']} N={pop} (attempt {attempt_num})", flush=True)
                try:
                    last_summary = await run_cohort(
                        task_id=row["task"],
                        population=pop,
                        model_cfg=row["model_cfg"],
                        env_cfg=row_env,
                        api_key=api_key,
                        out_dir=run_dir,
                        shared_gateway=shared_gateways[alias],
                    )
                except Exception as exc:
                    last_summary = {"complete": False, "reason": "runner_exception", "errors": {"runner": f"{type(exc).__name__}: {exc}"}}
                    print(f"[{time.strftime('%H:%M:%S')}] ERR   {tag}{alias} {row['task']} N={pop} (attempt {attempt_num}): {exc}", flush=True)
                if last_summary.get("complete"):
                    if arch.get("enabled", True):
                        target_dir = work_parent / cid
                        if run_dir != target_dir:
                            if not target_dir.exists():
                                run_dir.rename(target_dir)
                            else:
                                target_dir = run_dir
                        man = await asyncio.to_thread(
                            archive_cohort,
                            target_dir,
                            final_dir,
                            compressor=arch.get("compressor", "pigz"),
                            level=int(arch.get("compression_level", 1)),
                            hash_workers=int(arch.get("hash_workers", 8)),
                            remove_source=bool(arch.get("remove_source", True)),
                        )
                        print(f"[{time.strftime('%H:%M:%S')}] DONE  {tag}{alias} {row['task']} N={pop} ({man['archive_bytes']/1e6:.1f} MB)", flush=True)
                        return {"cohort_id": cid, "suite": suite_lbl, "alias": alias, "task": row["task"], "population": pop, "status": "archived", "archive_mb": round(man["archive_bytes"] / 1e6, 2), "summary": last_summary}
                    return {"cohort_id": cid, "suite": suite_lbl, "alias": alias, "task": row["task"], "population": pop, "status": "complete", "summary": last_summary}
                # Fail fast on non-recoverable auth/billing errors instead of burning retries
                if last_summary.get("reason") == "provider_rejected":
                    break
                if try_idx < max_attempts:
                    await asyncio.sleep(min(60.0, backoff_s * try_idx))
            return {"cohort_id": cid, "suite": suite_lbl, "alias": alias, "task": row["task"], "population": pop, "status": "incomplete", "summary": last_summary}
        finally:
            async with cond:
                active_agents -= pop
                active_agents_by_model[alias] = max(0, active_agents_by_model.get(alias, 0) - pop)
                active_cohorts_by_model[alias] = max(0, active_cohorts_by_model.get(alias, 0) - 1)
                cond.notify_all()

    try:
        tasks = [asyncio.create_task(_run_row(r)) for r in rows]
        idx_path = out_root / "index.json"
        for fut in asyncio.as_completed(tasks):
            res = await fut
            results.append(res)
            tmp_idx = idx_path.with_suffix(".tmp")
            tmp_idx.write_text(json.dumps({"total": len(rows), "completed": len(results), "runs": results}, indent=2) + "\n")
            tmp_idx.replace(idx_path)
    finally:
        await asyncio.gather(*(gw.close() for gw in shared_gateways.values()), return_exceptions=True)

    return {"total": len(rows), "runs": results}
