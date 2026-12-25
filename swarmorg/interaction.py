"""Separate paired experiment with one common objective and two resource conditions."""
import argparse
import asyncio
from copy import deepcopy
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import tarfile

from swarmorg import evidence, run, settings
from swarmorg.ablation import pair_id
from swarmorg.analyze import analyze_cohort
from swarmorg.scoring import unique_fields
from swarmorg.tasks import build_cohort_inputs


ARMS = ("interactive", "independent")
SCHEMA = "swarmorg-interaction-v1"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def plan_pairs(cfg, aliases, *, seed, tasks=None, repeats=None):
    """Randomize pair order and draw an independent first-slot coin for each pair."""
    if (not aliases or not cfg["archiving"]["enabled"] or cfg.get("pilot_stage")
            or cfg.get("ablation_mode") or "portfolio_tasks" in cfg):
        raise ValueError("Select archived interaction cohorts outside the pilot and turn study")
    if type(seed) is not int or seed < 0:
        raise ValueError("Supply a non-negative randomization seed")
    n = cfg["interaction"]["population"]
    base = deepcopy(cfg)
    extra = base["turn_ablation"]["extra_models"]
    if extra.keys() & base["models"].keys():
        raise ValueError("Overlapping model aliases")
    base["models"].update(extra)
    base["focused"]["populations"] = [n]
    models = settings.select_models(base, aliases)
    arms, matrices, rows = {}, {}, {}
    for arm in ARMS:
        c = arms[arm] = deepcopy(base)
        c["interaction_arm"] = arm
        if arm == "independent":
            c["comms"].update(mode="independent", unread_badge=False, minimal=False)
        matrices[arm] = run._matrix_digest(c)
        rows[arm] = run.build_suite_plan(cfg=c, models=models, populations=[n], repeats=repeats,
                                         tasks=cfg["pilot"]["tasks"] if tasks is None else tasks)
    rng = random.Random(seed)
    pairs, jobs = [], {}
    for a, b in zip(*rows.values(), strict=True):
        if any(a[k] != b[k] for k in ("model_cfg", "task", "population", "repeat")):
            raise ValueError("Mismatched pair")
        ids = {arm: row["cohort_id"] for arm, row in zip(ARMS, (a, b))}
        hashes = {}
        for arm, row in zip(ARMS, (a, b)):
            c = arms[arm]
            inputs = build_cohort_inputs(a["task"], n, comms_mode=row["comms_mode"],
                                         minimal_comms=settings.minimal_comms(c),
                                         max_turns=c["max_turns_per_agent"],
                                         command_timeout=c["command_timeout_seconds"])
            hashes[arm] = {"prompt_sha256": digest(inputs["prompts"]),
                           "tools_sha256": digest(run.cohort_tools(c)),
                           "opening_sha256": inputs["opening_sha256"]}
            jobs[ids[arm]] = (c, row)
        order = list(ARMS)
        if rng.getrandbits(1):
            order.reverse()
        pairs.append({"pair_id": pair_id(ids), "model": a["alias"], "deployment": a["model_cfg"]["model_id"],
                      "task": a["task"], "N": n, "repeat": a["repeat"], "order": order,
                      "cohort_ids": ids, "inputs": hashes})
    rng.shuffle(pairs)
    if len(jobs) != 2 * len(pairs):
        raise ValueError("Duplicate planned cohort")
    manifest = {"schema": SCHEMA, "seed": seed, "turns": cfg["max_turns_per_agent"],
                "minimal_comms": settings.minimal_comms(base),
                "matrix_sha256": matrices, "pairs": pairs,
                "measurement_sha256": evidence.file_sha256(Path(__file__).with_name("episodes.py"))}
    return manifest, jobs


