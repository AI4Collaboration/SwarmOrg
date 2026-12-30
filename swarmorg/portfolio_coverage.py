"""One interactive diagnostic per disjoint portfolio. No model or arm cross-product."""
import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from functools import cache
import json
from pathlib import Path
import time

from swarmorg import evidence, portfolio_study as study, run, settings
from swarmorg.scoring import unique_fields
from swarmorg.tasks import TASKS

ARM = "interactive"


def plan_coverage(cfg, aliases, bundles, workers=None, *, parallel=1, inline_brief=False):
    if (not aliases or len(set(aliases)) != len(aliases) or not cfg["archiving"]["enabled"]
            or cfg.get("ablation_mode") or cfg.get("interaction_arm")
            or cfg["comms"]["mode"] != "native" or cfg["portfolio"]["freeze_on_acceptance"]
            or cfg["max_attempts"] != 1):
        raise ValueError("Use an unlocked, single-attempt diagnostic with distinct models and native communication")
    if (not isinstance(bundles, list) or not bundles or len(aliases) > len(bundles)
            or not all(isinstance(b, list) and len(b) >= 2 and all(isinstance(t, str) for t in b) for b in bundles)
            or Counter(t for b in bundles for t in b) != Counter(TASKS)):
        raise ValueError("Cover every catalog task exactly once across the portfolios")
    for field in ("targets", "release_seconds"):
        values = cfg["portfolio"][field]
        if not isinstance(values, dict) or values.keys() - set(TASKS):
            raise ValueError(f"Unknown portfolio key in {field}")
    widths = [cfg["portfolio"]["workers"]] if workers is None else list(workers)
    if len(widths) == 1:
        widths *= len(bundles)
    if len(widths) != len(bundles) or any(type(w) is not int or w < 1 for w in widths):
        raise ValueError("Supply one positive worker count or one per portfolio")
    if type(inline_brief) is not bool:
        raise ValueError("Expected boolean inline_brief")
    base, models = settings.select_portfolio_models(cfg, aliases)
    base["portfolio_inline_brief"] = inline_brief
    n = base["portfolio_main"]["interactive"]
    sched = cfg["scheduler"]
    if (type(parallel) is not int or not 1 <= parallel <= min(len(aliases), sched["cohort_concurrency"])
            or n * parallel > sched["max_concurrent_agents"] or n > sched["max_agents_per_model"]):
        raise ValueError("Invalid diagnostic concurrency")
    base["focused"]["populations"] = [n]
    blocks, jobs = [], {}
    hash_source = cache(run.file_sha256)
    for i, (projects, w) in enumerate(zip(bundles, widths, strict=True)):
        c = deepcopy(base)
        c.update(interaction_arm=ARM, portfolio_tasks=projects.copy())
        c["portfolio"]["workers"] = w
        for field in ("targets", "release_seconds"):
            c["portfolio"][field] = {k: v for k, v in c["portfolio"][field].items() if k in projects}
        model = models[i % len(models)]
        row, = run.build_suite_plan(cfg=c, models=[model], tasks=projects, populations=[n], repeats=1,
                                    hash_source=hash_source)
        ident = row["cohort_id"]
        if ident in jobs:
            raise ValueError("Duplicate coverage cohort")
        inp = study.materials(c, n)
        hashes = dict(matrix_sha256=run._matrix_digest(c, hash_source=hash_source),
                      tools_sha256=evidence.json_digest(run.cohort_tools(c)),
                      prompt_sha256=evidence.json_digest(inp["prompts"]), opening_sha256=inp["opening_sha256"])
        jobs[ident] = c, row
        blocks.append(dict(name=f"{i+1:02d}-{model['alias']}", model=model["alias"], deployment=model["model_id"],
                           repeat=1, projects=projects.copy(), workers=w, ids={ARM: ident}, inputs={ARM: hashes}))
    return dict(schema="swarmorg-portfolio-coverage-v1", population=n, turns=cfg["max_turns_per_agent"],
                parallel=parallel, inline_brief=inline_brief, gateway_limits=deepcopy(cfg["gateway_limits"]),
                seconds=cfg["cohort_seconds"], service_tier="default", blocks=blocks,
                delivery_delay_seconds=cfg["portfolio"]["delivery_delay_seconds"],
                dev_case_workers=cfg["portfolio"].get("dev_case_workers", 1),
                separate_local_checks=cfg["portfolio"].get("separate_local_checks", False),
                async_shell=cfg["portfolio"].get("async_shell", False),
                **({"stagger_seconds": cfg["portfolio"]["stagger_seconds"]}
                   if "stagger_seconds" in cfg["portfolio"] else {}),
                minimal_comms=settings.minimal_comms(cfg),
                freeze_on_acceptance=False, history_event=cfg["portfolio"].get("history_event", "off"),
                history_trigger=cfg["portfolio"].get("history_trigger", "own_result"),
                **settings.response_bash_override(cfg)), jobs


