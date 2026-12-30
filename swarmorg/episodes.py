"""Offline work episodes and chance-corrected predictive specialization.

Never run candidate code or use assistant prose, self-assigned roles or outcomes
to classify work. Measure each swarm from its local tool evidence.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
import gzip
import json
from math import log2
from pathlib import Path
import re
from statistics import mean
import tarfile

from swarmorg import evidence
from swarmorg.analyze import analyze_cohort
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
    clock = None
    changed = set()
    raw_transcripts = {}
    needed = {f"Research{i:02d}" for i in range(1, reg["population"] + 1)}
    with tarfile.open(path, "r|*") as arc:
        for member in arc:
            if not member.isfile():
                continue
            name = member.name.lstrip("./")
            if name == "progress.jsonl":
                for line in arc.extractfile(member):
                    item = json.loads(line)
                    if item.get("text") is not None:
                        changed.add((item["actor"], item["turn"]))
            elif name == "timeline.jsonl":
                clock = [json.loads(line) for line in arc.extractfile(member)]
            elif name.startswith("transcripts/") and name.endswith(".json.gz"):
                actor = name.removeprefix("transcripts/").removesuffix(".json.gz")
                if actor in needed:
                    raw_transcripts[actor] = arc.extractfile(member).read()
    if clock is None or raw_transcripts.keys() != needed:
        raise ValueError(f"Missing timeline or transcript evidence in {path}")
    starts = [r["seq"] for r in clock if r["event"] == "response"]
    position = {s: i for i, s in enumerate(starts, 1)}
    for i in range(1, reg["population"] + 1):
        actor = f"Research{i:02d}"
        transcript = json.loads(gzip.decompress(raw_transcripts[actor]))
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
            last = None if saved else signature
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


def archives(root):
    """Yield sealed cohorts independently. No other group is required to measure a team."""
    paths = evidence.archive_targets(root)
    if not paths:
        raise ValueError("Expected sealed cohort archives")
    seen = set()
    for path in paths:
        sha = evidence.verified_archive_digest(path, require_complete=True)
        if sha in seen:
            raise ValueError("Repeated archive")
        seen.add(sha)
        reg = None
        with tarfile.open(path, "r|*") as arc:
            for member in arc:
                if member.name.lstrip("./") == "registration.json":
                    reg = json.load(arc.extractfile(member), object_pairs_hook=unique_fields)
                    break
        if reg is None:
            raise ValueError(f"Missing registration.json in {path}")
        report = analyze_cohort(path, audit_turns=True)
        if (not report["complete"] or report["archive_sha256"] != sha
                or report.get("model_identity") not in ("matched", "external")):
            raise ValueError("Incomplete or inconsistent cohort evidence")
        meta = dict(sha=sha, responses=report["usage"]["responses"], N=reg["population"],
                    task=reg["task"], model=reg["model_alias"], repeat=reg["repeat"],
                    model_identity=report["model_identity"])
        if cell := reg.get("size_cell"):
            meta.update(model=cell["model"], seed=cell["seed"], bundle=cell["bundle"], cell=cell["id"])
        yield path, reg, meta


def analyze(root):
    runs = []
    for path, reg, meta in archives(root):
        actions, total = extract(path, reg)
        if total != meta["responses"]:
            raise ValueError("Incomplete response clock")
        work, stats = score_variants(actions, total)
        runs.append(dict(**meta, episodes=[asdict(x) for x in work], metrics=stats))
    return {"runs": runs, "measurement_sha256": evidence.file_sha256(Path(__file__))}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--json-out", type=Path, required=True)
    args = ap.parse_args()
    try:
        out = evidence.report_path(args.json_out)
        if out.exists():
            raise FileExistsError(f"Use a fresh report path: {out}")
        if not out.parent.is_dir():
            raise FileNotFoundError(f"Missing output directory: {out.parent}")
        result = analyze(args.root)
        evidence.write_json(out, result)
    except (OSError, ValueError, tarfile.TarError) as exc:
        ap.error(str(exc))
    print(f"Measured {len(result['runs'])} cohorts")


if __name__ == "__main__":
    main()
