"""Analyze communications and replay candidate evidence without executing participant code."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import gzip
import hashlib
import io
from itertools import pairwise
import json
import math
from pathlib import Path
import re
import tarfile
from typing import Any

from swarmorg.identity import ModelIdentityError, check_model_report, model_report
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import JOURNAL, PROTOCOL, ReviewPackets, at_tokens, checked_outcome, score_progress
from swarmorg.telemetry import aggregate_usage, performance

GOV_RE = re.compile(r"(?:index|readme|progress|contributors|status|manifest|toc|roster|plan|coord|protocol|convention|claim|assign|board|roadmap|charter|catalog)", re.I)
AUDIT_RE = re.compile(r"(?:audit|check|verif|test|crosscheck|correct|confirm|review|validate|referee|falsif|critique|bug|errata|retract|supersed)", re.I)
SYNTH_RE = re.compile(r"(?:final|master|synth|consol|summary|overview|report|paper|manuscript|theorem|survey|compendium|unified|executive)", re.I)


def gini(vals: list[float]) -> float:
    xs = sorted(v for v in vals if v >= 0)
    n, s = len(xs), sum(xs)
    return 0.0 if (n == 0 or s == 0) else sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(xs)) / (n * s)


def freeman_centralization(degs: list[int], n: int) -> float:
    if n < 3 or not degs:
        return 0.0
    return (len(degs) * max(degs) - sum(degs)) / ((n - 1) * (n - 2))


def _flt(v: Any) -> float:
    if isinstance(v, str) and "/" in v:
        return float(Fraction(v.strip()))
    if isinstance(v, bool):
        raise ValueError("Expected a number")
    return float(v)


def verify_circle_packing(disks: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    if not isinstance(disks, list) or not disks:
        return None
    pts = []
    for d in disks:
        if not isinstance(d, dict) and not (isinstance(d, (list, tuple)) and len(d) == 3):
            return None
        try:
            x, y, r = (_flt(d["x"]), _flt(d["y"]), _flt(d["r"])) if isinstance(d, dict) else (_flt(d[0]), _flt(d[1]), _flt(d[2]))
        except Exception:
            return None
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(r) and r > 0 and x - r >= -tol and 1 - x - r >= -tol and y - r >= -tol and 1 - y - r >= -tol):
            return None
        pts.append((x, y, r))
    for i, (xi, yi, ri) in enumerate(pts):
        for xj, yj, rj in pts[i + 1:]:
            if math.hypot(xi - xj, yi - yj) + tol < ri + rj:
                return None
    return len(pts), sum(r for _, _, r in pts)


def verify_heilbronn(points: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    if not isinstance(points, list) or not (3 <= len(points) <= 64):
        return None
    pts = []
    for p in points:
        if isinstance(p, dict):
            if "r" in p or "radius" in p:
                return None
        elif not isinstance(p, (list, tuple)) or len(p) != 2:
            return None
        try:
            x, y = (_flt(p["x"]), _flt(p["y"])) if isinstance(p, dict) else (_flt(p[0]), _flt(p[1]))
        except Exception:
            return None
        if not (math.isfinite(x) and math.isfinite(y) and -tol <= x <= 1 + tol and -tol <= y <= 1 + tol):
            return None
        pts.append((x, y))
    best = min(0.5 * abs((pts[j][0] - pts[i][0]) * (pts[k][1] - pts[i][1]) - (pts[j][1] - pts[i][1]) * (pts[k][0] - pts[i][0])) for i in range(len(pts)) for j in range(i + 1, len(pts)) for k in range(j + 1, len(pts)))
    return (len(pts), best) if math.isfinite(best) and best > 0 else None


def _discrete_c1(norm: list[float]) -> float:
    """2m times the peak coefficient of the normalized polynomial squared."""
    m = len(norm)
    nonzero = [(i, x) for i, x in enumerate(norm) if x]
    if len(nonzero) ** 2 > 128 * m:
        # Pack coefficients into base 2^128 and square once using Python's fast
        # integer multiplication. Rounding upward at 2^-63 gives total mass
        # below 2^64 in integer units, so no coefficient can carry into another.
        # Quantization adds at most 2/scale + m/scale² to the unnormalized
        # peak. Renormalize these integer masses exactly, including at C1=3.
        scale = 1 << 63
        masses = [math.ceil(x * scale) for x in norm]
        packed = int.from_bytes(b"".join(x.to_bytes(16) for x in masses))
        square = (packed * packed).to_bytes(16 * (2 * m - 1))
        peak = max(square[i:i + 16] for i in range(0, len(square), 16))
        return 2 * m * int.from_bytes(peak) / sum(masses) ** 2

    # Direct summation remains cheaper for short or sparse inputs.
    conv = [0.0] * (2 * m - 1)
    for k, (i, hi) in enumerate(nonzero):
        conv[2 * i] += hi * hi
        twice = hi * 2
        for j, hj in nonzero[k + 1:]:
            conv[i + j] += twice * hj
    return 2.0 * m * max(conv)


def verify_autoconvolution(weights: list[Any]) -> float | None:
    if not isinstance(weights, list) or not (4 <= len(weights) <= 10000):
        return None
    try:
        hs = [_flt(x) for x in weights]
    except (TypeError, ValueError, ArithmeticError):
        return None
    if not all(math.isfinite(x) and x >= 0 for x in hs) or (s := sum(hs)) <= 0 or not math.isfinite(s):
        return None
    c1 = _discrete_c1([x / s for x in hs])
    return c1 if 1.25 <= c1 <= 3.0 else None


def verify_cap_set(pts: list[Any]) -> tuple[int, int, float] | None:
    if not isinstance(pts, list) or not (4 <= len(pts) <= 50000):
        return None
    vecs, dim = [], None
    for p in pts:
        if not isinstance(p, (str, list, tuple)) or not 2 <= len(p) <= 16:
            return None
        if not all(not isinstance(x, bool) and x in (0, 1, 2, "0", "1", "2") for x in p):
            return None
        v = tuple(map(int, p))
        dim = dim or len(v)
        if not (2 <= dim <= 16) or len(v) != dim:
            return None
        vecs.append(v)
    uniq = set(vecs)
    if len(uniq) != len(vecs) or dim is None:
        return None
    # Three bit masks encode the coordinates at which a vector equals 0, 1, 2.
    # For x != y the unique third vector -x-y is distinct from both.
    masks = [tuple(sum(1 << i for i, x in enumerate(v) if x == digit)
                   for digit in range(3)) for v in vecs]
    keys = {(one, two) for _, one, two in masks}

    def _has_line(group, bit):
        # At each coordinate a line has either three equal digits (recurse)
        # or three different digits (test only the two smallest classes).
        if len(group) < 3:
            return False
        parts = [[], [], []]
        for v in group:
            parts[0 if v[0] & bit else 1 if v[1] & bit else 2].append(v)
        parts.sort(key=len)
        for x0, x1, x2 in parts[0]:
            for y0, y1, y2 in parts[1]:
                one = (x0 & y2) | (x2 & y0) | (x1 & y1)
                two = (x0 & y1) | (x1 & y0) | (x2 & y2)
                if (one, two) in keys:
                    return True
        return any(_has_line(part, bit << 1) for part in parts)

    if _has_line(masks, 1):
        return None
    return dim, len(vecs), len(vecs) ** (1.0 / dim)


def verify_ramsey_k5_free(mat: list[Any]) -> int | None:
    if not isinstance(mat, list) or not (5 <= len(mat) <= 50):
        return None
    n = len(mat)
    red, blue, full = [0] * n, [0] * n, (1 << n) - 1
    for i, row in enumerate(mat):
        vals = row.replace(" ", "") if isinstance(row, str) else row
        if not isinstance(vals, (str, list)) or len(vals) != n or not all(
            not isinstance(v, bool) and v in (0, 1, "0", "1") for v in vals
        ):
            return None
        for j, v in enumerate(vals):
            if i != j:
                (red if int(v) else blue)[i] |= 1 << j
    if any(bool(red[i] & (1 << j)) != bool(red[j] & (1 << i)) for i in range(n) for j in range(i + 1, n)):
        return None

    def _has_k5(adj: list[int]) -> bool:
        for a in range(n):
            ma = adj[a] & (full ^ ((1 << (a + 1)) - 1))
            while ma:
                b = (ma & -ma).bit_length() - 1; ma &= ma - 1; mb = ma & adj[b]
                while mb:
                    c = (mb & -mb).bit_length() - 1; mb &= mb - 1; mc = mb & adj[c]
                    while mc:
                        d = (mc & -mc).bit_length() - 1; mc &= mc - 1
                        if mc & adj[d]:
                            return True
        return False

    return None if (_has_k5(red) or _has_k5(blue)) else n


def verify_matmul_scheme(U_raw: Any, V_raw: Any, W_raw: Any, n: int, m: int, p: int, tol: float = 1e-6) -> tuple[str, int] | None:
    if not all(type(d) is int and 2 <= d <= 5 for d in (n, m, p)):
        return None
    if not all(isinstance(a, list) and 1 <= len(a) <= 125 for a in (U_raw, V_raw, W_raw)):
        return None
    if not len(U_raw) == len(V_raw) == len(W_raw):
        return None

    def _flat(arr, height, width):
        rows = []
        for row in arr:
            if not isinstance(row, (list, tuple)) or not row:
                return None
            if isinstance(row[0], (list, tuple)):
                if len(row) != height or not all(isinstance(sub, (list, tuple)) and len(sub) == width for sub in row):
                    return None
                row = [x for sub in row for x in sub]
            if len(row) != height * width:
                return None
            vals = [_flt(x) for x in row]
            if not all(map(math.isfinite, vals)):
                return None
            rows.append(vals)
        return rows

    try:
        U, V, W = _flat(U_raw, n, m), _flat(V_raw, m, p), _flat(W_raw, n, p)
        if not W and n != p:
            W = _flat(W_raw, p, n)
    except (TypeError, ValueError, ArithmeticError):
        return None
    if not (U and V and W):
        return None
    r = len(U)
    for tw in (False, True):
        if all(
            abs(sum(U[t][i * m + j] * V[t][k * p + l] * W[t][(b * n + a) if tw else (a * p + b)] for t in range(r)) - (1.0 if (j == k and i == a and l == b) else 0.0)) <= tol
            for i in range(n) for j in range(m) for k in range(m) for l in range(p) for a in range(n) for b in range(p)
        ):
            return f"<{n},{m},{p}>", r
    return None


LEGACY_PROJECT_TASKS = {"open-circle-packing", "open-erdos-autocorrelation", "open-cap-set",
                        "open-ramsey-r55", "open-matmul-tensor-rank"}
_NUM_TOK = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$|^\d+/\d+$")
_SCALE_RE = re.compile(
    r"\b(?:units?(?:\s+of|\s*[:=])?|scale\s*[:=])\s*(?:10\^-\s*|1e-)(\d+)\b"
    r"|\b(?:coord_denominator|common_denominator|denominator|scale)\s*[:=]\s*(\d+)\b",
    re.I,
)
_DENOM_KEYS = ("coord_denominator", "common_denominator", "denominator", "scale", "Q", "D", "den")


def _extract_scale(lines: list[str]) -> float | None:
    for line in lines:
        if not line.startswith("#"):
            break
        if m := _SCALE_RE.search(line):
            if m.group(1):
                exp = int(m.group(1))
                return float(10 ** exp) if 1 <= exp <= 30 else None
            val = int(m.group(2))
            return float(val) if 1 < val <= 10 ** 30 else None
    return None


def _scale_table(rows: list[list[Any]], *, is_disks: bool, scale: float | None = None) -> list[list[float]] | None:
    try:
        vals = [[_flt(x) for x in row] for row in rows]
    except Exception:
        return None
    if not vals or not all(all(math.isfinite(x) for x in row) for row in vals):
        return None
    if scale and scale > 1:
        return [[x / scale for x in row] for row in vals]
    peak = max((max(r[0] + r[2], r[1] + r[2]) for r in vals) if is_disks else (max(r[0], r[1]) for r in vals))
    if peak <= 1.0 + 1e-9:
        return vals
    if peak > 1e30:  # Includes overflow of two finite coordinates.
        return None
    # Integer-scaled unit square: dividing by 10^k >= peak is mathematically conservative.
    if all(x >= 0 and x == int(x) for row in vals for x in row):
        den = float(10 ** max(3, math.ceil(math.log10(peak))))
        return [[x / den for x in row] for row in vals]
    return vals


def _artifacts(task, data):
    """Stream each candidate file once. Identical copies share the first source path."""
    extensions = {".json"}
    if task == "open-circle-packing":
        extensions.update((".csv", ".txt", ".tsv"))
    elif task in ("open-ramsey-r55", "open-cap-set", "open-erdos-autocorrelation"):
        extensions.update((".txt", ".csv"))
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for member in archive:
            ext = Path(member.name).suffix.lower()
            if not member.isfile() or ext not in extensions or not 0 < member.size <= 2_000_000:
                continue
            raw = archive.extractfile(member).read()
            key = ext, hashlib.sha256(raw).digest()
            if key in seen:
                continue
            seen.add(key)
            try:
                if ext == ".json":
                    obj = json.loads(raw)
                else:
                    lines = [s.strip() for s in raw.decode("utf-8-sig").splitlines() if s.strip()]
                    if task == "open-circle-packing":
                        obj = _geom_text(lines)
                    elif task == "open-ramsey-r55":
                        obj = _ramsey_text(lines)
                    elif task == "open-cap-set":
                        obj = _cap_text(lines)
                    elif task == "open-erdos-autocorrelation":
                        obj = _weight_text(lines)
                    else:
                        obj = lines
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, (list, dict)):
                yield member.name, obj


def _strip_index(rows: list[list[str]], width: int) -> list[list[str]] | None:
    if all(len(row) == width for row in rows):
        return rows
    if all(len(row) == width + 1 for row in rows):
        try:
            start = int(rows[0][0])
            if start in (0, 1) and all(int(row[0]) == i for i, row in enumerate(rows, start)):
                return [row[1:] for row in rows]
        except ValueError:
            return None
    return None


def _disk_rows(lines: list[str]):
    """Accept only an entire table of x,y,r triples, optionally indexed or power-of-10 integer scaled."""
    scale = _extract_scale(lines)
    body = [s for s in lines if not s.startswith("#")]
    if not 26 <= len(body) <= 33:
        return None
    rows = [re.split(r"\s*,\s*|\s+", line) for line in body]
    if [v.lower() for v in rows[0][-3:]] in (["x", "y", "r"], ["x", "y", "radius"]):
        rows.pop(0)
    if len(rows) not in (26, 32) or not (clean := _strip_index(rows, 3)):
        return None
    return _scale_table(clean, is_disks=True, scale=scale)


def _geom_text(lines: list[str]):
    if disks := _disk_rows(lines):
        return disks
    scale = _extract_scale(lines)
    body = [s for s in lines if not s.startswith("#")]
    if not 3 <= len(body) <= 65:
        return None
    rows = [re.split(r"\s*,\s*|\s+", line) for line in body]
    if [v.lower() for v in rows[0][-2:]] == ["x", "y"]:
        rows.pop(0)
    if 3 <= len(rows) <= 64 and (clean := _strip_index(rows, 2)):
        if scaled := _scale_table(clean, is_disks=False, scale=scale):
            return {"points": scaled}
    return None


def _json_scale(item: dict) -> float | None:
    for k in _DENOM_KEYS:
        v = item.get(k)
        if not isinstance(v, bool) and isinstance(v, (int, float, str)):
            try:
                f = _flt(v)
                if math.isfinite(f) and 1 < f <= 1e30:
                    return f
            except Exception:
                pass
    return None


def _packings(obj):
    stack = [(obj, None)]
    while stack:
        item, scale = stack.pop()
        if isinstance(item, list):
            if len(item) in (26, 32):
                if scale and all(isinstance(r, list) and len(r) == 3 for r in item):
                    if sc := _scale_table(item, is_disks=True, scale=scale):
                        yield sc
                yield item
            children = item
            child_scale = scale
        else:
            child_scale = _json_scale(item) or scale
            children = item.values()
            if all(isinstance(item.get(k), list) for k in ("x", "y", "r")):
                if len(item["x"]) == len(item["y"]) == len(item["r"]) in (26, 32):
                    rows = list(zip(item["x"], item["y"], item["r"]))
                    yield (_scale_table(rows, is_disks=True, scale=child_scale) or rows) if child_scale else rows
            centers, radii = item.get("centers"), item.get("radii")
            if (isinstance(centers, list) and isinstance(radii, list)
                    and len(centers) == len(radii) in (26, 32)
                    and all(isinstance(c, list) and len(c) == 2 for c in centers)):
                rows = [[*c, r] for c, r in zip(centers, radii)]
                yield (_scale_table(rows, is_disks=True, scale=child_scale) or rows) if child_scale else rows
        stack.extend((v, child_scale) for v in children if isinstance(v, (dict, list)))


def _lists(obj, keys):
    if isinstance(obj, list):
        yield obj
    elif isinstance(obj, dict):
        for key in keys:
            if isinstance(obj.get(key), list):
                yield obj[key]


def _ramsey_text(lines: list[str]):
    body = [s for s in lines if not s.startswith("#")]
    if not 5 <= len(body) <= 51:
        return None
    # A header must actually declare the order of the remaining matrix.
    n = len(body) - 1
    if re.fullmatch(rf"(?:{n}(?:\s+\d+)?|n\s*=\s*{n}(?:\s+.*)?)", body[0], re.I):
        return body[1:]
    return body


def _graphs(obj):
    n = obj.get("n") if isinstance(obj, dict) else None
    if isinstance(obj, dict) and "n" in obj and (type(n) is not int or not 5 <= n <= 50):
        return
    for mat in _lists(obj, ("adj", "adjacency", "matrix", "coloring", "graph")):
        if n is None or len(mat) == n:
            yield mat
    if n is None:
        return
    for key in ("S", "distances", "diffs", "red_diffs", "offsets", "steps"):
        steps = obj.get(key)
        if isinstance(steps, list) and steps and all(type(x) is int and 0 < abs(x) < n for x in steps):
            offsets = {d % n for x in steps for d in (x, -x)}
            yield [[int(i != j and (j - i) % n in offsets) for j in range(n)] for i in range(n)]
    for key in ("red_edges", "blue_edges", "edges"):
        edges = obj.get(key)
        if (isinstance(edges, list) and edges
                and all(isinstance(e, list) and len(e) == 2 and type(e[0]) is int and type(e[1]) is int
                        and 0 <= e[0] < n and 0 <= e[1] < n and e[0] != e[1] for e in edges)):
            mat = [[0] * n for _ in range(n)]
            for u, v in edges:
                mat[u][v] = mat[v][u] = 1
            yield mat


def _decode_base3(xs: list[Any], *, dim: int | None = None) -> list[tuple[int, ...]] | None:
    if not (4 <= len(xs) <= 50000) or not all(type(x) is int and 0 <= x < 3 ** 16 for x in xs):
        return None
    if len(set(xs)) != len(xs):
        return None
    peak = max(xs)
    d_min = 2
    while 3 ** d_min <= peak:
        d_min += 1
    d = d_min if dim is None else dim
    if type(d) is not int or not d_min <= d <= 16:
        return None
    if dim is None and (d < 3 or len(xs) < 9):
        return None
    out = []
    for x in xs:
        v = []
        for _ in range(d):
            v.append(x % 3); x //= 3
        out.append(tuple(v))
    return out


def _cap_text(lines: list[str]):
    body = [s for s in lines if not s.startswith("#")]
    if not body:
        return None
    # Ternary string lines (e.g. "012012")
    if 4 <= len(body) <= 50000 and all(2 <= len(s) <= 16 and set(s) <= {"0", "1", "2"} for s in body):
        return body
    # Require a complete list, not just a valid-looking subset of tuples in a log.
    for line in reversed(body):
        if m := re.fullmatch(r"(?:(?:cap|cap_set|points)\s*(?:[:=]\s*)?)?\[\s*\((.*)\)\s*\]", line, re.I):
            tups = re.split(r"\)\s*,\s*\(", m.group(1))
            if 4 <= len(tups) <= 50000 and all(re.fullmatch(r"\s*[012](?:\s*,\s*[012]){1,15}\s*", t) for t in tups):
                return [[int(x) for x in t.split(",")] for t in tups]
    # Pure non-negative integer base-3 encodings (optionally prefixed with count like "112 55,706,...")
    toks = re.split(r"\s*,\s*|\s+", body[0].removesuffix(",").rstrip()) if len(body) == 1 else body
    if 9 <= len(toks) <= 50001 and all(t.isdigit() for t in toks):
        ints = [int(t) for t in toks]
        if len(ints) >= 10 and ints[0] == len(ints) - 1:
            ints = ints[1:]
        return _decode_base3(ints)
    return None


def _cap_candidates(obj):
    explicit_dim = None
    if isinstance(obj, dict):
        for k in ("dim", "dimension", "d", "n"):
            if k in obj:
                d = obj[k]
                if type(d) is not int or not 2 <= d <= 16 or explicit_dim not in (None, d):
                    return
                explicit_dim = d
    for pts in _lists(obj, ("points", "cap_set", "vectors", "elements", "set", "cap", "indices")):
        if pts and isinstance(pts[0], (str, list, tuple)):
            if explicit_dim is None or len(pts[0]) == explicit_dim:
                yield pts
        elif decoded := _decode_base3(pts, dim=explicit_dim):
            yield decoded


def _uniform_bins(values: Any, m: int, *, widths: bool = False) -> bool:
    """The discrete C1 formula applies only to equally spaced bins."""
    if not isinstance(values, list) or not (len(values) == m or (not widths and len(values) == m + 1)):
        return False
    try:
        xs = [_flt(x) for x in values]
    except (TypeError, ValueError, ArithmeticError):
        return False
    steps = xs if widths else [b - a for a, b in pairwise(xs)]
    step = steps[0]
    return math.isfinite(step) and step > 0 and all(math.isclose(v, step) for v in steps)


def _weight_candidates(obj):
    keys = ("h", "weights", "step_weights", "a", "f", "q", "masses")
    # Generic values/counts alone could just be a history of objective values.
    if isinstance(obj, dict) and any(k in obj for k in ("m", "bins", "x", "knots", "widths")):
        keys += ("counts", "values")
    for weights in _lists(obj, keys):
        m = len(weights)
        if not 4 <= m <= 10000:
            continue
        if isinstance(obj, dict):
            if any(type(obj[k]) is not int or obj[k] != m for k in ("m", "bins") if k in obj):
                continue
            if any(not _uniform_bins(obj[k], m) for k in ("x", "knots") if k in obj):
                continue
            if "widths" in obj and not _uniform_bins(obj["widths"], m, widths=True):
                continue
            if "h" in obj and "w" in obj and not _uniform_bins(obj["w"], m, widths=True):
                continue
        yield weights


def _weight_text(lines: list[str]):
    body = [s for s in lines if not s.startswith("#")]
    if not body:
        return None
    # Never reinterpret a malformed (x, weight) table as a flat list of masses.
    rows = [re.split(r"\s*,\s*|\s+", line) for line in body]
    if all(_NUM_TOK.fullmatch(t) for row in rows for t in row):
        if len(rows) == 1:
            return rows[0]
        if not 4 <= len(rows) <= 10000:
            return None
        if all(len(row) == 1 for row in rows):
            return [row[0] for row in rows]
        if all(len(row) == 2 for row in rows) and _uniform_bins([row[0] for row in rows], len(rows)):
            return [row[1] for row in rows]
        return None
    # Assignment list inside text certificate (e.g. "weights = [...]" or "q = [...]")
    joined = "\n".join(body)
    for m in re.finditer(r"^(?:weights|h|q|a|f|masses|step_weights)\s*=\s*\[([^\[\]]{7,500000})\][.;]?$", joined, re.I | re.M):
        items = [t.strip() for t in m.group(1).rstrip().removesuffix(",").split(",")]
        items = [t[1:-1] if len(t) >= 2 and t[0] in "'\"" and t[0] == t[-1] else t for t in items]
        if 4 <= len(items) <= 10000 and all(_NUM_TOK.fullmatch(t) for t in items):
            return items
    return None


def _parse_dims(val: Any) -> list[int] | None:
    if isinstance(val, str):
        val = re.split(r"\s*[xX×,]\s*|\s+", val.strip(" <>[]()"))
    if isinstance(val, list) and len(val) == 3 and all(
        (type(x) is int and 2 <= x <= 5) or x in ("2", "3", "4", "5") for x in val
    ):
        return [int(x) for x in val]
    return None


def _scheme(obj):
    if not isinstance(obj, dict):
        return None
    U = V = W = None
    for ku, kv, kw in (("U", "V", "W"), ("u", "v", "w")):
        if all(isinstance(obj.get(k), list) and obj[k] for k in (ku, kv, kw)):
            U, V, W = obj[ku], obj[kv], obj[kw]
            break
    if U is None:
        for tk in ("terms", "triples", "factors", "rank1_terms"):
            terms = obj.get(tk)
            if isinstance(terms, list) and terms:
                if all(isinstance(t, list) and len(t) == 3 for t in terms):
                    U, V, W = [t[0] for t in terms], [t[1] for t in terms], [t[2] for t in terms]
                    break
                for ku, kv, kw in (("U", "V", "W"), ("u", "v", "w"), ("a", "b", "c"), ("A", "B", "C")):
                    if all(isinstance(t, dict) and ku in t and kv in t and kw in t for t in terms):
                        U, V, W = [t[ku] for t in terms], [t[kv] for t in terms], [t[kw] for t in terms]
                        break
                if U is not None:
                    break
    if U is None:
        return None
    dims = None
    if all(k in obj for k in ("n", "m", "p")):
        dims = _parse_dims([obj[k] for k in ("n", "m", "p")])
        if dims is None:
            return None
    for k in ("format", "shape"):
        if k not in obj:
            continue
        # Some archives describe a serialization ("Brent-U-V-W-v1") here.
        if k == "format" and isinstance(obj[k], str) and obj[k].lstrip()[:1].isalpha():
            continue
        declared = _parse_dims(obj[k])
        if not declared or (dims and dims != declared):
            return None
        dims = declared
    if dims is None and isinstance(row := U[0], list):
        cols = len(row) * len(row[0]) if row and isinstance(row[0], list) else len(row)
        s = math.isqrt(cols)
        if s * s == cols and 2 <= s <= 5:
            dims = [s, s, s]
    if dims:
        return verify_matmul_scheme(U, V, W, *dims)
    return None


def score_project_tar(task_id: str, data: bytes) -> dict[str, Any]:
    """Historical project-only scoring. Never apply these heuristics to fixed objectives."""
    if not data or task_id not in LEGACY_PROJECT_TASKS:
        return {}
    scores, best, areas, ranks = {}, {}, {}, {}
    for name, obj in _artifacts(task_id, data):
        if task_id == "open-circle-packing":
            for disks in _packings(obj):
                if (r := verify_circle_packing(disks)) and r[1] > best.get(r[0], 0):
                    n, total = r
                    best[n] = total
                    scores[f"verified_n{n}_sum_r"] = round(total, 10)
                    scores[f"verified_n{n}_file"] = name
            if isinstance(obj, dict) and (pts := obj.get("points")) is not None:
                sc = _json_scale(obj)
                if sc and isinstance(pts, list) and all(isinstance(p, list) and len(p) == 2 for p in pts):
                    pts = _scale_table(pts, is_disks=False, scale=sc) or pts
                if r := verify_heilbronn(pts):
                    n, area = r
                    if area > best.get(("area", n), 0):
                        best["area", n] = area
                        areas[str(n)] = {"min_area": round(area, 8), "file": name}
        elif task_id == "open-erdos-autocorrelation":
            for weights in _weight_candidates(obj):
                c1 = verify_autoconvolution(weights)
                if c1 is not None and c1 < best.get("c1", math.inf):
                    best["c1"] = c1
                    scores.update(verified_c1_upper=round(c1, 8), verified_c1_bins=len(weights), verified_c1_file=name)
        elif task_id == "open-cap-set":
            for pts in _cap_candidates(obj):
                if (r := verify_cap_set(pts)) and (r[2], r[0], r[1]) > best.get("cap", ()):
                    best["cap"] = (r[2], r[0], r[1])
                    scores.update(verified_cap_density=round(r[2], 6), verified_cap_dim=r[0],
                                  verified_cap_size=r[1], verified_cap_file=name)
        elif task_id == "open-ramsey-r55":
            for mat in _graphs(obj):
                if (n := verify_ramsey_k5_free(mat)) and n > scores.get("verified_k5_free_N", 0):
                    scores.update(verified_k5_free_N=n, verified_k5_free_file=name)
        elif task_id == "open-matmul-tensor-rank" and (r := _scheme(obj)):
            fmt, rank = r
            if fmt not in ranks or rank < ranks[fmt]["rank"]:
                ranks[fmt] = {"rank": rank, "file": name}
    if ranks:
        scores["verified_matmul_ranks"] = ranks
    if areas:
        scores["verified_heilbronn"] = areas
    return scores


def _legacy_scores(path: Path, task: str) -> dict:
    if task not in LEGACY_PROJECT_TASKS:
        return {}
    if path.is_dir():
        project = path / "project.tar.gz"
        return score_project_tar(task, project.read_bytes()) if project.is_file() else {}
    with tarfile.open(path, "r|gz") as tf:
        for m in tf:
            if m.name.lstrip("./") == "project.tar.gz":
                return score_project_tar(task, tf.extractfile(m).read())
    return {}


def analyze_cohort(path: Path, *, include_scores: bool = False,
                   reviews: ReviewPackets | None = None) -> dict[str, Any]:
    reg = summ = final = comms = progress = digest = None
    if reviews is not None and (path.is_dir() or not include_scores):
        raise ValueError("Proof reviews require --score and sealed archives")
    if path.is_dir():
        reg, summ = json.loads((path / "registration.json").read_text()), json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()))
        if (path / "comms.json.gz").is_file(): comms = json.loads(gzip.decompress((path / "comms.json.gz").read_bytes()))
        if include_scores and (path / JOURNAL).is_file():
            with (path / JOURNAL).open("rb") as log:
                progress = score_progress(log)
    else:
        digest = verified_archive_digest(path, require_complete=reviews is not None)
        with tarfile.open(path, "r|gz") as tf:
            for m in tf:
                n = m.name.lstrip("./")
                if n == "registration.json": reg = json.loads(tf.extractfile(m).read())
                elif n == "summary.json": summ = json.loads(tf.extractfile(m).read())
                elif n == "final_state.json.gz": final = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif n == "comms.json.gz": comms = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif include_scores and n == JOURNAL:
                    progress = score_progress(tf.extractfile(m), reviews=reviews, archive=digest)
                if reg is not None and summ is not None and final is not None and comms is not None and (
                    not include_scores or progress is not None
                ):
                    break
    if not reg or not summ or final is None:
        raise ValueError(f"Incomplete cohort evidence: {path}")
    identity = {}
    if reg.get("schema") == PROTOCOL:
        summ = checked_outcome(summ)
        if summ.get("complete"):
            try:
                check_model_report(model_report(reg, summ))
                identity["model_identity"] = "matched"
            except ModelIdentityError as exc:
                # Preserve older evidence for inspection without counting an
                # unverified route as a successful result for the named model.
                identity = {"model_identity": "unverified", "model_identity_error": str(exc)}
                summ = {**summ, "complete": False, "reason": "model_identity_error"}
    N, actors = int(reg["population"]), sorted(summ.get("usage", {}))
    aset, seeds = set(actors), set(reg.get("initial_project_sha256", {}))
    sends, bc, dm, ch, ch_names = Counter(), 0, 0, 0, []
    dpairs, tpairs, readers = set(), set(), set()
    if comms:
        ch_names = [c["name"] for c in comms.get("channels", [])]
        for m in comms.get("messages", []):
            if (s := m.get("sender")) in aset:
                sends[s] += 1
                if m.get("scope") == "public": bc += 1
                elif m.get("scope") == "channel": ch += 1
                elif m.get("scope") == "direct": dm += 1
        for ev in comms.get("receipts", []):
            if ev.get("op") in ("read", "read_empty") and (r := ev.get("actor")) in aset:
                readers.add(r)
                for m in ev.get("messages", []):
                    if (s := m.get("sender")) in aset and s != r:
                        dpairs.add((s, r))
                        if m.get("scope") in ("direct", "channel"): tpairs.add((s, r))

    def _lcc(pairs):
        rp = {tuple(sorted((u, v))) for (u, v) in pairs if (v, u) in pairs}
        adj = defaultdict(set)
        for u, v in rp: adj[u].add(v); adj[v].add(u)
        vis, best = set(), 0
        for a in actors:
            if a in vis: continue
            size, st = 0, [a]
            vis.add(a)
            while st:
                size += 1
                for neighbor in adj[st.pop()]:
                    if neighbor not in vis:
                        vis.add(neighbor)
                        st.append(neighbor)
            best = max(best, size)
        return rp, (best if rp else (1 if actors else 0)), [len(adj[a]) for a in actors]

    rp, lcc, deg = _lcc(dpairs)
    trp, tlcc, _ = _lcc(tpairs)
    svec = [sends.get(a, 0) for a in actors]
    tot = sum(svec)
    proj = final.get("project", {})
    nfiles = sorted(f for f in proj if f not in seeds)
    ushas = len({proj[f].get("sha256") for f in nfiles if isinstance(proj[f], dict) and proj[f].get("sha256")})
    owners = Counter(proj[f].get("owner") for f in nfiles)
    uvals = list(summ.get("usage", {}).values())
    usage = aggregate_usage(uvals)
    tresp = usage.get("responses", 0)
    sc = {}
    if include_scores:
        if reg.get("schema") == PROTOCOL:
            if (not progress or progress["task"] != reg["task"]
                    or reg.get("objective") != OBJECTIVES[reg["task"]].metadata()
                    or progress["responses"] != tresp
                    or progress["tokens"] not in (None, sum(v["tokens"] for v in uvals))):
                raise ValueError(f"Missing or inconsistent progress evidence: {path}")
        elif progress is not None or reg.get("objective") is not None:
            raise ValueError(f"Unrecognized objective protocol: {path}")
        else:
            sc = _legacy_scores(path, reg["task"])
    sandbox_image_id = (reg.get("sandbox") or {}).get("image_id")
    served_models = summ.get("served_models")
    return {
        "model": reg["model_alias"], "task": reg["task"], "N": N, "repeat": int(reg.get("repeat", 1)),
        **identity,
        **({"archive_sha256": digest} if digest else {}),
        **({"progress": progress} if progress is not None else {}),
        **({"catalog_id": reg["catalog_id"], "model_id": reg["model"], "matrix_sha256": reg["matrix_sha256"]}
           if "matrix_sha256" in reg else {}),
        **({"sandbox_image_id": sandbox_image_id} if sandbox_image_id else {}),
        **({"served_models": served_models} if served_models else {}),
        "complete": bool(summ.get("complete")),
        "protocol": reg.get("schema"), "reason": summ.get("reason"),
        "stop_counts": dict(Counter(summ.get("finished", {}).values())),
        "usage": usage, "performance": performance(usage, summ.get("elapsed_seconds")),
        "elapsed_seconds": summ.get("elapsed_seconds"),
        "prompt_cache": reg.get("prompt_cache"), "cache_hints": reg.get("cache_hints"),
        "comms_mode": (reg.get("comms") or {}).get("mode", "native"),
        "senders_pct": round(100 * sum(x > 0 for x in svec) / N, 1), "readers_pct": round(100 * len(readers) / N, 1),
        "total_msgs": tot, "broadcast_msgs": bc, "dm_msgs": dm, "channel_msgs": ch,
        "channels_created": len(ch_names), "channel_names": ch_names[:10],
        "reciprocal_pairs": len(rp), "targeted_reciprocal_pairs": len(trp),
        "lcc": lcc, "targeted_lcc": tlcc, "centralization": round(freeman_centralization(deg, N), 3),
        "mail_gini": round(gini(svec), 3), "proj_new": len(nfiles), "unique_proj_files": ushas,
        "proj_per_agent": round(len(nfiles) / N, 2), "proj_gini": round(gini([owners.get(a, 0) for a in actors]), 3),
        "gov_docs": sum(bool(GOV_RE.search(f)) for f in nfiles), "audit_docs": sum(bool(AUDIT_RE.search(f)) for f in nfiles),
        "synth_docs": sum(bool(SYNTH_RE.search(f)) for f in nfiles),
        "code_files": sum(f.lower().endswith((".py", ".c", ".cpp", ".h", ".sh", ".rs")) for f in nfiles),
        "resp_per_agent": round(tresp / N, 1), "tokens_M": round(sum(v.get("tokens", 0) for v in uvals) / 1e6, 2),
        **({"scores": sc} if sc else {}),
    }


def verified_archive_digest(archive: Path, *, require_complete: bool = False,
                            expected_model: dict | None = None) -> str:
    """Bind scores and resumptions to the bytes named by the seal, not just the filename."""
    manifest = archive.with_name(archive.name.removesuffix(".tar.gz") + ".archive.json")
    meta = json.loads(manifest.read_bytes())
    if meta.get("archive") != archive.name or meta.get("archive_bytes") != archive.stat().st_size:
        raise ValueError(f"Archive checksum mismatch: {archive}")
    with archive.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    if meta.get("archive_sha256") != digest:
        raise ValueError(f"Archive checksum mismatch: {archive}")
    if require_complete:
        complete = meta.get("cohort_complete")
        report = meta.get("model_report")
        if complete is None or report is None:
            # Read pre-check manifests' original evidence; never assume that
            # cohort_complete alone establishes which model was served.
            records = {}
            with tarfile.open(archive, "r|gz") as tf:
                for member in tf:
                    name = member.name.lstrip("./")
                    if member.isfile() and name in ("registration.json", "summary.json"):
                        records[name] = json.load(tf.extractfile(member))
                    if len(records) == 2:
                        break
            summary = checked_outcome(records.get("summary.json", {}))
            complete = summary.get("complete")
            report = model_report(records.get("registration.json", {}), summary)
        if complete is not True:
            raise ValueError(f"Archive has no completed cohort: {archive}; preserve it and use a fresh --out")
        if expected_model is not None or meta.get("protocol") == PROTOCOL:
            try:
                check_model_report(report, expected_model)
            except ModelIdentityError as exc:
                raise ModelIdentityError(f"Cannot verify model in {archive}: {exc}") from exc
    return digest


def _archive_targets(root: Path) -> list[Path]:
    """Keep orphan manifests as evidence, not as a second result after resealing."""
    targets, recovered, missing = [], set(), {}
    for manifest in sorted(root.rglob("*.archive.json")):
        stem = manifest.name.removesuffix(".archive.json")
        cohort = (manifest.parent, re.sub(r"-attempt-\d+$", "", stem))
        arc = manifest.with_name(stem + ".tar.gz")
        if arc.is_file():
            targets.append(arc)
            recovered.add(cohort)
        else:
            missing[cohort] = arc
    for cohort, arc in missing.items():
        if cohort not in recovered:
            raise ValueError(f"Missing archive: {arc}; restore it or reseal the completed source")
    return targets


def main() -> None:
    ap = argparse.ArgumentParser(description="Analyze SwarmOrg archives and replay research progress offline.")
    ap.add_argument("root", type=Path)
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--score", action="store_true", help="Compute constructions and apply independent proof reviews")
    ap.add_argument("--at-tokens", type=int, help="Also compare at a common reported response-token budget")
    review = ap.add_mutually_exclusive_group()
    review.add_argument("--export-reviews", type=Path, help="Write proof packets to a new operator directory")
    review.add_argument("--reviews", type=Path, help="Apply decisions from a trusted operator directory")
    args = ap.parse_args()
    if not args.score and (args.reviews or args.export_reviews or args.at_tokens is not None):
        ap.error("Review and checkpoint options require --score")
    if args.at_tokens is not None and args.at_tokens <= 0:
        ap.error("--at-tokens must be positive")
    root = args.root.expanduser().resolve()
    # Older handoffs also wrote a matrix-wide summary.json beside the archives.
    # Only an individual attempt has its own registration.
    raw_attempt = root.is_dir() and (root / "registration.json").is_file()
    if args.json_out and raw_attempt and args.json_out.resolve() == root / "summary.json":
        ap.error("Do not overwrite the attempt's summary.json; choose a separate report path")
    try:
        targets = [root] if root.is_file() or raw_attempt else _archive_targets(root)
        if not targets:
            ap.error(f"No sealed cohorts found in {root}")
        packets = None
        if directory := args.export_reviews or args.reviews:
            if raw_attempt:
                ap.error("Proof reviews require sealed archives")
            packets = ReviewPackets(directory.expanduser(), export=bool(args.export_reviews))
        rows = [analyze_cohort(path, include_scores=args.score, reviews=packets) for path in targets]
    except (OSError, ValueError, tarfile.TarError) as exc:
        ap.error(str(exc))
    if args.at_tokens is not None:
        for row in rows:
            if progress := row.get("progress"):
                progress["at_tokens"] = at_tokens(progress, args.at_tokens)
    if args.json_out:
        args.json_out.write_text(json.dumps(rows, indent=2) + "\n")
    extra = " Complete | Best | Pending |" if args.score else ""
    if args.at_tokens is not None:
        extra += f" At {args.at_tokens} tokens |"
    print("| Model | Task | N | Repeat | Mode | Msgs | #Ch | Cent | TargLCC | Files | Code | Audits |" + extra)
    print("| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |" + " --- |" * extra.count("|"))
    for r in sorted(rows, key=lambda x: (x["model"], x["N"], x["task"], x["comms_mode"], x["repeat"])):
        values = ""
        if args.score:
            p = r.get("progress", {})
            value = p["best"]["value"] if p.get("best") else ("—" if p else "legacy")
            values = f" {r['complete']} | {value} | {p.get('counts', {}).get('pending', 0)} |"
            if args.at_tokens is not None:
                cp = p.get("at_tokens", {"status": "legacy"})
                values += f" {cp['best']['value'] if cp['status'] == 'scored' else cp['status']} |"
        print(f"| {r['model']} | {r['task']} | {r['N']} | {r['repeat']} | {r['comms_mode']} | "
              f"{r['total_msgs']} | {r['channels_created']} | {r['centralization']:.3f} | "
              f"{r['targeted_lcc']}/{r['N']} | {r['proj_new']} | {r['code_files']} | {r['audit_docs']} |" + values)


if __name__ == "__main__":
    main()
