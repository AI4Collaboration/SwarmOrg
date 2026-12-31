"""Compare verified progress curves across swarm sizes and against single-agent baselines."""
import argparse
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
from statistics import median
import tarfile

from swarmorg import evidence, portfolio, settings
from swarmorg.portfolio_pilot import _root, research_plan, validate_inputs
from swarmorg.progress import JOURNAL, score_progress
from swarmorg.task_selection import score_ratio


def _score_archive(path, expected):
    digest = evidence.verified_archive_digest(path, require_complete=True)
    reg = summary = None
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            name = member.name.lstrip("./")
            if name == "registration.json":
                reg = json.load(archive.extractfile(member))
            elif name == "summary.json":
                summary = json.load(archive.extractfile(member))
            elif name == JOURNAL:
                if not reg or not summary or not summary.get("complete"):
                    raise ValueError(f"Missing completed research registration in {path}")
                cid = reg.get("size_cell", {}).get("id")
                if cid not in expected:
                    raise ValueError(f"Unregistered or duplicate research run in {path}")
                plan, cell = expected.pop(cid)
                validate_inputs(plan, cell, reg, summary)
                gateway = reg.get("pilot_limits", {}).get("gateway", {})
                served = summary.get("adapter_models", {})
                total = sum(r["responses"] for r in summary["usage"].values())
                if (gateway.get("thinking_level") != "high" or not served
                        or not set(served).issubset(gateway["response_ids"]) or sum(served.values()) != total):
                    raise ValueError(f"Missing matching high-effort gateway evidence for {cid}")
                p = score_progress(archive.extractfile(member))
                if (p["task"] != reg["task"] or p.get("objective") != reg["objective"]
                        or p["responses"] != total
                        or p["tokens"] not in (None, sum(r["tokens"] for r in summary["usage"].values()))):
                    raise ValueError(f"Inconsistent journal for {cid}")
                return dict(id=cid, model=cell["model"], seed=cell["seed"], population=cell["population"],
                            population_role=portfolio.population_role(cell["population"]),
                            archive_sha256=digest, image=reg["sandbox"]["image_id"], gateway=gateway,
                            elapsed_seconds=summary["elapsed_seconds"], **p)
    raise ValueError(f"Missing journal in {path}")


def finite_display(value):
    try:
        return float(value)
    except OverflowError:
        return None


def gain(base, result, direction):
    """Compare exact keys. Rationalize the square-root difference to retain small gains."""
    a, b = Fraction(base["key"]), Fraction(result["key"])
    delta = b - a if direction == "maximize" else a - b
    diff = finite_display(delta)
    pct = finite_display(100*delta/abs(a)) if a else None
    if delta and base["exact"].startswith("sqrt("):
        denom = (base["value"] + result["value"]) if (base["value"] is not None and result["value"] is not None) else 0.0
        if diff is None or not denom:
            diff = pct = None
        else:
            diff /= denom
            pct = 100 * diff / abs(base["value"]) if base["value"] else None
    ratio = score_ratio(a, b, direction, squared=base["exact"].startswith("sqrt("))
    return dict(baseline=base["exact"], swarm=result["exact"], gain=diff,
                uplift_pct=pct, ratio=finite_display(ratio) if ratio is not None else None,
                outcome="win" if delta > 0 else "loss" if delta < 0 else "tie")


def compare(smaller, larger, budget=None):
    """Match this pair directly, even when a third size has no usable result."""
    if smaller is None or larger is None:
        return {"outcome": "missing_run"}
    if (any(smaller[k] != larger[k] for k in ("model", "seed", "task", "objective", "gateway", "image"))
            or not 1 <= smaller["population"] < larger["population"]):
        raise ValueError("Unmatched runs or invalid size order")
    solo = smaller["population"] == 1
    info = {}
    if budget:
        if smaller[budget] is None or larger[budget] is None:
            return {"outcome": "missing_usage"}
        cap = min(smaller[budget], larger[budget])
        info[budget] = cap

    def eligible(event):
        return not budget or event[budget] <= cap

    left, right = (next((e for e in reversed(row["best_so_far"]) if eligible(e)), None)
                   for row in (smaller, larger))
    if left is None or right is None:
        one_sided = ("baseline_only", "swarm_only") if solo else ("smaller_only", "larger_only")
        status = one_sided[0] if left else one_sided[1] if right else "neither_verified"
        return dict(info, outcome=status)
    info.update(gain(left, right, larger["direction"]))
    if not solo:
        info["smaller"] = info.pop("baseline")
        info["larger"] = info.pop("swarm")
    return info


def trajectory(run, axis="tokens"):
    """Separate late entry, no further search and repeated attempts without gain."""
    total = run[axis]
    if total is None:
        return {"status": "missing_usage"}
    curve = run["best_so_far"]
    if not curve:
        return {"status": "no_verified_result"}
    checkpoints = {}
    for pct in (25, 50, 75):
        end = total * pct // 100
        before = next((e for e in reversed(curve) if e[axis] <= end), None)
        later = sum(e["status"] == "computed" and e[axis] > end for e in run["candidates"])
        row = dict(limit=end, later_verified=later, later_records=sum(e[axis] > end for e in curve))
        if before is None:
            row["status"] = "no_result_yet"
        else:
            change = gain(before, curve[-1], run["direction"])
            row.update(status="compared" if later else "no_later_verified_attempt",
                       at_cut=before["exact"], gain=change["gain"], uplift_pct=change["uplift_pct"])
        checkpoints[pct] = row
    return dict(status="verified", first=curve[0][axis], last_record=curve[-1][axis], checkpoints=checkpoints)


