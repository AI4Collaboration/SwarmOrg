"""Offline measurements along a swarm's selected records. Never select on these diagnostics."""
from fractions import Fraction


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
        change["selection"] = signed_gain(before["dev_score"], after["dev_score"], direction)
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
    if "case_values" in right or "case_values" in left:
        pairs = zip(left.get("case_values", []), right.get("case_values", []), strict=True)
        sign = 1 if direction == "maximize" else -1
        change["cases"] = _counts([((b > a) - (b < a)) * sign for a, b in pairs])
    return change


def _position(row):
    if row is not None:
        return {k: row.get(k) for k in ("responses", "tokens", "elapsed_ms")}
    return None


def summarize(events, records, direction):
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
