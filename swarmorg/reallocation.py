"""Offline, receipt-ordered portfolio allocation. No agent code is executed."""
import argparse
from array import array
from bisect import bisect_right
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import tarfile

from swarmorg import evidence
from swarmorg.analyze import analyze_cohort
from swarmorg.comms import tool_evidence
from swarmorg.ownership import work_turns
from swarmorg.scoring import unique_fields
from swarmorg.timeline import CommandOpens


def _messages(arc, actors, projects):
    """The decision occurs at the assistant response, not the end of a tool."""
    messages = {m["id"]: dict(sender=m["sender"], body=m["body"], scope=m["scope"], reads={})
                for m in json.loads(gzip.decompress(arc.extractfile("comms.json.gz").read()))["messages"]}
    clock, work, outputs = {}, {}, {}
    for a in actors:
        tr = json.loads(gzip.decompress(arc.extractfile(f"transcripts/{a}.json.gz").read()))
        work[a] = work_turns(tr, projects)
        for entry in tr:
            if entry["role"] == "user":
                continue
            stamp = entry["_clock"]
            turn, seq = stamp["turn"], stamp["seq"]
            if entry["role"] == "assistant":
                clock[a, turn] = seq
                calls = {c["id"]: c["function"]["name"] for c in entry.get("tool_calls") or []}
                continue
            name = calls[entry["tool_call_id"]]
            name, result = tool_evidence(name, entry)
            if name == "bash" and result.get("exit_code") == 0:
                outputs[seq] = result.get("stdout") or ""
            if not result.get("ok"):
                continue
            if name == "send_message":
                for mid in result["ids"]:
                    messages[mid].update(turn=turn, decision=clock[a, turn], sent=seq)
            if name == "read_messages":
                for m in result["messages"]:
                    if m["sender"] != a:
                        messages[m["id"]]["reads"].setdefault(a, seq)
    return messages, clock, work, outputs


_TOKEN_RE = re.compile(r"[a-zA-Z_]\w*|\d+(?:\.\d*)?|\S")
_IDENT_RE = re.compile(r"[a-zA-Z_]")


def _windows(text):
    tokens = _TOKEN_RE.findall(text)
    n = len(tokens)
    if n < 16:
        return set()
    flags = [bool(_IDENT_RE.search(t)) for t in tokens]
    out = set()
    add = out.add
    tup = tuple
    count = sum(flags[:15])
    for i in range(n - 15):
        count += flags[i + 15]
        if count:
            add(tup(tokens[i:i + 16]))
        count -= flags[i]
    return out


