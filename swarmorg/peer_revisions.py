"""Follow same-project code reuse from a public submission to the team's final choice."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile

from swarmorg import evidence
from swarmorg.portfolio import improvement
from swarmorg.progress import score_progress
from swarmorg.reallocation import handoffs
from swarmorg.timeline import audit_timeline


def incumbents(journal, records):
    """Look up the public leader immediately before each queue and delivery event."""
    leaders, before = {}, {}
    for event in journal:
        phase = event["phase"]
        jid = event["job_id"]
        if phase == "queued":
            before[jid] = {"project": event["project"]}
        row = before[jid]
        row[phase] = leaders.get(row["project"])
        # The existing portfolio replay decides when a tie can replace the leader.
        if phase == "delivered" and jid in records:
            leaders[row["project"]] = jid
    return before, leaders


def count_revisions(jobs, links, quality, before, selected, *, percent=10, first=False):
    """Count a child once, even if its code matches multiple opened versions."""
    sources = defaultdict(set)
    for link in links:
        matched = link["reuse"] if percent == 10 else (
            link["matching"] >= 30 and 100 * link["matching"] >= percent * link["windows"])
        if matched:
            sources[link["child"]].add(link["source"])

    counts = dict(revisions=0, multiple_sources=0, beat_source=0, tied_source=0,
                  beat_at_queue=0, beat_at_delivery=0, selected_revisions=0, selected_ties=0)
    readers = set()
    for jid in sorted(sources, key=lambda k: (jobs[k]["seq"], int(k[1:]))):
        reader = jobs[jid]["actor"]
        if first and reader in readers:
            continue
        readers.add(reader)
        strongest = max(quality[s] for s in sources[jid])
        value = quality[jid]
        queued = quality[before[jid]["queued"]]
        delivered = quality[before[jid]["delivered"]]
        if not strongest <= queued <= delivered:
            raise ValueError("A source or incumbent is inconsistent with the public board")
        counts["revisions"] += 1
        counts["multiple_sources"] += len(sources[jid]) > 1
        counts["beat_source"] += value > strongest
        counts["tied_source"] += value == strongest
        counts["beat_at_queue"] += value > queued
        counts["beat_at_delivery"] += value > delivered
        counts["selected_revisions"] += jid == selected
        counts["selected_ties"] += jid == selected and value == delivered
    return counts


def analyze_team(reg, progress, timeline):
    """Use public replay for quality and selection, and receipt order for exact-file handoffs."""
    cell = reg["size_cell"]
    trace = audit_timeline(BytesIO(timeline), keep_opens=True)
    clock = {(a, turn): seq for seq, (a, turn, _, call) in trace["messages"].items() if call is None}
    report = score_progress(BytesIO(progress))
    if (report["objective"] != reg["objective"] or report["responses"] != len(clock)
            or len(trace["exits"]) != cell["population"]):
        raise ValueError("Mismatched registration, journal or timeline")
    projects = report["objective"]["projects"]
    records = {r["job_id"] for r in report["best_so_far"]}
    journal = [event for event in map(json.loads, progress.splitlines())
               if event.get("phase") in ("queued", "delivered")]
    before, leaders = incumbents(journal, records)
    code = {r["job_id"]: r["text"] for r in journal if r["phase"] == "queued"}
    jobs = {}
    for candidate in report["candidates"]:
        jid = candidate["job_id"]
        strict = (jid in records and before[jid]["delivered"] is not None
                  and not candidate.get("replaced_tie"))
        jobs[jid] = dict(candidate, valid="public_quality" in candidate, strict=strict,
                         seq=clock[candidate["actor"], candidate["turn"]])
    opens = [op for group in trace["command_opens"].values() for op in group]
    links = handoffs(list(jobs.values()), opens, code)
    rows = []
    for project, spec in projects.items():
        if spec["objective"]["verification"] != "docker_eval":
            continue
        selected = report["portfolio"]["projects"][project]["job_id"]
        if selected != leaders.get(project):
            raise ValueError("Inconsistent final project selection")
        quality = {k: improvement(spec, Fraction(j["public_quality"])) for k, j in jobs.items()
                   if j["project"] == project and j["valid"] and j.get("score_eligible", True)}
        comparisons = [r for r in links if r["project"] == project
                       and r["source"] in quality and r["child"] in quality]
        args = jobs, comparisons, quality, before, selected
        row = dict(cell=cell["id"], population=cell["population"], project=project,
                   valid=len(quality), compared=len({r["child"] for r in comparisons}),
                   selected=int(selected is not None))
        for threshold in (5, 10, 15):
            row[str(threshold)] = count_revisions(*args, percent=threshold)
        row["first_per_reader"] = count_revisions(*args, first=True)
        rows.append(row)
    return rows


def summarize(rows):
    """Pool distinct versions. Also count teams and team-projects to expose concentration."""
    out = dict(teams=len({r["cell"] for r in rows}), team_projects=len(rows))
    for key in ("valid", "compared", "selected"):
        out[key] = sum(r[key] for r in rows)
    for sample in ("5", "10", "15", "first_per_reader"):
        counts = Counter()
        for row in rows:
            counts.update(row[sample])
        for key in ("revisions", "beat_at_delivery", "selected_revisions"):
            cells = [r["cell"] for r in rows if r[sample][key]]
            counts[key + "_teams"] = len(set(cells))
            counts[key + "_projects"] = len(cells)
        out[sample] = dict(counts)
    return out


def release(root, manifest):
    """Read the required files from the public bucket layout, checking each digest."""
    checksums = {}
    for line in manifest.decode().splitlines():
        digest, name = line.split("  ", 1)
        if name in checksums or Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Duplicate or unsafe path in release manifest")
        checksums[name] = digest

    def read(name):
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()):
            raise ValueError("File outside release")
        data = path.read_bytes()
        if sha256(data).hexdigest() != checksums[name]:
            raise ValueError(f"Checksum mismatch for {name}")
        return data

    for name in sorted(checksums):
        if name.endswith("/registration.json"):
            folder = name.rsplit("/", 1)[0]
            yield json.loads(read(name)), lambda entry, base=folder: read(f"{base}/{entry}")


def pilot(root):
    from swarmorg import portfolio_pilot

    audit = portfolio_pilot.check(portfolio_pilot.plan(), root)
    if not audit["ready"]:
        raise ValueError("Incomplete default pilot. Analyze completed archives separately.")
    for cell in audit["complete"]:
        folder = root / cell

        def read(name, path=folder):
            return (path / name).read_bytes()
        yield json.loads(read("registration.json")), read


def sealed(root):
    for path in ([root] if root.is_file() else evidence.archive_targets(root)):
        evidence.verified_archive_digest(path, require_complete=True)
        with tarfile.open(path) as arc:
            def read(name):
                return arc.extractfile(name).read()
            yield json.loads(read("registration.json")), read


def replay(root, *, per_project=False):
    manifest = None
    if (root / "SHA256SUMS").is_file():
        manifest = (root / "SHA256SUMS").read_bytes()
        cells = release(root, manifest)
    elif (root / "plan.json").is_file():
        cells = pilot(root)
    else:
        cells = sealed(root)
    seen, rows, solo = set(), [], 0
    for reg, read in cells:
        cell = reg["size_cell"]
        if (reg["task"] != "portfolio" or reg["population"] != cell["population"]
                or reg["interaction_arm"] != cell["arm"] or cell["id"] in seen
                or cell["tasks"] != list(reg["objective"]["projects"])):
            raise ValueError("Mismatched or repeated size-pilot cell")
        seen.add(cell["id"])
        if cell["arm"] == "solo" and cell["population"] == 1:
            solo += 1
            continue
        if cell["arm"] != "interactive" or cell["population"] < 2:
            raise ValueError("Unexpected size-pilot arm")
        rows.extend(analyze_team(reg, read("progress.jsonl"), read("timeline.jsonl")))
    if not rows:
        raise ValueError("No interactive programming projects")
    sizes = sorted({r["population"] for r in rows})
    report = dict(solo_excluded=solo, summary=summarize(rows),
                  by_size={str(n): summarize([r for r in rows if r["population"] == n]) for n in sizes})
    if manifest is not None:
        report["manifest_sha256"] = sha256(manifest).hexdigest()
    if per_project:
        report["projects"] = rows
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path,
                        help="Public release, complete pilot directory or sealed size-pilot archives")
    parser.add_argument("--per-project", action="store_true", help="Include counts for each team and project")
    args = parser.parse_args()
    print(json.dumps(replay(args.root, per_project=args.per_project), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
