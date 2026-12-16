"""Exact comparisons of fixed-instance data. A proof claim is never a verified score here."""
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
import json
from math import lcm, sqrt

from swarmorg.objectives import MAX_CANDIDATE_BYTES, OBJECTIVES


@dataclass(frozen=True)
class Candidate:
    key: Fraction  # For the distance ratio, compare the exact squared ratios.
    square_root: bool = False
    proof: str | None = None

    def score(self) -> dict:
        if self.square_root:
            return {"value": sqrt(self.key), "exact": f"sqrt({self.key})"}
        return {"value": float(self.key), "exact": str(self.key)}


def unique_fields(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return obj


_PRECISION_ERROR = "Expected a finite decimal within the stated precision limits"


def _number(token: str) -> Decimal:
    if len(token) > 128:
        raise ValueError("Number too long")
    x = Decimal(token)
    if not x.is_finite():
        raise ValueError(_PRECISION_ERROR)
    # A short fixed-point literal cannot exceed either limit. For scientific
    # notation count digits exactly: Context.normalize can underflow to zero.
    if len(token) <= 50 and "e" not in token and "E" not in token:
        return x
    if x.is_zero():
        return Decimal(0)
    _, digits, exponent = x.as_tuple()
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
    if end > 50 or abs(exponent + len(digits) - end) > 80:
        raise ValueError(_PRECISION_ERROR)
    return x


def _scaled(values: list) -> tuple[list[int], int]:
    """Clear powers of ten once, before any arithmetic (including feasibility tests)."""
    if not all(isinstance(x, Decimal) and x >= 0 for x in values):
        raise ValueError("Expected nonnegative JSON numbers")
    ratios = [x.as_integer_ratio() for x in values]
    scale = lcm(*(den for _, den in ratios))
    return [num * (scale // den) for num, den in ratios], scale


def _peak(left: list[int], right: list[int]) -> int:
    """Exact peak of a linear convolution, packing without carries between coefficients."""
    mass = sum(left)
    width = ((mass * (mass if left is right else sum(right))).bit_length() + 7) // 8

    def pack(xs):
        return int.from_bytes(b"".join(x.to_bytes(width) for x in xs))

    lhs = pack(left)
    rhs = lhs if left is right else pack(right)
    product = (lhs * rhs).to_bytes(width * (len(left) + len(right) - 1))
    return int.from_bytes(max(product[i:i + width] for i in range(0, len(product), width)))


def _step_function(field: str, data: list) -> Candidate:
    w, _ = _scaled(data)
    m, total = len(w), sum(w)
    if not total:
        raise ValueError("Zero mass")
    if field == "weights":
        return Candidate(Fraction(2 * m * _peak(w, w), total ** 2))
    # h = m*w/(2*total). Reverse the complement for correlation, not convolution.
    complement = [2 * total - m * x for x in w]
    if min(complement) < 0:
        raise ValueError("Normalized height exceeds one")
    return Candidate(Fraction(_peak(w, complement[::-1]), 2 * total ** 2))


def _geometry(metric: str, data: list) -> Candidate:
    dim = 2 if metric == "minimum_area" else 3
    if not all(isinstance(row, list) and len(row) == dim for row in data):
        raise ValueError(f"Expected {dim} coordinates per row")
    vals, scale = _scaled([x for row in data for x in row])
    if max(vals) > scale:
        raise ValueError("Coordinate outside [0,1]")
    pts = [tuple(vals[i:i + dim]) for i in range(0, len(vals), dim)]
    if metric == "sum_radii":
        for x, y, r in pts:
            if not 0 < r <= min(x, y, scale - x, scale - y):
                raise ValueError("Nonpositive radius or disk outside the square")
        for (x, y, r), (u, v, s) in combinations(pts, 2):
            if (x - u) ** 2 + (y - v) ** 2 < (r + s) ** 2:
                raise ValueError("Overlapping disks")
        return Candidate(Fraction(sum(r for _, _, r in pts), scale))
    if len(set(pts)) != len(pts):
        raise ValueError("Repeated point")
    if metric == "minimum_area":
        twice = min(abs((u - x) * (b - y) - (a - x) * (v - y))
                    for (x, y), (u, v), (a, b) in combinations(pts, 3))
        return Candidate(Fraction(twice, 2 * scale ** 2))
    if metric == "distance_ratio":
        d2 = [sum((x - y) ** 2 for x, y in zip(p, q)) for p, q in combinations(pts, 2)]
        return Candidate(Fraction(min(d2), max(d2)), square_root=True)
    raise ValueError("Unknown geometry objective")


def parse_candidate(task: str, text: str) -> Candidate:
    """Validate the evidence shape and compute constructions, without running participant code."""
    spec = OBJECTIVES[task]
    if len(text.encode()) > MAX_CANDIDATE_BYTES:
        raise ValueError("Oversized candidate")
    try:
        obj = json.loads(text, parse_int=_number, parse_float=_number, parse_constant=_number,
                         object_pairs_hook=unique_fields)
    except (ArithmeticError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid JSON or decimal") from exc
    keys = {"bound", "proof"} if spec.field == "proof" else {spec.field}
    if not isinstance(obj, dict) or obj.keys() != keys:
        raise ValueError(f"Expected fields: {', '.join(sorted(keys))}")
    data = obj[spec.field]
    if spec.field == "proof":
        value = obj["bound"]
        if not isinstance(data, str) or not data.strip().encode("utf-8"):
            raise ValueError("Missing proof")
        if not isinstance(value, Decimal) or value <= 0:
            raise ValueError("Expected a positive bound")
        if spec.metric in ("counting_exponent", "residue_coverage") and value > 1:
            raise ValueError("Bound exceeds one")
        if spec.metric == "competitive_factor" and value < 1:
            raise ValueError("Competitive factor below one")
        return Candidate(Fraction(value), proof=data)
    if not isinstance(data, list) or len(data) != spec.size:
        raise ValueError(f"Expected exactly {spec.size} entries")
    if spec.field in ("weights", "heights"):
        return _step_function(spec.field, data)
    return _geometry(spec.metric, data)
