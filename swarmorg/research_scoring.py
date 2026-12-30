"""Recompute certified bounds from data. Participant code never runs in the verifier."""
from collections import Counter
from dataclasses import dataclass
from decimal import Context, Decimal, MAX_EMAX, ROUND_FLOOR, localcontext
from functools import cache
from fractions import Fraction
import json
from math import gcd, sqrt, sumprod
import re

from swarmorg.continuous import CATALOG as OBJECTIVES, METHODS
from swarmorg.research_tasks import MAX_BINS, MAX_CANDIDATE_BYTES
from swarmorg.scoring import _number, _packed_convolution, _scaled, unique_fields


@dataclass(frozen=True)
class Candidate:
    key: Fraction
    square_root: bool = False

    def score(self):
        key = str(self.key)
        exact = f"sqrt({key})" if self.square_root else key
        try:
            value = float(self.key)
            if self.square_root:
                value = sqrt(value)
        except OverflowError:
            # A legal nearly coincident atom pair can have energy above 10^900.
            # The exact rational remains authoritative for ordering and replay.
            value = None
        return dict(key=key, exact=exact, value=value)


def _array(value, maximum=MAX_CANDIDATE_BYTES):
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError(f"Expected an array of length 1 to {maximum}")
    return value


def _integers(row, size, limit=10**9):
    if (not isinstance(row, list) or len(row) != size
            or any(type(x) is not int or abs(x) > limit for x in row)):
        raise ValueError(f"Expected {size} integers of magnitude at most {limit}")
    return row


def _field(data):
    coeff = {}
    energy = 0
    for row in _array(data):
        _integers(row, 9)
        k, a, b = tuple(row[:3]), row[3:6], row[6:]
        if k in coeff or k <= (0, 0, 0) or not any(row[3:]) or sumprod(k, a) or sumprod(k, b):
            raise ValueError("Invalid frequency, repeated mode or non-solenoidal coefficient")
        weight = sumprod(k, k)**3
        coeff[k] = a, b, weight
        coeff[tuple(-x for x in k)] = a, [-x for x in b], weight
        energy += 2 * weight * (sumprod(a, a) + sumprod(b, b))
    return coeff, energy


def _kato(v, w):
    v, v2 = _field(v)
    w, w2 = _field(w)
    numerator = 0
    for (x, y, z), (a, b, _) in v.items():
        if (x, y, z) < (0, 0, 0):
            continue  # conjugate (−h,−l,−k) contributes the same real part
        for ell, (c, d, _) in w.items():
            dest = w.get((x + ell[0], y + ell[1], z + ell[2]))
            if dest is None:
                continue
            e, f, weight = dest
            # Re(i (v_h · ell) (w_ell · conjugate(w_k))) at k = h + ell.
            real = sumprod(c, e) + sumprod(d, f)
            imag = sumprod(d, e) - sumprod(c, f)
            numerator -= 2 * weight * (sumprod(a, ell) * imag + sumprod(b, ell) * real)
    return Candidate(Fraction(numerator**2, v2 * w2**2), square_root=True)


_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?")


def _mass(x):
    # Quoting a decimal preserves precision in tools that only emit binary floats.
    if isinstance(x, str):
        if not _DECIMAL.fullmatch(x):
            raise ValueError("Expected a decimal string in JSON number syntax")
        return _number(x)
    return _number(str(x)) if type(x) is int else x


def _steps(values):
    w, _ = _scaled([_mass(x) for x in _array(values, MAX_BINS)])
    if len(w) < 2 or not sum(w):
        raise ValueError("Need at least two bins and positive mass")
    return w, len(w), sum(w)


def _extreme(left, right, choose=max, start=0, stop=None):
    """Carry-free exact convolution. Large grids use libmpdec's fast multiplication."""
    n = len(left)
    stop = 2*n - 1 if stop is None else stop
    bound = sum(left) * sum(right)
    if n * bound.bit_length() < 800_000:
        raw, width = _packed_convolution(left, right)
        return int.from_bytes(choose(raw[i*width:(i+1)*width] for i in range(start, stop)))
    width = len(str(bound))
    digits = width * (2*n - 1)

    def packed(seq):
        return Decimal("".join(str(x).zfill(width) for x in seq))

    # Each coefficient is <= bound. The product therefore needs at most
    # (2*n - 1) * width decimal digits, including the two end coefficients.
    with localcontext(Context(prec=digits, Emax=MAX_EMAX)):
        a = packed(left)
        b = a if right is left else packed(right)
        coeffs = format(a*b, "f").zfill(digits)
    return int(choose(coeffs[i*width:(i+1)*width] for i in range(start, stop)))


def _autoconvolution(weights):
    w, m, total = _steps(weights)
    return Fraction(2 * m * _extreme(w, w), total**2)


def _overlap(heights):
    w, m, total = _steps(heights)
    complement = [2 * total - m * x for x in w]
    if min(complement) < 0:
        raise ValueError("Normalized height exceeds one")
    return Fraction(_extreme(w, complement[::-1]), 2 * total**2)