def handoffs(jobs, opens, sources):
    """One record per source, receiver and later job. Exact-byte opens precede decisions."""
    index = defaultdict(list)
    by_actor_project = defaultdict(list)
    for j in jobs:
        if j["valid"]:
            index[j["candidate_sha256"]].append(j)
            by_actor_project[j["actor"], j["project"]].append(j)
    tok_map = {}
    id_flags = [False]
    win_intern = {}
    cache = {}
    first_actor, first_ms, second_ms = [], [], []
    indexed_jobs = False
    seen, links = set(), []

    def fragments(j):
        key = j["job_id"]
        res = cache.get(key)
        if res is not None:
            return res
        tokens = _TOKEN_RE.findall(sources[key])
        n = len(tokens)
        if n < 16:
            res = cache[key] = frozenset()
            return res
        ids = array("I")
        flags = []
        for t in tokens:
            tid = tok_map.get(t)
            if tid is None:
                tid = len(id_flags)
                tok_map[t] = tid
                id_flags.append(bool(_IDENT_RE.search(t)))
            ids.append(tid)
            flags.append(id_flags[tid])
        raw = ids.tobytes()
        get_wid = win_intern.setdefault
        wids = set()
        add = wids.add
        count = sum(flags[:15])
        for i in range(n - 15):
            count += flags[i + 15]
            if count:
                off = i * 4
                w = raw[off:off + 64]
                add(get_wid(w, len(win_intern)))
            count -= flags[i]
        res = cache[key] = frozenset(wids)
        return res

    def ensure_window_index():
        nonlocal indexed_jobs
        if indexed_jobs:
            return
        for old in jobs:
            wids = fragments(old)
            need = len(win_intern) - len(first_ms)
            if need > 0:
                first_actor.extend([None] * need)
                first_ms.extend([float("inf")] * need)
                second_ms.extend([float("inf")] * need)
            act, q = old["actor"], old["queued_ms"]
            for wid in wids:
                fa = first_actor[wid]
                if fa is None:
                    first_actor[wid] = act
                    first_ms[wid] = q
                elif act == fa:
                    if q < first_ms[wid]:
                        first_ms[wid] = q
                elif q < first_ms[wid]:
                    second_ms[wid] = first_ms[wid]
                    first_ms[wid] = q
                    first_actor[wid] = act
                elif q < second_ms[wid]:
                    second_ms[wid] = q
        indexed_jobs = True

    for op in sorted(opens, key=lambda o: o["seq"]):
        t_open = op["elapsed_ns"] / 1e6
        hits = [j for j in index.get(op["sha256"], ()) if j["elapsed_ms"] + 1 <= t_open]
        if len(hits) != 1 or hits[0]["actor"] == op["actor"]:
            continue
        source = hits[0]
        key = source["job_id"], op["actor"]
        if key in seen:
            continue
        seen.add(key)
        children = [c for c in by_actor_project.get((op["actor"], source["project"]), ())
                    if c["seq"] > op["seq"] and c["candidate_sha256"] != op["sha256"]]
        if not children:
            continue
        ensure_window_index()
        src_actor = source["actor"]
        distinctive = {wid for wid in fragments(source)
                       if (first_ms[wid] if first_actor[wid] != src_actor else second_ms[wid]) > t_open}
        for child in children:
            c_frags = fragments(child)
            overlap = len(distinctive & c_frags)
            size = len(c_frags)
            links.append(dict(source=source["job_id"], origin=src_actor, reader=op["actor"],
                              project=child["project"], open_seq=op["seq"], child=child["job_id"],
                              child_seq=child["seq"], matching=overlap, windows=size,
                              reuse=overlap >= 30 and 10 * overlap >= size, strict=child["strict"]))
    return links


