"""Preview the matched portfolio schedule, audit results or run your own agent."""
import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import cache
import fcntl
from importlib import import_module
import inspect
from itertools import product
import json
import os
from pathlib import Path
import random
import re

from swarmorg import environment, evidence, pilot_timing, portfolio, pricing, research, run, settings, telemetry
from swarmorg.pilot_scheduler import StepLimits, TeamQueue, dispatch, host_options, positive
from swarmorg.scoring import unique_fields

DEFAULT = Path(__file__).with_name("inputs") / "size-pilot.json"
_TAG = ("id", "phase", "model", "seed", "bundle", "population", "arm", "tasks", "graders")


def _read(path):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique_fields)


def _distinct(values, valid, name):
    if (not isinstance(values, list) or not values or not all(valid(v) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"Expected distinct valid {name}")
    return values


def _seed(value):
    return type(value) is int and 0 <= value < 2**32


def _graders(schedule, n):
    """Select the last threshold reached by this team, independent of model and bundle."""
    if (not isinstance(schedule, dict) or "1" not in schedule
            or any(not isinstance(k, str) or not re.fullmatch(r"[1-9][0-9]*", k)
                   or type(v) is not int or v < 1 for k, v in schedule.items())):
        raise ValueError("Expected positive grader counts by minimum team size starting at 1")
    return schedule[max((k for k in schedule if int(k) <= n), key=int)]


def _shared_objective(objective):
    # Only physical capacity may differ. Bind every scoring and task setting.
    settings = {k: v for k, v in objective["settings"].items() if k != "workers"}
    return evidence.json_digest(dict(objective, settings=settings))


def _design(path, selected, seeds):
    spec = _read(path)
    if not isinstance(spec, dict) or set(spec) != {
        "config", "bundles", "models", "populations", "pilot_seed", "graders"
    }:
        raise ValueError("Expected the size-pilot design fields")
    models = _distinct(spec["models"], lambda v: isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9][\w.-]*", v),
                       "model labels")
    if len({name.casefold() for name in models}) != len(models):
        raise ValueError("Model labels must be unambiguous on case-insensitive filesystems")
    sizes = _distinct(spec["populations"], lambda n: type(n) is int and n > 0, "populations")
    if len([n for n in sizes if n > 1]) < 2 or not _seed(spec["pilot_seed"]):
        raise ValueError("Screen at least two interactive swarm sizes with one pilot seed")
    if selected is None and seeds is None:
        phase, seeds = "pilot", [spec["pilot_seed"]]
    else:
        phase = "confirmation"
        _distinct(selected, lambda n: type(n) is int and n in sizes, "screened populations")
        _distinct(seeds, _seed, "confirmation seeds")
        if len(seeds) != 3 or spec["pilot_seed"] in seeds or max(selected) < 2:
            raise ValueError("Confirmation needs a swarm and three fresh seeds")
        sizes = selected
    config = path.parent / spec["config"]
    bundles = _read(path.parent / spec["bundles"])
    portfolio.check_bundles(bundles)
    return phase, config, bundles, models, sizes, seeds, spec['graders']


def _inputs(cfg, n):
    p = cfg["portfolio"]
    if (cfg["max_turns_per_agent"] != 50 or cfg["cohort_seconds"] != 7200 or cfg["cohort_idle_seconds"] != 600
            or cfg["command_timeout_seconds"] != 30 or cfg.get("response_bash_seconds") != 45
            or p["freeze_on_acceptance"] or p["targets"] or p["release_seconds"] or p.get("async_shell")
            or p.get("history_event", "off") != "off" or p.get("history_trigger", "own_result") != "own_result"
            or p.get("dev_case_workers") != 2 or not p.get("separate_local_checks")
            or p["delivery_delay_seconds"] != 5 or p["max_pending_per_member"] != 2):
        raise ValueError("Use the unlocked minimal T50 portfolio environment")
    inputs = run.portfolio_inputs(cfg, run._portfolio(cfg), n)
    return dict(opening_sha256=inputs["opening_sha256"], prompt_sha256=evidence.json_digest(inputs["prompts"]),
                tools_sha256=evidence.json_digest(run.cohort_tools(cfg)),
                objective_sha256=evidence.json_digest(inputs["objective"]),
                shared_objective_sha256=_shared_objective(inputs["objective"]))