def cells(root, manifest):
    seen = set()
    if manifest.get("schema") != SCHEMA:
        raise ValueError("Wrong study")
    if not manifest["pairs"]:
        raise ValueError("Empty interaction study")
    for pair in manifest["pairs"]:
        ids = pair["cohort_ids"]
        if (sorted(pair["order"]) != sorted(ARMS) or set(ids) != set(ARMS)
                or pair["pair_id"] != pair_id(ids)):
            raise ValueError("Inconsistent pair")
        for arm in pair["order"]:
            if ids[arm] in seen:
                raise ValueError("Reused cohort")
            seen.add(ids[arm])
            yield pair, arm, root / pair["pair_id"] / arm


def verify(folder, pair, arm, manifest, image_id=None):
    paths = evidence.archive_targets(folder)
    if len(paths) != 1:
        raise ValueError("Expected one archive per arm")
    path, = paths
    sha = evidence.verified_archive_digest(path, require_complete=True)
    with tarfile.open(path) as arc:
        reg = json.load(arc.extractfile("registration.json"), object_pairs_hook=unique_fields)
        inputs = build_cohort_inputs(pair["task"], pair["N"], max_turns=manifest["turns"],
                                     minimal_comms=settings.minimal_comms(reg),
                                     command_timeout=reg["command_timeout_seconds"],
                                     comms_mode=reg["comms"]["mode"])
        for actor in inputs["actors"]:
            tr = json.loads(gzip.decompress(arc.extractfile(f"transcripts/{actor}.json.gz").read()))
            if tr[0]["role"] != "user" or [tr[0]["content"]] != inputs["prompts"][actor]:
                raise ValueError("Wrong participant prompt")
        if (reg["objective"] != inputs["objective"] or reg["opening_sha256"] != inputs["opening_sha256"]
                or reg["initial_project_sha256"] != inputs["initial_project_sha256"]):
            raise ValueError("Wrong objective or starting files")
    expected = {"task": pair["task"], "population": pair["N"], "repeat": pair["repeat"],
                "model_alias": pair["model"], "model": pair["deployment"], "interaction_arm": arm,
                "max_turns_per_agent": manifest["turns"], "matrix_sha256": manifest["matrix_sha256"][arm],
                **pair["inputs"][arm]}
    if (any(reg.get(k) != v for k, v in expected.items())
            or settings.minimal_comms(reg) != (arm == "interactive" and manifest.get("minimal_comms", False))
            or reg["comms"]["mode"] != ("native" if arm == "interactive" else "independent")
            or (image_id and reg["sandbox"]["image_id"] != image_id)):
        raise ValueError("Registration differs from interaction plan")
    cid = run._cohort_id(reg["matrix_sha256"], reg["model"], reg["task"], reg["population"], reg["repeat"])
    if cid != pair["cohort_ids"][arm]:
        raise ValueError("Incorrect cohort identity")
    report = analyze_cohort(path, audit_turns=True)
    if (report["archive_sha256"] != sha or not report["complete"] or report["model_identity"] != "matched"
            or report["usage"]["missing_usage_responses"]):
        raise ValueError("Unverified cohort or usage")
    if arm == "independent" and any((report["total_msgs"], report["timeline"]["project_opens"],
                                     report["timeline"]["project_close_write_count"], report["proj_new"])):
        raise ValueError("Unexpected peer activity in independent cohort")
    return path, reg, report


def preflight(root, manifest, jobs):
    root = root.resolve()
    if root.is_relative_to(run.REPO):
        raise ValueError("Keep the study outside the repository")
    plan = root / "plan.json"
    if plan.exists():
        if json.loads(plan.read_bytes(), object_pairs_hook=unique_fields) != manifest:
            raise ValueError("Interaction plan changed. Use a new output root")
    elif root.exists() and any(root.iterdir()):
        raise ValueError("Use an empty study directory or restore its original plan")
    image, pending = None, 0
    for pair, arm, folder in cells(root, manifest):
        c, row = jobs[pair["cohort_ids"][arm]]
        if (folder.is_symlink() or folder.parent.is_symlink() or c.get("interaction_arm") != arm
                or settings.minimal_comms(c) != (arm == "interactive" and manifest.get("minimal_comms", False))
                or manifest["matrix_sha256"][arm] != run._matrix_digest(c)
                or (row["alias"], row["task"], row["population"], row["repeat"], row["model_cfg"]["model_id"])
                != (pair["model"], pair["task"], pair["N"], pair["repeat"], pair["deployment"])):
            raise ValueError("Wrong arm or redirected output")
        state = run._prepare([row], c, folder, image_id=image)
        image = state.recorded_image or image
        status = state.states[0][0]
        if status not in ("pending", "skipped_archived", "complete"):
            raise ValueError(f"Review {folder} before continuing ({status})")
        pending += status == "pending"
    return pending, image


