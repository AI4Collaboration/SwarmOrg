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


CATALOG.update({
    "hardy-littlewood-squares": Objective(
        "Sharp planar centered Hardy–Littlewood constant for squares", "Harmonic analysis",
        "certified weak (1,1) lower bound", "maximize", """
Maximize area{M mu >= 1} / mass(mu) for positive measures on the plane. M takes the
supremum of mass in a centered axis-parallel square divided by its area. Use atomic measures.
Submit {"atoms":[[x,y,mass],...], "groups":[[i,j,...],...]}. Use 1 to 128 positive
masses and up to 4096 nonempty subsets of distinct zero-based indices. All singleton
subsets are included automatically. Coordinates are unrestricted.
For each submitted subset of mass S, the verifier takes r = sqrt(S)/2 rounded down
at 24 decimal places. It intersects the closed squares of radius r around those atoms.
At every center in that rectangle the square of radius r collects at least S.
Your bound is the exact area of the union of these rectangles divided by total mass.
This is a certificate for the sharp constant by approximating the atoms with small squares.
""" + _NUMBERS, 2*1024*1024),
    "sum-radii-square-32": Objective(
        "Maximum total radius of 32 disks in a square", "Packing problems",
        "sum of fitted radii", "maximize", """
Pack 32 disks of possibly different radii inside [0,1]^2 with disjoint interiors.
Maximize the sum of their radii. Submit {"circles":[[x,y,w], ...]} with 32 distinct
centers strictly inside the square and positive relative radii w. The verifier finds
the largest common multiplier t for which the radii t*w fit all walls and all pairs.
It certifies t*sum(w) rounded down to 24 decimal places.
""" + _NUMBERS),
    "dispersion-square-50": Objective(
        "Smallest dispersion of 50 points in the square", "Discrete geometry",
        "area of the largest empty rectangle", "minimize", """
Choose 50 distinct points in [0,1]^2 to minimize the greatest area of an axis-parallel
rectangle inside the square whose open interior contains no point. Boundary points
do not block a rectangle. Submit {"points":[[x,y], ...]}. The verifier examines
every pair of possible vertical boundaries and all intervening gaps in height.
""" + _NUMBERS),
    "grothendieck-real": Objective(
        "Sharp real Grothendieck constant", "Functional analysis", "certified lower bound", "maximize", """
Find a large gap between real vector and sign optima for a bilinear form.
Submit {"matrix":[[...], ...], "vectors":[[...], ...]}. The real nonzero matrix A
has m rows and n columns, 2 <= m <= 64 and 2 <= n <= 15. Provide n real vectors v_j
of a common dimension 1 through 32, at least one nonzero. Write D=max_j ||v_j||_2.
Maximize sum_i ||sum_j A_ij v_j||_2 / (D * max_s sum_i |sum_j A_ij s_j|),
where s ranges over all sign vectors of length n. This uses v_j/D in the unit ball
and optimal row directions. Each row contribution to the ratio is rounded down
to 24 decimal places, with exhaustive verification of the sign optimum.
""" + _NUMBERS),
    "spherical-covering-27": Objective(
        "Cover a sphere with 27 equal caps", "Covering problems", "certified cosine of covering radius",
        "maximize", """
Cover the unit sphere in three dimensions with 27 equal caps of the smallest possible
angular radius. Submit {"points":[[x,y,z], ...]} with 27 distinct nonzero vectors whose
convex hull contains the origin strictly inside. They specify cap directions.
The score is a lower bound for the cosine of the worst angular distance to the nearest
direction. It is the radius of the largest origin-centered ball in the hull divided
by the largest vector norm, rounded down to 24 decimal places. Equal lengths make
this tight up to rounding. Every supporting facet is checked.
""" + _NUMBERS),
    "quantization-square-29": Objective(
        "Optimal 29-site quantization of the uniform square", "Approximation theory",
        "mean squared quantization error", "minimize", """
Choose 29 distinct points in [0,1]^2 to minimize the integral over the unit square of
the squared Euclidean distance to the nearest point. Submit {"points":[[x,y], ...]}.
The verifier clips each Voronoi cell exactly and integrates its quadratic moment
about its own site, rounding each contribution up to 24 decimal places before summing.
""" + _NUMBERS),
    "circle-in-circle-31": Objective(
        "Pack 31 unit disks in a disk", "Packing problems", "container radius", "minimize", """
Minimize the radius of a disk centered at the origin that contains 31 unit disks
with disjoint interiors. Submit {"points":[[x,y], ...]} with 31 distinct centers,
in arbitrary units. The verifier rescales them all about the origin so that the
smallest pair distance is 2. The score is 1 plus the largest rescaled distance
from the origin, rounded up to 24 decimal places.
""" + _NUMBERS),
    "covering-square-31": Objective(
        "Cover a square with 31 equal disks", "Covering problems", "covering radius", "minimize", """
Choose 31 distinct centers in [0,1]^2. Minimize the common radius needed for the
closed disks to cover every point of the unit square. Submit {"points":[[x,y], ...]}.
The verifier clips all Voronoi cells to the square using exact rational arithmetic
and finds the worst distance over all cell vertices, rounded up to 24 decimal places.
""" + _NUMBERS),
})


