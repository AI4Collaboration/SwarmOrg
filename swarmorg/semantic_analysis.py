"""Offline, two-panel semantic work analysis. Never contacts a model provider."""
import argparse
from collections import Counter, defaultdict
from dataclasses import replace
import json
from pathlib import Path
from statistics import mean

from swarmorg import episodes, evidence, interaction, semantic
from swarmorg.scoring import unique_fields


def agreement(pairs, codes):
    """Two nominal primary codes per item, plus optional additional functions."""
    confusion = Counter()
    jaccard = []
    for left, right in pairs:
        x, y = left[0], right[0]
        if x not in codes or y not in codes:
            raise ValueError("Unexpected primary")
        confusion[x, y] += 1
        a, b = set(left) - {"-"}, set(right) - {"-"}
        jaccard.append(len(a & b) / len(a | b))
    n = confusion.total()
    by_class, same, chance = {}, 0, 0
    for k in codes:
        l = sum(confusion[k, y] for y in codes)
        r = sum(confusion[x, k] for x in codes)
        match = confusion[k, k]
        same += match
        chance += l * r
        by_class[k] = dict(A=l, B=r, both=match, f1=2 * match / (l + r) if l + r else None)
    return dict(n=n, exact=same / n if n else None, jaccard=mean(jaccard) if n else None,
                kappa=(same*n - chance) / (n*n - chance) if chance != n*n else None,
                classes=by_class, matrix={x: {y: confusion[x, y] for y in codes} for x in codes})


def link(key, jobs, receipts):
    """Enforce distinct masks, matched evidence and exactly one complete answer per panel."""
    if key["schema"] != semantic.SCHEMA or semantic.digest(jobs) != key["jobs_sha"]:
        raise ValueError("Changed jobs")
    ledger = key["ledger"]
    crosswalk = {row[p]: (p, row["source"], row["text_hash"]) for row in ledger for p in "AB"}
    if len(crosswalk) != len(ledger)*2:
        raise ValueError("Keys reused")
    answers = {}
    sources = {p: set() for p in "AB"}
    for job, result in zip(jobs, receipts, strict=True):
        p = job["panel"]
        if result["panel"] != p or result["job"] != semantic.digest(job) or not result.get("model"):
            raise ValueError("Wrong panel or receipt")
        sources[p].add(result["model"])
        for k, text in job["items"]:
            if k in answers or k not in crosswalk:
                raise ValueError("Duplicate or unexpected record")
            panel, source, expected = crosswalk[k]
            if (p != panel or semantic.digest(text) != expected or
                    (source == "message") != (job["kind"] == "message")):
                raise ValueError("Excerpt mismatch")
        answers.update(semantic.validate(result["labels"], [k for k, _ in job["items"]], job["kind"]))
    if answers.keys() != crosswalk.keys():
        raise ValueError("Missing labels")
    if any(len(v) != 1 for v in sources.values()) or sources["A"] & sources["B"]:
        raise ValueError("Require two distinct panel deployments")
    return [{**row, "A": answers[row["A"]], "B": answers[row["B"]]} for row in ledger]


def samples(rows, *, style="cross", extras=False, total=None):
    """Aligned histories. Missing/handling codes stay in reliability, never become functions."""
    if style not in ("cross", "A", "B", "agreed", "multi"):
        raise ValueError("Unknown scoring rule")
    samples = []
    for row in rows:
        if row["source"] not in (("local", "extra") if extras else ("local",)):
            continue
        x = episodes.Work(**row["event"])
        if not x.success or total is not None and x.end > total:
            continue
        a, b = row["A"], row["B"]
        if style == "agreed" and a[0] != b[0]:
            continue
        if style == "A":
            b = a
        elif style == "B":
            a = b
        if any(v[0] not in semantic.FUNCTIONS for v in (a, b)):
            continue
        tags = [tuple(t for t in (v if style == "multi" else v[:1]) if t in semantic.FUNCTIONS) for v in (a, b)]
        samples.append((replace(x, tags=tags[0]), replace(x, tags=tags[1])))
    return sorted(samples, key=lambda pair: pair[0].start)


def windows(histories, total, parts, minimum, personal=False):
    panels = [episodes.divide([row[i] for row in histories], total, parts, personal=personal)
              for i in (0, 1)]
    eligible = sorted(set.intersection(*({u for u, xs in w.items() if len(xs) >= minimum}
                                         for panel in panels for w in panel)))
    return panels, eligible


def cross_gain(panels, ids, index):
    both = [episodes.predictive_gain(panels[i][index], panels[1-i][index+1], ids, semantic.FUNCTIONS)
            for i in (0, 1)]
    return {k: mean(v[k] for v in both) for k in both[0]}


