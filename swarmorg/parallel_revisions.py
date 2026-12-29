"""Offline replay of overlapping revisions in the released SwarmOrg size pilot."""
import argparse
from collections import defaultdict
import gzip
from hashlib import sha256
from io import BytesIO
from itertools import combinations
import json
from pathlib import Path

from swarmorg.progress import score_progress
from swarmorg.reallocation import handoffs
from swarmorg.timeline import audit_timeline


def direct_reads(comms):
    """First receipt of each direct message per reader, in rounded milliseconds."""
    messages = {m["id"]: m for m in comms["messages"]}
    reads = defaultdict(dict)
    for entry in comms["receipts"]:
        if entry["op"] != "read":
            continue
        actor = entry["actor"]
        for item in entry["messages"]:
            message = messages[item["id"]]
            if message["scope"] != "direct" or message["sender"] == actor:
                continue
            if actor not in message["recipients"] or item["sender"] != message["sender"]:
                raise ValueError("Inconsistent direct message receipt")
            reads[message["sender"], actor].setdefault(
                item["id"], (round(message["t_s"] * 1000), round(entry["t_s"] * 1000)))
    return reads


def shared_messages(source, left, right, reads):
    """Both received the same message from the source author before their decisions."""
    def received(child):
        entries = reads.get((source["actor"], child["actor"]), {})
        # Exclude ambiguous boundaries between rounded bus times and truncated journal times.
        return {mid for mid, (sent, read) in entries.items()
                if sent >= source["elapsed_ms"] + 2 and (read + 1) * 1_000_000 < child["decision_ns"]}

    return sorted(received(left) & received(right))


def overlaps(jobs, links, reads, selected, threshold=10):
    """One first matching submission per reader and source. Preserve separate source IDs."""
    readers = defaultdict(dict)
    records = defaultdict(list)
    for link in sorted(links, key=lambda x: (x["child_seq"], int(x["child"][1:]))):
        if link["matching"] < 30 or 100 * link["matching"] < threshold * link["windows"]:
            continue
        source, child = link["source"], link["child"]
        if source in jobs and child in jobs:
            reader = jobs[child]["actor"]
            readers[source].setdefault(reader, link)
            if jobs[child]["strict"]:
                records[source, reader].append(child)

    pairs = []
    for source, group in readers.items():
        for a, b in combinations(group.values(), 2):
            # A second reader appearing only after a submission decision is sequential.
            if max(a["open_seq"], b["open_seq"]) >= min(a["child_seq"], b["child_seq"]):
                continue
            x, y = a["child"], b["child"]
            left, right = jobs[x], jobs[y]
            both_pending = max(left["queue_order"], right["queue_order"]) < min(
                left["delivery_order"], right["delivery_order"])
            # A later attempt by the same reader must still match this source.
            after = (max(left["elapsed_ms"], right["elapsed_ms"]) + 1) * 1_000_000
            later = [jid for job in (left, right) for jid in records[source, job["actor"]]
                     if jobs[jid]["decision_ns"] >= (job["elapsed_ms"] + 1) * 1_000_000]
            pairs.append(dict(source=source, revisions=[x, y], later_records=later,
                              after_both=[jid for jid in later if jobs[jid]["decision_ns"] >= after],
                              records=int(left["strict"]) + int(right["strict"]),
                              both_pending=both_pending, selected=selected in (x, y),
                              shared_messages=shared_messages(jobs[source], left, right, reads)))
    # Earliest completed pair of decisions, with ties resolved without looking at outcomes.
    return sorted(pairs, key=lambda p: (jobs[p["revisions"][1]]["seq"],
                                        jobs[p["revisions"][0]]["seq"], int(p["source"][1:])))