def sensitivity(plans, runs, pairs):
    """Surface flat results and failed entry separately without removing either from comparisons."""
    out = {}
    for task in plans[0]["tasks"]:
        group = [r for r in runs.values() if r["task"] == task]
        verified = [r for r in group if r["best"] is not None]
        spreads, swarm_spreads = {}, {}
        spans, swarm_spans = {}, {}
        ties, swarm_ties = [], []
        for plan in plans:
            for model in plan["models"]:
                endpoint = {r["population"]: r["best"] for r in verified if r["model"] == model}
                for target, span, tied, sizes in (
                    (spreads, spans, ties, plan["populations"]),
                    (swarm_spreads, swarm_spans, swarm_ties, [n for n in plan["populations"] if n > 1]),
                ):
                    if len(sizes) < 2 or not set(sizes) <= endpoint.keys():
                        continue
                    scores = sorted((endpoint[n] for n in sizes), key=lambda r: Fraction(r["key"]))
                    change = gain(scores[-1], scores[0], "minimize")
                    target[model] = 0 if change["outcome"] == "tie" else change["uplift_pct"]
                    span[model] = change["gain"]
                    if change["outcome"] == "tie":
                        tied.append(model)
        out[task] = dict(completed=len(group), verified=len(verified),
                         no_verified_result=len(group) - len(verified),
                         tied_models=ties, tied_swarm_models=swarm_ties,
                         spread_by_model=spans, swarm_spread_by_model=swarm_spans,
                         swarm_spread_pct_by_model=swarm_spreads,
                         flat_swarm_models=[m for m, spread in swarm_spreads.items() if spread is not None and spread <= 0.1],
                         distinct_scores=len({r["best"]["key"] for r in verified}),
                         improved_after_first=sum(len(r["best_so_far"]) > 1 for r in verified),
                         full_outcomes=dict(Counter(p["full"]["outcome"] for p in pairs if p["task"] == task)),
                         spread_pct_by_model=spreads,
                         flat_models=[m for m, spread in spreads.items() if spread is not None and spread <= 0.1])
    return out


def report(root, owner, *, terra_fast=False):
    """Keep denominators even for missing runs, invalid submissions and valid zero baselines."""
    plans = [research_plan(name, terra_fast=terra_fast)[0]
             for name in (("ayush", "rishit") if owner == "all" else (owner,))]
    expected = {cell["id"]: (plan, cell) for plan in plans for cell in plan["cells"]}
    runs = {}
    for path in evidence.archive_targets(root):
        row = _score_archive(path, expected)
        runs[row["model"], row["task"], row["seed"], row["population"]] = row
    if not runs:
        raise ValueError(f"No sealed research runs under {root}")
    pairs, size_pairs = [], []
    modes = {"full": None, "matched_responses": "responses", "matched_tokens": "tokens",
             "matched_elapsed_ms": "elapsed_ms"}
    for plan in plans:
        for cell in plan["cells"]:
            n = cell["population"]
            if n == 1:
                continue
            key = cell["model"], cell["tasks"][0], cell["seed"]
            for m in plan["populations"]:
                if m >= n:
                    continue
                smaller, larger = runs.get((*key, m)), runs.get((*key, n))
                results = {label: compare(smaller, larger, budget) for label, budget in modes.items()}
                row = dict(model=key[0], task=key[1], seed=key[2], population=n, **results)
                if m == 1:
                    pairs.append(row)
                else:
                    size_pairs.append(dict(row, smaller_population=m))

    def summarize(rows):
        summary = {}
        for label in modes:
            group = [p[label] for p in rows]
            values = [p["uplift_pct"] for p in group if p.get("uplift_pct") is not None]
            ratios = [p["ratio"] for p in group if p.get("ratio") is not None]
            summary[label] = dict(expected=len(group), outcomes=dict(Counter(p["outcome"] for p in group)),
                                  relative_pairs=len(values), median_uplift_pct=median(values) if values else None,
                                  ratio_pairs=len(ratios), median_ratio=median(ratios) if ratios else None)
        return summary

    sizes = [n for n in plans[0]["populations"] if n > 1]
    by_size = {n: summarize([p for p in pairs if p["population"] == n]) for n in sizes}
    by_size_pair = {f"{n}/{m}": summarize([p for p in size_pairs if p["smaller_population"] == m
                                         and p["population"] == n]) for m in sizes for n in sizes if m < n}
    for row in runs.values():
        row["progress_by_budget"] = {axis: trajectory(row, axis) for axis in ("tokens", "responses", "elapsed_ms")}
    diagnostics = sensitivity(plans, runs, pairs)
    return dict(schema="swarmorg-research-report-v1", owner=owner, terra_fast=terra_fast,
                complete_runs=len(runs),
                missing_runs=sorted(expected), task_diagnostics=diagnostics, ready=not expected,
                by_size=by_size, pairs=pairs, by_size_pair=by_size_pair, size_pairs=size_pairs,
                runs=list(runs.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sealed", type=Path)
    parser.add_argument("--owner", choices=(*settings.research_assignments(), "all"), required=True)
    parser.add_argument("--terra-fast", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        out = evidence.report_path(_root(args.out))
        if out.exists():
            raise FileExistsError(f"Use a fresh report path to keep earlier results: {out}")
        if not out.parent.is_dir():
            raise FileNotFoundError(f"Missing output directory: {out.parent}")
        results = report(_root(args.sealed), args.owner, terra_fast=args.terra_fast)
        evidence.write_json(out, results)
    except (ValueError, OSError, tarfile.TarError) as exc:
        parser.error(str(exc))
    fields = ("ready", "complete_runs", "task_diagnostics", "by_size_pair", "by_size")
    print(json.dumps({k: results[k] for k in fields}, indent=2))


if __name__ == "__main__":
    main()
