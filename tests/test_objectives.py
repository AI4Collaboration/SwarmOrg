"""Independent reference calculations for the 12 balanced open-ended tasks (4 + 4 + 4)."""
from collections import Counter
from decimal import localcontext
from fractions import Fraction
import json
from random import Random
import unittest

from swarmorg.objectives import MAX_CANDIDATE_BYTES, OBJECTIVES
from swarmorg.scoring import parse_candidate


def constructions():
    return {
        "open-heilbronn-triangle": {"points": [[i / 100, i * i / 1000] for i in range(18)]},
        "open-erdos-autocorrelation": {"weights": [1] * 200},
        "open-cap-set": {"vectors": ["00000000", "00000002", "00000020", "00000022"]},
        "open-extremal-girth5": {"edges": [[0, 1], [1, 2], [2, 3], [3, 4], [0, 4]]},
    }


def code_samples():
    return {
        "adrs-cant-be-late": "class SpotPolicy:\n    def step(self, *a): return 'ON_DEMAND'\n",
        "adrs-cloudcast": "def search_algorithm(src, dsts, G, num_partitions): return None\n",
        "adrs-llm-sql": "def reorder_dataframe(df): return df\n",
        "adrs-txn-scheduling": "def schedule_transactions(workload): return list(range(workload.num_txns))\n",
        "ale-ahc002": "#include <iostream>\nint main() { std::cout << \"\\n\"; return 0; }\n",
        "ale-ahc004": "#include <iostream>\nint main() { return 0; }\n",
        "ale-ahc006": "#include <iostream>\nint main() { return 0; }\n",
        "ale-ahc009": "#include <iostream>\nint main() { std::cout << \"RD\\n\"; return 0; }\n",
    }


