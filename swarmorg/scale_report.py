"""Compare sealed OpenAI scale-pilot runs, including evidence at shorter budgets."""
import argparse
from collections import Counter
from fractions import Fraction
from itertools import accumulate
import json
from pathlib import Path
import tarfile

from swarmorg import evidence, research
from swarmorg.portfolio_pilot import _root
from swarmorg.progress import JOURNAL
from swarmorg.research_report import _score_archive, gain


SIZES = (16, 32)


def _best(events, direction):
    choose = max if direction == "maximize" else min
    return choose(events, key=lambda e: Fraction(e["key"]), default=None)


def _verified(run):
    return (e for e in run["candidates"] if e["status"] == "computed")


def _budget(run, axis, limit):
    return next((e for e in reversed(run["best_so_far"]) if e[axis] <= limit), None)


def _short(event):
    if event:
        return {k: event[k] for k in ("key", "exact", "value", "actor", "turn", "candidate_sha256") if k in event}


def _event_key(event):
    if "key" in event:
        return Fraction(event["key"])
    exact = event["exact"]
    if exact.startswith("sqrt(") and exact.endswith(")"):
        return Fraction(exact[5:-1])
    return Fraction(exact)


def _change(left, right, direction):
    if not left or not right:
        state = "smaller_only" if left else "larger_only" if right else "neither_verified"
        return dict(outcome=state)
    result = gain(left, right, direction)
    if direction == "minimize":
        delta = Fraction(left["key"]) - Fraction(right["key"])
        for bps in (1, 10):
            result[f"gain_at_least_{bps}bp"] = delta * 10000 >= bps * Fraction(left["key"])
    return result