def measure(histories, total, *, minimum=2, personal=False):
    """Forecast across different annotators, holding the eligible roster fixed within a swarm."""
    q, active = windows(histories, total, 4, minimum, personal)
    h, both = windows(histories, total, 2, 3, personal)
    res = dict(n=len(histories), eligible=len(active), half_eligible=len(both), delta=None,
               early=None, late=None, persistence=None)
    if len(active) >= 3:
        early, late = (cross_gain(q, active, i) for i in (0, 2))
        res.update(early=early, late=late, delta=late["excess"] - early["excess"])
    if len(both) >= 3:
        res["persistence"] = cross_gain(h, both, 0)
    return res


def preferred(window, ids, margin):
    """Unique mode with enough observations and enrichment over the other participants."""
    profiles = {u: Counter(tags[0] for tags in window[u]) for u in ids}
    all_counts = sum(profiles.values(), Counter())
    roles = {}
    for u, c in profiles.items():
        k, n = c.most_common(1)[0]
        if n < 2 or sum(v == n for v in c.values()) != 1:
            continue
        rest = all_counts - c
        if rest and n / c.total() - rest[k] / rest.total() >= margin - 1e-12:
            roles[u] = k
    return roles


def stable(histories, total, *, margin=.15):
    """A repeatable between-person difference is necessary but does not prove interdependence."""
    panels, ids = windows(histories, total, 2, 3)
    out = dict(eligible=ids, roles={}, early={}, late={}, distinct=None)
    if len(ids) < 3:
        return out
    for key, i in (("early", 0), ("late", 1)):
        a, b = (preferred(panel[i], ids, margin) for panel in panels)
        out[key] = {u: k for u, k in a.items() if b.get(u) == k}
    out["roles"] = {u: k for u, k in out["early"].items() if out["late"].get(u) == k}
    out["distinct"] = len(set(out["roles"].values()))
    return out


def agreement_report(rows):
    groups = defaultdict(list)
    for row in rows:
        source = row["source"]
        pair = row["A"], row["B"]
        groups[source].append(pair)
        if source == "local" and row["event"]["success"]:
            groups["effective"].append(pair)
            if all(v[0] in semantic.FUNCTIONS for v in pair):
                groups["substantive"].append(pair)
    return {k: agreement(pairs, semantic.MESSAGES if k == "message" else semantic.WORK)
            for k, pairs in groups.items()}


def study(key, rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["sha"]].append(row)
    roster = key["roster"]
    if len(groups) != len(roster) or set(groups) != {r["sha"] for r in roster}:
        raise ValueError("Cohort mismatch")
    out, by_pair = [], defaultdict(dict)
    for cohort in roster:
        total = cohort["responses"]
        history = samples(groups[cohort["sha"]])
        res = measure(history, total)
        roles = stable(history, total)
        out.append({**cohort, "main": res, "stable": roles})
        pair = by_pair[cohort["pair"]]
        if cohort["arm"] in pair:
            raise ValueError("Duplicate arm")
        pair[cohort["arm"]] = res["delta"]
    diffs = []
    for pair in by_pair.values():
        if set(pair) != set(interaction.ARMS):
            raise ValueError("Incomplete pair")
        a, b = (pair[k] for k in interaction.ARMS)
        diffs.append(a-b if None not in (a, b) else None)
    return dict(agreement=agreement_report(rows), runs=out, paired=episodes.paired_test(diffs))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    subs = ap.add_subparsers(dest="mode", required=True)
    prep = subs.add_parser("prepare")
    prep.add_argument("root", type=Path)
    prep.add_argument("--seed", type=int, required=True)
    prep.add_argument("--batch-size", type=int, default=18)
    prep.add_argument("--out", required=True, type=Path)
    for name in ("agreement", "analyze"):
        sub = subs.add_parser(name)
        sub.add_argument("prepared", type=Path)
        sub.add_argument("receipts", type=Path)
        sub.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    if args.out.exists() or args.out.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Use a new path outside the repository")
    if args.mode == "prepare":
        print(semantic.prepare(args.root, args.out, seed=args.seed, batch_size=args.batch_size))
        return

    def load(path):
        return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)

    key = load(args.prepared / "local-key.json")
    jobs = load(args.prepared / "jobs.json")
    receipts = [load(args.receipts / f"{job['panel']}-{i:04d}.json") for i, job in enumerate(jobs)]
    if len(list(args.receipts.glob("*.json"))) != len(jobs):
        raise ValueError("Extraneous receipts")
    rows = link(key, jobs, receipts)
    evidence.write_json(args.out, agreement_report(rows) if args.mode == "agreement" else study(key, rows))


if __name__ == "__main__":
    main()