def analyze_team(reg, progress, timeline, comms):
    cell = reg["size_cell"]
    audit = audit_timeline(BytesIO(timeline), keep_opens=True)
    clock = {(a, t): (seq, ns) for seq, (a, t, ns, call) in audit["messages"].items() if call is None}
    report = score_progress(BytesIO(progress))
    if (report["objective"] != reg["objective"] or report["responses"] != len(clock)
            or len(audit["exits"]) != cell["population"]):
        raise ValueError("Registration, progress and timeline disagree")
    code, queued, delivered = {}, {}, {}
    for i, event in enumerate(map(json.loads, progress.splitlines())):
        if event.get("phase") == "queued":
            queued[event["job_id"]] = i
            code[event["job_id"]] = event["text"]
        elif event.get("phase") == "delivered":
            delivered[event["job_id"]] = i
    records = {r["job_id"] for r in report["best_so_far"] if not r.get("replaced_tie")}
    jobs = {}
    for row in report["candidates"]:
        jid = row["job_id"]
        seq, ns = clock[row["actor"], row["turn"]]
        jobs[jid] = dict(row, valid="public_quality" in row, strict=jid in records,
                         seq=seq, decision_ns=ns, queue_order=queued[jid], delivery_order=delivered[jid])
    opens = [op for group in audit["command_opens"].values() for op in group]
    links = handoffs(list(jobs.values()), opens, code)
    reads = direct_reads(json.loads(gzip.decompress(comms)))
    rows = []
    for project, spec in report["objective"]["projects"].items():
        if spec["objective"]["verification"] != "docker_eval":
            continue
        eligible = {k: j for k, j in jobs.items() if j["project"] == project and j["valid"]
                    and j.get("score_eligible", True)}
        selected = report["portfolio"]["projects"][project]["job_id"]
        comparisons = [l for l in links if l["source"] in eligible and l["child"] in eligible]
        rows.append(dict(cell=cell["id"], model=cell["model"], population=cell["population"],
                         project=project, valid=len(eligible), compared=len({l["child"] for l in comparisons}),
                         pairs={str(t): overlaps(eligible, comparisons, reads, selected, t)
                                for t in (5, 10, 15)}))
    return rows


def summarize(rows, threshold="10", first=False):
    """Count each team and each team-project once for each condition."""
    groups = [(r["cell"], r["pairs"][threshold][:1] if first else r["pairs"][threshold]) for r in rows]

    def count(test):
        cells = [cell for cell, pairs in groups if any(test(p) for p in pairs)]
        return dict(teams=len(set(cells)), projects=len(cells))

    return dict(teams=len({cell for cell, _ in groups}), projects=len(groups),
                valid=sum(r["valid"] for r in rows), compared=sum(r["compared"] for r in rows),
                overlap=count(lambda p: True),
                any_record=count(lambda p: p["records"] > 0),
                both_records=count(lambda p: p["records"] == 2),
                both_pending=count(lambda p: p["both_pending"]),
                both_pending_records=count(lambda p: p["both_pending"] and p["records"] == 2),
                selected=count(lambda p: p["selected"]),
                neither_record=count(lambda p: p["records"] == 0),
                later_record_after_neither=count(lambda p: p["records"] == 0 and p["later_records"]),
                later_record_after_both=count(lambda p: p["records"] == 0 and p["after_both"]),
                shared_message=count(lambda p: p["shared_messages"]),
                shared_message_records=count(lambda p: p["shared_messages"] and p["records"] == 2))


def replay(root, *, details=False):
    root = root.resolve()
    manifest = (root / "SHA256SUMS").read_bytes()
    checksums = {}
    for line in manifest.decode().splitlines():
        digest, name = line.split("  ", 1)
        if name in checksums or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Duplicate or unsafe path in release manifest")
        checksums[name] = digest

    def read(name):
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Path outside release")
        data = path.read_bytes()
        if sha256(data).hexdigest() != checksums[name]:
            raise ValueError(f"Checksum mismatch for {name}")
        return data

    rows, seen, solo = [], set(), 0
    for name in sorted(checksums):
        if not name.endswith("/registration.json"):
            continue
        reg = json.loads(read(name))
        cell = reg["size_cell"]
        if (reg["task"] != "portfolio" or cell["id"] in seen or cell["population"] != reg["population"]
                or cell["arm"] != reg["interaction_arm"] or cell["tasks"] != list(reg["objective"]["projects"])):
            raise ValueError(f"Invalid or repeated cell in {name}")
        seen.add(cell["id"])
        if cell["arm"] == "solo" and cell["population"] == 1:
            solo += 1
            continue
        if cell["arm"] != "interactive" or cell["population"] < 2:
            raise ValueError(f"Unexpected arm in {name}")
        folder = name.rsplit("/", 1)[0]
        rows.extend(analyze_team(reg, read(f"{folder}/progress.jsonl"), read(f"{folder}/timeline.jsonl"),
                                 read(f"{folder}/comms.json.gz")))
    if not rows:
        raise ValueError("No interactive programming projects")

    def grouped(key):
        return {str(k): summarize([r for r in rows if r[key] == k]) for k in sorted({r[key] for r in rows})}

    result = dict(manifest_sha256=sha256(manifest).hexdigest(), solo_excluded=solo, summary=summarize(rows),
                  first_per_project=summarize(rows, first=True), by_model=grouped("model"),
                  by_size=grouped("population"), sensitivity={t: summarize(rows, t) for t in ("5", "15")})
    if details:
        result["projects"] = [dict(r, pairs=r["pairs"]["10"]) for r in rows]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Local copy of the public size pilot with SHA256SUMS")
    parser.add_argument("--details", action="store_true", help="Include project, job and message IDs")
    args = parser.parse_args()
    print(json.dumps(replay(args.root, details=args.details), indent=2))


if __name__ == "__main__":
    main()