def _barnard(weights, per_unit):
    w, m, total = _steps(weights)
    q = per_unit
    if type(q) is not int or not 1 <= q < m:
        raise ValueError("Expected integer per_unit in [1,m)")
    # Reversing the second sequence puts zero lag at index m-1.
    low = _extreme(w, w[::-1], min, m-1-q, m)
    return Fraction(q * low, total**2)


def _bound(value):
    """Report a certified rational lower endpoint at a common resolution."""
    scale = 10**40
    return Fraction(int(value * scale), scale)


def _kakeya(pairs):
    """A type class of the joint distribution has injective differences.

    Its three projections have at most exp(n H(projection)) elements each.
    Taking n to infinity through multiples of the denominator proves the ratio.
    """
    rows = _array(pairs)
    if len(rows) < 2:
        raise ValueError("Expected at least two pairs")
    weights = {}
    for row in rows:
        x, y, w = _integers(row, 3, 10**15)
        if w <= 0 or x-y in weights:
            raise ValueError("Need positive weights and distinct differences")
        weights[x-y] = w
    common = gcd(*weights.values())
    classes = [Counter() for _ in range(4)]
    for x, y, w in rows:
        for counts, key in zip(classes, (x, y, x+y, x-y), strict=True):
            counts[key] += w // common
    if any(len(c) == len(rows) for c in classes[:3]):
        return 1  # A projection is already injective.
    total = sum(classes[3].values())

    # Decimal.ln is correctly rounded. Adjacent representable values enclose
    # the true log. All further arithmetic on these endpoints is rational.
    with localcontext(Context(prec=90)):
        @cache
        def terms(n):
            if n == 1:
                return 0, 0
            log = Decimal(n).ln()
            return n * Fraction(log.next_minus()), n * Fraction(log.next_plus())

        def entropy(counts, end):
            # Use unnormalized entropies. The common denominator cancels.
            return terms(total)[end] - sum(k * terms(w)[1-end] for w, k in Counter(counts.values()).items())

        num = entropy(classes[3], 0)
        den = max(entropy(c, 1) for c in classes[:3])
        return _bound(num / den)


def _capacity(size, power):
    if size == 1 or power == 1:
        return size
    # Correctly rounded ln and exp bracket the root. Avoid enormous powers for
    # long words. Handle integer capacities explicitly, including product ties.
    if power <= size.bit_length():
        for base in range(2, 8):
            if base**power == size:
                return base
    with localcontext(Context(prec=90, rounding=ROUND_FLOOR)):
        low = Decimal(size).ln().next_minus() / power
        return _bound(Fraction(low.exp().next_minus()))


