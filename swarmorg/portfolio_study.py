"""Counterbalanced resource conditions for one shared portfolio objective."""
import argparse
import asyncio
from copy import deepcopy
import fcntl
import gzip
import json
import os
from pathlib import Path
import random
import tarfile
import time

from swarmorg import evidence, portfolio, run, settings
from swarmorg.ablation import pair_id
from swarmorg.analyze import analyze_cohort
from swarmorg.interaction import digest
from swarmorg.scoring import unique_fields

ARMS = ("independent", "artifacts", "interactive")
SCHEMA = "swarmorg-portfolio-interaction-v1"


def materials(cfg, n):
    return portfolio.build_inputs(run._portfolio(cfg), n, comms_mode=cfg["comms"]["mode"],
                                  turns=cfg["max_turns_per_agent"], timeout=cfg["command_timeout_seconds"],
                                  seconds=cfg["cohort_seconds"])


def plan_blocks(cfg, aliases, *, tasks, population, seed, repeats=None):
    """Rotate projects within deployment. All three arms in a block see the same order."""
    if (not aliases or not cfg["archiving"]["enabled"] or cfg.get("pilot_stage") or cfg.get("ablation_mode")
            or cfg.get("interaction_arm") or cfg["comms"]["mode"] != "native"
            or cfg["portfolio"]["freeze_on_acceptance"] or type(seed) is not int or seed < 0):
        raise ValueError("Expected an archived, unlocked portfolio study with a non-negative seed")
    if repeats is not None and (type(repeats) is not int or not 1 <= repeats <= cfg["repeats"]):
        raise ValueError("Invalid repetition count")
    portfolio.manifest(tasks, cfg["portfolio"])
    base = deepcopy(cfg)
    extra = base["turn_ablation"]["extra_models"]
    if base["models"].keys() & extra.keys():
        raise ValueError("Overlapping model aliases")
    base["models"].update(extra)
    selection = settings.select_models(base, aliases)
    rng = random.Random(seed)
    sequence = tasks.copy()
    rng.shuffle(sequence)
    blocks, jobs = [], {}
    for index, model in enumerate(selection):
        if index and not index % 2:
            rng.shuffle(sequence)
        order = sequence.copy() if not index % 2 else sequence[::-1]
        for rep in range(1, (base["repeats"] if repeats is None else repeats) + 1):
            projects = order.copy()
            order = order[1:] + order[:1]
            ids, registrations = {}, {}
            for arm in ARMS:
                c = deepcopy(base)
                c.update(portfolio_tasks=projects.copy(), interaction_arm=arm)
                if arm != "interactive":
                    c["comms"].update(mode=arm, unread_badge=False)
                rows = run.build_suite_plan(cfg=c, models=[model], populations=[population],
                                            repeats=repeats, tasks=projects)
                row = rows[rep - 1]
                ident = ids[arm] = row["cohort_id"]
                if ident in jobs:
                    raise ValueError("Duplicate portfolio job")
                inp = materials(c, population)
                registrations[arm] = {
                    "matrix_sha256": run._matrix_digest(c), "prompt_sha256": digest(inp["prompts"]),
                    "tools_sha256": digest(run.cohort_tools(c)), "opening_sha256": inp["opening_sha256"],
                }
                jobs[ident] = (c, row)
            order_arms = list(ARMS)
            rng.shuffle(order_arms)
            blocks.append(dict(block_id=pair_id(ids), model=model["alias"], deployment=model["model_id"],
                               repeat=rep, projects=projects, order=order_arms, ids=ids, inputs=registrations))
    rng.shuffle(blocks)
    return dict(schema=SCHEMA, seed=seed, tasks=tasks.copy(), population=population,
                turns=base["max_turns_per_agent"], service_tier="default",
                portfolio=deepcopy(base["portfolio"]), blocks=blocks, **settings.response_bash_override(base)), jobs


def label(block, arm):
    return f"{block['model']}-r{block['repeat']}-{arm}"


