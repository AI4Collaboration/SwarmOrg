"""Select tasks using a single common pilot and a separate construction for each task."""
import argparse
from fractions import Fraction
from hashlib import sha256
import json
from math import isqrt
from pathlib import Path

KATO = "navier-stokes-kato-h3"
MIN_PROGRESS = Fraction(1, 10_000)
MIN_HEADROOM_RATIO = Fraction(103, 100)


def score_ratio(before, after, direction, *, squared=False):
    """Orient positive scores so that a larger ratio always means a better result."""
    if before is None or after is None or before <= 0 or after <= 0:
        return None
    ratio = Fraction(after, before) if direction == "maximize" else Fraction(before, after)
    if squared:
        # Kato stores squared amplitudes. Both inclusive thresholds lie on this grid.
        unit = 10**50
        return Fraction(isqrt(ratio.numerator * unit**2 // ratio.denominator), unit)
    return ratio


def improvement(before, after, direction, *, squared=False):
    if not before or after is None:
        return None
    if squared:
        return score_ratio(before, after, direction, squared=True) - 1
    return (after - before if direction == "maximize" else before - after) / abs(before)


def assess(task, row, score, reference):
    """Replay distinct valid submissions in host order, with no cross-run inputs."""
    if (row["model"], row["seed"], row["population"], row["responses"]) != ("astra", 7281, 16, 256):
        raise ValueError(f"Expected the complete 16-member Astra primary for {task}")
    direction = row["direction"]
    if direction not in ("maximize", "minimize"):
        raise ValueError(f"Unknown direction for {task}")
    records, seen, previous = [], set(), 0
    for digest, count in row["events"]:
        if not previous <= count <= 256 or digest in seen:
            raise ValueError(f"Duplicate or out-of-order candidate for {task}")
        seen.add(digest)
        previous = count
        key = score(digest)
        if not records or (key > records[-1][1] if direction == "maximize" else key < records[-1][1]):
            records.append((count, key))

    def at(budget):
        return next((k for i, k in reversed(records) if i <= budget), None)

    def gain(a, b):
        return improvement(a, b, direction, squared=task == KATO)

    end = at(256)
    second_half, last_quarter = gain(at(128), end), gain(at(192), end)
    ratio = score_ratio(end, reference, direction, squared=task == KATO)
    if len(records) < 3:
        status = "too_few_records"
    elif second_half is None or second_half < MIN_PROGRESS:
        status = "insufficient_progress"
    elif task == KATO and abs(end / Fraction(13689, 8000) - 1) <= Fraction(1, 10**12):
        status = "local_plateau"
    elif ratio is None:
        status = "unconfirmed_headroom"
    elif ratio < MIN_HEADROOM_RATIO:
        status = "insufficient_headroom"
    else:
        status = "eligible"

    def percent(x):
        return float(100 * x) if x is not None else None

    return dict(task=task, status=status, records=[[n, str(k)] for n, k in records],
                improvements=max(0, len(records) - 1), half_pct=percent(second_half),
                quarter_pct=percent(last_quarter),
                headroom_ratio=float(ratio) if ratio is not None else None,
                headroom_pct=percent(ratio - 1) if ratio is not None else None,
                reference_key=str(reference) if reference is not None else None,
                quarter_pass=last_quarter is not None and last_quarter >= MIN_PROGRESS)


def select(order, decisions):
    if len(order) != len(set(order)) or set(order) != set(decisions):
        raise ValueError("Require one primary per enrolled candidate")
    return [task for task in order if decisions[task]["status"] == "eligible"][:10]


def replay(folder, objectives, parse_candidate):
    from swarmorg.scoring import unique_fields

    order = json.loads((folder / "order.json").read_bytes(), object_pairs_hook=unique_fields)
    rows = json.loads((folder / "primaries.json").read_bytes(), object_pairs_hook=unique_fields)
    if not isinstance(order, list) or not all(isinstance(t, str) for t in order) or not isinstance(rows, dict):
        raise ValueError("Expected ordered task IDs in order.json and a mapping in primaries.json")
    decisions = {}
    for task, row in rows.items():
        if not isinstance(row, dict) or task not in objectives or objectives[task] != row.get("direction"):
            raise ValueError(f"Unknown task or changed objective direction for {task}")

        def score(digest):
            if not isinstance(digest, str) or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                raise ValueError("Invalid construction digest")
            wpath = folder / "witnesses" / (digest + ".json")
            if wpath.is_symlink():
                raise ValueError(f"Unexpected symlink witness for {task}")
            raw = wpath.read_bytes()
            if sha256(raw).hexdigest() != digest:
                raise ValueError(f"Construction digest mismatch for {task}")
            return parse_candidate(task, raw.decode("utf-8")).key

        path = folder / "references" / (task + ".json")
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink reference for {task}")
        ref = parse_candidate(task, path.read_text(encoding="utf-8")).key if path.is_file() else None
        decisions[task] = assess(task, row, score, ref)
    return dict(selected=select(order, decisions), decisions=[decisions[t] for t in order])


def main():
    from swarmorg.continuous import CATALOG
    from swarmorg.research_scoring import parse_candidate

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Fixed-size calibration evidence directory")
    args = parser.parse_args()
    try:
        result = replay(args.folder, {t: obj.direction for t, obj in CATALOG.items()}, parse_candidate)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
