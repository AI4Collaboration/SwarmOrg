"""Public crossings, held-out effects, and censored checkpoint regressions."""
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import time
import unittest
from unittest.mock import Mock

from swarmorg.increments import baseline_for, record_change, summarize
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import checked_verdict
from swarmorg.progress import ProgressLog, at_tokens, score_progress


class BaselineTests(unittest.TestCase):
    def test_every_reference_is_bound_to_its_objective_and_witness(self):
        source = Path(__file__).parents[1] / "swarmorg/baselines.json"
        refs = json.loads(source.read_bytes())["references"]
        self.assertEqual(set(refs), set(OBJECTIVES))
        for task, objective in OBJECTIVES.items():
            with self.subTest(task=task):
                ref = baseline_for(task, objective.metadata()["task_sha256"])
                self.assertEqual(ref["table_sha256"], sha256(source.read_bytes()).hexdigest())
                self.assertRegex(ref["candidate_sha256"], r"^[a-f0-9]{64}$")
                self.assertGreater(Fraction(ref["target"]), 0)
                self.assertEqual(ref["metric"] == "exact", objective.verification == "exact_math")
                with self.assertRaisesRegex(ValueError, "Baseline does not match"):
                    baseline_for(task, "stale")

    def test_exact_minimum_crossing_and_later_gain_survive_float_ties(self):
        base = 10**40
        records = [{"responses": i, "tokens": 100 * i, "exact": str(Fraction(base + x, base))}
                   for i, x in enumerate((1, 0, -1), 1)]
        for a, b in zip(records, records[1:]):
            b["increment"] = record_change(a, b, "minimize")
        ref = dict(metric="exact", target="1")
        measured = summarize(records, records, "minimize", ref)["after_baseline"]
        self.assertEqual(measured["first"]["tokens"], 200)
        self.assertEqual(measured["later_records"], 1)
        self.assertEqual(measured["net"]["outcome"]["gain_exact"], f"1/{base}")
        self.assertEqual(measured["net"]["outcome_pct"], 1e-38)

    def test_crossing_is_public_never_looks_ahead_and_keeps_negative_transfer(self):
        task = "adrs-cloudcast"
        stream = BytesIO()
        log = ProgressLog(stream, task, time.monotonic())
        for i in range(1, 5):
            log.response("A", i, 100)
            log.observe("A", i, {"candidate": f"value = {i}"})
        stream.seek(0)
        ref = baseline_for(task, OBJECTIVES[task].metadata()["task_sha256"])
        target = float(ref["target"])
        ev = Mock(manifest_sha256="manifest", image_id="image", edition="calibration")
        # First test score exceeds target. Second sets the *public* baseline.
        # Third ties in dev so private grading must skip it entirely.
        ev.evaluate.side_effect = [{"valid": True, "score": x}
                                   for x in (target - 1, 100, target, 5, target, target + 1, 4)]
        result = score_progress(stream, evaluator=ev)
        self.assertEqual(ev.evaluate.call_count, 7)
        self.assertEqual(at_tokens(result, 99)["status"], "no_result")
        self.assertEqual(at_tokens(result, 100)["incremental"]["after_baseline"]["status"], "not_reached")
        early = at_tokens(result, 300)["incremental"]["after_baseline"]
        self.assertEqual(early["first"]["tokens"], 200)
        self.assertEqual(early["later_records"], 0)
        self.assertEqual(early["net"]["outcome_pct"], 0)
        late = result["incremental"]["after_baseline"]
        self.assertEqual(late["later_records"], 1)
        self.assertEqual(late["net"]["outcome_pct"], -20)
        self.assertEqual(late["net"]["selection"]["gain"], 1)
        self.assertEqual(at_tokens(result, 401)["status"], "not_reached")
        stream.seek(0)
        pending = score_progress(stream)
        for report in (pending, at_tokens(pending, 100)):
            self.assertEqual(report["incremental"]["after_baseline"]["status"], "pending_eval")

    def test_quality_crossing_survives_flat_rating_and_missing_endpoints(self):
        ref = {"metric": "raw", "target": "200"}
        a, b = [{"value": 20, "dev_score": i, "tokens": i * 10,
                 "dev_details": {"quality_metric": "raw", "raw": i * 200},
                 "held_out_details": {"quality_metric": "raw", "raw": 1000 + i}} for i in (1, 2)]
        for missing in (False, True):
            if missing:
                a["value"] = None
                a.pop("held_out_details")
            b["increment"] = record_change(a, b, "maximize")
            net = summarize([], [a, b], "maximize", ref)["after_baseline"]["net"]
            if missing:
                self.assertIsNone(net["outcome"])
                self.assertIsNone(net["outcome_pct"])
                self.assertNotIn("quality", net)
            else:
                self.assertEqual(net["outcome_pct"], 0)
                self.assertEqual(net["quality"]["gain"], 1)
        a["dev_details"] = {}
        self.assertEqual(summarize([], [a], "maximize", ref)["after_baseline"]["status"], "unavailable")

    def test_misaligned_cases_are_rejected_even_on_the_first_record(self):
        for ids in ([], ["single"], ["a", "a"], ["a", None]):
            with self.subTest(ids=ids), self.assertRaisesRegex(ValueError, "identifier"):
                checked_verdict({"valid": True, "score": 1, "details": {"case_ids": ids, "case_values": [1, 1]}})

    def test_case_order_drift_cannot_look_like_progress(self):
        a, b = [{"value": 1, "held_out_details": {"case_values": [1, 1], "case_ids": order}}
                for order in (["a", "b"], ["b", "a"])]
        with self.assertRaisesRegex(ValueError, "case ordering"):
            record_change(a, b, "maximize")