def _check_matrix(manifest):
    """Reconstruct the full product independently of launch order."""
    if manifest.get("phase") == "independent":
        from swarmorg.independent import build
        if manifest != build(manifest["batch"])[0]:
            raise ValueError("Independent batch differs from the registered plan")
        return
    if manifest.get("schema") == research.SCHEMA:
        return research.check_matrix(manifest)
    portfolio.check_bundles(manifest["bundles"])
    expected = set(product(manifest["seeds"], manifest["models"], range(1, len(manifest["bundles"]) + 1),
                           manifest["populations"]))
    seen, objectives, shared, openings = set(), {}, {}, {}
    if not expected:
        raise ValueError("Empty size matrix")
    for cell in manifest["cells"]:
        s, m, b, n = key = tuple(cell[k] for k in ("seed", "model", "bundle", "population"))
        arm = "solo" if n == 1 else "interactive"
        if key not in expected or cell["id"] in seen:
            raise ValueError("Unexpected or duplicate size cell")
        expected.remove(key)
        seen.add(cell["id"])
        tasks = manifest["bundles"][b - 1]
        offset = manifest["seeds"].index(s)
        if (cell["id"] != f"{manifest['phase']}-s{s}-p{b:02d}-{m}-n{n}-{arm}"
                or cell["arm"] != arm or cell["phase"] != manifest["phase"]
                or cell["tasks"] != tasks[offset:] + tasks[:offset]):
            raise ValueError("Changed cell label or project order")
        opening = tuple(cell[k] for k in ("opening_sha256", "prompt_sha256", "tools_sha256"))
        workers = _graders(manifest["graders"], n)
        if (type(cell["graders"]) is not int or cell["graders"] != workers
                or shared.setdefault(b, cell["shared_objective_sha256"]) != cell["shared_objective_sha256"]
                or objectives.setdefault((b, workers), cell["objective_sha256"]) != cell["objective_sha256"]
                or openings.setdefault((s, b, n, arm), opening) != opening):
            raise ValueError("Unmatched objectives or agent inputs")
    if expected:
        raise ValueError("Missing size cells")


def _build(design, selected=None, seeds=None):
    phase, config, bundles, models, sizes, seeds, graders = _design(Path(design), selected, seeds)
    # Capacity is a registered function of N. Solo has no peer resources.
    # Rotate the launch order across model/bundle pairs, never the tasks across N.
    cells, configs, cache_map = [], {}, {}
    hash_source = cache(run.file_sha256)
    for repeat, seed in enumerate(seeds):
        rotation = sizes.copy()
        random.Random(seed).shuffle(rotation)
        for bundle, tasks in enumerate(bundles, 1):
            tasks = tasks[repeat:] + tasks[:repeat]
            for m, model in enumerate(models):
                offset = (m * len(bundles) + bundle - 1) % len(sizes)
                for n in rotation[offset:] + rotation[:offset]:
                    key = (repeat, bundle, n)
                    if key not in cache_map:
                        cfg = environment._config(tasks, config, n)
                        cfg["portfolio"]["workers"] = _graders(graders, n)
                        cache_map[key] = cfg, _inputs(cfg, n)
                    cfg, inputs = cache_map[key]
                    arm = cfg["interaction_arm"]
                    name = f"{phase}-s{seed}-p{bundle:02d}-{model}-n{n}-{arm}"
                    tag = dict(id=name, phase=phase, model=model, seed=seed, bundle=bundle,
                               population=n, arm=arm, tasks=tasks.copy(), graders=cfg["portfolio"]["workers"])
                    c = dict(cfg, size_cell=tag)
                    configs[name] = c
                    cells.append(dict(**tag, **inputs, matrix_sha256=run._matrix_digest(c, hash_source=hash_source)))
    plan = dict(schema="swarmorg-size-v2", phase=phase, populations=sizes, models=models, graders=graders,
                seeds=seeds, bundles=bundles, turns=50, seconds=7200,
                population_roles={str(n): portfolio.population_role(n) for n in sizes},
                peak_members=max(sizes),
                max_member_responses=50 * sum(c["population"] for c in cells), cells=cells)
    _check_matrix(plan)
    return plan, configs


def plan(design=DEFAULT, *, selected=None, seeds=None):
    """Return a read-only schedule. A three-seed run requires an explicit subset."""
    return _build(design, selected, seeds)[0]


