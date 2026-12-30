"""Preview or execute two independently initialized, matched turn budgets."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from functools import cache
import fcntl
import hashlib
import json
import os
from pathlib import Path

from swarmorg import evidence, prompt_cache, run, settings
from swarmorg.identity import response_ids
from swarmorg.scoring import unique_fields
from swarmorg.tasks import TASKS


@dataclass
class Arm:
    cfg: dict
    rows: list
    root: Path


def pair_id(cohort_ids):
    return hashlib.sha256(json.dumps(cohort_ids, sort_keys=True).encode()).hexdigest()[:20]


def plan_arms(cfg, root, aliases, *, tasks=None, populations=None, repeats=None, smoke=False):
    """Select identical cells independently of their outcomes or communication."""
    spec = cfg["turn_ablation"]
    limits = spec["arms"]
    if (not cfg["archiving"]["enabled"] or len(limits) != 2
            or not 0 < limits[0] < limits[1] or cfg["max_turns_per_agent"] != limits[0]):
        raise ValueError("Expected archived arms with the main turn limit as baseline")
    if not aliases:
        raise ValueError("Select the ablation models explicitly")
    cfg = deepcopy(cfg)
    if spec["extra_models"].keys() & cfg["models"].keys():
        raise ValueError("Ablation model aliases must be distinct from the main roster")
    cfg["models"].update(spec["extra_models"])
    cfg["ablation_mode"] = "smoke" if smoke else "paired"
    models = settings.select_models(cfg, aliases)
    if smoke:
        if populations or repeats not in (None, 1) or (tasks and len(tasks) != 1) or len(models) > 2:
            raise ValueError("Smoke mode fixes N and uses one task, one repeat and at most two models")
        populations = cfg["focused"]["populations"] = [spec["smoke_population"]]
        repeats = 1
        tasks = tasks or list(TASKS[:1])
    arms, matrices = {}, {}
    hash_source = cache(run.file_sha256)
    for turns in limits:
        arm_cfg = {**cfg, "max_turns_per_agent": turns}
        rows = run.build_suite_plan(cfg=arm_cfg, models=models, tasks=tasks,
                                    populations=populations, repeats=repeats, hash_source=hash_source)
        arms[turns] = Arm(arm_cfg, rows, root / f"t{turns}")
        matrices[str(turns)] = run._matrix_digest(arm_cfg, hash_source=hash_source)
    pairs = []
    for a, b in zip(*(arm.rows for arm in arms.values()), strict=True):
        if any(a[k] != b[k] for k in ("model_cfg", "task", "population", "repeat")):
            raise ValueError("Unmatched turn ablation")
        ids = {str(t): r["cohort_id"] for t, r in zip(limits, (a, b), strict=True)}
        pairs.append({"pair_id": pair_id(ids), "model": a["alias"], "task": a["task"],
                      "N": a["population"], "repeat": a["repeat"], "cohort_ids": ids})
    manifest = {"mode": cfg["ablation_mode"], "arms": limits, "matrix_sha256": matrices,
                "models": {m["alias"]: {"catalog_id": m["catalog_id"], "model_id": m["model_id"],
                                         "expected_response_ids": list(response_ids(m["catalog_id"]))}
                           for m in models}, "pairs": pairs}
    return manifest, arms


def preflight(root, manifest, arms):
    """Check both arms before any send, including resumes with one arm already sealed."""
    path = root / "plan.json"
    if root.is_relative_to(run.REPO) or root.name == run.PROTOCOL:
        raise ValueError("Use a dedicated ablation output directory outside the repository")
    if path.is_file():
        if json.loads(path.read_bytes(), object_pairs_hook=unique_fields) != manifest:
            raise ValueError("Paired selection or configuration changed. Use a fresh --out")
    elif root.exists() and any(root.iterdir()):
        raise ValueError("Expected an empty ablation root or the original plan.json")
    states, image = {}, None
    for turns, arm in arms.items():
        if arm.root.is_symlink():
            raise ValueError("Arm directories must belong to this ablation root")
        plan = run._prepare(arm.rows, arm.cfg, arm.root, image_id=image)
        image = plan.recorded_image or image
        states[str(turns)] = {"counts": dict(Counter(s for s, _ in plan.states)),
                              "max_agent_turns": sum(row["population"] * turns
                                  for row, (s, _) in zip(arm.rows, plan.states, strict=True) if s == "pending")}
    return states, image


async def execute(root, manifest, arms, *, allow_paid, key_file=None):
    cfg = next(iter(arms.values())).cfg
    if not cfg["api_base"] or not allow_paid:
        raise ValueError("Execution requires an explicit gateway and --allow-paid")
    if root.is_relative_to(run.REPO):
        raise ValueError("Output must be outside the repository")
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        states, recorded = preflight(root, manifest, arms)
        pending = any(v["max_agent_turns"] for v in states.values())
        if pending:
            image = await asyncio.to_thread(run.SwarmOrgSandbox.resolve_image, cfg)
            if recorded and recorded != image:
                raise ValueError("Sandbox image changed across arms. Use a separate --out")
        key = settings.resolve_api_key(key_file, api_base=cfg["api_base"]) if pending else ""
        if not (root / "plan.json").exists():
            evidence.write_json(root / "plan.json", manifest)
        # All HTTP sends in this invocation share cost, token and gateway limits.
        invocation = run.Invocation(settings.make_budget(cfg))

        async def launch(arm):
            return await run.execute_matrix(rows=arm.rows, cfg=arm.cfg, api_key=key, out_root=arm.root,
                                            analyze=True, allow_paid=allow_paid, invocation=invocation)

        results = {}
        if pending and manifest["mode"] == "smoke" and _fits_concurrently(cfg, manifest):
            # Small smoke pairs can run side by side. Never double the scheduler
            # or memory budget for a full collection.
            async with asyncio.TaskGroup() as group:
                jobs = {t: group.create_task(launch(arm)) for t, arm in arms.items()}
            results = {t: job.result() for t, job in jobs.items()}
        else:
            for t, arm in arms.items():
                if invocation.budget.stopped:
                    break
                results[t] = await launch(arm)
        return results
    finally:
        os.close(fd)


def _fits_concurrently(cfg, manifest):
    sched, pairs = cfg["scheduler"], manifest["pairs"]
    n = pairs[0]["N"]
    count = len(pairs) * len(manifest["arms"])
    if (count * n > sched["max_concurrent_agents"] or 2 * n > sched["max_agents_per_model"]
            or sched["cohort_concurrency"] < 2):
        return False
    for alias in manifest["models"]:
        model = cfg["models"][alias]
        if model.get("rpm_limit") or model.get("tpm_limit") or model.get("max_inflight", 2*n) < 2*n:
            return False
    memory = run._memory_plan(cfg, [n], docker=True)
    return count * memory["per_cohort_mb"][n] <= memory["budget_mb"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--tasks", nargs="+", choices=TASKS)
    ap.add_argument("--populations", nargs="+", type=int)
    ap.add_argument("--repeats", type=int)
    ap.add_argument("--smoke", action="store_true", help="One small pair per model, outside the study matrix")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--base-url", dest="api_base", type=str.strip)
    ap.add_argument("--key-file", type=Path)
    ap.add_argument("--prompt-cache", choices=prompt_cache.MODES)
    ap.add_argument("--max-run-tokens", type=int)
    ap.add_argument("--max-run-cost-usd", type=float)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--allow-paid", action="store_true")
    args = ap.parse_args()
    for key in ("max_run_tokens", "max_run_cost_usd"):
        if getattr(args, key) is not None and getattr(args, key) <= 0:
            ap.error(f"--{key.replace('_', '-')} must be positive when specified")
    try:
        cfg = settings.load_config(args.config)
        for key in ("api_base", "prompt_cache", "max_run_tokens", "max_run_cost_usd"):
            if getattr(args, key) is not None:
                cfg[key] = getattr(args, key)
        if args.execute and not args.smoke and not args.populations:
            ap.error("Explicitly select --populations for paired collection")
        root = args.out.expanduser().resolve()
        plan, arms = plan_arms(cfg, root, args.models, tasks=args.tasks, populations=args.populations,
                               repeats=args.repeats, smoke=args.smoke)
        if not args.execute:
            states, _ = preflight(root, plan, arms)
            print(json.dumps({**plan, "total_pairs": len(plan["pairs"]), "state": states,
                              "max_run_tokens": cfg["max_run_tokens"], "max_run_cost_usd": cfg["max_run_cost_usd"],
                              "prompt_cache": cfg["prompt_cache"]}, indent=2))
            return 0
        results = asyncio.run(execute(root, plan, arms, allow_paid=args.allow_paid, key_file=args.key_file))
    except (OSError, ValueError, RuntimeError) as exc:
        ap.error(str(exc))
    for t, result in results.items():
        print(f"T{t} completed {result['completed']}/{result['total']} {result['stop']}", flush=True)
    return int(len(results) != len(arms) or any(
        r["stop"] or r["completed"] != r["total"] for r in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