def reciprocal_contacts(messages, actors, clock, cap):
    """Derive ties before using project labels. Require direct reads in both directions."""
    starts = {a: sorted(s for (who, _), s in clock.items() if who == a) for a in actors}
    edges = [set(), set()]
    for m in messages.values():
        if m["scope"] != "direct":
            continue
        a = m["sender"]
        for b, seq in m["reads"].items():
            late = m["turn"] > cap // 2
            if (bisect_right(starts[b], seq) > cap // 2) == late:
                edges[int(late)].add((a, b))
    early, late = [{(a, b) for a, b in pairs if a < b and (b, a) in pairs} for pairs in edges]
    graph = defaultdict(set)
    for a, b in early:
        graph[a].add(b)
        graph[b].add(a)
    seen, groups = set(), []
    for a in sorted(graph):
        if a in seen:
            continue
        todo, group = [a], set()
        while todo:
            b = todo.pop()
            if b not in group:
                group.add(b)
                todo.extend(graph[b] - group)
        groups.append(sorted(group))
        seen.update(group)
    return dict(early=sorted(early), late=sorted(late), repeated=sorted(early & late),
                early_components=groups)


def contact_alignment(groups, panel):
    """Early links vs late project choices, conditioning on observable participation.

    Under a within-team permutation of intact late histories, the expected
    match rate on these edges is the all-pairs match rate among eligible actors.
    """
    late = {a: _leader(Counter(r["late"])) for a, r in panel.items()}
    late = {a: p for a, p in late.items() if p}

    def matches(pairs):
        valid = [late[a] == late[b] for a, b in pairs if a in late and b in late]
        return dict(eligible=len(valid), same=sum(valid), rate=sum(valid)/len(valid) if valid else None)

    def clique_matches(cliques):
        elig = same = 0
        for group in cliques:
            labels = [late[a] for a in group if a in late]
            m = len(labels)
            elig += m * (m - 1) // 2
            same += sum(c * (c - 1) // 2 for c in Counter(labels).values())
        return dict(eligible=elig, same=same, rate=same / elig if elig else None)

    return dict(reciprocal=matches(groups["early"]),
                within_component=clique_matches(groups["early_components"]),
                all_pairs=clique_matches([late]))


def switch_counts(candidates):
    """Restrict the first transition to two opportunities, with coverage reported."""
    by_actor = defaultdict(list)
    for j in candidates:
        if "public_quality" in j:
            by_actor[j["actor"]].append(j)
    repeats = [sorted(group, key=lambda j: (j["turn"], j["queued_ms"], int(j["job_id"][1:])))
               for group in by_actor.values() if len(group) > 1]
    any_change = sum(len({j["project"] for j in g}) > 1 for g in repeats)
    n = sum(g[0]["project"] != g[1]["project"] for g in repeats)
    return dict(repeat_submitters=len(repeats), any_switchers=any_change, first_two_switches=n,
                first_two_switch_share=n/len(repeats) if repeats else None)


def _leader(counts):
    best = counts.most_common(2)
    return best[0][0] if best and (len(best) == 1 or best[0][1] > best[1][1]) else None


def trajectories(actors, jobs, cap):
    """Comparable in every arm, including private workspaces with no peer messages."""
    panel = {}
    for actor in actors:
        valid = sorted((j for j in jobs if j["actor"] == actor and j["valid"]),
                       key=lambda j: (j["seq"], j["queued_ms"], int(j["job_id"][1:])))
        changes = [dict(before=x["job_id"], after=y["job_id"], turn=y["turn"], seq=y["seq"],
                        origin=x["project"], target=y["project"])
                   for x, y in zip(valid, valid[1:]) if x["project"] != y["project"]]
        early, late = (Counter(j["project"] for j in valid if (j["turn"] > cap//2) == second)
                       for second in (False, True))
        p = _leader(early)
        stable = p if p and p == _leader(late) else None
        panel[actor] = dict(valid=len(valid), first=valid[0]["project"] if valid else None,
                            first_two_switch=valid[0]["project"] != valid[1]["project"] if len(valid) >= 2 else None,
                            changes=changes, early=dict(early), late=dict(late), stable=stable,
                            stable_gain=bool(stable and any(j["strict"] and j["project"] == stable for j in valid)))
    return panel


def switch_evidence(labels, panel, messages, work):
    """Audit reported cues at actual changes, even outside the opening coding window.

    The analyst supplies semantics and chooses evidence, never its chronology.
    A member's prior offer or work on the project limits attribution to a peer.
    """
    switches = {x["after"]: (a, x) for a, row in panel.items() for x in row["changes"]}
    seen, rows = set(), []
    for item in labels:
        key = item["after"]
        if key not in switches or key in seen:
            raise ValueError("Expected a unique switch between valid submissions")
        seen.add(key)
        a, x = switches[key]
        peer, own = item.get("cue"), item.get("initiative")
        kind = item.get("cue_type")
        if (item["target"] != x["target"] or not (peer or own)
                or (kind not in {"request", "method", "general"} if peer else kind is not None)):
            raise ValueError("Invalid project or evidence type")
        exposure = announcement = None
        if peer:
            exposure = messages[peer]["reads"].get(a)
            if messages[peer]["sender"] == a or not exposure or exposure >= x["seq"]:
                raise ValueError("Peer cue must be received before the new submission decision")
        if own:
            announcement = messages[own]["decision"]
            if messages[own]["sender"] != a or announcement >= x["seq"]:
                raise ValueError("Initiative must precede the member's new submission")
        first = min([x["seq"]] + ([announcement] if announcement else []) +
                    [r["seq"] for r in work if r["actor"] == a and r["project"] == x["target"]])
        if not exposure:
            timing = "initiative_only"
        elif first <= exposure:
            timing = "existing_interest"
        else:
            timing = "cue_first"
        rows.append(dict(actor=a, **x, cue=peer, cue_type=kind, receipt=exposure,
                         initiative=own, initiative_seq=announcement, first_signal=first, timing=timing))
    return rows


def classify(messages, labels, actors, projects, cap):
    """Validate outcome-blind labels. An acknowledgment never backdates a decision."""
    declarations, proposals, used = defaultdict(list), defaultdict(list), set()
    for row in labels:
        mid = row["id"]
        if mid not in messages or mid in used or row.keys() - {"id", "commit", "accept", "propose", "crowding"}:
            raise ValueError("Missing, unknown or repeated message label")
        used.add(mid)
        m = messages[mid]
        if ("commit" not in row and not row.get("propose")) or m["turn"] > cap:
            raise ValueError("Empty label or message outside coding horizon")
        a = m["sender"]
        for peer, project in row.get("propose", {}).items():
            if peer not in actors or a == peer or project not in projects:
                raise ValueError("Invalid proposed assignment")
            if peer in m["reads"]:
                proposals[peer].append((m["reads"][peer], mid, project))
        if "commit" in row:
            if row["commit"] not in projects or type(row.get("crowding", False)) is not bool:
                raise ValueError("Invalid project commitment")
            declarations[a].append(row)
        elif "accept" in row or "crowding" in row:
            raise ValueError("An acknowledgment needs a commitment")
    changes, confirmations = [], []
    first_read = {a: min((m["reads"][a] for m in messages.values() if a in m["reads"]), default=None)
                  for a in actors}
    for a, rows in declarations.items():
        prior, history = None, set()
        for row in sorted(rows, key=lambda r: messages[r["id"]]["decision"]):
            mid, p = row["id"], row["commit"]
            m = messages[mid]
            seq = m["decision"]
            if prior and seq == prior["decision"]:
                raise ValueError("Multiple commitments in one decision")
            available = sorted((s, k, t) for s, k, t in proposals[a] if s < seq)
            match = {k: s for s, k, t in available if t == p}
            ref = row.get("accept")
            if "accept" in row and ref not in match:
                raise ValueError(f"{mid} needs a matching, earlier peer receipt")
            if prior and p == prior["project"]:
                if ref:
                    confirmations.append(dict(actor=a, decision=mid, proposal=ref, project=p,
                                              receipt=match[ref], committed_seq=prior["decision"]))
                continue
            if prior:
                fresh = {k: s for k, s in match.items() if s > prior["decision"]}
                if ref in fresh:
                    kind = "explicit"
                elif ref:
                    kind = "earlier_exposure"
                elif match:
                    kind = "aligned_only"
                elif row.get("crowding"):
                    kind = "self_rebalance"
                else:
                    kind = "unattributed"
                changes.append(dict(actor=a, prior=prior["id"], prior_seq=prior["decision"],
                                    origin=prior["project"], target=p,
                                    decision=mid, turn=m["turn"], seq=seq, kind=kind, proposal=ref,
                                    receipt=match.get(ref), matching=match, return_to_prior=p in history,
                                    crowding=row.get("crowding", False),
                                    competing=[k for s, k, t in available if s > prior["decision"] and t != p],
                                    prior_peer_read=first_read[a] is not None and first_read[a] < seq))
            history.add(p)
            prior = dict(id=mid, project=p, decision=seq)
    return sorted(changes, key=lambda r: r["seq"]), confirmations


def proposal_fates(messages, labels, clock):
    """Every directed proposal, including those never read or already acted on."""
    result = []
    decisions = defaultdict(list)
    for row in labels:
        m = messages[row["id"]]
        if "commit" in row:
            decisions[m["sender"]].append((m["decision"], row["commit"], row))
    for row in labels:
        mid = row["id"]
        m = messages[mid]
        for a, p in row.get("propose", {}).items():
            read = m["reads"].get(a)
            prior = [q for q in decisions[a] if read and q[0] < read]
            previous = max(prior, key=lambda x: x[0])[1] if prior else None
            later = sorted((q for q in decisions[a] if read and q[0] > read), key=lambda x: x[0])
            if read is None:
                outcome = "unread"
            elif previous == p:
                outcome = "already_committed"
            elif not any(who == a and seq > read for (who, _), seq in clock.items()):
                outcome = "no_opportunity"
            elif not later:
                outcome = "no_later_declaration"
            elif later[0][1] != p:
                outcome = "different_choice"
            elif later[0][2].get("accept") == mid:
                outcome = "acknowledged"
            else:
                outcome = "compatible"
            result.append(dict(id=mid, source=m["sender"], actor=a, project=p, receipt=read,
                               previous=previous, outcome=outcome))
    return result


def file_proposals(notices, timeline, outputs, completed, jobs, actors, projects):
    """A file open is weaker than the proposal text returning in a tool result.

    Bind the writer to a prior open of that inode by the same process. Writable
    closes themselves have no actor. A later board match is never an acknowledgment.
    """
    rows = []
    for note in notices:
        write = note["write_seq"]
        if type(write) is not int or not 1 <= write <= len(timeline) or not note["text"].strip():
            raise ValueError("Missing file proposal")
        event = timeline[write-1]
        digest = sha256(note["text"].encode()).hexdigest()
        if event["event"] != "project_close_write" or event.get("sha256") != digest:
            raise ValueError("Changed file proposal")
        key = ("path", "inode", "pid")
        prior = next((r for r in reversed(timeline[:write-1]) if r["event"] in ("project_open", "project_close_write")
                      and all(r.get(k) == event[k] for k in key)), None)
        if (not prior or prior["event"] != "project_open" or prior["actor"] != note["author"]
                or prior["actor"] not in actors):
            raise ValueError("Unresolved file author")
        for a, project in note["propose"].items():
            if a not in actors or a == prior["actor"] or project not in projects:
                raise ValueError("Invalid file assignment")
            hits = sorted((seq, op["seq"]) for seq, batch in completed.items() for op in batch
                          if op["actor"] == a and op["seq"] > write and op["sha256"] == digest)
            shown = next((seq for seq, _ in hits if note["text"] in outputs.get(seq, "")), None)
            first = next((j for j in jobs if j["actor"] == a and j["project"] == project and j["valid"]), None)
            rows.append(dict(author=note["author"], actor=a, project=project, write_seq=write, sha256=digest,
                             open_seq=hits[0][1] if hits else None, receipt=shown,
                             first_job=first["job_id"] if first else None, first_seq=first["seq"] if first else None,
                             proposal_before_submission=shown < first["seq"] if shown and first else None))
    return rows


def follow(changes, jobs, panel, work, links, cap):
    """Stop attributing work when the member declares another project."""
    rows = []
    for i, e in enumerate(changes):
        actor, task, start = e["actor"], e["target"], e["seq"]
        stop = next((u["seq"] for u in changes[i+1:] if u["actor"] == actor), None)
        def inside(seq):
            return seq > start and (stop is None or seq < stop)
        own = [j for j in jobs if j["actor"] == actor and j["valid"]]
        after = [j for j in own if inside(j["seq"])]
        here = [j for j in after if j["project"] == task]
        evidence_rows = [r for r in work if r["actor"] == actor and r["project"] == task]
        later_work = [r for r in evidence_rows if inside(r["seq"])]
        before = e["receipt"] or start
        origin_work = [r for r in work if r["actor"] == actor and r["project"] == e["origin"]
                       and e["prior_seq"] <= r["seq"] < before]
        prior_target = any(j["seq"] < start and j["project"] == task for j in own)
        peer_projects = {r["stable"] for b, r in panel.items() if b != actor and r["stable_gain"] and r["stable"] != task}
        early = any(j["turn"] <= cap//2 for j in here)
        late = any(j["turn"] > cap//2 for j in here)
        stable = early and late and panel[actor]["stable"] == task
        gain = any(j["strict"] for j in here)
        ids = {j["job_id"] for j in here}
        relay = [r for r in links if r["reuse"] and r["strict"] and
                 (r["source"] in ids or r["child"] in ids and r["open_seq"] > start)]
        rows.append(dict(e, superseded=stop is not None, prior_valid_on_target=prior_target,
                         preexisting_work=any(r["seq"] < start for r in evidence_rows),
                         prior_origin_work=bool(origin_work), prior_origin_turns=[r["turn"] for r in origin_work],
                         prior_origin_valid=any(e["prior_seq"] <= j["seq"] < before and j["project"] == e["origin"]
                                                for j in own),
                         first_valid=after[0]["project"] if after else None, submitted=bool(here),
                         jobs=[j["job_id"] for j in here], both_halves=early and late, stable=stable,
                         work_turns=[r["turn"] for r in later_work], gain=gain,
                         late_gain=any(j["strict"] and j["turn"] > cap//2 for j in here),
                         selected=any(j["selected"] for j in here), improving_relay=bool(relay),
                         complementary=stable and gain and bool(peer_projects),
                         peer_projects=sorted(peer_projects)))
    return rows


def analyze(path, *, annotations=None, export=False):
    path = Path(path)
    digest = evidence.verified_archive_digest(path, require_complete=True)
    report = analyze_cohort(path, include_scores=True, audit_turns=True)
    if (report["task"] != "portfolio" or not report["complete"] or report.get("model_identity") not in ("matched", "external")
            or report["archive_sha256"] != digest):
        raise ValueError("Expected one verified, complete portfolio")
    progress = report["progress"]
    projects = list(progress["objective"]["projects"])
    actors = sorted(report["turn_budget"]["agents"])
    cap = report["turn_budget"]["max_turns_per_agent"]
    with tarfile.open(path) as arc:
        if export:
            messages, *_ = _messages(arc, actors, projects)
            return dict(archive_sha256=digest, projects=projects, actors=actors, cap=cap, messages=messages)
        sources = {}
        for row in map(json.loads, arc.extractfile("progress.jsonl")):
            if row.get("phase") == "queued":
                if sha256(row["text"].encode()).hexdigest() != row["candidate_sha256"]:
                    raise ValueError("Changed submitted file")
                sources[row["job_id"]] = row["text"]
        tracker = CommandOpens()
        timeline = []
        for row in map(json.loads, arc.extractfile("timeline.jsonl")):
            if annotations and annotations.get("files"):
                timeline.append(row)
            tracker.observe(row)
        messages, clock, technical, outputs = _messages(arc, actors, projects)
    ownership = report["ownership"]["projects"]
    strict = {j["job_id"] for p in ownership.values() for j in p["changes"] if j["kind"] == "strict_gain"}
    winners = {p["selected"]["job_id"] for p in ownership.values() if p["selected"]}
    jobs = [dict(job_id=j["job_id"], actor=j["actor"], project=j["project"], turn=j["turn"],
                 candidate_sha256=j["candidate_sha256"], elapsed_ms=j["elapsed_ms"], queued_ms=j["queued_ms"],
                 valid="public_quality" in j, strict=j["job_id"] in strict, selected=j["job_id"] in winners,
                 seq=clock[j["actor"], j["turn"]]) for j in progress["candidates"]]
    jobs.sort(key=lambda j: (j["seq"], j["queued_ms"], int(j["job_id"][1:])))
    panel = trajectories(actors, jobs, cap)
    for a, row in panel.items():
        notice = report["portfolio"]["completion_notice_turn"].get(a)
        row["notice_turn"] = notice
        for switch in row["changes"]:
            switch["after_notice"] = notice is not None and switch["turn"] > notice
    opens = [op for group in tracker.completed.values() for op in group]
    links = handoffs(jobs, opens, sources)
    work = [dict(actor=a, turn=t, seq=clock[a, t], project=labels[0]) for a in actors
            for t, labels in technical[a].items() if len(labels) == 1]
    contacts = reciprocal_contacts(messages, actors, clock, cap) if report["comms_mode"] == "native" else None
    if contacts is not None:
        contacts["late_submissions"] = contact_alignment(contacts, panel)
    out = dict(schema="swarmorg-reallocation-v1", archive_sha256=digest, arm=report.get("interaction_arm"),
               model_identity=report["model_identity"],
               projects=projects, cap=cap, members=panel, jobs=jobs, handoffs=links, explicit_work=work,
               message_count=len(messages), contacts=contacts, changes=None, confirmations=None,
               **switch_counts(progress["candidates"]))
    if annotations is not None:
        if (annotations["archive_sha256"] != digest or type(annotations["through_turn"]) is not int
                or not 1 <= annotations["through_turn"] <= cap
                or (not messages and (annotations["labels"] or not annotations.get("files")))):
            raise ValueError("Incorrect annotation source, horizon or missing message channel")
        labels = annotations["labels"]
        if annotations.get("switches"):
            out["switch_evidence"] = switch_evidence(annotations["switches"], panel, messages, work)
        if messages:
            events, same = classify(messages, labels, actors, projects, annotations["through_turn"])
            out.update(changes=follow(events, jobs, panel, work, links, cap), confirmations=same,
                       proposals=proposal_fates(messages, labels, clock),
                       through_turn=annotations["through_turn"], labeled_messages=len(labels))
        if annotations.get("files"):
            out["file_proposals"] = file_proposals(annotations["files"], timeline, outputs, tracker.completed,
                                                   jobs, actors, projects)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--export-messages", action="store_true", help="Operator-only coding sheet, no outcomes")
    mode.add_argument("--annotations", type=Path)
    args = ap.parse_args()
    notes = json.loads(args.annotations.read_bytes(), object_pairs_hook=unique_fields) if args.annotations else None
    print(json.dumps(analyze(args.archive, annotations=notes, export=args.export_messages), indent=2))


if __name__ == "__main__":
    main()