def by_turn(run, journal, turns):
    """Include copies first seen at a later author turn. Never read model text."""
    lookup = {e["candidate_sha256"]: e for e in _verified(run)}
    versions, counts = [], Counter()
    author_tokens, group_tokens = Counter(), Counter()
    responses = 0
    usage_missing = False
    for line in journal:
        row = json.loads(line)
        if "response_tokens" in row:
            counts[row["actor"]] += 1
            usage_missing |= row["response_tokens"] is None
            author_tokens[row["turn"]] += row["response_tokens"] or 0
            group_tokens[responses // run["population"] + 1] += row["response_tokens"] or 0
            responses += 1
        elif (event := lookup.get(row.get("candidate_sha256"))) is not None:
            versions.append(dict(event, actor=row["actor"], turn=row["turn"]))
    if responses != run["responses"] or max(counts.values(), default=0) > turns:
        raise ValueError("Inconsistent response count or turn cap")
    histogram = Counter(counts.values())
    if len(counts) < run["population"]:
        histogram[0] = run["population"] - len(counts)

    def usage(bucket):
        if not usage_missing:
            return list(accumulate(bucket[t] for t in range(1, turns + 1)))

    return dict(author_tokens=usage(author_tokens), group_tokens=usage(group_tokens),
                turn_histogram=dict(sorted(histogram.items())), verified_authors=len({v["actor"] for v in versions}),
                author_prefix=[dict(turn=t, best=_short(_best((e for e in versions if e["turn"] <= t),
                                                             run["direction"])))
                               for t in range(1, turns + 1)])


def prefixes(run, turns):
    """Host order. A budget of Nt is a group response count, not a lockstep round."""
    result = []
    for t in range(1, turns + 1):
        cap = t * run["population"]
        early = _budget(run, "responses", cap)
        late = [e for e in _verified(run) if e["responses"] > cap]
        records = sum(e["responses"] > cap for e in run["best_so_far"])
        state = ("first_later" if run["best"] else "no_verified_result") if not early else (
            "improved" if records else "continued_flat" if late else "no_later_verified_candidate")
        result.append(dict(turn=t, cap=cap, reached=run["responses"] >= cap, best=_short(early),
                           later_verified=len(late), later_records=records, status=state,
                           remaining=gain(early, run["best"], run["direction"]) if early else None))
    return result


def _compare_sizes(group, smaller, larger, direction):
    left = _best((group[n]["best"] for n in smaller if group[n]["best"]), direction)
    run = group[larger]
    row = dict(smaller=list(smaller), larger=larger, full=_change(left, run["best"], direction))
    if left:
        def beats(event):
            return gain(left, event, direction)["outcome"] == "win"

        better = [e for e in _verified(run) if beats(e)]
        records = [e for e in run["best_so_far"] if beats(e)]
        row.update(better_candidates=len(better), better_bounds=len({e["key"] for e in better}),
                   better_records=len(records), better_record_authors=len({e["actor"] for e in records}),
                   first_better=records[0] if records else None)
    for axis in ("tokens", "responses", "elapsed_ms", "two_hours"):
        key = "elapsed_ms" if axis == "two_hours" else axis
        if any(group[n][key] is None for n in (*smaller, larger)):
            row[axis] = dict(outcome="missing_usage")
            continue
        cap = 7_200_000 if axis == "two_hours" else min(group[n][key] for n in (*smaller, larger))
        baseline = _best(filter(None, (_budget(group[n], key, cap) for n in smaller)), direction)
        row[axis] = dict(cap=cap, **_change(baseline, _budget(run, key, cap), direction))
    return row


def block(runs):
    group = {r["population"]: r for r in runs}
    if len(runs) != len(SIZES) or set(group) != set(SIZES):
        raise ValueError("Need one matched run for each of N=16, 32")
    first = group[SIZES[0]]
    keys = ("image", "gateway", "model", "seed", "objective", "task")
    if any(r[k] != first[k] for r in runs for k in keys):
        raise ValueError("Need one matched run for each of N=16, 32")
    comparisons = [_compare_sizes(group, SIZES[:-1], SIZES[-1], first["direction"])]
    caps = {}
    for axis in ("tokens", "responses", "elapsed_ms"):
        if all(r[axis] is not None for r in runs):
            limit = min(r[axis] for r in runs)
            caps[axis] = dict(cap=limit, results={n: _short(_budget(r, axis, limit)) for n, r in group.items()})
    return dict(model=first["model"], task=first["task"], seed=first["seed"], comparisons=comparisons,
                common=caps)


def _ranking(values, direction):
    """Keep all ties. A missing construction never counts as a last-place score."""
    if not all(values):
        return None
    keys = [_event_key(v) for v in values]
    return tuple(tuple(n for n, value in zip(SIZES, keys) if value == key)
                 for key in sorted(set(keys), reverse=direction == "maximize"))


def turn_sensitivity(runs, turns):
    """Compare winners and all ranks at shorter prefixes with final results."""
    groups = {}
    for r in runs:
        groups.setdefault((r["model"], r["task"], r["seed"]), {})[r["population"]] = r
    results = []
    for axis, metric in (("response_prefix", "group_tokens"), ("author_prefix", "author_tokens")):
        for i in range(turns):
            counts = Counter()
            tokens = 0
            for group in groups.values():
                direction = group[SIZES[0]]["direction"]
                before, final = [], []
                for n in SIZES:
                    run = group[n]
                    prefix = run[axis][i]["best"]
                    before.append(prefix)
                    final.append(run["best"])
                    if prefix is not None and _event_key(prefix) == _event_key(run["best"]):
                        counts["at_final"] += 1
                    if run[metric] is None:
                        tokens = None
                    elif tokens is not None:
                        tokens += run[metric][i]
                a, b = _ranking(before, direction), _ranking(final, direction)
                if a and b:
                    counts["rankable"] += 1
                    counts["same_winners"] += a[0] == b[0]
                    counts["same_ranking"] += a == b
            results.append(dict(axis=axis, turn=i+1, tokens=tokens, runs=len(runs), groups=len(groups),
                                **{k: counts[k] for k in ("rankable", "same_winners", "same_ranking", "at_final")}))
    return results


def schur_reference(runs):
    """Place a reproducible elementary construction beside the measured scores."""
    from swarmorg.research_scoring import parse_candidate

    colors = ""
    for color in "0123456":
        colors = colors + color * (len(colors) + 1) + colors
    length = parse_candidate("schur-7", json.dumps({"colors": colors})).key
    group = [r for r in runs if r["task"] == "schur-7"]
    keys = [Fraction(r["best"]["key"]) for r in group if r["best"]]
    return dict(length=int(length), runs=len(group), above=sum(k > length for k in keys),
                equal=keys.count(length), below=sum(k < length for k in keys), unverified=len(group)-len(keys))


def report(root):
    plan, _ = research.build("ayush", scale_pilot=True)
    expected = {cell["id"]: (plan, cell) for cell in plan["cells"]}
    runs = []
    for path in evidence.archive_targets(root):
        run = _score_archive(path, expected)
        if run["gateway"].get("requested_tier") != "priority":
            raise ValueError(f"Missing priority request for {run['id']}")
        with tarfile.open(path, "r|gz") as archive:
            member = next(m for m in archive if m.name.lstrip("./") == JOURNAL)
            run.update(by_turn(run, archive.extractfile(member), plan["turns"]))
        run["response_prefix"] = prefixes(run, plan["turns"])
        runs.append(run)
    if expected:
        raise ValueError(f"Missing {len(expected)} registered scale pilot runs")
    if len({r["image"] for r in runs}) != 1 or len({r["gateway"]["endpoint_sha256"] for r in runs}) != 1:
        raise ValueError("Inconsistent image or gateway")
    blocks = [block([r for r in runs if (r["model"], r["task"], r["seed"]) == (m, t, s)])
              for m in plan["models"] for t in plan["tasks"] for s in plan["seeds"]]
    return dict(schema="swarmorg-scale-report-v1", plan_sha256=evidence.json_digest(plan),
                runs=runs, blocks=blocks, turn_sensitivity=turn_sensitivity(runs, plan["turns"]),
                schur_reference=schur_reference(runs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sealed", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        out = evidence.report_path(_root(args.out))
        if out.exists():
            raise FileExistsError(f"Use a fresh report path to keep earlier results: {out}")
        if not out.parent.is_dir():
            raise FileNotFoundError(f"Missing output directory: {out.parent}")
        results = report(_root(args.sealed))
        evidence.write_json(out, results)
    except (ValueError, OSError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(f"Verified {len(results['runs'])} runs in {len(results['blocks'])} matched blocks")


if __name__ == "__main__":
    main()