def cells(root, plan, jobs):
    if plan.get("schema") != SCHEMA or not plan["blocks"] or plan["service_tier"] != "default":
        raise ValueError("Invalid portfolio study")
    seen = set()
    for b in plan["blocks"]:
        if (b["block_id"] != pair_id(b["ids"]) or sorted(b["order"]) != sorted(ARMS)
                or set(b["ids"]) != set(ARMS) or sorted(b["projects"]) != sorted(plan["tasks"])):
            raise ValueError("Invalid portfolio block")
        for arm in b["order"]:
            ident = b["ids"][arm]
            cfg, row = jobs[ident]
            dest = root / label(b, arm)
            inputs = materials(cfg, row["population"])
            if (dest.parent != root or dest.is_symlink() or ident in seen or ident != row["cohort_id"]
                    or arm != cfg["interaction_arm"] or cfg["portfolio_tasks"] != b["projects"]
                    or cfg["portfolio"] != plan["portfolio"] or cfg["max_turns_per_agent"] != plan["turns"]
                    or settings.response_bash_override(cfg) != settings.response_bash_override(plan)
                    or b["inputs"][arm] != dict(matrix_sha256=run._matrix_digest(cfg),
                                               prompt_sha256=digest(inputs["prompts"]),
                                               tools_sha256=digest(run.cohort_tools(cfg)),
                                               opening_sha256=inputs["opening_sha256"])
                    or (row["alias"], row["model_cfg"]["model_id"], row["population"], row["repeat"])
                    != (b["model"], b["deployment"], plan["population"], b["repeat"])):
                raise ValueError("Changed or redirected portfolio cell")
            seen.add(ident)
            yield b, arm, dest
    if seen != set(jobs):
        raise ValueError("Incomplete study manifest")


def verify(folder, block, arm, cfg, image=None):
    path, = evidence.archive_targets(folder)
    sha = evidence.verified_archive_digest(path, require_complete=True)
    with tarfile.open(path) as arc:
        reg = json.load(arc.extractfile("registration.json"), object_pairs_hook=unique_fields)
        inp = materials(cfg, reg["population"])
        expected = dict(task=portfolio.KEY, repeat=block["repeat"], interaction_arm=arm,
                        max_turns_per_agent=cfg["max_turns_per_agent"], service_tier="default",
                        objective=inp["objective"], comms=cfg["comms"], model_alias=block["model"],
                        model=block["deployment"], **block["inputs"][arm])
        cid = run._cohort_id(reg["matrix_sha256"], reg["model"], reg["task"], reg["population"], reg["repeat"])
        if (cid != block["ids"][arm] or settings.response_bash_override(reg) != settings.response_bash_override(cfg)
                or any(reg.get(k) != v for k, v in expected.items())
                or list(reg["objective"]["projects"]) != block["projects"]
                or image and reg["sandbox"]["image_id"] != image):
            raise ValueError("Mismatched portfolio registration")
        for actor in inp["actors"]:
            tr = json.loads(gzip.decompress(arc.extractfile(f"transcripts/{actor}.json.gz").read()))
            if tr[0]["role"] != "user" or [tr[0]["content"]] != inp["prompts"][actor]:
                raise ValueError("Changed portfolio prompt")
    result = analyze_cohort(path, include_scores=True, audit_turns=True)
    if (not result["complete"] or result["archive_sha256"] != sha or result["model_identity"] != "matched"
            or result["usage"]["missing_usage_responses"] or (arm != "interactive" and result["total_msgs"])):
        raise ValueError("Invalid portfolio rollout")
    if arm == "independent" and (result["proj_new"] or result["timeline"]["project_opens"]
                                 or result["timeline"]["project_close_write_count"]):
        raise ValueError("Unexpected shared file activity")
    return result


def preflight(root, plan, jobs, image=None):
    root = root.resolve()
    if root.is_relative_to(run.REPO):
        raise ValueError("Keep study data outside the repository")
    dest = root / "plan.json"
    if dest.exists():
        if dest.is_symlink() or json.loads(dest.read_bytes(), object_pairs_hook=unique_fields) != plan:
            raise ValueError("Plan differs from registered blocks")
    elif root.exists() and any(root.iterdir()):
        raise ValueError("Use an empty study directory")
    todo, used = {}, 0
    for b, arm, folder in cells(root, plan, jobs):
        cfg, row = jobs[b["ids"][arm]]
        state = run._prepare([row], cfg, folder, image_id=image)
        image = state.recorded_image or image
        status = state.states[0][0]
        if status == "skipped_archived":
            used += verify(folder, b, arm, cfg, image)["usage"]["tokens"]
        elif status in ("pending", "complete"):
            todo.setdefault(b["block_id"], []).append((b, arm, folder))
        else:
            raise ValueError(f"Review {folder} before continuing ({status})")
    return todo, used