async def execute(root, manifest, jobs, *, workers=1, allow_paid=False, key_file=None):
    """Run each pair sequentially, bounded across pairs, sharing pacing and spend."""
    cfg = next(iter(jobs.values()))[0]
    if workers < 1:
        raise ValueError("Supply a positive worker count")
    if not allow_paid or not cfg["api_base"]:
        raise ValueError("Use an explicit gateway and --allow-paid")
    root = root.resolve()
    if root.is_relative_to(run.REPO):
        raise ValueError("Use a separate output root")
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending, image = preflight(root, manifest, jobs)
        if pending:
            resolved = run.SwarmOrgSandbox.resolve_image(cfg)
            if image and image != resolved:
                raise ValueError("Different Docker image on resume")
            image = resolved
            n = manifest["pairs"][0]["N"]
            memory = run._memory_plan(cfg, [n], docker=True)
            cap = min(cfg["scheduler"]["cohort_concurrency"], settings.validate_limits(cfg) // n,
                      memory["budget_mb"] // memory["per_cohort_mb"][n])
            if not 1 <= workers <= cap:
                raise ValueError(f"Select 1 to {cap} concurrent pairs")
        key = settings.resolve_api_key(key_file, api_base=cfg["api_base"]) if pending else ""
        if not (root / "plan.json").exists():
            evidence.write_json(root / "plan.json", manifest)
        invocation = run.Invocation(settings.make_budget(cfg))
        slots = asyncio.Semaphore(workers)
        stop = asyncio.Event()

        async def collect(first, second):
            async with slots:
                for pair, arm, folder in (first, second):
                    if stop.is_set() or invocation.budget.stopped:
                        return False
                    c, row = jobs[pair["cohort_ids"][arm]]
                    try:
                        result = await run.execute_matrix(rows=[row], cfg=c, api_key=key, out_root=folder,
                                                          allow_paid=True, invocation=invocation)
                        if result["stop"] or result["completed"] != 1:
                            raise RuntimeError(f"Review {folder} before continuing")
                        _, _, report = await asyncio.to_thread(verify, folder, pair, arm, manifest, image)
                        print("verified", pair["pair_id"], arm, report["archive_sha256"][:12],
                              invocation.budget.tokens, flush=True)
                    except Exception:
                        stop.set()
                        raise
            return True

        it = iter(cells(root, manifest))
        results = await asyncio.gather(*(collect(a, b) for a, b in zip(it, it, strict=True)),
                                       return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException):
                raise r
        if not all(results):
            raise RuntimeError("Incomplete interaction study")
        return invocation.budget.tokens
    finally:
        os.close(fd)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--tasks", nargs="+")
    ap.add_argument("--repeats", type=int)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--key-file", type=Path)
    ap.add_argument("--base-url")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--allow-paid", action="store_true")
    args = ap.parse_args()
    cfg = settings.load_config(args.config)
    if args.base_url:
        cfg["api_base"] = args.base_url
    root = args.out.expanduser().resolve()
    manifest, jobs = plan_pairs(cfg, args.models, seed=args.seed, tasks=args.tasks, repeats=args.repeats)
    if not args.execute:
        pending, _ = preflight(root, manifest, jobs)
        print(json.dumps({**manifest, "pending": pending}, indent=2))
        return
    tokens = asyncio.run(execute(root, manifest, jobs, workers=args.workers,
                                 allow_paid=args.allow_paid, key_file=args.key_file))
    print(f"Verified {len(jobs)} cohorts. Invocation tokens {tokens}")


if __name__ == "__main__":
    main()
