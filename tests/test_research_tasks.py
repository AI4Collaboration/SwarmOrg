"""Independent small-instance checks of all ten mathematical verifiers."""
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import combinations, product
import json
from random import Random
import unittest

from swarmorg.research_tasks import CANDIDATE_PATH, MAX_CANDIDATE_BYTES, OBJECTIVES
from swarmorg.research_scoring import parse_candidate


def constructions():
    return {
        "navier-stokes-kato-3d": {
            "v": [[1,0,0, 0,0,0, 0,1,0]],
            "w": [[0,1,0, 0,0,1, 0,0,0], [1,1,0, 0,0,1, 0,0,0]]},
        "open-erdos-autocorrelation": {"weights": [1]*200},
        "open-erdos-minimum-overlap": {"heights": [1]*200},
        "barnard-steinerberger": {"weights": [1]*200, "per_unit": 100},
        "kakeya-sums-differences": {"pairs": [[0,0,1],[0,1,1]]},
        "shannon-c7": {"words": ["0","2","4"]},
        "kissing-11": {"vectors": [[1,1,0]+[0]*8, [1,0,1]+[0]*8, [-1,-1,0]+[0]*8]},
        "schur-7": {"colors": "0110"},
        "ramsey-6-6": {"rows": ["0"*5]*5},
        "van-der-waerden-2-7": {"colors": "000000111111"},
    }


def score(task, obj):
    return parse_candidate(task, json.dumps(obj)).key


