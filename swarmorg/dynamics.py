"""Continuous specialization and genuinely out-of-window forecasts from two work panels."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from statistics import mean

from swarmorg import episodes, evidence, interaction, semantic_analysis as analysis
from swarmorg.semantic import FUNCTIONS
from swarmorg.scoring import unique_fields


def counts(rows):
    result = Counter()
    for tags in rows:
        if not tags or not set(tags) <= set(FUNCTIONS) or len(tags) != len(set(tags)):
            raise ValueError("Expected distinct substantive functions")
        for tag in tags:
            result[tag] += 1 / len(tags)
    return result


def profiles(window, actors, *, strength=4):
    """Per-member probability and deviation from activity-weighted team frequency."""
    if strength < 0 or len(actors) != len(set(actors)) or not actors:
        raise ValueError("Invalid smoothing or roster")
    observed = {u: counts(window[u]) for u in actors}
    team = sum(observed.values(), Counter())
    if any(not c for c in observed.values()):
        raise ValueError("Empty history")
    pool = {k: team[k] / team.total() for k in FUNCTIONS}
    result = {}
    for u, c in observed.items():
        prob = {k: (c[k] + strength*pool[k]) / (c.total()+strength) for k in FUNCTIONS}
        result[u] = dict(n=len(window[u]), probability=prob, preference={k: prob[k]-pool[k] for k in FUNCTIONS})
    return result


def directed(train, test, actors, *, strength=4):
    """Half Brier loss in percentage points, relative to every whole-member permutation."""
    if len(actors) < 3:
        raise ValueError("Too few actors")
    p = profiles(train, actors, strength=strength)
    y = profiles(test, actors, strength=0)
    # E loss against one-hot future observations. The all-permutation average
    # is exact: test member j is assigned to train member i with probability 1/m.
    def loss(q, target):
        return 50 * (1 + sum(q[k]**2 - 2*q[k]*target[k] for k in FUNCTIONS))

    avg = {k: mean(y[u]["probability"][k] for u in actors) for k in FUNCTIONS}
    observed = mean(loss(p[u]["probability"], y[u]["probability"]) for u in actors)
    null = mean(loss(p[u]["probability"], avg) for u in actors)
    return dict(loss=observed, null=null, gain=null-observed)


def forecast(windows, actors, i, j, *, strength=4):
    if i >= j or i < 0 or len(windows) != 2:
        raise ValueError("Expected two panels, past to future")
    if len(actors) < 3:
        return None
    values = [directed(windows[k][i], windows[1-k][j], actors, strength=strength) for k in (0, 1)]
    return {k: mean(v[k] for v in values) for k in values[0]}


def eligible(windows, indices, minimum):
    if minimum < 1:
        raise ValueError("Require observed work")
    return sorted(set.intersection(*({u for u, rows in panel[i].items() if len(rows) >= minimum}
                                     for panel in windows for i in indices)))


def gain(result):
    return None if result is None else result["gain"]


def dynamics(history, total, *, minimum=1, personal=False, strength=4):
    """One endpoint and exactly the same people for both forecasts in the primary contrast."""
    q, all_four = analysis.windows(history, total, 4, minimum, personal)
    h, halves = analysis.windows(history, total, 2, 3, personal)
    fixed = eligible(q, (0, 2, 3), minimum)
    recent = forecast(q, fixed, 2, 3, strength=strength)
    remote = forecast(q, fixed, 0, 3, strength=strength)
    persistence = forecast(h, halves, 0, 1, strength=strength)
    result = dict(actors=fixed, recent=recent, remote=remote,
                  delta=gain(recent)-gain(remote) if recent else None,
                  halves=halves, persistence=persistence, four=all_four, lags={})
    for i in range(3):
        for j in range(i+1, 4):
            result["lags"][f"q{i+1}{j+1}"] = forecast(q, all_four, i, j, strength=strength)
    return result


def past(history, before, *, limit=None, after=0, minimum=2, strength=4):
    """Profiles at a decision time. No current, overlapping or future work enters the estimate."""
    if limit is not None and limit < 1 or minimum < 1 or before <= after:
        raise ValueError("Invalid lookback")
    groups = defaultdict(list)
    for x, y in sorted(history, key=lambda row: row[0].end):
        if (x.actor, x.start, x.end) != (y.actor, y.start, y.end):
            raise ValueError("Misaligned panels")
        if x.success and y.success and after < x.start <= x.end < before:
            groups[x.actor].append((x.tags, y.tags))
    actors = sorted(u for u, rows in groups.items() if len(rows) >= minimum)
    if len(actors) < 3:
        return {}
    panels = []
    for panel in (0, 1):
        z = {u: [row[panel] for row in groups[u][-(limit or len(groups[u])):]] for u in actors}
        panels.append(profiles(z, actors, strength=strength))
    return {u: {k: mean(row[u]["preference"][k] for row in panels) for k in FUNCTIONS} for u in actors}


def study(key, rows):
    roster = {r["sha"]: r for r in key["roster"]}
    groups, pairs = defaultdict(list), defaultdict(dict)
    if len(roster) != len(key["roster"]):
        raise ValueError("Repeated archive")
    for row in rows:
        if row["source"] in ("local", "extra"):
            groups[row["sha"]].append(row)
    if not groups or groups.keys() != roster.keys():
        raise ValueError("Unexpected archive coverage")
    runs = []
    for sha, meta in roster.items():
        g = groups[sha]
        hist = analysis.samples(g)
        q = dynamics(hist, meta["responses"])
        old = analysis.measure(hist, meta["responses"])
        roles = analysis.stable(hist, meta["responses"])
        runs.append(dict(**meta, windows=q, previous=old, stability=roles))
        pair = pairs[meta["pair"]]
        if meta["arm"] in pair:
            raise ValueError("Repeated condition")
        pair[meta["arm"]] = q["delta"]
    gaps = []
    for pair in pairs.values():
        if set(pair) != set(interaction.ARMS):
            raise ValueError("Incomplete pair")
        left, right = (pair[k] for k in interaction.ARMS)
        gaps.append(None if None in (left, right) else left-right)
    return dict(runs=runs, primary=episodes.paired_test(gaps))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared", type=Path)
    parser.add_argument("receipts", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() or args.out.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("Use a new path outside the repository")

    def load(p):
        return json.loads(p.read_bytes(), object_pairs_hook=unique_fields)

    key = load(args.prepared/"local-key.json")
    jobs = load(args.prepared/"jobs.json")
    files = [args.receipts / f"{job['panel']}-{i:04d}.json" for i, job in enumerate(jobs)]
    if set(files) != set(args.receipts.glob("*.json")):
        raise ValueError("Incomplete or extra batches")
    rows = analysis.link(key, jobs, [load(f) for f in files])
    evidence.write_json(args.out, study(key, rows))


if __name__ == "__main__":
    main()