def research_plan(owner, **options):
    """Keep a separate version comparison in the reference model's seeded order."""
    plan, configs = research.build(owner, **options)
    cfg = next(iter(configs.values()))
    if job := cfg.get("supplements", {}).get(owner):
        reference = job["reference"]
        owners = cfg["research"]["owners"]
        source = next(name for name, models in owners.items() if reference in models)
        original, _ = research.build(source)
        order = {(c["bundle"], c["population"]): i for i, c in enumerate(original["cells"])
                 if c["model"] == reference}
        plan["cells"].sort(key=lambda c: order[c["bundle"], c["population"]])
    return plan, configs


def _root(out):
    root = Path(out).expanduser().resolve()
    if root.is_relative_to(run.REPO):
        raise ValueError("Keep pilot outputs outside the repository")
    return root


def _check_root(root, manifest):
    path = root / "plan.json"
    if path.is_symlink() or (path.exists() and _read(path) != manifest):
        raise ValueError("Plan differs from the registered size experiment")
    if not path.exists() and root.exists() and any(root.iterdir()):
        raise ValueError("Use an empty output directory")


@contextmanager
def _registered(root, manifest):
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _check_root(root, manifest)
        if not (root / "plan.json").exists():
            evidence.write_json(root / "plan.json", manifest)
        yield
    finally:
        os.close(fd)


async def run_cell(bind, *, design=DEFAULT, manifest, cell_id, out, pilot_limits=None):
    """Run one cell. bind(model, seed, bundle) returns a fresh make_agent factory."""
    confirm = manifest.get("phase") == "confirmation"
    if manifest.get("schema") == research.SCHEMA:
        expected, configs = research_plan(
            manifest["owner"], terra_fast=manifest["terra_fast"], scale_pilot=manifest.get("scale_pilot", False),
            screen_pilot=manifest["tasks"] if manifest.get("screen_pilot") else None,
            tie_break=manifest.get("tie_break", False), astra_round=manifest.get("astra_round"))
    else:
        expected, configs = _build(design, manifest["populations"] if confirm else None,
                                   manifest["seeds"] if confirm else None)
    if evidence.json_digest(expected) != evidence.json_digest(manifest) or cell_id not in configs:
        raise ValueError("Unregistered or changed size cell")
    root = _root(out)
    folder = root / cell_id
    with _registered(root, expected):
        if folder.exists() or folder.is_symlink():
            raise FileExistsError(folder)
    cfg = configs[cell_id]
    if pilot_limits is not None:
        cfg = dict(cfg, pilot_limits=dict(pilot_limits))
    cell = cfg["size_cell"]
    make_agent = bind(cell["model"], cell["seed"], cell["bundle"])
    return await environment._run(make_agent, cfg, cell["population"], folder)


def validate_inputs(manifest, cell, reg, summary):
    single = manifest.get("schema") == research.SCHEMA
    if (reg.get("size_cell") != {k: cell[k] for k in _TAG}
            or reg.get("population") != cell["population"] or reg.get("interaction_arm") != cell["arm"]
            or not reg.get("external_agent") or reg.get("max_turns_per_agent") != manifest["turns"]
            or reg.get("cohort_seconds") != manifest["seconds"] or summary.get("population") != cell["population"]
            or reg.get("task") != (cell["tasks"][0] if single else "portfolio")
            or reg.get("model_alias") != "external-agent"
            or reg.get("command_timeout_seconds") != (manifest["command_timeout_seconds"] if single else 30)
            or reg.get("response_bash_seconds") != (manifest["response_bash_seconds"] if single else 45)
            or reg["comms"]["mode"] != ("native" if cell["population"] > 1 else "solo")
            or reg["comms"].get("unread_badge") != (cell["population"] > 1)
            or reg["comms"].get("minimal") != (cell["population"] > 1)
            or (single and reg.get("thinking_level") != "high")
            or ((manifest.get("terra_fast") or manifest.get("scale_pilot") or manifest.get("screen_pilot"))
                and reg.get("pilot_limits", {}).get("gateway", {}).get("requested_tier") != "priority")
            or (not single and (list(reg["objective"]["projects"]) != cell["tasks"]
                                or reg["objective"]["settings"]["workers"] != cell["graders"]
                                or _shared_objective(reg["objective"]) != cell["shared_objective_sha256"]))
            or evidence.json_digest(reg["objective"]) != cell["objective_sha256"]
            or any(reg.get(k) != cell[k] for k in ("matrix_sha256", "tools_sha256", "prompt_sha256", "opening_sha256"))):
        raise ValueError(f"Wrong inputs for {cell['id']}")