def _union_area(rects):
    """Compressed vertical intervals. Track the union length over a horizontal sweep."""
    ys = sorted({y for _, _, c, d in rects for y in (c, d)})
    where = {v: k for k, v in enumerate(ys)}
    cover, length = [0]*(4*len(ys)), [0]*(4*len(ys))

    def update(i, left, right, start, stop, change):
        if start <= left and right <= stop:
            cover[i] += change
        else:
            mid = (left+right)//2
            if start < mid:
                update(2*i, left, mid, start, stop, change)
            if mid < stop:
                update(2*i+1, mid, right, start, stop, change)
        if cover[i]:
            length[i] = ys[right]-ys[left]
        else:
            length[i] = 0 if right-left == 1 else length[2*i]+length[2*i+1]

    prev = area = 0
    events = [(x, sign, where[c], where[d]) for a, b, c, d in rects for x, sign in ((a, 1), (b, -1))]
    for x, sign, start, stop in sorted(events):
        area += (x-prev)*length[1]
        update(1, 0, len(ys)-1, start, stop, sign)
        prev = x
    return area


def _hardy(atoms, groups):
    n = len(atoms) if isinstance(atoms, list) else 0
    if not 1 <= n <= 128 or not isinstance(groups, list) or len(groups) > 4096:
        raise ValueError("Expected 1..128 atoms and at most 4096 groups")
    a, q = _grid(atoms, n, 3)
    if min(w for x, y, w in a) <= 0:
        raise ValueError("Positive masses required")
    scale, rects = 10**24, []
    for indices in groups+[[i] for i in range(n)]:
        if (not isinstance(indices, list) or not 1 <= len(indices) <= n
                or any(type(i) is not int or not 0 <= i < n for i in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError("Use each index at most once per group")
        xs, ys, weights = zip(*(a[i] for i in indices))
        radius = (isqrt(sum(weights)*scale**2//q)//2)*q
        x0, x1 = max(xs)*scale-radius, min(xs)*scale+radius
        y0, y1 = max(ys)*scale-radius, min(ys)*scale+radius
        if x0 < x1 and y0 < y1:
            rects.append((x0, x1, y0, y1))
    return Fraction(_union_area(rects), q*scale**2*sum(w for _, _, w in a))


def _groth(matrix, vectors):
    m = len(matrix) if isinstance(matrix, list) else 0
    n = len(vectors) if isinstance(vectors, list) else 0
    d = len(vectors[0]) if n and isinstance(vectors[0], list) else 0
    if not 2 <= m <= 64 or not 2 <= n <= 15 or not 1 <= d <= 32:
        raise ValueError("Expected an m by n matrix and n vectors of dimension d")
    a, _ = _grid(matrix, m, n)
    v, _ = _grid(vectors, n, d)
    sign = max(sum(map(abs, s)) for s in _gray(list(zip(*a))))
    den = sign**2*max(sumprod(x, x) for x in v)
    if not den:
        raise ValueError("Zero sign optimum or zero vectors")
    total = 0
    for row in a:
        norm2 = sum(sumprod(row, coord)**2 for coord in zip(*v))
        total += isqrt(norm2*10**48//den)
    return Fraction(total, 10**24)


def _root24(squared, up):
    num, den = squared.numerator*10**48, squared.denominator
    integer = isqrt(num//den)
    return Fraction(integer+int(up and integer**2*den < num), 10**24)


def _radii(circles):
    p, q = _grid(circles, 32, 3)
    if any(w <= 0 or not 0 < min(x, y) or max(x, y) >= q for x, y, w in p):
        raise ValueError("Use interior centers and positive radii")
    t2 = min(Fraction(min(x, q-x, y, q-y), w)**2 for x, y, w in p)
    for (x,y,w), (a,b,r) in combinations(p, 2):
        dist = (x-a)**2+(y-b)**2
        if not dist:
            raise ValueError("Coincident centers")
        t2 = min(t2, Fraction(dist, (w+r)**2))
    return _root24(t2*Fraction(sum(w for x, y, w in p), q)**2, False)


def _disk(points):
    p, _ = _grid(points, 31, 2)
    sep = min((x-a)**2+(y-b)**2 for (x, y), (a, b) in combinations(p, 2))
    if not sep:
        raise ValueError("Coincident centers")
    return 1+_root24(Fraction(4*max(x*x+y*y for x, y in p), sep), True)


def _caps(points):
    p, _ = _grid(points, 27, 3)
    norms = [sumprod(v, v) for v in p]
    if not all(norms) or len(set(p)) != len(p):
        raise ValueError("Use distinct nonzero vectors")
    best, largest = None, max(norms)
    for a, b, c in combinations(p, 3):
        x, y, z = (w-v for v, w in zip(a, b))
        i, j, k = (w-v for v, w in zip(a, c))
        normal = (y*k-z*j, z*i-x*k, x*j-y*i)
        n2 = sumprod(normal, normal)
        if not n2:
            continue
        h = sumprod(normal, a)
        lo = hi = h
        for v in p:
            dot = sumprod(normal, v)
            lo, hi = min(lo, dot), max(hi, dot)
            if lo < h < hi:
                break
        else:
            if (lo == h and h >= 0) or (hi == h and h <= 0):
                raise ValueError("The origin must be strictly inside the hull")
            ratio = Fraction(h*h, n2*largest)
            best = ratio if best is None else min(best, ratio)
    if best is None:
        raise ValueError("Degenerate hull")
    return _root24(best, False)


def _square(points, n):
    p, q = _grid(points, n, 2)
    if len(set(p)) != n or any(not 0 <= x <= q for row in p for x in row):
        raise ValueError("Expected distinct points in the closed unit square")
    return p, q


def _dispersion(points):
    p, q = _square(points, 50)
    largest = 0
    for left, right in combinations(sorted({0, q} | {x for x, y in p}), 2):
        heights = [0, *sorted(y for x, y in p if left < x < right), q]
        largest = max(largest, (right-left)*max(b-a for a, b in zip(heights, heights[1:])))
    return Fraction(largest, q*q)


def _cells(points, n):
    """Intersect the unit square with each site's nearest-neighbor half-planes."""
    p, q = _square(points, n)
    for x, y in p:
        poly = [(0, 0), (q, 0), (q, q), (0, q)]
        for a, b in p:
            if (x, y) == (a, b):
                continue
            u, v, c = 2*(a-x), 2*(b-y), a*a+b*b-x*x-y*y
            signed = [u*i+v*j-c for i, j in poly]
            if max(signed) <= 0:
                continue
            new = []
            for k, (i, j) in enumerate(poly):
                first, second = signed[k-1], signed[k]
                if first*second < 0:
                    prev, other = poly[k-1]
                    t = Fraction(first, first-second)
                    new.append((prev+t*(i-prev), other+t*(j-other)))
                if second <= 0:
                    new.append((i, j))
            poly = new
        yield [(Fraction(i-x, q), Fraction(j-y, q)) for i, j in poly]


def _quantization(points):
    scale, total = 10**24, 0
    for poly in _cells(points, 29):
        moment = sum((x*b-y*a)*(x*x+x*a+a*a+y*y+y*b+b*b)
                     for (x, y), (a, b) in zip(poly, poly[1:]+poly[:1]))/12
        total -= (-moment*scale)//1
    return Fraction(total, scale)


def _cover(points):
    return _root24(max(i*i+j*j for poly in _cells(points, 31) for i, j in poly), True)


METHODS.update({
    "hardy-littlewood-squares": (_hardy, ("atoms", "groups"), [_values, _grid, _union_area]),
    "grothendieck-real": (_groth, ("matrix", "vectors"), [_values, _grid, _gray]),
    "sum-radii-square-32": (_radii, ("circles",), [_values, _grid, _root24]),
    "circle-in-circle-31": (_disk, ("points",), [_values, _grid, _root24]),
    "spherical-covering-27": (_caps, ("points",), [_values, _grid, _root24]),
    "dispersion-square-50": (_dispersion, ("points",), [_values, _grid, _square]),
    "quantization-square-29": (_quantization, ("points",), [_values, _grid, _square, _cells]),
    "covering-square-31": (_cover, ("points",), [_values, _grid, _square, _cells, _root24]),
})