class ExactTasks(unittest.TestCase):
    def test_quoted_bin_values_preserve_exact_constructions(self):
        for task, field, extra in (
            ("open-erdos-autocorrelation", "weights", {}),
            ("open-erdos-minimum-overlap", "heights", {}),
            ("barnard-steinerberger", "weights", {"per_unit": 2}),
        ):
            plain = json.dumps({field: [1, 2, 3], **extra})
            self.assertEqual(score(task, {field: ["1e-3", "0.002", .003], **extra}),
                             parse_candidate(task, plain).key)
            digits = "0." + "1"*49 + "2"
            source = json.dumps({field: [digits, 1, 1], **extra})
            self.assertEqual(parse_candidate(task, source).key,
                             parse_candidate(task, source.replace(f'"{digits}"', digits)).key)
            for bad in ("", ".", "00", "-0.2", "1/3", "1_2", "nan", "Infinity",
                        "e40", "1e-81", "1e81", digits+"3", True, None):
                with self.subTest(task=task, bad=bad), self.assertRaises(ValueError):
                    score(task, {field: [bad, 1, 1], **extra})
        with self.assertRaises(ValueError):
            score("barnard-steinerberger", dict(weights=["1", "2"], per_unit="1"))

    def test_every_task_distinguishes_three_verified_levels(self):
        fields = []
        for t in (3, 2, 1):
            witness = constructions()["navier-stokes-kato-3d"]
            witness["w"][1][5] = t
            fields.append(witness)
        ladder = {
            "navier-stokes-kato-3d": fields,
            "open-erdos-autocorrelation": [dict(weights=[1,k]) for k in (5,3,1)],
            "open-erdos-minimum-overlap": [dict(heights=w) for w in ([1]*4+[0]*4, [1,1,1,0,1,0,0,0], [1]*8)],
            "barnard-steinerberger": [dict(weights=[1]*8, per_unit=q) for q in (1,2,4)],
            "kakeya-sums-differences": [dict(pairs=[[0,0,1],[0,1,w],[1,0,1]]) for w in (4,2,1)],
            "shannon-c7": [dict(words=[c*7 for c in "024"[:n]]) for n in (1,2,3)],
            "kissing-11": [dict(vectors=constructions()["kissing-11"]["vectors"][:n]) for n in (1,2,3)],
            "schur-7": [dict(colors="0110"[:n]) for n in (2,3,4)],
            "ramsey-6-6": [dict(rows=["0"*n]*n) for n in (3,4,5)],
            "van-der-waerden-2-7": [dict(colors="000000111111"[:n]) for n in (6,9,12)],
        }
        self.assertEqual(set(ladder), set(OBJECTIVES))
        for task, values in ladder.items():
            with self.subTest(task=task):
                results = [score(task, data) for data in values]
                self.assertEqual(results, sorted(set(results), reverse=OBJECTIVES[task].direction == "minimize"))

    def test_all_ten_have_one_verifiable_witness_and_direction(self):
        self.assertEqual(set(OBJECTIVES), set(constructions()))
        expected = [Fraction(49,162), 2, Fraction(1,2), Fraction(1,4), 1, 3, 3, 4, 6, 13]
        for (task, data), value in zip(constructions().items(), expected, strict=True):
            with self.subTest(task=task):
                spec = OBJECTIVES[task]
                self.assertIn(CANDIDATE_PATH, spec.task)
                self.assertIn(spec.direction, spec.task.lower())
                self.assertEqual(spec.metadata()["verification"], "exact_construction")
                self.assertEqual(score(task, data), value)
                for bad in (dict(data, score=999), {"proof": "claimed", "bound": 42},
                            {k: None for k in data}, {k: [] for k in data}):
                    with self.assertRaises(ValueError):
                        score(task, bad)

    def test_integer_triads_against_direct_complex_fourier_convolution(self):
        task = "navier-stokes-kato-3d"
        rng = Random(10)

        def dot(x, y):
            return sum(a*b for a,b in zip(x,y))

        def field():
            modes, rows = {}, []
            for k in product((-1,0,1), repeat=3):
                if k <= (0,0,0):
                    continue
                x,y,z = k
                while True:
                    a,b,c = (complex(rng.randrange(-4,5), rng.randrange(-4,5)) for _ in range(3))
                    u = [y*c-z*b, z*a-x*c, x*b-y*a]
                    if any(u):
                        break
                modes[k] = u
                modes[tuple(-v for v in k)] = [v.conjugate() for v in u]
                rows.append([*k, *(int(z.real) for z in u), *(int(z.imag) for z in u)])
            energy = sum(dot(k,k)**3 * sum((z*z.conjugate()).real for z in u) for k,u in modes.items())
            return modes, rows, int(energy)

        v, vv, V = field()
        w, ww, W = field()
        total = 0
        for k,wk in w.items():
            for h,vh in v.items():
                ell = tuple(x-y for x,y in zip(k,h))
                if ell in w:
                    total += dot(k,k)**3 * 1j * dot(vh,ell) * dot(w[ell],[z.conjugate() for z in wk])
        self.assertEqual(total.imag, 0)
        self.assertEqual(score(task, dict(v=vv, w=ww)), Fraction(int(total.real)**2, V*W**2))
        for bad in ([vv[0]]*2, [[1,0,0,1,0,0,0,0,0]], [[0]*9], [[-1,0,0,0,1,0,0,0,0]]):
            with self.assertRaises(ValueError):
                score(task, dict(v=bad, w=ww))

    def test_all_continuous_shift_extrema_against_direct_nonperiodic_sums(self):
        rng = Random(23)
        for m in (2, 7, 67, 200):
            w = [rng.randrange(100, 200) for _ in range(m)]
            total = sum(w)
            conv, overlap, corr = ([0]*(2*m-1) for _ in range(3))
            for i,a in enumerate(w):
                for j,b in enumerate(w):
                    conv[i+j] += a*b
                    corr[i-j+m-1] += a*b
                    overlap[i-j+m-1] += a * (2*total - m*b)
            self.assertEqual(score("open-erdos-autocorrelation", dict(weights=w)), Fraction(2*m*max(conv), total**2))
            self.assertEqual(score("open-erdos-minimum-overlap", dict(heights=w)), Fraction(max(overlap), 2*total**2))
            q = m//2
            self.assertEqual(score("barnard-steinerberger", dict(weights=w, per_unit=q)),
                             Fraction(q*min(corr[m-1:m+q]), total**2))
        self.assertEqual(score("open-erdos-autocorrelation", dict(weights=[.002]*4096)), 2)
        for w in ([0,0], [-1,2], [3,0,0], [True,1], [1]*262145):
            with self.assertRaises(ValueError):
                score("open-erdos-minimum-overlap", dict(heights=w))

    def test_kakeya_entropy_is_a_lower_endpoint_and_is_scale_invariant(self):
        task = "kakeya-sums-differences"
        triples = [[0,0,1], [0,1,1], [1,0,1]]
        bound = score(task, dict(pairs=triples))
        with localcontext() as ctx:
            ctx.prec = 70
            expected = Decimal(27).ln() / Decimal("6.75").ln()
            err = expected - Decimal(bound.numerator)/bound.denominator
            self.assertGreaterEqual(err, 0)
            self.assertLess(err, Decimal("1.1e-40"))
        self.assertEqual(score(task, dict(pairs=[[x+5,y-2,7*w] for x,y,w in triples])), bound)
        self.assertEqual(score(task, dict(pairs=[[i,0,1] for i in range(257)])), 1)
        for bad in (triples[:1], triples+[[1,1,1]], [[0,1,1],[1,0,0]], [[1,1,True],[1,0,1]]):
            with self.assertRaises(ValueError):
                score(task, dict(pairs=bad))

    def test_shannon_changes_power_without_rewarding_repetition(self):
        task = "shannon-c7"
        code = ["".join(x) for x in product("024",repeat=4)]
        self.assertEqual(score(task, dict(words=code)), 3)
        self.assertEqual(score(task, dict(words=["00","22","44"])),
                         score(task, dict(words=[a+b for a in ("00","22","44") for b in ("00","22","44")])))
        root = score(task, dict(words=["00","22","44"]))
        self.assertLess(root**2, 3)
        self.assertGreater((root+Fraction(1,10**40))**2, 3)
        for bad in ([""], ["0","00"], ["06","07"], code+["0006"], code+code[:1]):
            with self.assertRaises(ValueError):
                score(task, dict(words=bad))
        self.assertEqual(score(task, dict(words=["".join(x) for x in product("024",repeat=9)])), 3)

    def test_extended_grids_and_fourier_support(self):
        m = 16384
        z = [10**15] * m
        # Unequal ends exercise zero padding of the decimal product.
        self.assertEqual(score("open-erdos-autocorrelation", dict(weights=[0]+z)), Fraction(2*(m+1),m))
        self.assertEqual(score("open-erdos-minimum-overlap", dict(heights=z)), Fraction(1,2))
        self.assertEqual(score("barnard-steinerberger", dict(weights=z, per_unit=m//2)), Fraction(1,4))
        task = "navier-stokes-kato-3d"
        v = [[i,0,0,0,1,0,0,0,0] for i in range(1,258)]
        self.assertEqual(score(task, dict(v=v, w=v[:1])), 0)

    def test_ramsey_checks_both_colors_against_enumeration(self):
        rng = Random(4)
        for n in (6,7,12):
            for p in (0,.2,.5,.8,1):
                matrix = [["0"]*n for _ in range(n)]
                for i,j in combinations(range(n),2):
                    matrix[i][j] = matrix[j][i] = str(int(rng.random() < p))
                rows = ["".join(row) for row in matrix]
                bad = any(len({rows[i][j] for i,j in combinations(c,2)}) == 1
                          for c in combinations(range(n),6))
                if bad:
                    with self.assertRaises(ValueError):
                        score("ramsey-6-6", dict(rows=rows))
                else:
                    self.assertEqual(score("ramsey-6-6", dict(rows=rows)), n+1)

    def test_colorings_against_all_differences_including_equal_summands(self):
        rng = Random(9)
        for n in range(1,50):
            colors = "".join(str(rng.randrange(7)) for _ in range(n))
            bits = "".join(str(rng.randrange(2)) for _ in range(n))
            schur = any(colors[x-1] == colors[y-1] == colors[x+y-1]
                        for x in range(1,n) for y in range(1,n+1-x))
            ap = any(len(set(bits[i:i+7*d:d])) == 1 for d in range(1,n) for i in range(n-6*d))
            for task, text, invalid in (("schur-7",colors,schur), ("van-der-waerden-2-7",bits,ap)):
                if invalid:
                    with self.assertRaises(ValueError):
                        score(task, dict(colors=text))
                else:
                    self.assertEqual(score(task, dict(colors=text)), n + (task != "schur-7"))

    def test_witness_edge_cases(self):
        for task, data in [
            ("shannon-c7", dict(words=["0000000","6666666"])),
            ("shannon-c7", dict(words=["0000000"]*2)),
            ("kissing-11", dict(vectors=[[1]+[0]*10, [9]+[0]*10])),
            ("kissing-11", dict(vectors=[[0]*11])),
            ("ramsey-6-6", dict(rows=["01","00"])),
            ("schur-7", dict(colors="00")),
            ("van-der-waerden-2-7", dict(colors="01"*7)),
            ("kakeya-sums-differences", dict(A=[1,1],B=[2],S=[3])),
            ("kakeya-sums-differences", dict(A=[1],B=[2],S=[4])),
            ("barnard-steinerberger", dict(weights=[1,2],per_unit=2))]:
            with self.subTest(task=task), self.assertRaises(ValueError):
                score(task, data)
        for bad in ('{"weights":[1,NaN]}','{"weights":[1,1e-10000000]}',
                    '{"weights":[1,2],"weights":[1,2]}', " "* (MAX_CANDIDATE_BYTES+1)):
            with self.assertRaises(ValueError):
                parse_candidate("open-erdos-autocorrelation",bad)