class ObjectiveTests(unittest.TestCase):
    def test_balanced_twelve_tasks_across_three_domains(self):
        self.assertEqual(len(OBJECTIVES), 12)
        self.assertEqual(Counter(s.domain for s in OBJECTIVES.values()), {
            "Math & Combinatorics": 4,
            "Systems & Scheduling": 4,
            "Heuristic Algorithms": 4,
        })
        self.assertEqual({t for t, s in OBJECTIVES.items() if s.verification == "exact_math"}, set(constructions()))
        self.assertEqual({t for t, s in OBJECTIVES.items() if s.verification == "docker_eval"}, set(code_samples()))
        self.assertEqual({t for t, s in OBJECTIVES.items() if s.direction == "minimize"},
                         {"open-erdos-autocorrelation"})
        for spec in OBJECTIVES.values():
            self.assertIn(spec.candidate_path, spec.task)
            self.assertIn(spec.direction, spec.task.lower())
            self.assertNotIn("{size}", spec.task)
            if spec.size is not None:
                self.assertIn(str(spec.size), spec.task)
            if spec.verification == "docker_eval":
                self.assertTrue(spec.benchmark_dir and spec.benchmark_dir in spec.task)

    def test_exact_math_constructions_and_invalid_inputs(self):
        expected = {
            "open-heilbronn-triangle": Fraction(1, 100_000),
            "open-erdos-autocorrelation": Fraction(2),
            "open-cap-set": Fraction(4),
            "open-extremal-girth5": Fraction(5),
        }
        for task, data in constructions().items():
            with self.subTest(task=task):
                cand = parse_candidate(task, json.dumps(data))
                self.assertIsNone(cand.code)
                self.assertEqual(cand.key, expected[task])
                with self.assertRaises(ValueError):
                    parse_candidate(task, json.dumps({**data, "score": 99}))

    def test_heilbronn_geometry_bounds_and_zero_area(self):
        data = constructions()["open-heilbronn-triangle"]
        for row in (data["points"][1], [0], [2, 0], [-0.1, 0.5]):
            bad = {"points": [row, *data["points"][1:]]}
            with self.subTest(row=row), self.assertRaises(ValueError):
                parse_candidate("open-heilbronn-triangle", json.dumps(bad))
        area = parse_candidate("open-heilbronn-triangle", json.dumps({"points": [[i / 20, 0] for i in range(18)]}))
        self.assertEqual(area.key, 0)

    def test_autocorrelation_matches_direct_convolution(self):
        rng, m = Random(8), 200
        for w in ([1] * m, [0] * 100 + [1] * 100, [rng.randrange(100, 200) for _ in range(m)]):
            total = sum(w)
            conv = [0] * (2 * m - 1)
            for i, a in enumerate(w):
                for j, b in enumerate(w):
                    conv[i + j] += a * b
            c1 = parse_candidate("open-erdos-autocorrelation", json.dumps({"weights": w}))
            self.assertEqual(c1.key, Fraction(2 * m * max(conv), total ** 2))
        for bad in ([0] * m, [-1] + [1] * (m - 1), [1] * (m - 1)):
            with self.assertRaises(ValueError):
                parse_candidate("open-erdos-autocorrelation", json.dumps({"weights": bad}))

    def test_cap_set_rejects_lines_duplicates_and_bad_coords(self):
        # Accept both ternary strings and integer lists in F_3^8.
        mixed = {"vectors": [[0, 0, 0, 0, 0, 0, 0, 0], "00000002", [0, 0, 0, 0, 0, 0, 2, 0], "00000022"]}
        self.assertEqual(parse_candidate("open-cap-set", json.dumps(mixed)).key, 4)
        self.assertEqual(parse_candidate("open-cap-set", '{"vectors":[]}').key, 0)
        for bad in (
            {"vectors": None},
            {"vectors": ["00000000", [0] * 8]},
            {"vectors": ["00000000", "00000000"]},                        # duplicate
            {"vectors": ["00000000", "00000001", "00000002"]},            # 3-term AP
            {"vectors": ["00000000", "11111111", "22222222"]},            # diagonal 3-term AP
            {"vectors": ["0000000"]},                                     # wrong length
            {"vectors": ["00000003"]},                                    # invalid digit
            {"vectors": [[0, 0, 0, 0, 0, 0, 0, 1.5]]},                   # non-integer
            {"vectors": [[0, 0, 0, 0, 0, 0, 0, True]]},                  # boolean
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_candidate("open-cap-set", json.dumps(bad))

    def test_girth5_rejects_c3_c4_duplicates_and_out_of_range(self):
        # C_5 has girth 5; C_3 and C_4 must both be rejected.
        self.assertEqual(parse_candidate("open-extremal-girth5", json.dumps({"edges": []})).key, 0)
        for bad in (
            {"edges": [[0, 1], [1, 2], [0, 2]]},                          # C_3 triangle
            {"edges": [[0, 1], [1, 2], [2, 3], [0, 3]]},                  # C_4 cycle
            {"edges": [[0, 1], [0, 1]]},                                  # duplicate
            {"edges": [[1, 0]]},                                          # unsorted pair
            {"edges": [[0, 0]]},                                          # self-loop
            {"edges": [[0, 80]]},                                         # out of range
            {"edges": [[0, 1.5]]},                                        # non-integer
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_candidate("open-extremal-girth5", json.dumps(bad))

    def test_code_candidates_enforce_syntax_and_size(self):
        for task, code in code_samples().items():
            cand = parse_candidate(task, code)
            self.assertIsNone(cand.key)
            self.assertEqual(cand.code, code)
        with self.assertRaisesRegex(ValueError, "syntax"):
            parse_candidate("adrs-cant-be-late", "def broken(:\n")
        cpp = "int ma\\\nin() { return 0; }\n"
        self.assertNotIn("main", cpp)
        self.assertEqual(parse_candidate("ale-ahc002", cpp).code, cpp)
        with self.assertRaisesRegex(ValueError, "Oversized"):
            parse_candidate("adrs-llm-sql", "x = 1\n" * (MAX_CANDIDATE_BYTES // 4))

    def test_integer_tasks_require_integer_tokens(self):
        for task, template in (
            ("open-cap-set", '{"vectors":[[0,0,0,0,0,0,0,%s]]}'),
            ("open-extremal-girth5", '{"edges":[[0,%s]]}'),
        ):
            self.assertEqual(parse_candidate(task, template % "1").key, 1)
            for number in ("1.0", "1e0", "10E-1", "0e999999", "true", "9" * 50_000):
                with self.subTest(task=task, number=number[:12]), self.assertRaises(ValueError):
                    parse_candidate(task, template % number)

    def test_decimal_limits_apply_to_normalized_values_before_scaling(self):
        def score(x, y):
            text = '{"weights":[' + x + "," + y + ",0" * 198 + "]}"
            return parse_candidate("open-erdos-autocorrelation", text).key

        digits = "1234567890" * 4 + "1234567891"
        large = int(digits) * 10**160  # rescale both inputs by 10^80
        expected = Fraction(400 * large**2, (large + 1)**2)
        self.assertLess(expected, 400)
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(score(digits + "0" * 80, "1e-80"), expected)
            self.assertEqual(score(digits + "e80", "10e-81"), expected)
            self.assertEqual(score("1." + "0" * 50_000, "-0e" + "9" * 10_000), 400)
        for number in (digits + "1", digits + "0" * 81, "1e-" + "9" * 10_000, "NaN", "Infinity"):
            with self.subTest(number=number[:12]), self.assertRaises(ValueError):
                score(number, "1")

    def test_tiny_nonzero_triangle_areas_are_exact(self):
        points = ",".join(f"[{i}e-80,{i*i}e-80]" for i in range(18))
        text = '{"points":[' + points + "]}"
        self.assertEqual(parse_candidate("open-heilbronn-triangle", text).key, Fraction(1, 10**160))

    def test_precision_and_exponent_bounds(self):
        one_50 = "1." + "0" * 50
        zero_50 = "0." + "0" * 50
        exact_50 = "0." + "1234567890" * 5
        pts = [f"[{zero_50},{one_50}]"] + [f"[{i / 20:.2f},{exact_50}]" for i in range(1, 18)]
        cand = parse_candidate("open-heilbronn-triangle", '{"points":[' + ",".join(pts) + "]}")
        self.assertGreaterEqual(cand.key, 0)
        for number in ("-1e-10000000", "1e-10000000", "1e10000000", "10e80", "1.0e-81"):
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, "precision"):
                parse_candidate("open-erdos-autocorrelation", '{"weights":[' + number + ",1" * 199 + "]}")
