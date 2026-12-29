"""Exact code-free math verifiers and static checks for code candidates.

Untrusted model code is never executed on the host; ADRS and ALE-Bench code
candidates are evaluated offline inside isolated Docker containers.
"""
import ast
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
import json
from math import isfinite, lcm

from swarmorg.objectives import MAX_CANDIDATE_BYTES, OBJECTIVES


@dataclass(frozen=True)
class Candidate:
    key: Fraction | None
    code: str | None = None

    def score(self) -> dict:
        assert self.key is not None
        return {"value": float(self.key), "exact": str(self.key)}


def unique_fields(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return obj


def _finite_number(value):
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def checked_verdict(result: dict) -> dict:
    """A malformed evaluator response cannot set a record or invalidate a submission."""
    if not isinstance(result, dict) or type(result.get("valid")) is not bool:
        raise ValueError("Missing evaluator verdict")
    score = result.get("score")
    if result["valid"]:
        if not _finite_number(score):
            raise ValueError("Expected a finite numeric score")
        details = result.get("details")
        if details is not None:
            if not isinstance(details, dict):
                raise ValueError("Malformed evaluation details")
            if "quality_metric" in details:
                key = details["quality_metric"]
                if not isinstance(key, str) or not key or not _finite_number(details.get(key)):
                    raise ValueError("Expected a finite quality measurement")
            if "case_values" in details:
                values = details["case_values"]
                if not isinstance(values, list) or not values or not all(map(_finite_number, values)):
                    raise ValueError("Expected finite per-case measurements")
            if "case_ids" in details:
                ids = details["case_ids"]
                if (not isinstance(ids, list) or not all(isinstance(k, str) and k for k in ids)
                        or len(set(ids)) != len(ids) or len(ids) != len(details.get("case_values", []))
                        or not ids):
                    raise ValueError("Expected one unique identifier per case")
    elif score is not None:
        raise ValueError("Invalid candidate has a numeric score")
    return result


_PRECISION_ERROR = "Expected a finite decimal within the stated precision limits"


def _number(token: str) -> Decimal:
    # Zero has no significant exponent. Recognize it before Decimal tries
    # to represent a potentially out-of-range exponent from JSON.
    if not token.lower().partition("e")[0].strip("-0."):
        return Decimal(0)
    x = Decimal(token)
    if not x.is_finite():
        raise ValueError(_PRECISION_ERROR)
    if len(token) <= 50 and "e" not in token and "E" not in token:
        return x
    sign, digits, exponent = x.as_tuple()
    end = len(digits)
    while digits[end - 1] == 0:
        end -= 1
    exponent += len(digits) - end
    if end > 50 or abs(exponent) > 80:
        raise ValueError(_PRECISION_ERROR)
    # Drop padding before as_integer_ratio() or int(). Decimal.normalize()
    # would round under the ambient decimal context.
    return Decimal((sign, digits[:end], exponent))


def _reject_fractional_token(token: str) -> Decimal:
    raise ValueError("Expected a JSON integer without a decimal point or exponent")


def _scaled(values: list) -> tuple[list[int], int]:
    """Clear powers of ten once, before any arithmetic."""
    if not all(isinstance(x, Decimal) and x >= 0 for x in values):
        raise ValueError("Expected nonnegative JSON numbers")
    ratios = [x.as_integer_ratio() for x in values]
    scale = lcm(*(den for _, den in ratios))
    return [num * (scale // den) for num, den in ratios], scale


def _packed_convolution(left: list[int], right: list[int]) -> tuple[bytes, int]:
    """Exact linear convolution, packing without carries between coefficients."""
    mass = sum(left)
    width = ((mass * (mass if left is right else sum(right))).bit_length() + 7) // 8

    def pack(xs):
        return int.from_bytes(b"".join(x.to_bytes(width) for x in xs))

    lhs = pack(left)
    rhs = lhs if left is right else pack(right)
    product = (lhs * rhs).to_bytes(width * (len(left) + len(right) - 1))
    return product, width


def _peak(left: list[int], right: list[int]) -> int:
    product, width = _packed_convolution(left, right)
    return int.from_bytes(max(product[i:i + width] for i in range(0, len(product), width)))


def _heilbronn(data: list, size: int) -> Candidate:
    if not isinstance(data, list) or len(data) != size:
        raise ValueError(f"Expected exactly {size} points")
    if not all(isinstance(row, list) and len(row) == 2 for row in data):
        raise ValueError("Expected 2 coordinates per point")
    vals, scale = _scaled([x for row in data for x in row])
    if max(vals) > scale:
        raise ValueError("Coordinate outside [0,1]")
    pts = [tuple(vals[i:i + 2]) for i in range(0, len(vals), 2)]
    if len(set(pts)) != len(pts):
        raise ValueError("Repeated point")
    twice = min(abs((u - x) * (b - y) - (a - x) * (v - y))
                for (x, y), (u, v), (a, b) in combinations(pts, 3))
    return Candidate(Fraction(twice, 2 * scale ** 2))


def _autocorrelation(data: list, size: int) -> Candidate:
    if not isinstance(data, list) or len(data) != size:
        raise ValueError(f"Expected exactly {size} entries")
    w, _ = _scaled(data)
    total = sum(w)
    if not total:
        raise ValueError("Zero mass")
    return Candidate(Fraction(2 * size * _peak(w, w), total ** 2))


def _cap_set(data: list, dim: int) -> Candidate:
    """Verify a 3-AP-free subset of F_3^dim in exact integer arithmetic."""
    if not isinstance(data, list) or len(data) > 3 ** dim:
        raise ValueError(f"Expected 0..{3 ** dim} vectors")
    vecs: list[tuple[int, ...]] = []
    for item in data:
        if isinstance(item, str):
            if len(item) != dim or any(ch not in "012" for ch in item):
                raise ValueError(f"Expected length-{dim} ternary string")
            vec = tuple(ord(ch) - 48 for ch in item)
        elif isinstance(item, list) and len(item) == dim:
            coords = []
            for v in item:
                if not isinstance(v, Decimal) or v != int(v) or not 0 <= int(v) <= 2:
                    raise ValueError("Expected ternary integers in {0, 1, 2}")
                coords.append(int(v))
            vec = tuple(coords)
        else:
            raise ValueError(f"Expected length-{dim} ternary vector")
        vecs.append(vec)
    seen = set(vecs)
    if len(seen) != len(vecs):
        raise ValueError("Duplicate vector in cap set")
    # Every 3-AP {a, b, c} in F_3^dim satisfies c = (-a - b) mod 3 and a != b != c.
    for i, a in enumerate(vecs):
        for b in vecs[i + 1:]:
            third = tuple((-(x + y)) % 3 for x, y in zip(a, b))
            if third in seen:
                raise ValueError("Contains a 3-term arithmetic progression")
    return Candidate(Fraction(len(vecs)))


def _girth5(data: list, n: int) -> Candidate:
    """Verify a simple graph on 0..n-1 with zero C_3 triangles and zero C_4 4-cycles."""
    if not isinstance(data, list):
        raise ValueError("Expected a list of [u, v] edges")
    masks = [0] * n
    seen = set()
    for item in data:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("Expected [u, v] integer edge pairs")
        u_d, v_d = item
        if not (isinstance(u_d, Decimal) and isinstance(v_d, Decimal) and u_d == int(u_d) and v_d == int(v_d)):
            raise ValueError("Expected integer vertex IDs")
        u, v = int(u_d), int(v_d)
        if not (0 <= u < v < n):
            raise ValueError(f"Expected 0 <= u < v < {n}")
        if (u, v) in seen:
            raise ValueError("Duplicate edge")
        seen.add((u, v))
        if masks[u] & masks[v]:
            raise ValueError("Graph contains a 3-cycle (C_3)")
        masks[u] |= 1 << v
        masks[v] |= 1 << u
    for u in range(n):
        mu = masks[u]
        if not mu:
            continue
        for v in range(u + 1, n):
            if (mu & masks[v]).bit_count() >= 2:
                raise ValueError("Graph contains a 4-cycle (C_4)")
    return Candidate(Fraction(len(seen)))


def parse_candidate(task: str, text: str) -> Candidate:
    """Validate candidate shape and score exact math constructions without running model code."""
    spec = OBJECTIVES[task]
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Empty candidate")
    if len(text.encode("utf-8")) > MAX_CANDIDATE_BYTES:
        raise ValueError("Oversized candidate")
    if spec.field == "code":
        if spec.candidate_path.endswith(".py"):
            try:
                ast.parse(text)
            except SyntaxError as exc:
                raise ValueError(f"Python syntax error: {exc.msg}") from exc
            except RecursionError as exc:
                raise ValueError("Python syntax exceeds parser depth") from exc
        # Only the compiler/linker can decide whether the preprocessed C++ has an entry point.
        return Candidate(key=None, code=text)

    try:
        parse_float = _reject_fractional_token if spec.field in ("vectors", "edges") else _number
        obj = json.loads(text, parse_int=_number, parse_float=parse_float, parse_constant=_number,
                         object_pairs_hook=unique_fields)
    except (ArithmeticError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid JSON or decimal") from exc
    if not isinstance(obj, dict) or obj.keys() != {spec.field}:
        raise ValueError(f"Expected field: {spec.field}")
    data = obj[spec.field]
    if spec.metric == "minimum_area":
        return _heilbronn(data, spec.size)
    if spec.metric == "autoconvolution_peak":
        return _autocorrelation(data, spec.size)
    if spec.metric == "cap_set_size":
        return _cap_set(data, spec.size)
    if spec.metric == "girth5_edges":
        return _girth5(data, spec.size)
    raise ValueError(f"Unknown objective metric: {spec.metric}")
