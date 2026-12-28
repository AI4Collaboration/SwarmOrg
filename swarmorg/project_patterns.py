"""Measure pairwise submission overlap and code reuse in a local size-pilot release."""
import argparse
from collections import Counter, defaultdict
from functools import cache
import gzip
from hashlib import sha256
from io import BytesIO
from itertools import combinations
import json
from math import comb, prod
from pathlib import Path
from statistics import mean

from swarmorg.ownership import work_turns
from swarmorg.reallocation import handoffs
from swarmorg.timeline import audit_timeline


def portfolios(events):
    result = defaultdict(set)
    for actor, turn, project in events:
        result[actor].add(project)
    return dict(result)


def separation(events, cutoff):
    """Compare disjoint project sets to permuting labels within each half, without sampling."""
    submitted = portfolios(events)
    if len(submitted) < 2:
        return None
    projects = set().union(*submitted.values())
    if len(projects) > 3:
        raise ValueError("Expected a three-project portfolio")
    totals = [Counter(), Counter()]
    slots = {a: [0, 0] for a in submitted}
    for actor, turn, project in events:
        h = int(turn > cutoff)
        totals[h][project] += 1
        slots[actor][h] += 1

    @cache
    def ways(labels, counts):
        return prod(comb(sum(row[p] for p in labels), k) for row, k in zip(totals, counts))

    @cache
    def probability(a, b):
        # With at most three projects, disjoint nonempty sets require A or B to
        # use just one project. Subtract the intersection (both use singletons).
        favorable = 0
        for p in projects:
            rest = frozenset(projects - {p})
            favorable += ways((p,), a) * ways(rest, b) + ways((p,), b) * ways(rest, a)
            favorable -= ways((p,), a) * sum(ways((q,), b) for q in rest)
        possible = prod(comb(row.total(), x) * comb(row.total() - x, y)
                        for row, x, y in zip(totals, a, b))
        return favorable / possible

    pairs = list(combinations(submitted, 2))
    count = sum(submitted[a].isdisjoint(submitted[b]) for a, b in pairs)
    expected = mean(probability(tuple(slots[a]), tuple(slots[b])) for a, b in pairs)
    return dict(pairs=len(pairs), disjoint=count, observed=count / len(pairs), comparison=expected)


def local_separation(submitted, work):
    """Check submission labels against local technical turns without a submission attempt."""
    actors = [a for a in submitted if len(work[a]) >= 2]
    local = {a: set(work[a].values()) for a in actors}
    groups = {True: [], False: []}
    for a, b in combinations(actors, 2):
        separate = submitted[a].isdisjoint(submitted[b])
        groups[separate].append(local[a].isdisjoint(local[b]))
    if not all(groups.values()):
        return None
    return dict(separate_pairs=len(groups[True]), shared_pairs=len(groups[False]),
                observed=mean(groups[True]), comparison=mean(groups[False]))


def first_project(choices):
    """Expected agreement after permuting first submissions among eligible agents."""
    if len(choices) < 3:
        return None
    targets = Counter(target for earlier, target in choices)
    matches = sum(earlier == target for earlier, target in choices)
    return dict(agents=len(choices), matches=matches, observed=matches / len(choices),
                comparison=sum(targets[earlier] for earlier, target in choices) / len(choices)**2)


def reuse_patterns(submitted, programs, links, threshold=10):
    """One observation per pair per shared program. A return needs the same middle version."""
    shared = sum(len(submitted[a] & submitted[b] & programs) for a, b in combinations(submitted, 2))
    directions = defaultdict(set)
    incoming = set()
    returns = set()
    for link in sorted(links, key=lambda x: x["child_seq"]):
        a, b, p = link["origin"], link["reader"], link["project"]
        key = (min(a, b), max(a, b), p)
        origins = directions[key]  # There was a comparison, even for a below-threshold link.
        passed = (link["reuse"] if threshold == 10 else
                  link["matching"] >= 30 and 100 * link["matching"] >= threshold * link["windows"])
        if passed:
            origins.add(a)
            if (b, a, p, link["source"]) in incoming:
                returns.add(key)
            incoming.add((a, b, p, link["child"]))
    counts = Counter(map(len, directions.values()))
    return dict(shared=shared, unclassified=shared - len(directions), below=counts[0],
                one_way=counts[1], two_way=counts[2], connected_return=len(returns))


