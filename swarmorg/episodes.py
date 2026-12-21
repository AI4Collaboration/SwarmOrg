"""Offline work episodes and paired, chance-corrected predictive specialization.

Never run candidate code or use assistant prose, self-assigned roles or outcomes
to classify work. Both arms are measured through the same local interface.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
import gzip
import json
from math import log2
from pathlib import Path
import random
import re
from statistics import mean
import tarfile

from swarmorg import evidence, interaction
from swarmorg.scoring import unique_fields
from swarmorg.tasks import PROJECT


FUNCTIONS = ("inspect", "implement", "compute", "check", "candidate")
WRITE = re.compile(
    r"\b(?:tee|patch|apply_patch)\s|\bsed\s+-\S*i|(?:cat|echo|printf)\b[^\n]*?>\s*(?![&>])"
    r"|\b(?:cp|mv)\s|\bopen\([^,\n]+,\s*['\x22][wax]|\bwrite_(?:bytes|text)\s*\(")
RUN = re.compile(r"(?:^|[\s;|&])(?:python[\d.]*|pypy\d?|node|g\+\+|clang\+\+|gcc|cargo|java|make|"
                 r"bash|sh|time|timeout|\./\S+)(?:\s|$)")
CHECK = re.compile(r"\beval_worker\.py\b|\b(?:pytest|unittest|assert|assertEqual)\b|"
                   r"\b(?:test|verify|validate|check|bench|eval)[\w-]*\.(?:py|sh)\b|--split\s+dev\b")


@dataclass(frozen=True)
class Work:
    actor: str
    start: int
    end: int
    turn: int
    last_turn: int
    tags: tuple[str, ...]
    success: bool = True
    commands: int = 1
    failures: int = 0


def labels(command, changed=False):
    """Observable operations. Exclude project-only commands, including simple copies."""
    local = "\n".join(s for s in command.splitlines() if PROJECT not in s and s.strip()).strip()
    if not local:
        return ()
    tags = []
    if WRITE.search(local):
        tags.append("implement")
    if CHECK.search(local):
        tags.append("check")
    elif RUN.search(local):
        tags.append("compute")
    if changed:
        tags.append("candidate")
    return tuple(tags or ["inspect"])


def episodes(work):
    """Join preparation and retries to a terminal action, up to three work responses.

    Pure communication does not start or split an episode. A terminal action is
    a changed private candidate or a completed compute/check. Emit partial
    episodes too, preserving entirely failed attempts for the sensitivity run.
    """
    groups = defaultdict(list)
    for event in work:
        groups[event.actor].append(event)
    out = []
    for actor, events in groups.items():
        current = []
        for i, x in enumerate(sorted(events, key=lambda row: row.start), 1):
            current.append(x)
            if (len(current) < 3 and i < len(events) and "candidate" not in x.tags
                    and not (x.success and {"compute", "check"}.intersection(x.tags))):
                continue
            tags = set().union(*(r.tags for r in current))
            out.append(Work(actor, current[0].start, x.end, current[0].turn, x.last_turn,
                            tuple(t for t in FUNCTIONS if t in tags), any(r.success for r in current),
                            sum(r.commands for r in current), sum(r.failures for r in current)))
            current = []
    return sorted(out, key=lambda x: x.start)


def extract(path, reg):
    """Bind local tool results and changed snapshots to their actor and response."""
    actions = []
    with tarfile.open(path) as arc:
        clock = [json.loads(line) for line in arc.extractfile("timeline.jsonl")]
        starts = [r["seq"] for r in clock if r["event"] == "response"]
        position = {s: i for i, s in enumerate(starts, 1)}
        changed = set()
        for line in arc.extractfile("progress.jsonl"):
            item = json.loads(line)
            if item.get("text") is not None:
                changed.add((item["actor"], item["turn"]))
        for i in range(1, reg["population"] + 1):
            actor = f"Research{i:02d}"
            transcript = json.loads(gzip.decompress(arc.extractfile(f"transcripts/{actor}.json.gz").read()))
            buckets = defaultdict(list)
            calls = {}
            for row in transcript:
                if row["role"] == "assistant":
                    calls = {f["id"]: f["function"] for f in row.get("tool_calls") or []}
                    start = position[row["_clock"]["seq"]]
                elif row["role"] == "tool":
                    fn = calls[row["tool_call_id"]]
                    if fn["name"] != "bash":
                        continue
                    try:
                        args = json.loads(fn["arguments"])
                    except (ValueError, TypeError, KeyError):
                        continue
                    cmd = args.get("command") if isinstance(args, dict) else None
                    if not isinstance(cmd, str):
                        continue
                    t = row["_clock"]["turn"]
                    tags = labels(cmd)
                    if tags:
                        end = bisect_right(starts, row["_clock"]["seq"])
                        ok = json.loads(row["content"]).get("exit_code") == 0
                        buckets[t].append((start, end, ok, tags, cmd.strip()))
            last = None
            for t, items in sorted(buckets.items()):
                tags = set().union(*(x[3] for x in items))
                saved = (actor, t) in changed
                if saved:
                    tags.add("candidate")
                step = Work(actor, items[0][0], max(x[1] for x in items), t, t,
                            tuple(k for k in FUNCTIONS if k in tags),
                            saved or any(x[2] for x in items), len(items),
                            sum(not x[2] for x in items))
                signature = tuple(x[4] for x in items)
                if not saved and last == signature and actions[-1].turn + 3 > t:
                    prev = actions[-1]
                    actions[-1] = replace(prev, last_turn=t, end=step.end, commands=prev.commands + step.commands,
                                          failures=prev.failures + step.failures, success=prev.success or step.success)
                else:
                    actions.append(step)
                last = signature
    return sorted(actions, key=lambda x: x.start), len(starts)


def divide(events, total, parts, *, personal=False, failed=False):
    """Use disjoint group-response windows. An episode cannot straddle windows."""
    result = [defaultdict(list) for _ in range(parts)]
    kept = [x for x in events if x.success or failed]
    counts = Counter(x.actor for x in kept)
    seen = Counter()
    for x in sorted(kept, key=lambda r: r.start):
        seen[x.actor] += 1
        if personal:
            start = end = seen[x.actor]
            size = counts[x.actor]
        else:
            start, end, size = x.start, x.end, total
        if not 1 <= start <= end <= size:
            raise ValueError("Episode outside response clock")
        i = (start * parts - 1) // size
        if (end * parts - 1) // size == i:
            result[i][x.actor].append(x.tags)
    return result


def predictive_gain(early, late, actors, functions=FUNCTIONS):
    """Mean log score in bits. The all-permutation mean has a closed form.

    Each late history is assigned to each early identity with probability 1/m.
    Whole histories stay intact. A degenerate reference has zero excess.
    """
    def counts(episodes):
        c = Counter()
        for tags in episodes:
            for t in tags:
                c[t] += 1 / len(tags)
        return c

    a = [counts(early[u]) for u in actors]
    b = [counts(late[u]) for u in actors]
    pooled = counts(tags for rows in early.values() for tags in rows)
    q = {t: (pooled[t] + .5) / (pooled.total() + .5 * len(functions)) for t in functions}
    log = [{t: log2((c[t] + 8 * q[t]) / (c.total() + 8) / q[t]) for t in functions} for c in a]
    probs = [{t: c[t] / c.total() for t in functions} for c in b]
    avg = {t: mean(p[t] for p in probs) for t in functions}
    observed = mean(sum(l[t] * p[t] for t in functions) for l, p in zip(log, probs))
    null = mean(sum(l[t] * avg[t] for t in functions) for l in log)
    return {"bits": observed, "null": null, "excess": observed - null}


def measure(events, total, *, minimum=2, personal=False, failed=False, functions=FUNCTIONS):
    windows = divide(events, total, 4, personal=personal, failed=failed)
    common = sorted(set.intersection(*({a for a, x in w.items() if len(x) >= minimum} for w in windows)))
    result = {"eligible": len(common), "delta": None}
    if len(common) >= 3:
        early = predictive_gain(*windows[:2], common, functions)
        late = predictive_gain(*windows[2:], common, functions)
        result.update(early=early, late=late, delta=late["excess"] - early["excess"])
    halves = divide(events, total, 2, personal=personal, failed=failed)
    both = sorted(set.intersection(*({a for a, x in w.items() if len(x) >= 3} for w in halves)))
    result.update(half_eligible=len(both), persistence=predictive_gain(*halves, both, functions)
                  if len(both) >= 3 else None)
    return result


def score_variants(actions, total):
    work = episodes(actions)
    by_actor = defaultdict(list)
    for x in work:
        if x.success:
            by_actor[x.actor].append(x)
    fixed = [event for rows in by_actor.values() if len(rows) >= 12 for event in rows[:12]]
    operations = [replace(x, tags=tuple(t for t in x.tags if t != "candidate"))
                  for x in work if any(t != "candidate" for t in x.tags)]
    return work, {
        "main": measure(work, total),
        "min1": measure(work, total, minimum=1),
        "min3": measure(work, total, minimum=3),
        "personal": measure(work, total, personal=True),
        "first12": measure(fixed, total, personal=True),
        "operations": measure(operations, total, functions=FUNCTIONS[:-1]),
        "failures": measure(work, total, failed=True),
        "unmerged": measure(actions, total),
    }


def paired_test(differences, *, seed=0):
    """Two-sided paired randomization test. Never treat members as replicates."""
    x = [d for d in differences if d is not None]
    n = len(x)
    result = {"n": n, "missing_pairs": len(differences) - n, "mean": None, "p": None}
    if not x:
        return result
    observed = abs(sum(x))
    if n <= 20:
        values = [0.]
        for d in x:
            values = [v + sign * d for sign in (-1, 1) for v in values]
        p = sum(abs(v) >= observed - 1e-12 for v in values) / len(values)
    else:
        rng = random.Random(seed)
        count = sum(abs(sum(d if rng.getrandbits(1) else -d for d in x)) >= observed - 1e-12
                    for _ in range(49999))
        p = (1 + count) / 50000
    result.update(mean=mean(x), p=p, positive=sum(v > 0 for v in x))
    return result


def analyze(root):
    plan = json.loads((root / "plan.json").read_bytes(), object_pairs_hook=unique_fields)
    if plan["measurement_sha256"] != evidence.file_sha256(Path(__file__)):
        raise ValueError("Use the registered measurement version")
    runs, pairs, contrasts = [], {}, defaultdict(list)
    image, seen = None, set()
    for pair, arm, folder in interaction.cells(root, plan):
        path, reg, report = interaction.verify(folder, pair, arm, plan, image)
        image = reg["sandbox"]["image_id"]
        sha = report["archive_sha256"]
        if sha in seen:
            raise ValueError("Repeated archive")
        seen.add(sha)
        actions, total = extract(path, reg)
        if total != report["usage"]["responses"]:
            raise ValueError("Incomplete response clock")
        work, stats = score_variants(actions, total)
        key = pair["pair_id"]
        pairs.setdefault(key, {})[arm] = stats
        runs.append({"pair": key, "arm": arm, "sha256": sha, "responses": total,
                     "episodes": [asdict(x) for x in work], "metrics": stats})
    for arms in pairs.values():
        for name in arms["interactive"]:
            a, b = (arms[arm][name]["delta"] for arm in interaction.ARMS)
            contrasts[name].append(a - b if None not in (a, b) else None)
    return {"runs": runs, "tests": {name: paired_test(x, seed=plan["seed"]) for name, x in contrasts.items()}}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--json-out", type=Path, required=True)
    args = ap.parse_args()
    result = analyze(args.root)
    with args.json_out.open("x") as f:
        json.dump(result, f)
    print(json.dumps(result["tests"], indent=2))


if __name__ == "__main__":
    main()
