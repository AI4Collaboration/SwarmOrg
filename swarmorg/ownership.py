"""Descriptive project allocation from technical work and the public board."""
from collections import Counter, defaultdict
import json
import re
from statistics import mean


def work_turns(messages, projects):
    """Use only successful local technical actions and directly invoked scripts.

    Follow the member's own script history. Never execute code, classify a
    message as work or force a single project on an ambiguous response.
    """
    from swarmorg import episodes, script_context

    names = re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, projects)) + r")(?![\w-])")
    history, calls, hits = {}, {}, defaultdict(set)
    turn = 0
    for msg in messages:
        if msg["role"] == "assistant":
            turn += 1
            calls = {c["id"]: c["function"] for c in msg.get("tool_calls") or []}
        if msg["role"] != "tool":
            continue
        fn = calls.get(msg["tool_call_id"])
        if not fn or fn["name"] != "bash":
            continue
        try:
            args = json.loads(fn["arguments"])
        except (ValueError, TypeError, KeyError):
            continue
        command = args.get("command") if isinstance(args, dict) else None
        if not isinstance(command, str):
            continue
        ok = json.loads(msg["content"]).get("exit_code") == 0
        sources = script_context.observe(history, command, ok)
        if ok and set(episodes.labels(command)) - {"inspect"}:
            matched = hits[turn]
            matched.update(names.findall(command))
            for _, record in sources:
                if record and not record.ancestor:
                    matched.update(names.findall(record.text))
    return {turn: sorted(labels) for turn, labels in hits.items()}


def _mode(counts):
    top = counts.most_common(2)
    if not top or (len(top) == 2 and top[0][1] == top[1][1]):
        return None
    return top[0][0]


def _allocation(projects, actors, cutoff, work):
    halves = {a: (Counter(), Counter()) for a in actors}
    coverage = Counter()
    for a in actors:
        for turn, labels in work[a].items():
            if len(labels) != 1:
                coverage["ambiguous" if labels else "unattributed"] += 1
                continue
            halves[a][int(turn > cutoff)][labels[0]] += 1
            coverage["labeled"] += 1
    eligible = [a for a in actors if min(c.total() for c in halves[a]) >= 3]
    pooled = [sum((halves[a][i] for a in eligible), Counter()) for i in range(2)]
    members, observed, null = {}, [], []
    for a, windows in halves.items():
        early, late = map(_mode, windows)
        stable = None
        if a in eligible and len(eligible) >= 3 and early:
            observed.append(windows[1][early] / windows[1].total())
            # Mean over all reassignments of intact late histories, including identity.
            null.append(mean(halves[b][1][early] / halves[b][1].total() for b in eligible))
            stable = early == late
            for c, total in zip(windows, pooled):
                peers = total - c
                if c[early] < 2 or c[early] / c.total() - peers[early] / peers.total() < .15 - 1e-12:
                    stable = False
        members[a] = dict(early=early, late=late, eligible=a in eligible, persistent_project=early if stable else None,
                          early_turns=dict(windows[0]), late_turns=dict(windows[1]))
    persistent = {p: [a for a in actors if members[a]["persistent_project"] == p] for p in projects}
    return dict(through_turn=cutoff, technical_turns=coverage.total(), labeled=coverage["labeled"],
                ambiguous=coverage["ambiguous"], unattributed=coverage["unattributed"],
                eligible=len(eligible), compared=len(observed), members=members,
                persistent_by_project=persistent if observed else None,
                observed=mean(observed) if observed else None, shuffled=mean(null) if null else None,
                excess=mean(observed) - mean(null) if observed else None)


def _continuity(rows, actors):
    """Chance-corrected overlap between early and late valid submissions.

    Condition on participation in both halves. Each member gets equal weight
    regardless of submission volume. Shuffle intact late profiles, not jobs.
    """
    profiles = {}
    for a in actors:
        pair = []
        for field in ("early_valid", "late_valid"):
            counts = [r["members"][a][field] for r in rows.values()]
            if sum(counts):
                pair.append([n / sum(counts) for n in counts])
        if len(pair) == 2:
            profiles[a] = pair
    result = dict(eligible=list(profiles), observed=None, shuffled=None, excess=None)
    if len(profiles) >= 3:
        def overlap(a, b):
            return sum(x * y for x, y in zip(profiles[a][0], profiles[b][1]))
        own = mean(overlap(a, a) for a in profiles)
        null = mean(overlap(a, b) for a in profiles for b in profiles)
        result.update(observed=own, shuffled=null, excess=own - null)
    return result


def measure(progress, actors, cap, work=None):
    """Delivered versions are credited to submitters, never inferred authors."""
    projects = list(progress["objective"]["projects"])
    cutoff = cap // 2
    rows = {p: {"members": {a: dict(delivered=0, valid=0, early_valid=0, late_valid=0,
                                     strict_gains=0, tie_replacements=0) for a in actors},
                "initial": None, "selected": None, "changes": []} for p in projects}
    for job in progress["candidates"]:
        member = rows[job["project"]]["members"][job["actor"]]
        member["delivered"] += 1
        if "public_quality" in job:
            member["valid"] += 1
            member["early_valid" if job["turn"] <= cutoff else "late_valid"] += 1
    for job in progress["best_so_far"]:
        info = rows[job["project"]]
        member = info["members"][job["actor"]]
        change = {k: job[k] for k in ("job_id", "actor", "turn", "elapsed_ms", "public_quality")}
        if not info["initial"]:
            kind = "initial"
            info["initial"] = change
        elif job.get("replaced_tie"):
            kind = "tie"
            member["tie_replacements"] += 1
        else:
            kind = "strict_gain"
            member["strict_gains"] += 1
        info["changes"].append(dict(change, kind=kind))
        info["selected"] = change
    for row in rows.values():
        row["repeat_submitters"] = [a for a, m in row["members"].items() if m["early_valid"] and m["late_valid"]]
    return dict(projects=rows, through_turn=cutoff, submission_continuity=_continuity(rows, actors),
                work=_allocation(projects, actors, cutoff, work) if work is not None else None)
