"""Matched portfolio sizes for caller-supplied agents. The CLI only previews or checks."""
import argparse
import fcntl
from itertools import product
import json
import os
from pathlib import Path
import random
import re

from swarmorg import environment, evidence, portfolio_study, run
from swarmorg.scoring import unique_fields

_TAG = ("id", "phase", "model", "seed", "bundle", "population", "arm", "tasks")


def _read(path):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique_fields)


def _distinct(values, valid, name):
    if (not isinstance(values, list) or not values or not all(valid(v) for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"Expected distinct valid {name}")
    return values


def _seed(value):
    return type(value) is int and 0 <= value < 2**32


def _design(path, selected, seeds):
    spec = _read(path)
    if not isinstance(spec, dict) or set(spec) != {
        "config", "bundles", "models", "populations", "pilot_seed"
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
    portfolio_study._check_bundles(bundles)
    return phase, config, bundles, models, sizes, seeds


def _inputs(cfg, n):
    p = cfg["portfolio"]
    if (cfg["max_turns_per_agent"] != 50 or cfg["cohort_seconds"] != 7200 or cfg["cohort_idle_seconds"] != 600
            or cfg["command_timeout_seconds"] != 30 or cfg.get("response_bash_seconds") != 45
            or p["freeze_on_acceptance"] or p["targets"] or p["release_seconds"] or p.get("async_shell")
            or p.get("history_event", "off") != "off" or p.get("history_trigger", "own_result") != "own_result"
            or p["workers"] != 2 or p.get("dev_case_workers") != 2 or not p.get("separate_local_checks")
            or p["delivery_delay_seconds"] != 5 or p["max_pending_per_member"] != 2):
        raise ValueError("Use the unlocked minimal T50 portfolio environment")
    inputs = portfolio_study.materials(cfg, n)
    return dict(opening_sha256=inputs["opening_sha256"], prompt_sha256=evidence.json_digest(inputs["prompts"]),
                tools_sha256=evidence.json_digest(run.cohort_tools(cfg)), objective_sha256=evidence.json_digest(inputs["objective"]))


def _check_matrix(manifest):
    """Reconstruct the full product independently of launch order."""
    portfolio_study._check_bundles(manifest["bundles"])
    expected = set(product(manifest["seeds"], manifest["models"], range(1, len(manifest["bundles"]) + 1),
                           manifest["populations"]))
    seen, objectives, openings = set(), {}, {}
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
        if (objectives.setdefault(b, cell["objective_sha256"]) != cell["objective_sha256"]
                or openings.setdefault((s, b, n, arm), opening) != opening):
            raise ValueError("Unmatched objectives or agent inputs")
    if expected:
        raise ValueError("Missing size cells")


def _build(design, selected=None, seeds=None):
    phase, config, bundles, models, sizes, seeds = _design(Path(design), selected, seeds)
    # Within a block only N varies. Solo has no peer resources.
    # Rotate the launch order across model/bundle pairs, never the tasks across N.
    cells, configs, cache = [], {}, {}
    for repeat, seed in enumerate(seeds):
        rotation = sizes.copy()
        random.Random(seed).shuffle(rotation)
        for bundle, tasks in enumerate(bundles, 1):
            tasks = tasks[repeat:] + tasks[:repeat]
            for m, model in enumerate(models):
                offset = (m * len(bundles) + bundle - 1) % len(sizes)
                for n in rotation[offset:] + rotation[:offset]:
                    key = (repeat, bundle, n)
                    if key not in cache:
                        cfg = environment._config(tasks, config, n)
                        cache[key] = cfg, _inputs(cfg, n)
                    cfg, inputs = cache[key]
                    arm = cfg["interaction_arm"]
                    name = f"{phase}-s{seed}-p{bundle:02d}-{model}-n{n}-{arm}"
                    tag = dict(id=name, phase=phase, model=model, seed=seed, bundle=bundle,
                               population=n, arm=arm, tasks=tasks.copy())
                    c = dict(cfg, size_cell=tag)
                    configs[name] = c
                    cells.append(dict(**tag, **inputs, matrix_sha256=run._matrix_digest(c)))
    plan = dict(schema="swarmorg-size-v1", phase=phase, populations=sizes, models=models,
                seeds=seeds, bundles=bundles, turns=50, seconds=7200,
                peak_members=max(sizes),
                max_member_responses=50 * sum(c["population"] for c in cells), cells=cells)
    _check_matrix(plan)
    return plan, configs


def plan(design, *, selected=None, seeds=None):
    """Return a read-only schedule. A three-seed run requires an explicit subset."""
    return _build(design, selected, seeds)[0]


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


async def run_cell(bind, *, design, manifest, cell_id, out):
    """Run one cell. bind(model, seed, bundle) returns a fresh make_agent factory."""
    confirm = manifest.get("phase") == "confirmation"
    expected, configs = _build(design, manifest["populations"] if confirm else None,
                               manifest["seeds"] if confirm else None)
    if evidence.json_digest(expected) != evidence.json_digest(manifest) or cell_id not in configs:
        raise ValueError("Unregistered or changed size cell")
    root = _root(out)
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _check_root(root, expected)
        folder = root / cell_id
        if folder.exists() or folder.is_symlink():
            raise FileExistsError(folder)
        if not (root / "plan.json").exists():
            evidence.write_json(root / "plan.json", expected)
    finally:
        os.close(fd)
    cfg = configs[cell_id]
    cell = cfg["size_cell"]
    make_agent = bind(cell["model"], cell["seed"], cell["bundle"])
    return await environment._run(make_agent, cfg, cell["population"], folder)


def check(manifest, out):
    """Keep partial, mislabelled and missing cells separate from complete matched blocks."""
    root = _root(out)
    _check_matrix(manifest)
    _check_root(root, manifest)
    pending, complete, incomplete, images = [], [], [], set()
    for cell in manifest["cells"]:
        folder = root / cell["id"]
        if not folder.exists() and not folder.is_symlink():
            pending.append(cell["id"])
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("Invalid output path")
        if any((folder / f).is_symlink() for f in ("registration.json", "summary.json")):
            raise ValueError("Redirected size cell metadata")
        if not all((folder / f).is_file() for f in ("registration.json", "summary.json")):
            incomplete.append(cell["id"])
            continue
        reg, summary = _read(folder / "registration.json"), _read(folder / "summary.json")
        if (reg.get("size_cell") != {k: cell[k] for k in _TAG}
                or reg.get("population") != cell["population"] or reg.get("interaction_arm") != cell["arm"]
                or not reg.get("external_agent") or reg.get("max_turns_per_agent") != manifest["turns"]
                or reg.get("cohort_seconds") != manifest["seconds"] or summary.get("population") != cell["population"]
                or reg.get("task") != "portfolio" or reg.get("model_alias") != "external-agent"
                or reg.get("command_timeout_seconds") != 30 or reg.get("response_bash_seconds") != 45
                or reg["comms"]["mode"] != ("native" if cell["population"] > 1 else "solo")
                or reg["comms"].get("unread_badge") != (cell["population"] > 1)
                or reg["comms"].get("minimal") != (cell["population"] > 1)
                or list(reg["objective"]["projects"]) != cell["tasks"]
                or evidence.json_digest(reg["objective"]) != cell["objective_sha256"]
                or any(reg.get(k) != cell[k] for k in ("matrix_sha256", "tools_sha256", "prompt_sha256", "opening_sha256"))):
            raise ValueError(f"Wrong inputs for {cell['id']}")
        images.add((reg["sandbox"]["image_id"], reg["sandbox"]["public_sha256"]))
        if len(images) > 1:
            raise ValueError("Mixed sandbox images or public benchmarks")
        if not summary["complete"]:
            incomplete.append(cell["id"])
            continue
        evidence.require_complete_source(folder, summary)
        complete.append(cell["id"])
    return dict(ready=not pending and not incomplete, complete=complete, pending=pending, incomplete=incomplete)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--design", type=Path, default=Path("examples/size-pilot.json"))
    parser.add_argument("--selected", type=int, nargs="+")
    parser.add_argument("--seeds", type=int, nargs="+")
    parser.add_argument("--check", type=Path)
    args = parser.parse_args()
    manifest = plan(args.design, selected=args.selected, seeds=args.seeds)
    report = check(manifest, args.check) if args.check else manifest
    print(json.dumps(report, indent=2))
    if args.check and not report["ready"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
