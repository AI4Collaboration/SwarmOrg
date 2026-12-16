"""Independent reference calculations for the fixed task instances."""
from fractions import Fraction
from itertools import product
import json
from math import sqrt
from random import Random
import unittest

from swarmorg.objectives import CANDIDATE_PATH, MAX_CANDIDATE_BYTES, OBJECTIVES
from swarmorg.scoring import parse_candidate


def constructions():
    return {
        "open-circle-packing": {"disks": [[(i % 8 + 1) / 10, (i // 8 + 1) / 10, .05] for i in range(40)]},
        "open-heilbronn-triangle": {"points": [[i / 100, i * i / 1000] for i in range(18)]},
        "open-erdos-autocorrelation": {"weights": [1] * 200},
        "open-erdos-minimum-overlap": {"heights": [1] * 200},
        "open-distance-ratio-3d": {"points": [[x/10, y/10, z/10] for x, y, z in product(range(4), range(3), range(2))]},
    }


class ObjectiveTests(unittest.TestCase):
    def test_fixed_targets_and_directions(self):
        self.assertEqual(len(OBJECTIVES), 10)
        self.assertEqual({t for t, s in OBJECTIVES.items() if s.field != "proof"}, set(constructions()))
        self.assertEqual({t for t, s in OBJECTIVES.items() if s.direction == "minimize"},
                         {"open-splay-optimality", "open-erdos-autocorrelation", "open-erdos-minimum-overlap"})
        for spec in OBJECTIVES.values():
            self.assertIn(CANDIDATE_PATH, spec.task)
            self.assertIn(spec.direction, spec.task.lower())
            self.assertNotIn("{size}", spec.task)
            if spec.size:
                self.assertIn(str(spec.size), spec.task)

    def test_exact_constructions_and_wrong_instances(self):
        expected = {
            "open-circle-packing": 2, "open-heilbronn-triangle": Fraction(1, 100_000),
            "open-erdos-autocorrelation": 2, "open-erdos-minimum-overlap": Fraction(1, 2),
            "open-distance-ratio-3d": Fraction(1, 14),
        }
        for task, data in constructions().items():
            with self.subTest(task=task):
                cand = parse_candidate(task, json.dumps(data))
                self.assertIsNone(cand.proof)
                self.assertEqual(cand.key, expected[task])
                if task == "open-distance-ratio-3d":
                    self.assertEqual(cand.score()["value"], sqrt(1/14))
                with self.assertRaises(ValueError):
                    parse_candidate(task, json.dumps({**data, "score": 99}))
                data[OBJECTIVES[task].field].pop()
                with self.assertRaises(ValueError):
                    parse_candidate(task, json.dumps(data))

    def test_no_geometric_tolerance_or_implicit_rescaling(self):
        task = "open-circle-packing"
        text = json.dumps(constructions()[task])
        for radius in ("0.05000000000000000000001", "0", "1e1000", "-1", "true", '"0.04"'):
            with self.subTest(radius=radius), self.assertRaises(ValueError):
                parse_candidate(task, text.replace("0.05", radius, 1))
        for task in ("open-heilbronn-triangle", "open-distance-ratio-3d"):
            data = constructions()[task]
            for row in (data["points"][1], [0], [2] * len(data["points"][0])):
                data["points"][0] = row
                with self.assertRaises(ValueError):
                    parse_candidate(task, json.dumps(data))
        area = parse_candidate("open-heilbronn-triangle", json.dumps({"points": [[i/20, 0] for i in range(18)]}))
        self.assertEqual(area.key, 0)  # a valid zero is distinct from no result

    def test_step_functions_match_direct_nonperiodic_sums(self):
        rng, m = Random(8), 200
        for w in ([1] * m, [0] * 100 + [1] * 100, [rng.randrange(100, 200) for _ in range(m)]):
            total = sum(w)
            conv = [0] * (2*m-1)
            corr = [0] * (2*m-1)
            for i, a in enumerate(w):
                for j, b in enumerate(w):
                    conv[i+j] += a*b
                    corr[i-j+m-1] += a*(2*total - m*b)
            c1 = parse_candidate("open-erdos-autocorrelation", json.dumps({"weights": w}))
            overlap = parse_candidate("open-erdos-minimum-overlap", json.dumps({"heights": w}))
            self.assertEqual(c1.key, Fraction(2*m*max(conv), total**2))
            self.assertEqual(overlap.key, Fraction(max(corr), 2*total**2))
        for w in ([0]*m, [-1] + [1]*(m-1), [1] + [0]*(m-1)):
            with self.assertRaises(ValueError):
                parse_candidate("open-erdos-minimum-overlap", json.dumps({"heights": w}))

    def test_proof_shape_is_not_an_attestation(self):
        for task, spec in OBJECTIVES.items():
            if spec.field != "proof":
                continue
            value = 2 if task == "open-splay-optimality" else .25
            claim = {"bound": value, "proof": "fixture only"}
            self.assertEqual(parse_candidate(task, json.dumps(claim)).proof, claim["proof"])
            for bad in ({**claim, "verified": True}, {"bound": value}, {**claim, "proof": " "},
                        {**claim, "bound": True}, {**claim, "bound": -1}):
                with self.assertRaises(ValueError):
                    parse_candidate(task, json.dumps(bad))
        for task, value in (("open-erdos-straus", 1.1), ("open-collatz", 2), ("open-splay-optimality", .9)):
            with self.assertRaises(ValueError):
                parse_candidate(task, json.dumps({"bound": value, "proof": "claim"}))
        for bad in ('{"bound":1,"bound":2,"proof":"x"}', '{"bound":NaN,"proof":"x"}',
                    '{"bound":Infinity,"proof":"x"}', '{"bound":1,"proof":"\\ud800"}',
                    '[' * 2000, ' ' * (MAX_CANDIDATE_BYTES + 1)):
            with self.assertRaises(ValueError):
                parse_candidate("navier-stokes-3d-possible", bad)

    def test_trailing_zeros_do_not_count_against_significant_digits(self):
        one_50 = "1." + "0" * 50
        zero_50 = "0." + "0" * 50
        exact_50 = "0." + "1234567890" * 5
        over_51 = "0." + "1234567890" * 5 + "1"
        pts = [f"[{zero_50},{one_50}]"] + [f"[{i/20:.2f},{exact_50}]" for i in range(1, 18)]
        cand = parse_candidate("open-heilbronn-triangle", '{"points":[' + ",".join(pts) + "]}")
        self.assertGreaterEqual(cand.key, 0)
        for bad in (over_51, "1e-81", "1e81"):
            with self.assertRaises(ValueError):
                parse_candidate("navier-stokes-3d-possible", f'{{"bound":{bad},"proof":"x"}}')

    def test_extreme_exponents_cannot_underflow_into_valid_zero_weights(self):
        for number in ("-1e-10000000", "1e-10000000", "1e10000000", "10e80", "1.0e-81"):
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, "precision"):
                parse_candidate("open-erdos-autocorrelation", '{"weights":[' + number + ",1" * 199 + "]}")
        for token, expected in (("10e-81", Fraction(1, 10**80)), ("1.000e80", 10**80)):
            claim = parse_candidate("navier-stokes-3d-possible", f'{{"bound":{token},"proof":"test"}}')
            self.assertEqual(claim.key, expected)