async def execute(root, cfg, aliases, bundles, workers=None, *, allow_paid=False, key_file=None,
                  parallel=1, inline_brief=False, invocation_for=None):
    """Use a fresh destination and one attempt per portfolio, even after a failure."""
    root = root.resolve()
    if not allow_paid or not cfg["api_base"] or root.is_relative_to(run.REPO):
        raise ValueError("Supply gateway, paid consent and an external destination")
    plan, jobs = plan_coverage(cfg, aliases, bundles, workers, parallel=parallel, inline_brief=inline_brief)
    n = plan["population"]
    blocks = plan["blocks"]
    batches = [blocks[i:i + parallel] for i in range(0, len(blocks), parallel)]
    if root.exists():
        raise FileExistsError(root)
    image = run.SwarmOrgSandbox.resolve_image(cfg)
    for batch in batches:
        memory = [run._memory_plan(jobs[b["ids"][ARM]][0], [n], docker=True) for b in batch]
        if sum(m["per_cohort_mb"][n] for m in memory) > min(m["budget_mb"] for m in memory):
            raise ValueError("Lower diagnostic concurrency to fit sandbox and evaluation workers")
    shared = run.Invocation(settings.make_budget(cfg))
    key = settings.resolve_api_key(key_file, api_base=cfg["api_base"])
    root.mkdir(parents=True, exist_ok=False)
    evidence.write_json(root / "plan.json", plan)

    async def collect(b):
        c, row = jobs[b["ids"][ARM]]
        folder = root / b["name"]
        inv = invocation_for(shared, b["name"]) if invocation_for else shared
        print("BEGIN", folder.name, time.time(), flush=True)
        result = await run.execute_matrix(rows=[row], cfg=c, api_key=key, out_root=folder,
                                          allow_paid=True, invocation=inv)
        if result["stop"] or result["completed"] != 1:
            raise RuntimeError(f"Review {folder}")
        r = await asyncio.to_thread(study.verify, folder, b, ARM, c, image)
        print("VERIFIED", folder.name, r["usage"]["responses"], r["elapsed_seconds"], flush=True)

    for batch in batches:
        if (root / "PAUSE").exists():
            break
        outcomes = await asyncio.gather(*(collect(b) for b in batch), return_exceptions=True)
        for item in outcomes:
            if isinstance(item, BaseException):
                raise item
    return shared.budget.tokens


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--bundles", required=True, type=Path)
    ap.add_argument("--models", required=True, nargs="+")
    ap.add_argument("--workers", type=int, nargs="+")
    ap.add_argument("--inline-brief", action="store_true", help="Include the two common startup files in turn one")
    ap.add_argument("--stagger-seconds", type=float, default=None,
                    help="Linearly stagger member starts across [0, SECONDS]")
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--history-event", choices=("off", "unexplained", "explained"),
                    help="Choose the display condition for the configured portfolio history trigger")
    ap.add_argument("--base-url")
    ap.add_argument("--key-file", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--allow-paid", action="store_true")
    args = ap.parse_args()
    cfg = settings.load_config(args.config, for_portfolio=True)
    if args.stagger_seconds is not None:
        cfg["portfolio"]["stagger_seconds"] = args.stagger_seconds
    if args.history_event is not None:
        cfg["portfolio"]["history_event"] = args.history_event
    if args.base_url:
        cfg["api_base"] = args.base_url
    bundles = json.loads(args.bundles.read_bytes(), object_pairs_hook=unique_fields)
    if not args.execute:
        plan, _ = plan_coverage(cfg, args.models, bundles, args.workers, parallel=args.parallel,
                                inline_brief=args.inline_brief)
        print(json.dumps(plan, indent=2))
        return
    if not args.out or not args.allow_paid:
        ap.error("Execution requires --out and --allow-paid")
    asyncio.run(execute(args.out, cfg, args.models, bundles, args.workers, key_file=args.key_file,
                        allow_paid=args.allow_paid, parallel=args.parallel, inline_brief=args.inline_brief))


if __name__ == "__main__":
    main()
