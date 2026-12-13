"""Offline regressions for scoring data files, never participant programs."""
from itertools import combinations, product
import json
from random import Random
import unittest

from swarmorg.analyze import score_project_tar, verify_autoconvolution, verify_cap_set, verify_matmul_scheme
from tests.test_swarmorg import _tar_files


def score(task, files):
    return score_project_tar("open-" + task, _tar_files(files))


class AnalysisTests(unittest.TestCase):
    def test_autoconvolution_matches_integer_reference(self):
        rng = Random(19)
        for m in (8, 128, 129, 257, 513):
            with self.subTest(m=m):
                weights = [rng.randrange(1, 100) for _ in range(m)]
                weights[::9] = [0] * len(weights[::9])
                conv = [0] * (2 * m - 1)
                for i, x in enumerate(weights):
                    for j, y in enumerate(weights):
                        conv[i + j] += x * y
                expected = 2 * m * max(conv) / sum(weights) ** 2
                self.assertAlmostEqual(verify_autoconvolution(weights), expected, places=13)
                self.assertAlmostEqual(verify_autoconvolution([f"{x}/101" for x in weights]), expected, places=13)

    def test_autoconvolution_limits_and_invalid_weights(self):
        self.assertEqual(verify_autoconvolution([1] * 10000), 2.0)
        self.assertEqual(verify_autoconvolution([1] * 420 + [0] * 210), 3.0)
        self.assertIsNone(verify_autoconvolution([1] * 419 + [0] * 211))
        self.assertIsNone(verify_autoconvolution([0] * 9999 + [1]))
        self.assertIsNone(verify_autoconvolution([1] * 10001))
        for value in (True, None, {}, [], "1/0", "NaN", "inf", 10**400):
            self.assertIsNone(verify_autoconvolution([1, 1, 1, value]))

    def test_weight_tables_and_assignments_are_not_guessed(self):
        bad = [
            "data = [1,1,1,1]", "graph = [1,1,1,1]", "weights = [1,,1,1,1]",
            "h = ['1\",1,1,1]", "q = [1,1,1,1] + [0]", "1,1,,1,1",
            "1 1\n1 1", "1 1\n1 1\n1 1\n1 1", "1 1 1\n1 1 1",
            "0 1\n1 1\n3 1\n4 1", "0 1\n1 1\n2 1\n1e999 1",
        ]
        for text in bad:
            with self.subTest(text=text):
                self.assertEqual(score("erdos-autocorrelation", {"bad.txt": text}), {})
        for text in ("1, 1, 1, 1", "0 1\n1/3 1\n2/3 1\n1 1", "note\nq = [1,\n1, 1, 1,]."):
            self.assertEqual(score("erdos-autocorrelation", {"good.txt": text})["verified_c1_upper"], 2)

    def test_explicit_nonuniform_bins_are_not_scored_as_equal_bins(self):
        for grid in ({"w": [1, 2, 1, 2]}, {"widths": [1, 1, 1, 0]}, {"x": [0, 1, 3, 4]},
                     {"knots": [0, 1, 2, 3, None]}, {"knots": [0, 1]}):
            files = {"invalid.json": json.dumps({"h": [1] * 4, **grid}),
                     "valid.json": json.dumps({"weights": [1] * 4, "knots": [0, 1, 2, 3, 4]})}
            self.assertEqual(score("erdos-autocorrelation", files),
                             {"verified_c1_file": "valid.json", "verified_c1_bins": 4, "verified_c1_upper": 2.0})

    def test_generic_weight_metadata_requires_bin_evidence(self):
        files = {"history.json": '{"values":[1,1,1,1]}', "log.json": '{"counts":[1,1,1,1]}',
                 "wrong.json": '{"m":5,"weights":[1,1,1,1]}', "valid.json": '{"m":4,"counts":[1,1,1,1]}'}
        self.assertEqual(score("erdos-autocorrelation", files)["verified_c1_file"], "valid.json")

    def test_cap_partitions_match_direct_triple_check(self):
        rng = Random(12)
        space = list(product(range(3), repeat=4))
        for _ in range(64):
            # Exercise both shared prefixes and lines spanning different classes.
            pts = [(1,) * 12 + p for p in rng.sample(space, 10)]
            valid = not any(all(sum(axis) % 3 == 0 for axis in zip(*triple)) for triple in combinations(pts, 3))
            self.assertEqual(verify_cap_set(pts) is not None, valid)

    def test_cap_requires_whole_vectors_and_consistent_dimension(self):
        indices = [0, 1, 3, 4, 11, 14, 15, 16, 26]
        files = {
            "bad.txt": "CAP [(0,0), (0,2), (2,0), (2,2), (3,3)]",
            "overflow.json": json.dumps({"dim": 2, "indices": indices}),
            "invalid.json": json.dumps({"dimension": True, "indices": indices}),
            "mismatch.json": json.dumps({"d": 3, "points": ["00", "02", "20", "22"]}),
        }
        self.assertEqual(score("cap-set", files), {})
        files["cap.txt"] = "9 " + ",".join(map(str, indices)) + ","
        self.assertEqual(score("cap-set", files)["verified_cap_file"], "cap.txt")

    def test_ramsey_requires_matching_header_and_valid_offsets(self):
        rows = ["01001", "10100", "01010", "00101", "10010"]
        matrix = "\n".join(rows)
        files = {
            "extra.txt": "unrelated log\n" + matrix,
            "order.txt": "6 0\n" + matrix,
            "matrix.json": json.dumps({"n": 6, "matrix": rows}),
            "steps.json": json.dumps({"n": 5, "steps": [6]}),
        }
        self.assertEqual(score("ramsey-r55", files), {})
        files["good.txt"] = "n=5 monochromatic_K5=0\n" + matrix
        self.assertEqual(score("ramsey-r55", files)["verified_k5_free_file"], "good.txt")

    def test_geometry_overflow_and_precision_note(self):
        disks = [f"{(i % 6 + .5) / 6} {(i // 6 + .5) / 6} .07" for i in range(26)]
        files = {
            "overflow.txt": "1e308 0 1e308\n" * 26,
            "decimal.txt": "# Radii scaled by 1-1e-8 for feasibility.\n" + "\n".join(disks),
            "disks.json": json.dumps({"points": [{"x": x, "y": y, "radius": 0.1}
                                                 for x, y in ((0, 0), (1, 0), (0, 1))]}),
        }
        self.assertEqual(score("circle-packing", files), {"verified_n26_file": "decimal.txt", "verified_n26_sum_r": 1.82})

    def test_matmul_rejects_ragged_factors_and_conflicting_dimensions(self):
        basis = [[int(i == j) for j in range(4)] for i in range(4)]
        terms = [[basis[i * 2 + j], basis[j * 2 + k], basis[i * 2 + k]]
                 for i, j, k in product(range(2), repeat=3)]
        u, v, w = map(list, zip(*terms))
        self.assertIsNone(verify_matmul_scheme(u, v, w, None, 2, 2))
        self.assertIsNone(verify_matmul_scheme([[r[:1], r[1:]] for r in u], v, w, 2, 2, 2))
        self.assertIsNone(verify_matmul_scheme(["".join(map(str, r)) for r in u], v, w, 2, 2, 2))
        self.assertEqual(verify_matmul_scheme([[r[:2], r[2:]] for r in u], v, w, 2, 2, 2), ("<2,2,2>", 8))
        self.assertEqual(score("matmul-tensor-rank", {
            "bad.json": json.dumps({"shape": [2, 2, 2], "n": 2, "m": 3, "p": 2, "terms": terms}),
            "negative.json": json.dumps({"shape": "-2x2x2", "terms": terms}),
        }), {})