def _shannon(words):
    words = _array(words)
    if not isinstance(words[0], str) or not words[0]:
        raise ValueError("Expected a nonempty word")
    power = len(words[0])
    if any(not isinstance(w, str) or len(w) != power or set(w) - set("0123456") for w in words):
        raise ValueError("Expected equal-length base-seven words")
    m = len(words)
    if m <= 32:
        for i, word in enumerate(words):
            for other in words[:i]:
                if all(abs(ord(x)-ord(y)) in (0, 1, 6) for x, y in zip(word, other)):
                    raise ValueError("Confusable pair of words")
        return _capacity(m, power)
    # Construct the masks in linear space without repeatedly growing long ints.
    masks = []
    for column in zip(*words):
        bits = [bytearray((m+7)//8) for _ in range(7)]
        for i, digit in enumerate(column):
            bits[int(digit)][i//8] |= 1 << (i%8)
        b = [int.from_bytes(x, "little") for x in bits]
        masks.append([b[d-1] | b[d] | b[(d+1)%7] for d in range(7)])
    for i, word in enumerate(words):
        possible = (1 << i) - 1
        for mask, digit in zip(masks, word):
            possible &= mask[int(digit)]
            if not possible:
                break
        if possible:
            raise ValueError("Confusable pair of words")
    return _capacity(m, power)


def _kissing(vectors):
    previous = []
    for v in _array(vectors):
        _integers(v, 11)
        norm = sumprod(v, v)
        if not norm:
            raise ValueError("Zero vector")
        for u, u2 in previous:
            dot = sumprod(u, v)
            if dot > 0 and 4 * dot**2 > u2 * norm:
                raise ValueError("Angular separation below 60 degrees")
        previous.append((v, norm))
    return len(previous)


def _colors(text, alphabet):
    if not isinstance(text, str) or not text or set(text) - set(alphabet):
        raise ValueError(f"Expected a nonempty string over {alphabet}")
    return [int("".join("1" if c == color else "0" for c in reversed(text)), 2) for color in alphabet]


def _schur(colors):
    for mask in _colors(colors, "0123456"):
        rest = mask
        while rest:
            bit = rest & -rest
            x = bit.bit_length()  # bit zero denotes the integer 1
            if mask & (mask >> x):
                raise ValueError("Monochromatic x+y=z")
            rest ^= bit
    return len(colors)


def _waerden(colors):
    for mask in _colors(colors, "01"):
        for d in range(1, (len(colors) - 1)//6 + 1):
            pairs = mask & (mask >> d)
            fours = pairs & (pairs >> (2*d))
            if fours & (fours >> (3*d)):
                raise ValueError("Monochromatic seven-term progression")
    return len(colors) + 1


def _has_clique(neighbors, available, need):
    if need == 1:
        return bool(available)
    while available.bit_count() >= need:
        bit = available & -available
        available ^= bit
        if _has_clique(neighbors, available & neighbors[bit.bit_length()-1], need - 1):
            return True
    return False


def _ramsey(rows):
    n = len(_array(rows))
    red, blue = [], []
    all_bits = (1 << n) - 1
    for i, row in enumerate(rows):
        if (not isinstance(row, str) or len(row) != n or set(row) - {"0", "1"} or row[i] != "0"
                or any(row[j] != rows[j][i] for j in range(i))):
            raise ValueError("Expected a symmetric binary matrix with diagonal zero")
        red.append(int(row[::-1], 2))
        blue.append(all_bits ^ red[-1] ^ (1 << i))
    if any(_has_clique(edges, all_bits, 6) for edges in (red, blue)):
        raise ValueError("Monochromatic six-clique")
    return n + 1


_CHECKERS = {
    **{task: (fn, fields) for task, (fn, fields, _) in METHODS.items()},
    "navier-stokes-kato-3d": (_kato, ("v", "w")),
    "navier-stokes-kato-h3": (_kato, ("v", "w")),
    "open-erdos-autocorrelation": (_autoconvolution, ("weights",)),
    "open-erdos-minimum-overlap": (_overlap, ("heights",)),
    "barnard-steinerberger": (_barnard, ("weights", "per_unit")),
    "kakeya-sums-differences": (_kakeya, ("pairs",)),
    "shannon-c7": (_shannon, ("words",)),
    "kissing-11": (_kissing, ("vectors",)),
    "schur-7": (_schur, ("colors",)),
    "ramsey-6-6": (_ramsey, ("rows",)),
    "van-der-waerden-2-7": (_waerden, ("colors",)),
}


def parse_candidate(task, text):
    if not isinstance(text, str) or len(text.encode()) > OBJECTIVES[task].candidate_bytes:
        raise ValueError("Missing or oversized candidate")
    checker, fields = _CHECKERS[task]
    try:
        data = json.loads(text, parse_float=_number, parse_constant=_number, object_pairs_hook=unique_fields)
        if not isinstance(data, dict) or data.keys() != set(fields):
            raise ValueError(f"Expected only {', '.join(fields)}")
        result = checker(**data)
    except (ArithmeticError, RecursionError) as exc:
        raise ValueError("Invalid number or nesting") from exc
    return result if isinstance(result, Candidate) else Candidate(Fraction(result))


@cache
def workspace_checker(task):
    """Package the selected pure verifier for offline use. Never import a participant's copy."""
    from inspect import getsource
    from swarmorg.scoring import _PRECISION_ERROR

    checker, fields = _CHECKERS[task]
    density = [_scaled, _packed_convolution, _mass, _steps, _extreme]
    helpers = {
        _kato: [_field], _autoconvolution: density, _overlap: density, _barnard: density,
        _kakeya: [_bound], _shannon: [_bound, _capacity], _kissing: [],
        _schur: [_colors], _ramsey: [_has_clique], _waerden: [_colors],
    }
    if task in METHODS:
        helpers[checker] = METHODS[task][2]
    header = f"""# Run python3 check.py [path] to check one candidate privately.
from collections import Counter
from dataclasses import dataclass
from decimal import Context, Decimal, MAX_EMAX, ROUND_FLOOR, localcontext
from functools import cache
from fractions import Fraction
import json
from math import gcd, isqrt, lcm, sqrt, sumprod
from itertools import combinations
import re
from types import SimpleNamespace

TASK = {task!r}
LIMIT = {OBJECTIVES[task].candidate_bytes}
OBJECTIVES = {{TASK: SimpleNamespace(candidate_bytes=LIMIT)}}
MAX_CANDIDATE_BYTES = {MAX_CANDIDATE_BYTES}
MAX_BINS = {MAX_BINS}
_PRECISION_ERROR = {_PRECISION_ERROR!r}
_DECIMAL = re.compile({_DECIMAL.pattern!r})
"""
    functions = [unique_fields, _number, Candidate, _array, _integers, *helpers[checker], checker, parse_candidate]
    registry = f"_CHECKERS = {{TASK: ({checker.__name__}, {fields!r})}}"
    cli = """
if __name__ == "__main__":
    import sys
    try:
        with open(sys.argv[1] if len(sys.argv) > 1 else "candidate.json", "rb") as f:
            value = parse_candidate(TASK, f.read(LIMIT + 1).decode()).score()
    except (OSError, ValueError) as exc:
        sys.exit(f"Invalid candidate: {exc}")
    print(json.dumps({"valid": True, "value": value["value"], "exact": value["exact"]}))
"""
    return "\n".join([header, *map(getsource, functions), registry, cli])
