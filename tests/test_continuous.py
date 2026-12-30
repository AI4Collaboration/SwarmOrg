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
        }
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
