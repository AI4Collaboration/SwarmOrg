"""Replay the primary paired contrasts on de-identified, already bound technical ratings."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from swarmorg import episodes, evidence, specialization, technical
from swarmorg.scoring import unique_fields


def validate(data, books):
    roster = data["roster"]
    domains = data["domain"]
    if (not roster or len({z["sha"] for z in roster.values()}) != len(roster)
            or set(domains) != {z["task"] for z in roster.values()}
            or len(set(domains.values())) != len(domains) or set(domains.values()) != set(books)):
        raise ValueError("Archive or dictionary mismatch")
    pairs = defaultdict(dict)
    signature = {}
    for team, z in roster.items():
        key, arm = z["pair"], z["arm"]
        ids = tuple(z[k] for k in ("model", "task", "repeat", "N"))
        if (signature.setdefault(key, ids) != ids or arm in pairs[key] or z["responses"] < 4
                or z["N"] < 1 or not z["sha"]):
            raise ValueError("Invalid pair")
        pairs[key][arm] = team
    if any(set(v) != {"interactive", "independent"} for v in pairs.values()):
        raise ValueError("Missing arm")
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
    return pairs


def work(row, axis, *, panel=None):
    if not row["success"] or row["source"] not in ("local", "extra"):
        return None
    codes = specialization.focus(row, axis, panel=panel)
    if codes:
        return specialization.Work(row["label"], row["uid"], row["actor"], row["start"],
                                   row["end"], row["turn"], row["last_turn"], codes)
    return None


def study(data, books):
    """All contrasts are interactive minus independent. Unknown codes stay in agreement."""
    pairs = validate(data, books)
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
        gaps = {}
        for pair, names in pairs.items():
            a, b = (runs[names[k]]["persistence"] for k in ("interactive", "independent"))
            gaps[pair] = a-b if a is not None and b is not None else None
        agreement = {}
        for task in data["domain"]:
            rows = ratings[task]
            identified = [v for v in rows if not set(v) & {technical.OUTSIDE, technical.UNKNOWN}]
            agreement[task] = dict(full=specialization.reliability(rows),
                                   identified=specialization.reliability(identified))
        results[axis] = dict(agreement=agreement, teams=runs, gaps=gaps,
                             test=episodes.paired_test(list(gaps.values())))
    # Preserve both planned hypotheses even if one is entirely missing.
    floor = 0
    for i, p in enumerate(sorted((v["test"] for v in results.values()),
                                 key=lambda v: v["p"] if v["p"] is not None else 1)):
        if p["p"] is None:
            p["holm"] = None
        else:
            floor = min(1, max(floor, (2-i)*p["p"]))
            p["holm"] = floor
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
