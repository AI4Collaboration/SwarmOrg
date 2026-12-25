"""Measure technical specialization per cohort using de-identified, bound ratings."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from swarmorg import evidence, specialization, technical
from swarmorg.scoring import unique_fields


def validate(data, books):
    roster = data["roster"]
    domains = data["domain"]
    if (not roster or len({z["sha"] for z in roster.values()}) != len(roster)
            or set(domains) != {z["task"] for z in roster.values()}
            or len(set(domains.values())) != len(domains) or set(domains.values()) != set(books)):
        raise ValueError("Archive or dictionary mismatch")
    for z in roster.values():
        if z["responses"] < 4 or z["N"] < 1 or not z["sha"]:
            raise ValueError("Invalid cohort")
    seen = set()
    actors = defaultdict(set)
    batches = defaultdict(list)
    for r in data["items"]:
        team, uid = r["label"], r["uid"]
        if (team not in roster or r["source"] not in ("message", "local", "extra")
                or not 0 < r["start"] <= r["end"] <= roster[team]["responses"]
                or not 0 < r["turn"] <= r["last_turn"] or not r["actor"] or uid <= 0
                or uid in seen or not isinstance(r["success"], bool)):
            raise ValueError("Invalid episode")
        seen.add(uid)
        actors[team].add(r["actor"])
        book = domains[roster[team]["task"]]
        kind = "message" if r["source"] == "message" else "work"
        for p in "AB":
            batches[book, kind, p].append([str(uid), *r[p]])
    if actors.keys() != roster.keys() or any(len(v) > roster[k]["N"] for k, v in actors.items()):
        raise ValueError("Check members and team coverage")
    for (book, kind, _), rows in batches.items():
        technical.validate(rows, {r[0] for r in rows}, books[book], kind)


def work(row, axis, *, panel=None):
    if not row["success"] or row["source"] not in ("local", "extra"):
        return None
    codes = specialization.focus(row, axis, panel=panel)
    if codes:
        return specialization.Work(row["label"], row["uid"], row["actor"], row["start"],
                                   row["end"], row["turn"], row["last_turn"], codes)
    return None


def study(data, books):
    """Report persistence and agreement. Unknown codes stay in agreement."""
    validate(data, books)
    roster = data["roster"]
    results = {}
    for axis, column in (("M", 0), ("O", 1)):
        ratings = defaultdict(list)
        local = defaultdict(list)
        for r in data["items"]:
            if r["source"] != "local" or not r["success"]:
                continue
            team = r["label"]
            task = roster[team]["task"]
            ratings[task].append((r["A"][column], r["B"][column]))
            x = work(r, axis)
            if x:
                local[team].append(x)
        runs = {team: specialization.measure(local[team], z["responses"]) for team, z in roster.items()}
        agreement = {}
        for task in data["domain"]:
            rows = ratings[task]
            identified = [v for v in rows if not set(v) & {technical.OUTSIDE, technical.UNKNOWN}]
            agreement[task] = dict(full=specialization.reliability(rows),
                                   identified=specialization.reliability(identified))
        results[axis] = dict(agreement=agreement, teams=runs)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("books", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Use a fresh output file")
    data, books = (json.loads(p.read_bytes(), object_pairs_hook=unique_fields)
                   for p in (args.data, args.books))
    evidence.write_json(args.out, study(data, books))


if __name__ == "__main__":
    main()
