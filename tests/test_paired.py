"""Offline comparison fixtures. No gateway, Docker or private benchmark data."""
import gzip
from fractions import Fraction
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from swarmorg.ablation import pair_id
from swarmorg.analyze import analyze_cohort
from swarmorg.evidence import archive_cohort, write_json
from swarmorg.objectives import OBJECTIVES
from swarmorg.paired import _scores, compare, main
from swarmorg.progress import JOURNAL, PROTOCOL, ProgressLog
from swarmorg.run import _cohort_id
from swarmorg.scoring import parse_candidate
from swarmorg.timeline import CLOCK, TIMELINE, Timeline
from tests.test_objectives import code_samples
from tests.test_progress import FakeEvaluator


class PairedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.matrix = {"50": "a" * 64, "60": "b" * 64}
        self.register("open-cap-set")

    def register(self, task):
        self.cell = {"model": "mock", "task": task, "N": 2, "repeat": 1}
        self.ids = {a: _cohort_id(d, "gateway/mock", self.cell["task"], 2, 1) for a, d in self.matrix.items()}
        pair = {**self.cell, "pair_id": pair_id(self.ids), "cohort_ids": self.ids}
        model = {"catalog_id": "mock", "model_id": "gateway/mock", "expected_response_ids": ["mock"]}
        self.plan = {"arms": [50, 60], "pairs": [pair], "matrix_sha256": self.matrix, "models": {"mock": model}}
        write_json(self.root / "plan.json", self.plan)
        self.archives = {}
        for a in self.matrix:
            (self.root / f"t{a}").mkdir(exist_ok=True)

    def row(self, arm, evaluator=None):
        return analyze_cohort(self.archives[arm], include_scores=True, audit_turns=True, evaluator=evaluator)

    def reports(self):
        self.seal()
        for a in self.matrix:
            write_json(self.root / f"t{a}/analysis.json", [self.row(a)])

    def test_incomplete_or_reassigned_plan_is_rejected_before_comparison(self):
        for bad in [{"models": {}}, {"pairs": [{**self.plan["pairs"][0], "pair_id": "wrong"}]},
                    {"pairs": [{**self.plan["pairs"][0], "repeat": 2}]}]:
            write_json(self.root / "plan.json", {**self.plan, **bad})
            with self.assertRaises(ValueError):
                compare(self.root)

    def test_distinct_exact_scores_do_not_tie_on_float_underflow(self):
        def progress(left, right):
            weights = [left, "9" * 50 + "e80", right] + ["0"] * 197
            text = '{"weights":[' + ",".join(weights) + ']}'
            best = parse_candidate("open-erdos-autocorrelation", text).score()
            return {"best": best, "best_so_far": [dict(best, tokens=1)],
                    "tokens": 1, "candidates": []}

        a, b = progress("1e-80", "1e-80"), progress("2e-80", "0")
        expected = Fraction(800, (int("9" * 50) * 10**160 + 2)**2)
        for budget in (None, 1):
            for x, y, sign in ((a, b, 1), (b, a, -1), (a, a, 0)):
                result = _scores({"50": x, "60": y}, "minimize", budget)
                self.assertEqual(result["scores"], {"50": 400.0, "60": 400.0})
                self.assertEqual(result["gain_exact"], str(sign * expected))
                self.assertEqual(result["gain_sign"], sign)
                self.assertEqual(result["gain"], None if sign else 0.0)

    def test_different_reference_tables_cannot_be_paired(self):
        self.reports()
        path = self.root / "t60/analysis.json"
        rows = json.loads(path.read_bytes())
        rows[0]["progress"]["baseline"]["target"] = "1"
        write_json(path, rows)
        with self.assertRaisesRegex(ValueError, "baseline"):
            compare(self.root)

    def test_minimization_can_reverse_at_equal_reported_tokens(self):
        self.register("open-erdos-autocorrelation")
        self.reports()
        pair, = compare(self.root)["pairs"]
        self.assertEqual(pair["status"], "matched")
        self.assertEqual(pair["final"]["gain"], 2)
        self.assertEqual(pair["at_tokens"]["tokens"], 100)
        self.assertEqual(pair["at_tokens"]["gain"], -4)
        self.assertEqual(pair["final"]["incremental"]["60"]["selection_improvements"], 1)
        self.assertEqual(pair["at_tokens"]["incremental"]["60"]["selection_improvements"], 0)
        self.assertEqual(pair["at_tokens"]["incremental"]["50"]["selection_improvements"], 1)
        self.assertIsNone(pair["observed"]["50"]["completion_tokens"])
        cp = compare(self.root, token_budget=125)["pairs"][0]["at_tokens"]
        self.assertEqual(cp["statuses"]["50"], "not_reached")
        self.assertIsNone(cp["gain"])
        self.assertIsNone(cp["incremental"]["50"])

    def test_equal_rating_preserves_different_raw_scores(self):
        task = "ale-ahc004"
        self.register(task)
        self.seal()
        code = code_samples()[task]
        for arm in self.matrix:
            ev = FakeEvaluator({("dev", code): {"valid": True, "score": 5},
                                ("private", code): {"valid": True, "score": -21,
                                    "details": {"quality_metric": "total_score", "total_score": int(arm)}}})
            ev.manifest_sha256 = self.matrix["50"]
            ev.image_id = "fixture"
            write_json(self.root / f"t{arm}/scored.json", [self.row(arm, ev)])
        result, = compare(self.root)["pairs"]
        for key in ("final", "at_tokens"):
            self.assertEqual(result[key]["gain"], 0)
            self.assertEqual(result[key]["quality"]["gain"], 10)

    def test_deadline_in_earlier_invocation_and_missing_partner(self):
        old = self.root / "t50/invocations"
        old.mkdir()
        entry = {"cohort_id": self.ids["50"], "status": "incomplete", "summary": {"reason": "time_limit"}}
        write_json(old / "one.json", {"matrix_sha256": self.matrix["50"], "runs": [entry]})
        pair, = compare(self.root)["pairs"]
        self.assertEqual(pair["status"], "unmatched")
        self.assertEqual(pair["observed"], {"50": {"status": "time_limit"}, "60": {"status": "missing"}})
        self.assertNotIn("final", pair)
        self.reports()
        with self.assertRaisesRegex(ValueError, "timeout"):
            compare(self.root)

    def test_unsealed_attempts_and_deadlines_do_not_make_a_pair(self):
        dirs = {a: self.root / f"t{a}/mock/n2" / f"{cid}-attempt-03" for a, cid in self.ids.items()}
        for path in dirs.values():
            path.mkdir(parents=True)
            write_json(path / "registration.json", {})
        write_json(dirs["60"] / "summary.json", {"complete": False, "reason": "idle_timeout"})
        pair, = compare(self.root)["pairs"]
        self.assertEqual(pair["observed"], {"50": {"status": "partial"}, "60": {"status": "idle_timeout"}})
        self.assertEqual(pair["status"], "unmatched")

    def test_mixed_or_duplicate_evidence_rejected(self):
        self.reports()
        changes = ({"model": "other"}, {"repeat": 2}, {"N": 3}, {"task": "other"},
                   {"sandbox_image_id": "other"}, {"model_identity": "unverified"},
                   {"model_id": "other"}, {"matrix_sha256": self.matrix["50"]},
                   {"turn_budget": {"max_turns_per_agent": 50}}, {"served_models": {"wrong": 2}})
        path = self.root / "t60/analysis.json"
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                write_json(path, [{**self.row("60"), **change}])
                compare(self.root)
        write_json(path, [self.row("60")] * 2)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            compare(self.root)

    def test_held_out_scores_must_use_the_same_benchmark(self):
        task = "ale-ahc002"
        self.register(task)
        self.seal()
        code = code_samples()[task]
        for a in self.matrix:
            ev = FakeEvaluator({("dev", code): {"valid": True, "score": 9},
                                ("private", code): {"valid": True, "score": int(a)}})
            ev.manifest_sha256 = self.matrix[a]
            ev.image_id = "fixture"
            row = self.row(a, ev)
            write_json(self.root / f"t{a}/scored.json", [row])
        with self.assertRaisesRegex(ValueError, "benchmark manifest"):
            compare(self.root)
        ev.manifest_sha256 = self.matrix["50"]
        write_json(self.root / "t60/scored.json", [self.row("60", ev)])
        self.assertEqual(compare(self.root)["pairs"][0]["final"]["gain"], 10)
        ev.image_id = "different"
        write_json(self.root / "t60/scored.json", [self.row("60", ev)])
        with self.assertRaisesRegex(ValueError, "benchmark image"):
            compare(self.root)

    def test_wrong_objective_in_both_reports_is_rejected(self):
        self.seal()
        for a in self.matrix:
            row = self.row(a)
            row["progress"]["direction"] = "minimize"
            write_json(self.root / f"t{a}/analysis.json", [row])
        with self.assertRaisesRegex(ValueError, "scoring evidence"):
            compare(self.root)

    def test_pending_and_unknown_usage_are_not_zero(self):
        self.register("ale-ahc002")
        self.reports()
        row = self.row("60")
        row["usage"]["missing_usage_responses"] = 1
        row["progress"].update(tokens=None, known_tokens=0, best=None, best_so_far=[],
                               candidates=[{"status": "pending_eval", "tokens": None}], counts={"pending_eval": 1})
        write_json(self.root / "t60/analysis.json", [row])
        pair, = compare(self.root)["pairs"]
        self.assertEqual(pair["final"]["statuses"]["60"], "pending_eval")
        self.assertEqual(pair["at_tokens"]["status"], "unknown_usage")
        self.assertIsNone(pair["final"]["gain"])
        self.assertIsNone(pair["observed"]["60"]["tokens"])

    def seal(self):
        task = self.cell["task"]
        for a in self.matrix:
            src = self.root / "source"
            src.mkdir()
            write_json(src / "registration.json", {
                "schema": PROTOCOL, "clock": CLOCK, "model_alias": "mock", "population": 2, "task": task,
                "catalog_id": "mock", "model": "gateway/mock", "objective": OBJECTIVES[task].metadata(),
                "sandbox": {"image_id": "image"}, "matrix_sha256": self.matrix[a], "max_turns_per_agent": int(a),
            })
            tokens = {"A": 60, "B": 40 if a == "50" else 90}
            if task == "open-erdos-autocorrelation":
                samples = [json.dumps({"weights": [1]*n + [0]*(200-n)}) for n in (50, 100 if a == "50" else 200)]
            elif task == "open-cap-set":
                samples = [json.dumps({"vectors": ["00000000"] if a == "50" else ["00000000", "00000001"]})]
            else:
                samples = [code_samples()[task]]
            with (src / JOURNAL).open("xb") as f:
                log = ProgressLog(f, task, time.monotonic())
                for i, actor in enumerate("AB"):
                    log.response(actor, 1, tokens[actor])
                    if i < len(samples):
                        log.observe(actor, 1, {"candidate": samples[i]})
            exits = {}
            (src / "transcripts").mkdir()
            with (src / TIMELINE).open("xb") as f:
                timeline = Timeline(f)
                for actor in "AB":
                    data = [{"role": "assistant", "_clock": timeline.record("response", actor, 1)}]
                    (src / f"transcripts/{actor}.json.gz").write_bytes(gzip.compress(json.dumps(data).encode()))
                    fields = {"reason": "final_answer", "messages_at_exit": 0}
                    exits[actor] = {**timeline.record("exit", actor, 1, **fields), **fields}
            (src / "comms.json.gz").write_bytes(gzip.compress(b'{"messages":[],"receipts":[]}'))
            write_json(src / "summary.json", {
                "exit_details": exits, "timeline_events": timeline.seq, "final": {"project_open_count": 0},
                "complete": True, "served_models": {"mock": 2}, "finished": dict.fromkeys("AB", "final_answer"),
                "usage": {k: {"responses": 1, "tokens": tokens[k], "missing_usage_responses": 0} for k in "AB"},
            })
            (src / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            meta = archive_cohort(src, self.root / f"t{a}/mock/n2", archive_name=self.ids[a] + "-attempt-02")
            self.archives[a] = self.root / f"t{a}/mock/n2" / meta["archive"]

    def test_replay_uncached_sealed_retries_and_refuse_stale_scores(self):
        self.seal()
        self.assertEqual(compare(self.root)["pairs"][0]["final"]["gain"], 1)
        write_json(self.root / "t50/analysis.json", [{**self.row("50"), "archive_sha256": "outdated"}])
        with self.assertRaisesRegex(ValueError, "Stale"):
            compare(self.root)

    def test_cli_stdout_explicit_report_and_protected_plan(self):
        self.reports()
        argv = ["paired", str(self.root)]
        with patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO) as stream:
            main()
        target = self.root / "result.json"
        with patch("sys.argv", [*argv, "--json-out", str(target)]):
            main()
        self.assertEqual(json.loads(stream.getvalue()), json.loads(target.read_text()))
        for path in ("plan.json", "t50/analysis.json"):
            with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO), \
                 patch("sys.argv", [*argv, "--json-out", str(self.root / path)]):
                main()