def pending_blocks(todo, root, max_blocks=None):
    """Check the operator's stop marker only between matched blocks."""
    if max_blocks is not None and (type(max_blocks) is not int or max_blocks < 1):
        raise ValueError("Expected a positive block limit")
    for index, block in enumerate(todo.values()):
        if (max_blocks is not None and index >= max_blocks) or (root / "PAUSE").exists():
            return
        yield block


async def execute(root, plan, jobs, *, allow_paid, key_file=None, invocation_for=None, max_blocks=None):
    cfg = next(iter(jobs.values()))[0]
    root = root.resolve()
    if not allow_paid or not cfg["api_base"] or root.is_relative_to(run.REPO):
        raise ValueError("Supply a gateway, paid consent and a separate output directory")
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        image = run.SwarmOrgSandbox.resolve_image(cfg)
        todo, used = preflight(root, plan, jobs, image)
        if not next(pending_blocks(todo, root, max_blocks), None):
            if todo:
                print("PAUSED before next portfolio block", flush=True)
            return used
        n = plan["population"]
        mem = run._memory_plan(cfg, [n], docker=True)
        sched = cfg["scheduler"]
        width = min(len(ARMS), mem["budget_mb"] // mem["per_cohort_mb"][n], sched["cohort_concurrency"],
                    sched["max_concurrent_agents"] // n, sched["max_agents_per_model"] // n)
        if width < 1:
            raise ValueError("Insufficient capacity for study")
        sem = asyncio.Semaphore(width)
        key = settings.resolve_api_key(key_file, api_base=cfg["api_base"])
        if not (root / "plan.json").exists():
            evidence.write_json(root / "plan.json", plan)
        shared = run.Invocation(settings.make_budget(cfg))
        shared.budget.tokens = used

        async def collect(b, arm, folder):
            async with sem:
                c, row = jobs[b["ids"][arm]]
                inv = invocation_for(shared, folder.name) if invocation_for else shared
                print("BEGIN", folder.name, time.time(), flush=True)
                result = await run.execute_matrix(rows=[row], cfg=c, api_key=key, out_root=folder,
                                                  allow_paid=True, invocation=inv)
                if result["stop"] or result["completed"] != 1:
                    raise RuntimeError(f"Review {folder}")
                report = await asyncio.to_thread(verify, folder, b, arm, c, image)
                print("VERIFIED", folder.name, report["usage"]["responses"], shared.budget.tokens, flush=True)

        finished = 0
        for block in pending_blocks(todo, root, max_blocks):
            outcomes = await asyncio.gather(*(collect(*args) for args in block), return_exceptions=True)
            for item in outcomes:
                if isinstance(item, BaseException):
                    raise item
            finished += 1
        if finished < len(todo):
            print(f"PAUSED with {len(todo) - finished} portfolio blocks pending", flush=True)
        return shared.budget.tokens
    finally:
        os.close(fd)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--models", nargs="+", required=True)
    ap.add_argument("--tasks", nargs="+", required=True)
    ap.add_argument("--populations", type=int, nargs=1, required=True)
    ap.add_argument("--repeats", type=int)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--max-blocks", type=int, help="Start at most this many pending matched blocks this invocation")
    ap.add_argument("--key-file", type=Path)
    ap.add_argument("--base-url")
    ap.add_argument("--formal", action="store_true")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--allow-paid", action="store_true")
    args = ap.parse_args()
    if args.max_blocks is not None and args.max_blocks < 1:
        ap.error("--max-blocks must be positive")
    cfg = settings.load_config(args.config)
    if args.base_url:
        cfg["api_base"] = args.base_url
    plan, jobs = plan_blocks(cfg, args.models, tasks=args.tasks, population=args.populations[0],
                             seed=args.seed, repeats=args.repeats)
    if not args.execute:
        todo, _ = preflight(args.out, plan, jobs)
        scheduled = list(pending_blocks(todo, args.out, args.max_blocks))
        print(json.dumps({**plan, "pending": sum(map(len, todo.values())),
                          "scheduled": sum(map(len, scheduled))}, indent=2))
        return
    if not args.formal or not args.allow_paid:
        ap.error("Execution requires --formal and --allow-paid")
    asyncio.run(execute(args.out, plan, jobs, allow_paid=args.allow_paid, key_file=args.key_file, max_blocks=args.max_blocks))


if __name__ == "__main__":
    main()