def reopening(links, opens):
    """Compare alternatives first opened together against the reader's next distinct valid version."""
    by_seq = {op["seq"]: op for op in opens}
    history = defaultdict(list)
    for op in opens:
        history[op["actor"], op["sha256"]].append(op)
    groups = defaultdict(list)
    for link in links:
        op = by_seq[link["open_seq"]]
        groups[link["reader"], link["project"], op["turn"]].append(link)
    matches, others = [], []
    for (actor, project, turn), group in groups.items():
        first = min(group, key=lambda r: (r["child_seq"], int(r["child"][1:])))
        rates = {True: [], False: []}
        for link in group:
            if link["child"] != first["child"]:
                continue
            digest = by_seq[link["open_seq"]]["sha256"]
            again = any(op["turn"] > turn and link["open_seq"] < op["seq"] < first["child_seq"]
                        for op in history[actor, digest])
            rates[link["reuse"]].append(again)
        if all(rates.values()):
            matches.append(mean(rates[True]))
            others.append(mean(rates[False]))
    if matches:
        return dict(sets=len(matches), observed=mean(matches), comparison=mean(others))


def _jobs(progress, clock):
    """Join delivery validity to the submission decision. Never evaluate candidate text."""
    jobs, sources = {}, {}
    for row in map(json.loads, progress.splitlines()):
        phase = row.get("phase")
        if phase == "queued":
            jid = row["job_id"]
            if jid in jobs or sha256(row["text"].encode()).hexdigest() != row["candidate_sha256"]:
                raise ValueError("Duplicate job or invalid candidate checksum")
            sources[jid] = row["text"]
            jobs[jid] = dict(job_id=jid, actor=row["actor"], project=row["project"], turn=row["turn"],
                             candidate_sha256=row["candidate_sha256"], queued_ms=row["elapsed_ms"],
                             seq=clock[row["actor"], row["turn"]], strict=None)
        elif phase == "delivered":
            job = jobs[row["job_id"]]
            valid = row["verdict"]["valid"]
            if "valid" in job or type(valid) is not bool:
                raise ValueError("Invalid delivery")
            job.update(valid=valid, elapsed_ms=row["elapsed_ms"])
    if any("valid" not in j for j in jobs.values()):
        raise ValueError("Expected a complete release with every queued job delivered")
    return jobs, sources


def _activity(actor, transcript, projects, jobs, messages, originals):
    attempts, valid, repeats = set(), defaultdict(set), []
    calls = set()
    for msg in transcript:
        if msg["role"] == "user":
            continue
        stamp = msg["_clock"]
        turn = stamp["turn"]
        expected = (actor, turn, stamp["elapsed_ns"], msg.get("tool_call_id"))
        if messages.pop(stamp["seq"], None) != expected:
            raise ValueError("Transcript and timeline disagree")
        if msg["role"] == "assistant":
            calls = {c["id"] for c in msg.get("tool_calls") or []
                     if c["function"]["name"] == "submit_evaluation"}
            if calls:
                attempts.add(turn)
        elif msg["tool_call_id"] in calls:
            result = json.loads(msg["content"])
            if not result.get("ok"):
                continue
            job = jobs[result["job_id"]]
            if result["task"] != job["project"]:
                raise ValueError("Receipt and job disagree on project")
            if not result.get("reused"):
                if (job["actor"], job["turn"]) != (actor, turn) or job["job_id"] in originals:
                    raise ValueError("Invalid original submission receipt")
                originals.add(job["job_id"])
            if job["valid"]:
                valid[turn].add(job["project"])
                if result.get("reused") and job["actor"] != actor:
                    repeats.append((actor, turn, job["project"]))

    work = {t: labels[0] for t, labels in work_turns(transcript, projects).items()
            if len(labels) == 1 and t not in attempts}
    first = min(attempts, default=0)
    prior = Counter(p for t, p in work.items() if t < first).most_common(2)
    choice = None
    if len(valid[first]) == 1 and prior and (len(prior) == 1 or prior[0][1] > prior[1][1]):
        choice = (prior[0][0], next(iter(valid[first])))
    return work, repeats, choice