def _status(root, manifest, cell, images, timings=None, cache_totals=None):
    folder = root / cell["id"]
    if not folder.exists() and not folder.is_symlink():
        return "pending"
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Invalid output path")
    if any((folder / f).is_symlink() for f in ("registration.json", "summary.json")):
        raise ValueError("Redirected size cell metadata")
    if not all((folder / f).is_file() for f in ("registration.json", "summary.json")):
        return "incomplete"
    reg, summary = _read(folder / "registration.json"), _read(folder / "summary.json")
    validate_inputs(manifest, cell, reg, summary)
    public = None if manifest.get("schema") == research.SCHEMA else reg["sandbox"]["public_sha256"]
    images.add((reg["sandbox"]["image_id"], public))
    if len(images) > 1:
        raise ValueError("Mixed sandbox images or public benchmarks")
    if timings is not None:
        overview = pilot_timing.overview(cell, reg, summary)
        est = summary.get("estimated_cost") or pricing.estimate_cohort_cost(reg, summary)
        overview["estimated_cost_usd"] = None if est.get("missing_usage_responses") else est.get("total_usd")
        overview["pricing_model"] = est.get("model")
        if "cot_summary" in summary:
            overview.update(summary["cot_summary"])
        timings[cell["id"]] = overview
    if not summary["complete"]:
        return "incomplete"
    evidence.require_complete_source(folder, summary)
    if cache_totals is not None:
        total = cache_totals.setdefault(cell["model"], {})
        for actor in summary.get("usage", {}).values():
            for k in (
                "responses", "prompt_reports", "prompt_tokens", "cached_tokens", "cache_hit_responses",
                "cache_read_reports", "cache_write_reports", "cache_write_tokens",
            ):
                total[k] = total.get(k, 0) + actor.get(k, 0)
    return "complete"


def _check_max_population(manifest, max_population):
    if max_population is None:
        return
    if type(max_population) is not int or max_population < 1:
        raise ValueError("Expected a positive integer for max_population")
    if not any(n <= max_population for n in manifest["populations"]):
        raise ValueError(f"No populations at or below {max_population}")


def _audit(root, manifest, images, *, max_population=None):
    _check_matrix(manifest)
    _check_max_population(manifest, max_population)
    _check_root(root, manifest)
    groups = dict(complete=[], pending=[], incomplete=[])
    timings = {}
    cache_totals = {}
    by_id = {}
    for cell in manifest["cells"]:
        by_id[cell["id"]] = cell
        groups[_status(root, manifest, cell, images, timings, cache_totals)].append(cell["id"])
    for counts in cache_totals.values():
        counts.update({k: v for k, v in telemetry.performance(counts).items() if k.startswith("cache_")})
    review = {k: row["review"] for k, row in timings.items() if row["review"]}
    by_model_usd: dict[str, float] = {}
    by_pop_usd: dict[str, float] = {}
    total_usd = 0.0
    unpriced_cells: list[str] = []
    for cid, row in timings.items():
        c = by_id[cid]
        usd = row.get("estimated_cost_usd")
        if usd is None:
            unpriced_cells.append(cid)
            continue
        total_usd += usd
        by_model_usd[c["model"]] = round(by_model_usd.get(c["model"], 0.0) + usd, 6)
        pkey = str(c["population"])
        by_pop_usd[pkey] = round(by_pop_usd.get(pkey, 0.0) + usd, 6)
    cost_summary = {
        "total_estimated_usd": round(total_usd, 6),
        "by_model_usd": by_model_usd,
        "by_population_usd": by_pop_usd,
        "priced_cells": len(timings) - len(unpriced_cells),
        "unpriced_cells": unpriced_cells,
    }
    report = dict(**groups, review=review, cost_summary=cost_summary,
                  prompt_cache_by_model=cache_totals, timing=timings)
    if max_population is None:
        return dict(ready=not groups["pending"] and not groups["incomplete"], **report)
    deferred = [cid for cid in groups["pending"] + groups["incomplete"]
                if by_id[cid]["population"] > max_population]
    required_pending = [cid for cid in groups["pending"] if by_id[cid]["population"] <= max_population]
    return dict(ready=not required_pending and not set(groups["incomplete"]).difference(deferred),
                max_population=max_population, deferred=deferred, **report)


