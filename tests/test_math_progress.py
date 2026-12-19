"""Replay strict improvements on each exact math objective."""
from fractions import Fraction
import io
import json
import time
import unittest

from swarmorg.progress import ProgressLog, at_tokens, score_progress


class MathProgressTests(unittest.TestCase):
    def test_only_strict_records_advance_the_curve(self):
        # The first two convolution peaks both round to 400.0 as floats.
        mass = 10**20
        vectors = ["00000000", "00000001", "00000010"]
        edges = [[0, 1], [1, 2], [2, 3]]
        cases = [
            ("open-cap-set", "vectors", [vectors[:n] for n in (1, 2, 3)], [1, 2, 3]),
            ("open-extremal-girth5", "edges", [edges[:n] for n in (1, 2, 3)], [1, 2, 3]),
            ("open-heilbronn-triangle", "points",
             [[[k * i / 100, i * i / 1000] for i in range(18)] for k in (1, 2, 3)],
             [Fraction(k, 100_000) for k in (1, 2, 3)]),
            ("open-erdos-autocorrelation", "weights",
             [[mass] + [0] * 199, [mass, 1] + [0] * 198, [1] * 200],
             [400, Fraction(400 * mass**2, (mass + 1)**2), 2]),
        ]
        for task, field, (first, second, third), scores in cases:
            with self.subTest(task=task):
                stream = io.BytesIO()
                log = ProgressLog(stream, task, time.monotonic())
                # Reversing the second submission ties its score with different bytes.
                for turn, data in enumerate((first, second, second[::-1], first, third), 1):
                    log.response("A", turn, 10)
                    log.observe("A", turn, {"candidate": json.dumps({field: data})})
                stream.seek(0)
                progress = score_progress(stream)
                self.assertEqual(progress["counts"], {"computed": 4, "duplicate": 1})
                records = [(r["tokens"], r["exact"]) for r in progress["best_so_far"]]
                self.assertEqual(records, list(zip((10, 20, 50), map(str, scores))))
                summary = progress["incremental"]
                self.assertEqual(summary["selection_improvements"], 2)
                self.assertEqual(summary["outcome"]["changes"]["better"], 2)
                self.assertEqual(summary["outcome"]["net"]["gain_exact"], str(abs(scores[2] - scores[0])))
                early = at_tokens(progress, 40)["incremental"]
                self.assertEqual(early["selection_improvements"], 1)
                self.assertEqual(early["last_record"]["tokens"], 20)
                self.assertEqual(early["outcome"]["net"]["gain_exact"], str(abs(scores[1] - scores[0])))
                self.assertEqual(at_tokens(progress, 40)["best"]["turn"], 2)
                self.assertEqual(progress["best"]["turn"], 5)