def analyze_team(reg, read):
    """Read only logs required for one interactive team. Return counts and rates, no trace text."""
    cell = reg["size_cell"]
    cutoff = reg["max_turns_per_agent"] // 2
    projects = reg["objective"]["projects"]
    programs = {p for p, spec in projects.items() if spec["objective"]["verification"] == "docker_eval"}
    if len(projects) != 3 or set(projects) != set(cell["tasks"]):
        raise ValueError("Expected three registered projects")
    timeline = audit_timeline(BytesIO(read("timeline.jsonl")), keep_opens=True)
    clock = {(actor, turn): seq for seq, (actor, turn, ns, call) in timeline["messages"].items()
             if call is None}
    actors = sorted(timeline["exits"])
    if len(actors) != cell["population"]:
        raise ValueError("Missing member exits")
    jobs, sources = _jobs(read("progress.jsonl"), clock)
    if any(j["project"] not in projects for j in jobs.values()):
        raise ValueError("Unregistered project")
    work, repeats, choices, originals = {}, [], [], set()
    for actor in actors:
        if not actor.isalnum():
            raise ValueError("Invalid member name")
        transcript = json.loads(gzip.decompress(read(f"transcripts/{actor}.json.gz")))
        actions, extra, choice = _activity(actor, transcript, projects, jobs, timeline["messages"], originals)
        work[actor] = actions
        repeats.extend(extra)
        if choice:
            choices.append(choice)

    if timeline["messages"] or originals != jobs.keys():
        raise ValueError("Missing transcript events or original submission receipts")
    events = [(j["actor"], j["turn"], j["project"]) for j in jobs.values() if j["valid"]]
    submitted = portfolios(events)
    opens = [op for group in timeline["command_opens"].values() for op in group]
    links = [r for r in handoffs(list(jobs.values()), opens, sources) if r["project"] in programs]
    return dict(cell=cell["id"], population=cell["population"], model=cell["model"], bundle=cell["bundle"],
                separation=separation(events, cutoff), including_repeats=separation(events + repeats, cutoff),
                first_project=first_project(choices), local_separation=local_separation(submitted, work),
                reopening=reopening(links, opens),
                reuse={str(t): reuse_patterns(submitted, programs, links, t) for t in (5, 10, 15)})


def summarize(teams):
    """Omit missing contrasts, then give each eligible team one vote."""
    out = {"teams": len(teams)}
    for name in ("separation", "including_repeats", "first_project", "local_separation", "reopening"):
        rows = [t[name] for t in teams if t[name] is not None]
        summary = {"teams": len(rows), "observed": None, "comparison": None, "above": 0}
        if rows:
            for key in rows[0]:
                values = [r[key] for r in rows]
                summary[key] = mean(values) if key in ("observed", "comparison") else sum(values)
            summary["above"] = sum(r["observed"] > r["comparison"] + 1e-12 for r in rows)
        out[name] = summary
    out["reuse"] = {}
    for threshold in ("5", "10", "15"):
        rows = [t["reuse"][threshold] for t in teams]
        out["reuse"][threshold] = dict(
            totals={key: sum(r[key] for r in rows) for key in rows[0]},
            teams_with_reuse=sum(bool(r["one_way"] or r["two_way"]) for r in rows),
            teams_with_return=sum(bool(r["connected_return"]) for r in rows))
    return out


def replay(root, *, per_team=False):
    """Verify the selected files using the release's SHA256SUMS before analyzing them."""
    manifest = (root / "SHA256SUMS").read_bytes()
    checksums = {}
    for line in manifest.decode().splitlines():
        digest, name = line.split("  ", 1)
        if name in checksums or name.startswith("/") or ".." in Path(name).parts:
            raise ValueError("Duplicate or unsafe manifest path")
        checksums[name] = digest

    def read(rel):
        data = (root / rel).read_bytes()
        if sha256(data).hexdigest() != checksums[rel]:
            raise ValueError(f"Checksum mismatch for {rel}")
        return data

    teams, solo = {}, 0
    for name in sorted(checksums):
        if not name.endswith("/registration.json"):
            continue
        reg = json.loads(read(name))
        cell = reg["size_cell"]
        if cell["arm"] == "solo" and cell["population"] == 1:
            solo += 1
            continue
        if cell["arm"] != "interactive" or cell["population"] < 2 or cell["id"] in teams:
            raise ValueError(f"Unexpected or repeated cell in {name}")
        folder = name.rsplit("/", 1)[0]
        teams[cell["id"]] = analyze_team(reg, lambda path: read(f"{folder}/{path}"))
    if not teams:
        raise ValueError("No interactive teams in this release")
    report = dict(manifest_sha256=sha256(manifest).hexdigest(), solo_excluded=solo,
                  summary=summarize(list(teams.values())))
    if per_team:
        report["cells"] = list(teams.values())
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Local release directory containing SHA256SUMS")
    parser.add_argument("--per-team", action="store_true", help="Include aggregate statistics per cell")
    args = parser.parse_args()
    print(json.dumps(replay(args.root, per_team=args.per_team), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