_RETRYABLE_REASONS = frozenset({"transient_error", "idle_timeout", "export_error", "incomplete_response"})


def _retryable_summary(folder: Path) -> dict | None:
    summary_path = folder / "summary.json"
    if folder.is_symlink() or not folder.is_dir() or summary_path.is_symlink() or not summary_path.is_file():
        return None
    try:
        summary = _read(summary_path)
    except (OSError, ValueError):
        return None
    if summary.get("complete") is False and summary.get("reason") in _RETRYABLE_REASONS:
        return summary
    return None


def _preserve_attempt(root: Path, cell_id: str) -> Path:
    """Never overwrite partial evidence; archive failed attempt under <cell_id>-attempt-XX."""
    src = root / cell_id
    idx = 1
    while True:
        dest = root / f"{cell_id}-attempt-{idx:02d}"
        if not dest.exists() and not dest.is_symlink():
            src.rename(dest)
            return dest
        idx += 1


def _prior_attempts(root):
    """Count preserved attempts once per resume, including interrupted retries."""
    counts = Counter()
    for path in root.iterdir():
        cell_id, sep, number = path.name.rpartition("-attempt-")
        if sep and number.isdecimal():
            counts[cell_id] += 1
    return counts


def seal_completed(src_root: Path, seal_dir: Path, completed_ids: list[str]) -> dict:
    """Idempotently seal completed pilot cells into immutable .tar.gz archives outside source."""
    src_root, seal_dir = _root(src_root), _root(seal_dir)
    if seal_dir == src_root or seal_dir.is_relative_to(src_root) or src_root.is_relative_to(seal_dir):
        raise ValueError("Keep --seal directory separate from the pilot source directory")
    seal_dir.mkdir(parents=True, exist_ok=True)
    sealed_now, skipped = [], []

    def _seal_one(cid: str) -> tuple[str, bool]:
        arc = seal_dir / f"{cid}.tar.gz"
        man = seal_dir / f"{cid}.archive.json"
        if arc.is_symlink() or man.is_symlink():
            raise ValueError(f"Redirected archive for {cid}")
        if arc.is_file() and man.is_file():
            evidence.verified_archive_digest(arc, require_complete=True)
            # A different pilot can use identical IDs. A valid archive alone
            # does not establish that it contains this source's evidence.
            source = src_root / cid
            files = _read(man)["files"]
            if any(evidence.file_sha256(source / name) != files.get(name)
                   for name in ("registration.json", "summary.json")):
                raise ValueError(f"Existing archive differs from source for {cid}. Use a fresh --seal directory")
            return cid, False
        evidence.archive_cohort(src_root / cid, seal_dir, remove_source=False, require_complete=True)
        return cid, True

    workers = min(8, max(1, len(completed_ids)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for cid, created in pool.map(_seal_one, completed_ids):
            (sealed_now if created else skipped).append(cid)
    return {"seal_dir": str(seal_dir), "sealed": len(sealed_now), "reused": len(skipped)}


def check(manifest, out, *, max_population=None):
    """Audit the registered schedule without importing the caller's agent."""
    return _audit(_root(out), manifest, set(), max_population=max_population)


async def _collect(module, root, manifest, configs, *, max_inflight, rpm, model_limit,
                   parallel, memory_gib, max_active_members=None, max_population=None, max_attempts=3):
    """Hold the output lock until every active team has finished writing."""
    with _registered(root, manifest):
        images = set()
        state = _audit(root, manifest, images, max_population=max_population)
        if state["ready"]:
            return state
        retry = set(state["incomplete"])
        todo = set(state["pending"]) | retry
        pending = [cell for cell in manifest["cells"]
                   if cell["id"] in todo and (max_population is None or cell["population"] <= max_population)]
        used = _prior_attempts(root)
        for cell in pending:
            cid = cell["id"]
            if cid in retry:
                if _retryable_summary(root / cid) is None:
                    raise ValueError(f"Review incomplete cell {cid} before resuming")
                used[cid] += 1
            if used[cid] >= max_attempts:
                raise ValueError(f"Attempt limit reached for {cid}. Review preserved attempts before increasing --max-attempts")
        queue = TeamQueue(pending, configs, parallel=parallel, memory_gib=memory_gib,
                          max_active_members=max_active_members)
        eff_inflight = max_inflight if max_inflight is not None else queue.auto_inflight
        first = configs[pending[0]["id"]]
        image = run.SwarmOrgSandbox.resolve_image(first)
        if images and image != next(iter(images))[0]:
            raise ValueError("Sandbox image changed since the previous run")
        mod = import_module(module)
        factory = getattr(mod, "make_agent", None)
        close_clients = getattr(mod, "close_clients", None)
        if not callable(factory) or inspect.iscoroutinefunction(factory):
            raise ValueError("Define a synchronous make_agent returning an async step function")
        inspect.signature(factory).bind("member", "prompt", {}, model="model", seed=0, bundle=1)
        axonhub = module == "swarmorg.axonhub_agent"
        if supplement := first.get("supplements", {}).get(manifest.get("owner")):
            if image != supplement["image_id"]:
                raise ValueError("Load the original DeepSeek 1017 research image on the collection host")
            if not axonhub or mod.resolve_model_id(supplement["alias"]) != supplement["model_id"]:
                raise ValueError(f"Use swarmorg.axonhub_agent with {supplement['model_id']}")
        if axonhub and manifest.get("schema") == research.SCHEMA and mod.resolve_thinking_level() != "high":
            raise ValueError("Set SWARMORG_THINKING_LEVEL=high for research runs")
        if (manifest.get("terra_fast") or manifest.get("scale_pilot") or manifest.get("screen_pilot")) and (
                not axonhub or mod.resolve_service_tier() != "priority"):
            raise ValueError("The priority diagnostic requires swarmorg.axonhub_agent and SWARMORG_SERVICE_TIER=priority")
        limits = StepLimits(manifest["models"], eff_inflight, rpm, model_limit,
                            client_limit=mod.client_limit(eff_inflight) if axonhub else None)

        launch = environment._run
        if manifest.get("phase") == "independent":
            from swarmorg.independent import Batch
            launch = Batch(manifest, pending, queue, mod, image)

        async def collect(cell):
            caps = dict(limits.settings(cell["model"]), parallel=queue.parallel, pool_mib=queue.pool,
                        reserved_mib=queue.cost[cell["id"]],
                        **({"max_active_members": max_active_members} if max_active_members is not None else {}),
                        **({"max_population": max_population} if max_population is not None else {}))
            if axonhub:
                caps["gateway"] = mod.pilot_profile(cell["model"])
                caps["admission"] = "http_attempt"
                caps["max_cell_attempts"] = max_attempts
            cfg = dict(configs[cell["id"]], pilot_limits=caps)
            folder = root / cell["id"]
            if cell["id"] in retry:
                dest = _preserve_attempt(root, cell["id"])
                retry.remove(cell["id"])
                print(f"Preserved transient incomplete cell {cell['id']} -> {dest.name} for retry", flush=True)
            if folder.exists() or folder.is_symlink():
                raise FileExistsError(folder)
            used[cell["id"]] += 1
            attempt = used[cell["id"]]
            make_agent = mod.bind_chat(limits, cell) if axonhub else limits.bind(factory, cell)
            label = cell["id"] if attempt == 1 else f"{cell['id']} (attempt {attempt}/{max_attempts})"
            print(f"Starting {label}", flush=True)
            await launch(make_agent, cfg, cell["population"], folder, sandbox_budget=queue.sandbox_budget)
            if _status(root, manifest, cell, images) == "complete":
                print(f"Completed {cell['id']}", flush=True)
                return
            retry_summary = _retryable_summary(folder)
            if attempt >= max_attempts or retry_summary is None:
                raise RuntimeError(f"Incomplete cell {cell['id']}. Preserved {folder}")
            dest = _preserve_attempt(root, cell["id"])
            wait_s = max(2.0, float(retry_summary.get("retry_after_seconds") or min(60, 2 ** attempt)))
            print(f"Transient failure on {cell['id']} ({retry_summary.get('reason')}); "
                  f"preserved {dest.name}, retrying after {wait_s:.1f}s", flush=True)
            return wait_s

        try:
            worker = launch.guard(collect) if manifest.get("phase") == "independent" else collect
            await dispatch(queue, worker, limits.delay)
        finally:
            if callable(close_clients) and inspect.iscoroutinefunction(close_clients):
                await close_clients()
        return _audit(root, manifest, images, max_population=max_population)


def main(*, research_mode=False):
    parser = argparse.ArgumentParser(description=research.__doc__ if research_mode else __doc__, allow_abbrev=False)
    if research_mode:
        parser.add_argument("--owner", choices=settings.research_assignments(), required=True)
        pilots = parser.add_argument_group("Separate pilots", "Omit these options for the formal study.")
        pilots.add_argument("--screen-pilot", nargs="+", metavar="TASK", help="Paired N=4/16 task screen")
        pilots.add_argument("--astra-round", choices=("primary", "repeat"), help="Astra-only screening round")
        pilots.add_argument("--tie-break", action="store_true", help="Run the separate Sol confirmation pair")
        pilots.add_argument("--scale-pilot", action="store_true", help="Separate N=16/32 OpenAI priority study")
        pilots.add_argument("--terra-fast", action="store_true", help="Separate Terra-only priority diagnostic")
    else:
        parser.add_argument("--design", type=Path, default=DEFAULT)
        parser.add_argument("--selected", type=int, nargs="+", help="Confirmation sizes only")
        parser.add_argument("--seeds", type=int, nargs="+", help="Three fresh confirmation seeds")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", type=Path, metavar="DIR", help="Validate existing outputs offline")
    mode.add_argument("--execute", action="store_true", help="Collect pending teams")
    host_options(parser)
    parser.add_argument("--max-inflight", type=positive, default=None,
                        help="Shared concurrency ceiling (default: auto for any active team overlap)")
    parser.add_argument("--rpm", type=positive, default=0,
                        help="Starts per rolling minute, per HTTP attempt for AxonHub, per step otherwise")
    parser.add_argument("--model-limit", action="append", default=[], metavar="MODEL=INFLIGHT[,RPM]",
                        help="Extra per-model ceiling, repeat for distinct models")
    parser.add_argument("--max-attempts", type=positive, default=3,
                        help="Maximum attempts per cell across resumes (default 3, preserves earlier attempts)")
    parser.add_argument("--agent", metavar="MODULE", help="Trusted Python module defining make_agent")
    parser.add_argument("--out", type=Path, help="Results directory outside this checkout")
    parser.add_argument("--seal", type=Path, metavar="DIR",
                        help="Seal verified completed cells into immutable .tar.gz archives under DIR")
    parser.add_argument("--allow-paid", action="store_true", help="Acknowledge potential inference charges")
    args = parser.parse_args()
    if args.execute and not (args.allow_paid and args.agent and args.out):
        parser.error("Execution requires --agent MODULE, --out DIR and --allow-paid")
    if args.check and (args.out or args.agent or args.allow_paid):
        parser.error("Use --check DIR without --out, --agent or --allow-paid")
    if args.seal and not (args.check or args.execute):
        parser.error("--seal requires --check DIR or --execute")
    try:
        manifest, configs = (research_plan(args.owner, terra_fast=args.terra_fast,
                                          scale_pilot=args.scale_pilot, screen_pilot=args.screen_pilot,
                                          tie_break=args.tie_break, astra_round=args.astra_round) if research_mode
                             else _build(args.design, args.selected, args.seeds))
        _check_max_population(manifest, args.max_population)
        StepLimits.validate_overrides(manifest["models"], args.max_inflight or max(128, manifest["peak_members"]),
                                      args.rpm, args.model_limit)
        if args.execute:
            report = asyncio.run(_collect(args.agent, _root(args.out), manifest, configs,
                                          max_inflight=args.max_inflight, rpm=args.rpm,
                                          model_limit=args.model_limit,
                                          parallel=args.parallel, memory_gib=args.memory_gib,
                                          max_active_members=args.max_active_members,
                                          max_population=args.max_population,
                                          max_attempts=args.max_attempts))
            if args.seal:
                report = dict(report, archives=seal_completed(args.out, args.seal, report["complete"]))
        elif args.check:
            report = check(manifest, args.check, max_population=args.max_population)
            if args.seal and report["complete"]:
                report = dict(report, archives=seal_completed(args.check, args.seal, report["complete"]))
        else:
            report = manifest
    except (ImportError, OSError, ValueError, TypeError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    if args.check and not report["ready"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
