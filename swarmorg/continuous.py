"""Continuous research witnesses. The workspace gets only its own objective and pure scorer."""
from decimal import Context, Decimal, MAX_EMAX, localcontext
from fractions import Fraction
from itertools import combinations
from math import isqrt, lcm, sumprod
import re

from swarmorg.research_tasks import MAX_BINS, MAX_CANDIDATE_BYTES, OBJECTIVES, Objective
from swarmorg.scoring import _number


_NUMBERS = """
Use finite decimal numbers (JSON numbers or strings in the same syntax).
Up to 50 significant digits and reduced decimal exponents from -80 to 80 are supported.
"""

CATALOG = {
    **OBJECTIVES,
    "signed-autoconvolution": Objective(
        "Signed autoconvolution constant", "Harmonic analysis", "absolute convolution peak", "minimize", f"""
For real f supported on [-1/4,1/4] with integral one, minimize max_t |(f*f)(t)|.
Use m equal bins, 2 <= m <= {MAX_BINS}. Submit {{"weights":[...]}} with m real weights
whose sum is nonzero. The mass in bin i is w_i / sum(w). Negative weights are allowed.
The peak is 2m max_k |sum_(i+j=k) w_i w_j| / sum(w)^2, with 0 <= i,j < m.
Use the full linear convolution. The absolute value is taken before the maximum.
""" + _NUMBERS, MAX_CANDIDATE_BYTES),
    "heilbronn-square-20": Objective(
        "Heilbronn triangle problem in the square, 20 points", "Discrete geometry",
        "minimum triangle area", "maximize", """
Choose 20 distinct points in the closed unit square [0,1]^2. Maximize the area of
the smallest triangle determined by any three of them. A collinear triple gives zero.
Submit {"points":[[x,y], ...]}. The verifier checks every triple using exact determinants.
""" + _NUMBERS),
    "star-discrepancy-100": Objective(
        "Optimal planar star discrepancy, 100 points", "Numerical integration",
        "star discrepancy", "minimize", """
Choose 100 distinct points in [0,1)^2 to minimize the supremum over all u,v in [0,1] of
| #{i: x_i < u and y_i < v} / 100 - u v |.
Submit {"points":[[x,y], ...]}. The verifier checks both sides of the jumps on
the full coordinate grid, including the outer boundary. Repeated individual coordinates are fine.
""" + _NUMBERS),
    "spherical-code-5-80": Objective(
        "Optimal spherical code of 80 points in five dimensions", "Discrete geometry",
        "minimum squared chord length", "maximize", """
Place 80 points on the unit sphere in R^5. Submit {"points":[[x1,x2,x3,x4,x5], ...]}
with 80 nonzero direction vectors. Each is normalized to unit length by the verifier.
Maximize min_(i<j) ||u_i-u_j||^2 for the normalized points. The verifier computes
a lower bound by rounding the largest pairwise inner product upward to 24 decimal places.
""" + _NUMBERS),
    "lennard-jones-98": Objective(
        "Lennard-Jones ground state for 98 atoms", "Chemical physics", "binding energy", "maximize", """
Find the lowest-energy unconstrained 98-atom cluster in R^3, in reduced units epsilon=sigma=1.
Submit {"points":[[x,y,z], ...]} with 98 distinct positions. There is no box or cutoff.
Maximize the negative of the potential, sum_(i<j) 4 (r_ij^(-6) - r_ij^(-12)),
where r_ij is Euclidean distance. Every pair contributes. Each contribution is rounded
down to 24 decimal places to certify the binding energy.
""" + _NUMBERS),
    "komlos-lower": Objective(
        "Sharp Komlós discrepancy constant", "Discrepancy theory", "discrepancy lower bound", "maximize", """
Improve the lower bound on the supremum, over all square matrices with column
Euclidean norms at most 1, of min_{s in {-1,1}^n} ||A s||_infinity.
Submit {"matrix":[[...], ...]} giving the rows of a nonzero real n by n matrix.
Choose n from 2 through 18 for exhaustive verification. The verifier divides the
whole matrix by its largest column norm, checks every sign choice up to global
sign, and rounds the resulting bound down to 24 decimal places.
""" + _NUMBERS),
}


