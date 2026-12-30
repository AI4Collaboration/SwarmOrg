"""Audit the registered continuous-objective screen from sealed, matched runs."""
import argparse
from collections import defaultdict
from fractions import Fraction
import json
from pathlib import Path
import tarfile

from swarmorg import analyze, evidence, research
from swarmorg.portfolio_pilot import _root
from swarmorg.progress import JOURNAL
from swarmorg.research_report import _score_archive
from swarmorg.scale_report import _budget, by_turn


def relative(a, b, direction):
    """Relative change in the beneficial direction, including negative energies."""
    if not a or not b:
        return None
    if a["exact"].startswith("sqrt(") or b["exact"].startswith("sqrt("):
        raise ValueError("This screen compares rational certificates only")
    x, y = Fraction(a["key"]), Fraction(b["key"])
    if not x:
        return None
    return (y-x if direction == "maximize" else x-y)/abs(x)


def _pct(value):
    return None if value is None else float(value*100)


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


def read_batch(root):
    plan = json.loads((root/"raw/plan.json").read_bytes())
    expected_plan, _ = research.build("ayush", screen_pilot=plan["tasks"], tie_break=plan["tie_break"])
    if plan != expected_plan:
        raise ValueError(f"Changed pilot plan in {root}")
    expected = {c["id"]: (plan, c) for c in plan["cells"]}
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
    args = parser.parse_args()
    try:
        out = _root(args.out)
        if out.exists():
            raise FileExistsError(f"Use a fresh path to preserve earlier results: {out}")
        result = report([_root(r) for r in args.batches])
        evidence.write_json(out, result)
    except (OSError, ValueError, tarfile.TarError) as exc:
        parser.error(str(exc))
    for row in result["decisions"]:
        print(row["task"], row["decision"], row["wins"], row["mean_pct"])


if __name__ == "__main__":
    main()
