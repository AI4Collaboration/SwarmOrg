"""Replay the historical paired pilot only. Use swarmorg.task_selection for task selection."""
import argparse
from collections import defaultdict
from fractions import Fraction
from math import isqrt
import json
from pathlib import Path
import tarfile

from swarmorg import analyze, evidence, research, settings
from swarmorg.portfolio_pilot import _root
from swarmorg.progress import JOURNAL
from swarmorg.research_report import _score_archive, finite_display
from swarmorg.scale_report import _budget, by_turn


def relative(a, b, direction):
    """Relative change in the beneficial direction, including negative energies."""
    if not a or not b:
        return None
    x, y = Fraction(a["key"]), Fraction(b["key"])
    if not x:
        return None
    if a["exact"].startswith("sqrt(") or b["exact"].startswith("sqrt("):
        if not (a["exact"] == f"sqrt({x})" and b["exact"] == f"sqrt({y})" and direction == "maximize"):
            raise ValueError("Incompatible score units")
        # Compare amplitudes. Flooring on a grid divisible by 10,000 leaves
        # both >= gate decisions exact, even right on a threshold.
        ratio = y/x
        scale = 10**50
        return Fraction(isqrt(ratio.numerator*scale**2//ratio.denominator), scale)-1
    return (y-x if direction == "maximize" else x-y)/abs(x)


def _pct(value):
    return None if value is None else finite_display(value*100)


def pair(small, large):
    if ((small["population"], large["population"]) != (4, 16)
            or any(small[k] != large[k] for k in
                   ("task", "model", "direction", "seed", "objective", "image", "gateway"))):
        raise ValueError("Unmatched screening pair")
    direction = small["direction"]
    end = relative(small["best"], large["best"], direction)
    late = relative(_budget(large, "responses", 192), large["best"], direction)
    cap = min(small["tokens"], large["tokens"]) if small["tokens"] and large["tokens"] else None
    equal = (relative(*(_budget(r, "tokens", cap) for r in (small, large)), direction)
             if cap else None)
    full = all(r["responses"] == 16*r["population"] for r in (small, large))
    ok = full and end is not None
    win = ok and end >= Fraction(1, 1000)
    late_ok = late is not None and late >= Fraction(1, 10000) and len(large["best_so_far"]) >= 3
    return dict(model=small["model"], full=full, valid=ok, win=win, late_ok=late_ok,
                records=len(large["best_so_far"]), gain_pct=_pct(end), late_pct=_pct(late),
                equal_tokens=cap, equal_pct=_pct(equal), equal_positive=equal is not None and equal > 0,
                gain_fraction=str(end) if end is not None else None)


def decide(task, runs):
    by_key = {(r["model"], r["population"]): r for r in runs}
    models = ["astra", "terra"] + (["sol"] if ("sol", 4) in by_key else [])
    if (len(by_key) != len(runs) or set(by_key) != {(m, n) for m in models for n in (4, 16)}
            or any(r["task"] != task for r in runs)):
        raise ValueError(f"Expected one complete matched set for {task}")
    pairs = [pair(by_key[m, 4], by_key[m, 16]) for m in models]
    split = all(p["valid"] for p in pairs[:2]) and sum(p["win"] for p in pairs[:2]) == 1
    if "sol" in models and not split:
        raise ValueError("Sol is reserved for a split primary decision")
    wins = sum(p["win"] for p in pairs)
    mean = (sum(Fraction(p["gain_fraction"]) for p in pairs)/len(pairs)
            if all(p["valid"] for p in pairs) else None)
    if mean is None:
        decision = "incomplete_budget" if any(not p["full"] for p in pairs) else "missing_score_or_zero_base"
    elif split and len(pairs) == 2:
        decision = "confirm"
    elif wins < 2:
        decision = "insufficient_wins"
    elif mean <= 0:
        decision = "nonpositive_mean"
    elif not any(p["win"] and p["late_ok"] for p in pairs):
        decision = "insufficient_late_growth"
    else:
        decision = "pass"
    return dict(task=task, decision=decision, wins=wins, mean_pct=_pct(mean), pairs=pairs)


def astra_decision(task, runs, primary_seed, repeat_seed):
    """A replication is an independent rollout. The scheduler seeds do not control sampling."""
    lookup = {(r["seed"], r["population"]): r for r in runs}
    seeds = [primary_seed] + ([repeat_seed] if (repeat_seed, 4) in lookup else [])
    if (len(lookup) != len(runs) or set(lookup) != {(s, n) for s in seeds for n in (4, 16)}
            or any(r["task"] != task or r["model"] != "astra" or r["gateway"] != runs[0]["gateway"]
                   or r["image"] != runs[0]["image"] or r["objective"] != runs[0]["objective"] for r in runs)):
        raise ValueError(f"Missing, duplicate or unmatched Astra pair for {task}")
    pairs = [dict(pair(lookup[s, 4], lookup[s, 16]), seed=s) for s in seeds]
    if len(pairs) > 1 and not pairs[0]["win"]:
        raise ValueError("Only first-round winners are eligible to repeat")
    wins = sum(p["win"] for p in pairs)
    mean = (sum(Fraction(p["gain_fraction"]) for p in pairs)/len(pairs)
            if all(p["valid"] for p in pairs) else None)
    if not all(p["full"] for p in pairs):
        result = "incomplete_budget"
    elif mean is None:
        result = "missing_score_or_zero_base"
    elif not pairs[0]["win"]:
        result = "missed_primary"
    elif len(pairs) < 2:
        result = "repeat"
    elif wins < 2:
        result = "missed_repeat"
    elif not any(p["late_ok"] for p in pairs):
        result = "insufficient_late_growth"
    elif task == "navier-stokes-kato-h3" and all(
        abs(Fraction(lookup[s, 16]["best"]["key"])/Fraction(13689,8000)-1) <= Fraction(1,10**12)
        for s in seeds
    ):
        # A post-pilot exclusion, distinct from the numeric uplift gate.
        # The single triad of squared lengths 1,2,5 attains this limit.
        result = "local_plateau"
    else:
        result = "pass"
    return dict(task=task, decision=result, wins=wins, mean_pct=_pct(mean), pairs=pairs)


def _match_prior(plan, expected, expected_digest):
    """Require the original preregistered digest AND identical prompts, tools and objectives.

    The addition of the Astra-only CLI changes the research.py source hash.
    The original digest pins all older matrix hashes, including the cancelled rows.
    """
    if (plan.get("tie_break") or plan["models"] != ["astra", "terra"]
            or evidence.json_digest(plan) != expected_digest):
        raise ValueError("Unverified prior screen plan")
    for current, prior in zip(expected["cells"], plan["cells"], strict=True):
        current["matrix_sha256"] = prior["matrix_sha256"]


def astra_report(roots, prior_plan_sha256=None, pinned_plans=None):
    if pinned_plans is not None and (not isinstance(pinned_plans, list) or len(roots) != len(pinned_plans)):
        raise ValueError("Provide a plan digest for every batch, in order")
    tasks, runs, groups, plans, inputs = [], [], defaultdict(list), [], {}
    study = settings.load_config()["research"]
    for index, root in enumerate(roots):
        previous = prior_plan_sha256 if index == 0 else None
        pin = pinned_plans[index] if pinned_plans is not None else None
        if pinned_plans is not None and not pin:
            raise ValueError("Missing pinned plan digest")
        plan, rows = read_batch(root, prior_plan_sha256=previous, display_pin=pin)
        if not previous and not plan.get("astra_round"):
            raise ValueError("Expected an Astra screening round")
        plans.append(evidence.json_digest(plan))
        if plan.get("astra_round") != "repeat":
            tasks.extend(plan["tasks"])
        for cell in plan["cells"]:
            key = cell["tasks"][0], cell["population"]
            sig = tuple(cell[k] for k in ("opening_sha256", "tools_sha256", "prompt_sha256", "objective_sha256"))
            if inputs.setdefault(key, sig) != sig:
                raise ValueError("Input changed across repetitions")
        for row in rows:
            groups[row["task"]].append(row)
        runs.extend(rows)
    if not tasks or set(groups) != set(tasks) or len(tasks) != len(set(tasks)):
        raise ValueError("Missing or repeated primary tasks")
    if len({(r["image"], r["gateway"]["endpoint_sha256"], r["gateway"]["deployment"]) for r in runs}) != 1:
        raise ValueError("Changed sandbox, gateway or deployment")
    results = [astra_decision(t, groups[t], study["seed"], study["screen_pilot"]["astra_repeat_seed"])
               for t in tasks]
    return dict(schema="swarmorg-astra-screen-v1", plan_sha256=plans, runs=runs, decisions=results)


def read_batch(root, *, prior_plan_sha256=None, display_pin=None):
    plan = json.loads((root/"raw/plan.json").read_bytes())
    expected_plan, _ = research.build("ayush", screen_pilot=plan["tasks"], tie_break=plan["tie_break"],
                                      astra_round=plan.get("astra_round"))
    if prior_plan_sha256:
        _match_prior(plan, expected_plan, prior_plan_sha256)
    if display_pin is not None:
        # A display-only checker revision changes both the file embedded in the
        # opening and the source hash. Use the enrolled hashes only on an
        # explicit match of the entire prior plan, including every cell.
        if evidence.json_digest(plan) != display_pin:
            raise ValueError("Wrong enrollment digest")
        for old, new in zip(plan["cells"], expected_plan["cells"], strict=True):
            for key in ("matrix_sha256", "opening_sha256"):
                new[key] = old[key]
    if plan != expected_plan:
        raise ValueError(f"Changed pilot plan in {root}")
    expected = {c["id"]: (plan, c) for c in plan["cells"]
                if not prior_plan_sha256 or c["model"] == "astra"}
    runs = []
    for path in evidence.archive_targets(root/"sealed"):
        r = _score_archive(path, expected)
        if r["gateway"].get("requested_tier") != "priority":
            raise ValueError(f"Missing priority request for {r['id']}")
        with tarfile.open(path, "r|gz") as archive:
            member = next(m for m in archive if m.name.lstrip("./") == JOURNAL)
            r.update(by_turn(r, archive.extractfile(member), plan["turns"]))
        audit = analyze.analyze_cohort(path, include_scores=False, audit_turns=True)["turn_budget"]
        delivery = audit.get("message_delivery")
        if delivery is None or delivery["truncated"] or sum(a["turns"] for a in audit["agents"].values()) != r["responses"]:
            raise ValueError(f"Missing or damaged turn evidence for {r['id']}")
        r.update(delivery=delivery, communication=audit["communication"])
        runs.append(r)
    if expected:
        raise ValueError(f"Missing {len(expected)} registered runs in {root}")
    return plan, runs


def report(roots):
    groups, runs, tasks, plans, openings = defaultdict(list), [], [], [], {}
    for root in roots:
        plan, rows = read_batch(root)
        if plan.get("astra_round"):
            raise ValueError("Use --astra for Astra-only pairs")
        plans.append(evidence.json_digest(plan))
        for cell in plan["cells"]:
            key = cell["tasks"][0], cell["population"]
            inputs = tuple(cell[k] for k in ("opening_sha256", "prompt_sha256", "tools_sha256", "objective_sha256"))
            if openings.setdefault(key, inputs) != inputs:
                raise ValueError("Changed inputs across model pairs")
        if not plan["tie_break"]:
            tasks.extend(plan["tasks"])
        for r in rows:
            groups[r["task"]].append(r)
        runs.extend(rows)
    if not tasks or set(groups) != set(tasks) or len(tasks) != len(set(tasks)):
        raise ValueError("Missing or repeated primary batch")
    if len({(r["image"], r["gateway"]["endpoint_sha256"]) for r in runs}) != 1:
        raise ValueError("Inconsistent image or gateway")
    return dict(schema="swarmorg-screen-v1", plan_sha256=plans, runs=runs,
                decisions=[decide(t, groups[t]) for t in tasks])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", type=Path, nargs="+", help="Batch directories containing raw/plan.json and sealed/")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--astra", action="store_true", help="Audit two independent Astra rounds")
    parser.add_argument("--pinned-plans", type=Path,
                        help="JSON list of enrolled plan digests for replay across the float display fix")
    parser.add_argument("--prior-plan-sha256", help="Pinned digest of a first batch interrupted after Astra finished")
    args = parser.parse_args()
    if (args.prior_plan_sha256 or args.pinned_plans) and not args.astra:
        parser.error("Screen enrollment pins require --astra")
    try:
        out = evidence.report_path(_root(args.out))
        if out.exists():
            raise FileExistsError(f"Use a fresh path to preserve earlier results: {out}")
        if not out.parent.is_dir():
            raise FileNotFoundError(f"Missing output directory: {out.parent}")
        roots = [_root(r) for r in args.batches]
        pins = json.loads(args.pinned_plans.read_bytes()) if args.pinned_plans else None
        result = astra_report(roots, args.prior_plan_sha256, pins) if args.astra else report(roots)
        evidence.write_json(out, result)
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.error(str(exc))
    for row in result["decisions"]:
        print(row["task"], row["decision"], row["wins"], row["mean_pct"])


if __name__ == "__main__":
    main()