def _values(values):
    """Parse once, then work over integers with a common denominator."""
    ratios = []
    for x in values:
        if isinstance(x, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?", x):
            x = _number(x)
        if type(x) is int:
            x = _number(str(x))
        if not isinstance(x, Decimal) or not x.is_finite():
            raise ValueError("Expected a finite decimal")
        ratios.append(x.as_integer_ratio())
    scale = lcm(*(q for _, q in ratios))
    return [p*(scale//q) for p, q in ratios], scale


def _grid(data, n, d):
    if (not isinstance(data, list) or len(data) != n
            or any(not isinstance(v, list) or len(v) != d for v in data)):
        raise ValueError(f"Expected {n} rows with {d} coordinates each")
    a, scale = _values(x for row in data for x in row)
    return [tuple(a[i:i+d]) for i in range(0, len(a), d)], scale


def _signed(weights):
    if not isinstance(weights, list) or not 2 <= len(weights) <= MAX_BINS:
        raise ValueError("Expected an array of signed weights")
    w, _ = _values(weights)
    total, n = sum(w), len(w)
    if not total:
        raise ValueError("Weights must have a nonzero sum")
    # Two nonnegative polynomials. Their products have no inter-bin carries.
    width = len(str(sum(map(abs, w))**2))
    digits = width * (2*n-1)
    with localcontext(Context(prec=digits, Emax=MAX_EMAX)):
        pos = Decimal("".join(str(max(x, 0)).zfill(width) for x in w))
        neg = Decimal("".join(str(max(-x, 0)).zfill(width) for x in w))
        same = format(pos*pos + neg*neg, "f").zfill(digits)
        cross = format(2*pos*neg, "f").zfill(digits)
    peak = max(abs(int(same[i:i+width]) - int(cross[i:i+width])) for i in range(0, digits, width))
    return Fraction(2*n*peak, total**2)


def _heilbronn(points):
    p, q = _grid(points, 20, 2)
    if len(set(p)) < 20 or any(not 0 <= v <= q for row in p for v in row):
        raise ValueError("Need distinct points in the closed unit square")
    return Fraction(min(abs((b-x)*(d-y)-(c-y)*(a-x))
                        for (x, y), (b, c), (a, d) in combinations(p, 3)), 2*q*q)


def _star(points):
    p, q = _grid(points, 100, 2)
    if len(set(p)) < 100 or any(not 0 <= v < q for row in p for v in row):
        raise ValueError("Need distinct points in [0,1)^2")
    xs = sorted({a for a, _ in p} | {q})
    ys = sorted({b for _, b in p} | {q})
    by_x = {x: [] for x in xs}
    for x, y in p:
        by_x[x].append(y)
    freq, best = dict.fromkeys(ys, 0), 0
    for x in xs:
        count = 0
        for y in ys:
            best = max(best, 100*x*y-count*q*q)
            count += freq[y]
        for y in by_x[x]:
            freq[y] += 1
        count = 0
        for y in ys:
            count += freq[y]
            best = max(best, count*q*q-100*x*y)
    return Fraction(best, 100*q*q)


def _directions(points, n, d, lines=False):
    p, _ = _grid(points, n, d)
    norm = [sumprod(v, v) for v in p]
    if not all(norm):
        raise ValueError("Zero directions are undefined")
    # n > 2d here, so the maximum inner product is positive.
    hi, den = 0, 1
    for i, j in combinations(range(n), 2):
        dot = sumprod(p[i], p[j])
        prod = norm[i]*norm[j]
        if (lines or dot > 0) and dot*dot*den > hi*prod:
            hi, den = dot*dot, prod
    scale = 10**24
    ceil = isqrt((hi*scale**2-1)//den) + 1 if hi else 0
    return Fraction(2*(scale-ceil), scale)


def _sphere(points):
    return _directions(points, 80, 5)


def _lj(points):
    p, q = _grid(points, 98, 3)
    if len(set(p)) != 98:
        raise ValueError("Colliding atoms")
    scale, q6, total = 10**24, q**6, 0
    for (x,y,z), (a,b,c) in combinations(p, 2):
        r6 = ((x-a)**2+(y-b)**2+(z-c)**2)**3
        total += 4*scale*q6*(r6-q6)//(r6*r6)
    return Fraction(total, scale)


def _gray(rows):
    """Enumerate all sign choices fixing the last vector's sign."""
    sums = [sum(col) for col in zip(*rows)]
    yield sums
    for bit in range(1, 1 << (len(rows)-1)):
        j = (bit & -bit).bit_length()-1
        sign = 2 if (bit >> (j+1)) & 1 else -2
        sums = [a+sign*b for a, b in zip(sums, rows[j])]
        yield sums


def _komlos(matrix):
    n = len(matrix) if isinstance(matrix, list) else 0
    if not 2 <= n <= 18:
        raise ValueError("Expected matrix size 2 through 18")
    rows, _ = _grid(matrix, n, n)
    cols = list(zip(*rows))
    den = max(sumprod(v,v) for v in cols)
    if not den:
        raise ValueError("Zero matrix")
    num = min(max(map(abs, v)) for v in _gray(cols))
    return Fraction(isqrt(num**2*10**48//den), 10**24)


METHODS = {
    "signed-autoconvolution": (_signed, ("weights",), [_values]),
    "heilbronn-square-20": (_heilbronn, ("points",), [_values, _grid]),
    "star-discrepancy-100": (_star, ("points",), [_values, _grid]),
    "spherical-code-5-80": (_sphere, ("points",), [_values, _grid, _directions]),
    "lennard-jones-98": (_lj, ("points",), [_values, _grid]),
    "komlos-lower": (_komlos, ("matrix",), [_values, _grid, _gray]),
}
