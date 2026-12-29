"""Recompute certified bounds from data. Participant code never runs in the verifier."""
from dataclasses import dataclass
from fractions import Fraction
import json
from math import sqrt, sumprod

from swarmorg.research_tasks import MAX_CANDIDATE_BYTES
from swarmorg.scoring import _number, _packed_convolution, _peak, _scaled, unique_fields


@dataclass(frozen=True)
class Candidate:
    key: Fraction
    square_root: bool = False

    def score(self):
        exact, value = str(self.key), float(self.key)
        if self.square_root:
            exact, value = f"sqrt({exact})", sqrt(value)
        return dict(key=str(self.key), exact=exact, value=value)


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
    for row in _array(data, 256):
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


def _steps(values):
    w, _ = _scaled(_array(values, 4096))
    if len(w) < 2 or not sum(w):
        raise ValueError("Need at least two bins and positive mass")
    return w, len(w), sum(w)


def _autoconvolution(weights):
    w, m, total = _steps(weights)
    return Fraction(2 * m * _peak(w, w), total**2)


def _overlap(heights):
    w, m, total = _steps(heights)
    complement = [2 * total - m * x for x in w]
    if min(complement) < 0:
        raise ValueError("Normalized height exceeds one")
    return Fraction(_peak(w, complement[::-1]), 2 * total**2)


def _barnard(weights, per_unit):
    w, m, total = _steps(weights)
    q = per_unit
    if type(q) is not int or not 1 <= q < m:
        raise ValueError("Expected integer per_unit in [1,m)")
    raw, width = _packed_convolution(w, w[::-1])
    # Reversing the second sequence puts zero lag at index m-1.
    low = min(raw[j*width:(j+1)*width] for j in range(m-1-q, m))
    return Fraction(q * int.from_bytes(low), total**2)


def _kakeya(A, B, S):
    for row in (A, B, S):
        _integers(_array(row, 256), len(row), 10**15)
        if len(set(row)) != len(row):
            raise ValueError("Repeated set element")
    sums = set(S)
    differences = {a-b for a in A for b in B if a+b in sums}
    if not differences:
        raise ValueError("No eligible pair")
    return len(differences)


def _shannon(words):
    masks = [[0] * 7 for _ in range(7)]
    for i, word in enumerate(_array(words)):
        if not isinstance(word, str) or len(word) != 7 or set(word) - set("0123456"):
            raise ValueError("Expected seven base-seven digits")
        # Mask j,d indexes earlier words confusable with d at coordinate j.
        possible = (1 << i) - 1
        bit = 1 << i
        for mask, digit in zip(masks, map(int, word)):
            possible &= mask[digit]
            for offset in (-1, 0, 1):
                mask[(digit + offset) % 7] |= bit
        if possible:
            raise ValueError("Confusable pair of words")
    return len(words)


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
    "navier-stokes-kato-3d": (_kato, ("v", "w")),
    "open-erdos-autocorrelation": (_autoconvolution, ("weights",)),
    "open-erdos-minimum-overlap": (_overlap, ("heights",)),
    "barnard-steinerberger": (_barnard, ("weights", "per_unit")),
    "kakeya-sums-differences": (_kakeya, ("A", "B", "S")),
    "shannon-c7": (_shannon, ("words",)),
    "kissing-11": (_kissing, ("vectors",)),
    "schur-7": (_schur, ("colors",)),
    "ramsey-6-6": (_ramsey, ("rows",)),
    "van-der-waerden-2-7": (_waerden, ("colors",)),
}


def parse_candidate(task, text):
    if not isinstance(text, str) or len(text.encode()) > MAX_CANDIDATE_BYTES:
        raise ValueError("Missing or oversized candidate")
    checker, fields = _CHECKERS[task]
    try:
        data = json.loads(text, parse_float=_number, parse_constant=_number, object_pairs_hook=unique_fields)
        if not isinstance(data, dict) or data.keys() != set(fields):
            raise ValueError(f"Expected only {', '.join(fields)}")
        if checker in (_autoconvolution, _overlap, _barnard):
            key = fields[0]
            data[key] = [_number(str(x)) if type(x) is int else x for x in _array(data[key], 4096)]
        result = checker(**data)
    except (ArithmeticError, RecursionError) as exc:
        raise ValueError("Invalid number or nesting") from exc
    return result if isinstance(result, Candidate) else Candidate(Fraction(result))
