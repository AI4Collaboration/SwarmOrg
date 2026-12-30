"""Cross-check continuous bounds with independent small exact examples."""
from copy import deepcopy
from fractions import Fraction
from itertools import product
import json
from random import Random
import unittest

from swarmorg import continuous, research, settings
from swarmorg.research_scoring import parse_candidate, workspace_checker


def score(task, obj):
    return parse_candidate(task, json.dumps(obj)).key


class ContinuousTests(unittest.TestCase):
    def test_preview_and_match(self):
        tasks = settings.load_config()["research"]["screen_pilot"]["tasks"]
        plan, configs = research.build("ayush", screen_pilot=tasks)
        self.assertEqual(plan["max_member_responses"], 640*len(tasks))
        self.assertEqual(plan["models"], ["astra", "terra"])
        self.assertEqual(plan["populations"], [4, 16])
        sol, _ = research.build("ayush", screen_pilot=[tasks[0]], tie_break=True)
        self.assertEqual(sol["models"], ["sol"])
        self.assertEqual(len(sol["cells"]), 2)
        for c in sol["cells"]:
            row = next(x for x in plan["cells"] if x["population"] == c["population"])
            self.assertEqual(c["opening_sha256"], row["opening_sha256"])
        self.assertEqual(len(configs), len(plan["cells"]))
        for k, v in (("populations", [1, 8]), ("models", ["terra"]), ("turns", 12)):
            with self.assertRaises(ValueError):
                research.check_matrix(dict(plan, **{k: v}))
        changed = deepcopy(plan)
        changed["cells"].pop()
        with self.assertRaises(ValueError):
            research.check_matrix(changed)
        for bad in (["unknown"], [], [tasks[0]]*2):
            with self.assertRaises(ValueError):
                research.build("ayush", screen_pilot=bad)
        with self.assertRaises(ValueError):
            research.build("ayush", tie_break=True)

    def test_workspace_matches_host(self):
        examples = {
            "signed-autoconvolution": {"weights": [-1, 0.5, "2.1"]},
            "heilbronn-square-20": {"points": [[x/20, x*x/400] for x in range(20)]},
            "star-discrepancy-100": {"points": [[i/10, j/10] for i in range(10) for j in range(10)]},
            "spherical-code-5-80": {"points": [[1, i, 2, 0, 1] for i in range(80)]},
            "lennard-jones-98": {"points": [[i, 0, 0] for i in range(98)]},
            "komlos-lower": {"matrix": [[1, 1], [1, -1]]},
            "hardy-littlewood-squares": dict(atoms=[[0,0,1], [1,0,1]], groups=[[0,1]]),
            "grothendieck-real": dict(matrix=[[1, 1], [1, -1]], vectors=[[1, 0], [0, 1]]),
            "sum-radii-square-32": dict(circles=[[(2*i+1)/16, (2*j+1)/8, 1] for i in range(8) for j in range(4)]),
            "circle-in-circle-31": dict(points=[[i, 0] for i in range(-15, 16)]),
            "spherical-covering-27": dict(points=self.octahedron()),
            "dispersion-square-50": dict(points=[[i/10, j/5] for i in range(10) for j in range(5)]),
            "quantization-square-29": dict(points=[[i/10, j/10] for i in range(3) for j in range(10)][1:]),
            "covering-square-31": dict(points=[[i/10, j/10] for i in range(4) for j in range(10)][:31]),
            "navier-stokes-enstrophy": dict(modes=self.fluid_modes()),
            "unimodular-energy-128": dict(phases=[[i+1,i%7] for i in range(128)]),
            "erasure-frame-4-12": dict(vectors=[[1,i,i*i,i**3] for i in range(12)]),
            "projection-design-4-16": dict(points=list(product([0,1],repeat=4))),
            "grassmannian-5-20": dict(planes=[[[1,i,i*i,0,0],[0,0,1,i,1]] for i in range(20)]),
            "kakeya-four-slopes": dict(pairs=[[0,0,1],[0,1,1],[1,0,1],[2,0,1]]),
            "torus-cubature-3-32": dict(points=[[i/32,0,0] for i in range(32)]),
            "mesh-ratio-square-37": dict(points=[[i/40,0.5] for i in range(37)]),
            "nearest-sum-square-47": dict(points=[[i/50,0] for i in range(47)]),
            "turan-power-sums": dict(phases=[[1,i] for i in range(22)]),
            "squares-in-square-37": dict(squares=self.squaregrid()),
            "complex-lines-4-25": dict(vectors=[[1,i,2,1,0,-i,1,0] for i in range(25)]),
            "cube-diameter-43": dict(points=[[i/50,0,0] for i in range(43)]),
            "fekete-triangle-8": dict(points=[[i/8,j/8] for i in range(9) for j in range(9-i)]),
        }
        self.assertEqual(examples.keys(), continuous.METHODS.keys())
        for task, obj in examples.items():
            local = {"__name__": "offline_checker"}
            exec(workspace_checker(task), local)
            self.assertEqual(score(task, obj), local["parse_candidate"](task, json.dumps(obj)).key)
            for bad in ([], [[1]], None, True, ["nan"]):
                with self.assertRaises(ValueError):
                    score(task, dict.fromkeys(obj, bad))

    def test_signed_cancellation_and_scale(self):
        rng = Random(91)
        for m in range(2, 28):
            w = [rng.randrange(-20, 16) for i in range(m)]
            if not sum(w):
                w[0] += 1
            h = [0]*(2*m-1)
            for i, x in enumerate(w):
                for j, y in enumerate(w):
                    h[i+j] += x*y
            result = Fraction(2*m*max(map(abs, h)), sum(w)**2)
            self.assertEqual(score("signed-autoconvolution", dict(weights=w)), result)
            self.assertEqual(score("signed-autoconvolution", dict(weights=[-x for x in w])), result)

    def test_discrepancy_boundary(self):
        p = [[x/10, y/10] for x in range(10) for y in range(10)]
        self.assertEqual(score("star-discrepancy-100", dict(points=p)), Fraction(19, 100))
        p[0] = [1, 1]
        with self.assertRaises(ValueError):
            score("star-discrepancy-100", dict(points=p))

    def test_triangle_and_sphere(self):
        p = [[i/20, i*i/400] for i in range(20)]
        self.assertEqual(score("heilbronn-square-20", dict(points=p)), Fraction(1, 8000))
        with self.assertRaises(ValueError):
            score("spherical-code-5-80", dict(points=[[0]*5]*80))
        self.assertEqual(continuous._directions([[1,0], [3,4], [-1,0], [0,-1], [0,1]], 5, 2), Fraction(2,5))

    def test_binding_energy_is_conservative(self):
        e = score("lennard-jones-98", dict(points=[[i, 0, 0] for i in range(98)]))
        exact = sum(4*(98-i)*(Fraction(1, i**6)-Fraction(1, i**12)) for i in range(1, 98))
        self.assertTrue(0 <= exact-e < Fraction(98*97, 2*10**24))

    def test_gray_all_signs(self):
        rng = Random(33)
        for n in range(2,9):
            a = [[rng.randint(-6, 6) for _ in range(n)] for _ in range(n)]
            keys = [max(abs(sum(x*y for x,y in zip(row, s))) for row in a)
                    for s in product([-1,1], repeat=n)]
            den = max(sum(x*x for x in v) for v in zip(*a))
            key = score("komlos-lower", dict(matrix=a))
            target = Fraction(min(keys)**2,den)
            self.assertTrue(key**2 <= target < (key+Fraction(1,10**24))**2)

    def octahedron(self):
        vertices = [[sign*int(i == j) for i in range(3)] for j in range(3) for sign in (-1, 1)]
        return vertices+[[str(i/100), 0, 0] for i in range(1, 22)]

    def test_caps_hull(self):
        value = continuous._caps(self.octahedron())
        self.assertTrue(value**2 <= Fraction(1,3) < (value+Fraction(1,10**24))**2)
        for p in ([[i+1,1,2] for i in range(27)], [[i+1,j,k] for i,j,k in product(range(3), repeat=3)]):
            with self.assertRaises(ValueError):
                continuous._caps(p)

    def test_rectangles_against_unit_grid(self):
        rng = Random(1)
        rects = []
        for _ in range(30):
            a, b = sorted(rng.sample(range(-6, 7), 2))
            c, d = sorted(rng.sample(range(-6, 7), 2))
            rects.append((a, b, c, d))
            self.assertEqual(continuous._union_area(rects),
                             len({(x, y) for i,j,k,l in rects for x in range(i,j) for y in range(k,l)}))
        atoms = [[0,0,1], [1,0,1]]
        self.assertEqual(continuous._hardy(atoms, []), 1)
        radius = continuous._root24(Fraction(1, 2), False)
        self.assertEqual(continuous._hardy(atoms, [[0,1], [0,1]]), 1+(2*radius-1)**2/2)
        for bad in ([[0,0]], [[]], [[False]], [[2]]):
            with self.assertRaises(ValueError):
                continuous._hardy(atoms, bad)

    def test_grothendieck_chsh(self):
        val = continuous._groth([[1, 1], [1, -1]], [[1,0], [0,1]])
        self.assertTrue(val**2 <= 2 < (val+Fraction(2,10**24))**2)

    def test_exact_tangency_and_gaps(self):
        p = [[(2*i+1)/16,(2*j+1)/8,1] for i in range(8) for j in range(4)]
        self.assertEqual(score("sum-radii-square-32", dict(circles=p)), 2)
        self.assertEqual(continuous._disk([[i,0] for i in range(-15, 16)]), 31)
        self.assertEqual(continuous._dispersion([[str(i/10),str(j/5)] for i in range(10) for j in range(5)]), Fraction(1,5))
        self.assertEqual(continuous._root24(Fraction(4), True), 2)

    def test_clipping_integral(self):
        # Sites all at y=1/2. Vertical error is 1/12 and horizontal error
        # on each interval of length h between adjacent sites is h^3 / 12.
        # Use an exactly representable step of 1/32 and account for the right tail.
        sites = [[str(i/32), "0.5"] for i in range(29)]
        ideal = Fraction(1,12)+28*Fraction(1,12*32**3)+Fraction(1,3*8**3)
        val = continuous._quantization(sites)
        self.assertTrue(ideal <= val < ideal+Fraction(29,10**24))
        cover = continuous._cover([[str(i/32), "0.5"] for i in range(31)])
        self.assertTrue((cover-Fraction(1,10**24))**2 < Fraction(65,256) <= cover**2)
        rng = Random(67)
        sites = [list(divmod(i, 100)) for i in rng.sample(range(10000), 31)]
        sites = [[str(i/100),str(j/100)] for i,j in sites]
        self.assertEqual(sum((x*b-y*a)/2 for poly in continuous._cells(sites, 31)
                             for (x,y), (a,b) in zip(poly, poly[1:]+poly[:1])), 1)

    def test_astra_only_repeats(self):
        task = "heilbronn-square-20"
        for name, seed in (("primary", 7281), ("repeat", 7282)):
            p, _ = research.build("ayush", screen_pilot=[task], astra_round=name)
            self.assertEqual(p["models"], ["astra"])
            self.assertEqual(p["seeds"], [seed])
            self.assertEqual(p["max_member_responses"], 320)
            self.assertEqual({c["seed"] for c in p["cells"]}, {seed})
            with self.assertRaises(ValueError):
                research.check_matrix(dict(p, seeds=[7271]))
        for args in (dict(), dict(screen_pilot=[task], tie_break=True)):
            with self.assertRaises(ValueError):
                research.build("ayush", **args, astra_round="primary")

    def test_frames(self):
        from itertools import combinations
        from math import prod
        p = [[1,i,i*i,i**3] for i in range(12)]
        expected = min(Fraction(prod(j-i for i,j in combinations(t,2))**2,
                                prod(sum(x*x for x in p[i]) for i in t))
                       for t in combinations(range(12),4))
        self.assertEqual(continuous._frame(p), expected)
        planes = [[[1,i,i*i,0,0],[0,0,1,i,1]] for i in range(20)]
        value = continuous._planes(planes)
        self.assertGreater(value, 0)
        self.assertEqual(continuous._planes([[v,[x+2*y for x,y in zip(u,v)]] for u,v in planes]), value)
        planes[2] = planes[3]
        self.assertEqual(continuous._planes(planes), 0)
        planes[0][0] = planes[0][1]
        with self.assertRaises(ValueError):
            continuous._planes(planes)

    def test_unimodular_bound(self):
        target = sum(i*i for i in range(1,128))
        for p in ([[1,0]]*128, [[1,i%2] if i%2 else [1,0] for i in range(128)]):
            upper = continuous._unimodular(p)
            if p[1][1]:
                # Alternating 1 and i. Only one unmatched product on odd shifts.
                target = sum(i*i if i%2 == 0 else 1 for i in range(1,128))
            self.assertTrue(target <= upper <= target+Fraction(1,10**24))

    def test_torus_and_projection(self):
        designs = [("torus-cubature-3-32", [[i/32,0,0] for i in range(32)], 3+Fraction(4,32**2)),
                   ("projection-design-4-16", list(product([0,1],repeat=4)), Fraction(7,144)),
                   ("mesh-ratio-square-37", [[i/40,0.5] for i in range(37)], 80**2*Fraction(26,100))]
        for name,p,expected in designs:
            key = score(name, dict(points=p))
            self.assertTrue((key-Fraction(1,10**24))**2 < expected <= key**2)
        self.assertEqual(score("nearest-sum-square-47", dict(points=[[i/50,0] for i in range(47)])), Fraction(47,50))

    def test_four_slopes(self):
        rows = [[0,0,1],[0,1,1],[1,0,1],[2,0,1]]
        val = continuous._four_slopes(rows)
        self.assertTrue(val < Fraction(4,3) < val+Fraction(1,10**40))
        self.assertEqual(continuous._four_slopes([[x,y,5*w] for x,y,w in rows]), val)
        with self.assertRaises(ValueError):
            continuous._four_slopes(rows+[[1,1,1]])

    def test_extreme_energy_keeps_exact_order_on_replay(self):
        from swarmorg.research_report import gain
        from swarmorg.research_scoring import Candidate
        task = "lennard-jones-98"
        source = json.dumps({"points": [[0,0,0], ["1e-80",0,0]]+[[i,0,0] for i in range(2,98)]})
        event = parse_candidate(task, source).score()
        self.assertIsNone(event["value"])
        self.assertLess(Fraction(event["key"]), -10**950)
        self.assertEqual(event["key"], event["exact"])
        json.dumps(event, allow_nan=False)
        ns = {"__name__": "offline_checker"}
        exec(workspace_checker(task), ns)
        self.assertEqual(ns["parse_candidate"](task, source).score(), event)
        result = gain(event, Candidate(Fraction(1)).score(), "maximize")
        self.assertEqual(result["outcome"], "win")
        self.assertEqual(result["uplift_pct"], 100)
        self.assertIsNone(result["gain"])

    def test_kato_registration_and_example(self):
        from swarmorg.screen_report import relative
        task = "navier-stokes-kato-h3"
        start = continuous.KATO_START
        self.assertIn(start, continuous.CATALOG[task].task)
        initial = parse_candidate(task, start)
        self.assertEqual(initial.key, Fraction(49,162))
        self.assertTrue(initial.square_root)
        ns = {"__name__": "offline_checker"}
        exec(workspace_checker(task), ns)
        self.assertEqual(ns["parse_candidate"](task, start).score(), initial.score())
        for threshold in (Fraction(1,1000), Fraction(1,10000)):
            target = initial.key*(1+threshold)**2
            for delta in (0, Fraction(-1,10**72), Fraction(1,10**72)):
                cand = type(initial)(target+delta, square_root=True).score()
                self.assertEqual(relative(initial.score(), cand, "maximize") >= threshold, delta >= 0)

    def fluid_modes(self):
        return [[1,0,0,0,0,0,0,1,0],[0,1,0,0,0,1,0,0,0],[1,1,0,0,0,1,0,0,0]]

    def test_enstrophy_example_and_invariance(self):
        from swarmorg.continuous import _enstrophy
        p = self.fluid_modes()
        self.assertEqual(_enstrophy(p[:1]), Fraction(-1,100))
        energy = _enstrophy(p)+Fraction(3,200)
        self.assertTrue(energy**2 <= Fraction(4,8**3) < (energy+Fraction(1,10**24))**2)
        self.assertEqual(_enstrophy(p), _enstrophy([a[:3]+[-71*x for x in a[3:]] for a in p]))
        for bad in (p+p, [[1,0,0,1,0,0,0,0,0]], [[0]*9]):
            with self.assertRaises(ValueError):
                _enstrophy(bad)

    def squaregrid(self):
        return [[(2*i+1)/16,(2*j+1)/16,1,0] for i in range(8) for j in range(8)][:37]

    def test_separating_axes_and_distances(self):
        p = self.squaregrid()
        self.assertEqual(score("squares-in-square-37", dict(squares=p)), 8)
        p[0][-1] = .5
        self.assertEqual(score("squares-in-square-37", dict(squares=p)), Fraction(56,5))
        self.assertEqual(score("cube-diameter-43", dict(points=[[i/50,0,0] for i in range(43)])), Fraction(1,50))
        self.assertEqual(continuous._complex_lines([[1,2,3,4,0,0,0,0], [0,0,0,0,1,2,3,4]]+[
            [1,2,3,i,0,0,0,0] for i in range(5,28)]), 1)
        self.assertEqual(continuous._turan([[1,0]]*22), 22+Fraction(1,10**24))

    def test_fekete_grid_and_singular_matrix(self):
        from math import factorial as f, prod
        self.assertEqual(continuous._bareiss([[0,2],[3,4]]), 6)
        self.assertEqual(continuous._bareiss([[1,2],[2,4]]), 0)
        p = [(i,j) for i in range(9) for j in range(9-i)]
        # Change from monomials to Bernstein polynomials. Falling factorials
        # on the triangular grid give the determinant in the monomial basis.
        target = prod(Fraction(f(8), f(8-i-j)*8**(i+j)) for i,j in p)
        key = score("fekete-triangle-8", dict(points=[[i/8,j/8] for i,j in p]))
        self.assertTrue(0 < key <= target < key+Fraction(1,10**100))
        self.assertEqual(score("fekete-triangle-8", dict(points=[[i/50,0] for i in range(45)])), 0)
