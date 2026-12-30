"""Offline measurements along a swarm's selected records. Never select on these diagnostics."""
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path


_BASELINES_PATH = Path(__file__).with_name("baselines.json")
_BASELINES_CACHE: tuple[tuple[int, int, int], dict, str] | None = None


def baseline_for(task, task_sha256):
    """Offline calibration only. A different objective cannot reuse a threshold."""
    global _BASELINES_CACHE
    st = _BASELINES_PATH.stat()
    stamp = (st.st_ino, st.st_size, st.st_mtime_ns)
    if _BASELINES_CACHE is None or _BASELINES_CACHE[0] != stamp:
        raw = _BASELINES_PATH.read_bytes()
        table = json.loads(raw)
        if table.get("schema") != "swarmorg-baselines-v1":
            raise ValueError("Unknown baseline schema")
        _BASELINES_CACHE = (stamp, table, sha256(raw).hexdigest())
    _, table, table_sha256 = _BASELINES_CACHE
    ref = table["references"].get(task)
    if ref is None:
        return None
    if ref["task_sha256"] != task_sha256:
        raise ValueError(f"Baseline does not match {task}")
    return {**ref, "table_sha256": table_sha256}


def signed_gain(before, after, direction):
    """Preserve a nonzero change even when its floating approximation underflows."""
    delta = (Fraction(str(after)) - Fraction(str(before))) * (1 if direction == "maximize" else -1)
    approx = float(delta)
    return {"gain": None if delta and not approx else approx,
            "gain_exact": str(delta), "gain_sign": (delta > 0) - (delta < 0)}


def _score(record):
    return record.get("exact", record.get("value"))


def _counts(signs):
    return {"better": signs.count(1), "equal": signs.count(0), "worse": signs.count(-1),
            "unavailable": signs.count(None)}


def _details(record):
    return record.get("held_out_details") or {}


def record_change(before, after, direction):
    """Only compare adjacent records. A failed private evaluation breaks the series."""
    change = {"outcome": None}
    if "dev_score" in after:
        change["selection"] = signed_gain(before.get("public_exact", before["dev_score"]),
                                          after.get("public_exact", after["dev_score"]), direction)
        left, right = before.get("dev_details") or {}, after.get("dev_details") or {}
        if metric := right.get("quality_metric"):
            if left.get("quality_metric") != metric:
                raise ValueError("Different dev quality metrics across records")
            change["dev_quality"] = signed_gain(left[metric], right[metric], direction)
    if _score(before) is None or _score(after) is None:
        return change
    change["outcome"] = signed_gain(_score(before), _score(after), direction)
    left, right = _details(before), _details(after)
    metric = right.get("quality_metric")
    if left.get("quality_metric") != metric:
        raise ValueError("Different quality metrics across records")
    if metric:
        change["quality"] = signed_gain(left[metric], right[metric], direction)
    # Both case lists follow the same fixed order in the pinned private manifest.
    if left.get("case_ids") != right.get("case_ids"):
        raise ValueError("Different case ordering across records")
    if "case_values" in right or "case_values" in left:
        pairs = zip(left.get("case_values", []), right.get("case_values", []), strict=True)
        sign = 1 if direction == "maximize" else -1
        change["cases"] = _counts([((b > a) - (b < a)) * sign for a, b in pairs])
    return change


def _position(row):
    if row is not None:
        return {k: row.get(k) for k in ("responses", "tokens", "elapsed_ms")}
    return None


def _relative(gain, start):
    if gain and Fraction(str(start)) > 0:
        relative = 100 * Fraction(gain["gain_exact"]) / Fraction(str(start))
        return None if relative and not float(relative) else float(relative)
    return None


def _after_baseline(records, direction, reference):
    """Locate a public crossing, then follow that incumbent through all later records."""
    metric, target = reference["metric"], Fraction(reference["target"])
    result = {"status": "not_reached", "first": None, "later_records": None}
    for i, record in enumerate(records):
        if metric in ("dev_score", "exact"):
            value = record.get(metric)
        else:
            details = record.get("dev_details") or {}
            value = details.get(metric) if details.get("quality_metric") == metric else None
        if value is None:
            return {**result, "status": "unavailable"}
        score = Fraction(str(value))
        if (score >= target if direction == "maximize" else score <= target):
            end = records[-1]
            change = record_change(record, end, direction)
            change["outcome_pct"] = _relative(change["outcome"], _score(record))
            if "quality" in change:
                left = _details(record)
                change["quality_pct"] = _relative(change["quality"], left[left["quality_metric"]])
            return {"status": "reached", "first": _position(record),
                    "candidate_sha256": record.get("candidate_sha256"),
                    "later_records": len(records) - i - 1, "net": change}
    return result


def summarize(events, records, direction, reference=None):
    """Separate entry into feasibility, strict selection records and generalization."""
    first = records[0] if records else None
    scored = next((r for r in records if _score(r) is not None), None)
    result = {
        "first_submission": _position(events[0]) if events else None,
        "first_feasible": _position(first),
        "first_scored": _position(scored),
        "last_record": _position(records[-1]) if records else None,
        "selection_improvements": len(records) - 1 if records else None,
    }
    if reference:
        result["after_baseline"] = _after_baseline(records, direction, reference)
    if not records:
        return result
    last = records[-1]
    changes = [r["increment"] for r in records[1:]]

    def series(key, start, end):
        signs = [(step.get(key) or {}).get("gain_sign") for step in changes]
        return {"changes": _counts(signs), "first": start, "last": end,
                "net": signed_gain(start, end, direction) if start is not None and end is not None else None}

    result["outcome"] = series("outcome", _score(first), _score(last))
    if "dev_score" in first:
        result["selection"] = series("selection", first["dev_score"], last["dev_score"])
        if metric := (first.get("dev_details") or {}).get("quality_metric"):
            result["dev_quality"] = {"metric": metric, **series(
                "dev_quality", first["dev_details"][metric], last["dev_details"][metric])}
    if scored and (metric := _details(scored).get("quality_metric")):
        result["quality"] = {"metric": metric, **series(
            "quality", _details(first).get(metric), _details(last).get(metric))}
    return result


def case_support(before, after, direction):
    """Matched public case changes. A deletion drops the same case on both sides."""
    a, b = before.get("details") or {}, after.get("details") or {}
    x, y = a.get("case_values"), b.get("case_values")
    if (not x or not y or len(x) != len(y) or a.get("case_ids") != b.get("case_ids")
            or a.get("quality_metric") != b.get("quality_metric")):
        return None
    sign = 1 if direction == "maximize" else -1
    delta = [(Fraction(str(v)) - Fraction(str(u))) * sign for u, v in zip(x, y)]
    total = sum(delta)
    return {"n": len(delta), **_counts([(d > 0) - (d < 0) for d in delta]),
            "leave_one_out_positive": sum(total > d for d in delta) if len(delta) > 1 else None}
