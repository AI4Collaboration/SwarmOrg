"""Evidence replay, exact math scoring, and unbiased dev-to-private evaluation fixtures."""
import gzip
import io
import json
from pathlib import Path
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from swarmorg.analyze import analyze_cohort, main
from swarmorg.evidence import validate_report, write_json
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import JOURNAL, PROTOCOL, ProgressLog, at_tokens, score_progress
from swarmorg.run import archive_cohort
from swarmorg.tasks import TASKS, build_cohort_inputs
from tests.test_objectives import code_samples, constructions


class FakeEvaluator:
    def __init__(self, scores: dict[tuple[str, str], dict]):
        self.scores = scores
        self.calls: list[tuple[str, str]] = []

    def evaluate(self, task: str, split: str, code: str, *, digest: str | None = None) -> dict:
        self.calls.append((split, code))
        return dict(self.scores[(split, code)])


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def cohort(self, task, results):
        src = self.root / task
        src.mkdir()
        reg = {"schema": PROTOCOL, "model_alias": "fixture", "population": 2, "task": task,
               "catalog_id": "fixture", "model": "gateway/deployment", "objective": OBJECTIVES[task].metadata()}
        with (src / JOURNAL).open("xb") as f:
            log = ProgressLog(f, task, time.monotonic())
            for turn, obj in enumerate(results, 1):
                log.response("A", turn, 10)
                text = obj if isinstance(obj, str) else json.dumps(obj)
                log.observe("A", turn, {"candidate": text})
            log.response("B", 1, 15)
        usage = {"A": {"responses": len(results), "tokens": 10 * len(results)}, "B": {"responses": 1, "tokens": 15}}
        (src / "registration.json").write_text(json.dumps(reg))
        (src / "summary.json").write_text(json.dumps({
            "complete": True, "usage": usage, "served_models": {"fixture": len(results) + 1},
        }))
        (src / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
        return src

    def seal(self, src):
        dest = self.root / "sealed"
        return dest / archive_cohort(src, dest)["archive"]

    def test_matrix_report_and_cli_scoring(self):
        self.seal(self.cohort("open-heilbronn-triangle", [constructions()["open-heilbronn-triangle"]]))
        cap = self.seal(self.cohort("open-cap-set", [constructions()["open-cap-set"]]))
        root = cap.parent

        def score(output, *extra):
            args = ["swarmorg-analyze", str(root), "--score", "--json-out", str(output), *map(str, extra)]
            with patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO):
                main()
            return output.read_bytes()

        alt_report = root / "summary.json"
        report = root / "matrix-summary.json"
        original = score(alt_report)
        self.assertEqual(len(json.loads(original)), 2)
        self.assertEqual(score(alt_report), original)
        self.assertEqual(score(report), original)
        rows = json.loads(report.read_bytes())
        self.assertEqual(next(r for r in rows if r["task"] == "open-cap-set")["progress"]["best"]["value"], 4.0)
        self.assertEqual(alt_report.read_bytes(), original)
        timed = json.loads(score(report, "--at-tokens", 5, "--at-tokens", 10, "--at-tokens", 99))
        for row in timed:
            progress = row["progress"]
            checks = progress["token_checkpoints"]
            self.assertEqual(checks[0], progress["at_tokens"])
            self.assertEqual([c["status"] for c in checks], ["no_result", "scored", "not_reached"])
            self.assertIsNone(checks[0]["incremental"]["first_feasible"])
            self.assertEqual(checks[1]["incremental"]["first_feasible"]["tokens"], 10)
            self.assertNotIn("incremental", checks[2])

    def test_raw_attempt_summary_remains_evidence(self):
        src = self.cohort("open-cap-set", [])
        summary = src / "summary.json"
        original = summary.read_bytes()
        report = self.root / "report.json"
        args = ["swarmorg-analyze", str(src), "--score"]
        with patch("sys.argv", [*args, "--json-out", str(report)]), patch("sys.stdout", new_callable=io.StringIO):
            main()
        self.assertEqual(json.loads(report.read_bytes())[0]["task"], "open-cap-set")
        with patch("sys.argv", [*args, "--json-out", str(summary)]), \
                patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
            main()
        self.assertEqual(summary.read_bytes(), original)

    def test_reports_cannot_replace_ledger_seals_or_nested_attempts(self):
        archive = self.seal(self.cohort("open-cap-set", []))
        raw = self.cohort("open-heilbronn-triangle", [])
        receipt = self.root / "invocations" / "saved.json"
        receipt.parent.mkdir()
        receipt.write_text("{}")
        index = self.root / "index.json"
        index.write_text("{}")
        alias = self.root / "alias.json"
        alias.symlink_to(index)
        seal = archive.with_name("open-cap-set.archive.json")
        for target in (archive, seal, receipt, index, alias, raw / "registration.json", raw / "summary.json", raw / JOURNAL):
            original = target.read_bytes()
            argv = ["swarmorg-analyze", str(archive.parent), "--json-out", str(target)]
            with self.subTest(path=target), patch("sys.argv", argv), patch("sys.stderr", new_callable=io.StringIO), \
                 self.assertRaises(SystemExit):
                main()
            self.assertEqual(target.read_bytes(), original)

    def test_atomic_report_does_not_destroy_previous_output_or_other_temporary_files(self):
        out = self.root / "report.json"
        out.write_text("previous")
        partial = self.root / "report.tmp"
        partial.write_text("previous partial")
        with self.assertRaises(TypeError):
            write_json(out, [{"unserializable": object()}])
        self.assertEqual(out.read_text(), "previous")
        write_json(out, [{"valid": True}])
        self.assertEqual(json.loads(out.read_text()), [{"valid": True}])
        self.assertEqual(partial.read_text(), "previous partial")
        self.assertEqual(set(self.root.iterdir()), {out, partial})

    def test_same_cell_or_mixed_conditions_cannot_hide_behind_different_filenames(self):
        row = {"protocol": PROTOCOL, "matrix_sha256": "abc", "sandbox_image_id": "img",
               "complete": True, "model": "m", "task": "open-cap-set", "N": 128, "repeat": 1}
        validate_report([row, {**row, "repeat": 2}])
        with self.assertRaisesRegex(ValueError, "Duplicate completed cell"):
            validate_report([row, {**row, "archive_sha256": "other"}])
        for change in ({"matrix_sha256": "other"}, {"sandbox_image_id": "other"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Mixed experiment"):
                validate_report([row, {**row, "repeat": 2, **change}])

    def test_all_twelve_tasks_have_an_evidence_path(self):
        math_fixtures = constructions()
        code_fixtures = code_samples()
        for task in TASKS:
            with self.subTest(task=task):
                spec = OBJECTIVES[task]
                for n in (16, 64, 128):
                    inputs = build_cohort_inputs(task, n)
                    self.assertEqual(inputs["objective"], spec.metadata())
                    self.assertEqual(inputs["candidate_path"], spec.candidate_path)
                    self.assertEqual({x["/workspace/task.md"] for x in inputs["startup"].values()}, {spec.task})
                item = math_fixtures[task] if task in math_fixtures else code_fixtures[task]
                arc = self.seal(self.cohort(task, [item]))
                if task in math_fixtures:
                    p = analyze_cohort(arc, include_scores=True)["progress"]
                    self.assertEqual(p["counts"], {"computed": 1})
                    self.assertEqual(p["best"]["actor"], "A")
                else:
                    # Without evaluator, valid code candidates stay pending_eval cleanly.
                    p_pending = analyze_cohort(arc, include_scores=True)["progress"]
                    self.assertEqual(p_pending["counts"], {"pending_eval": 1})
                    self.assertIsNone(p_pending["best"])
                    self.assertEqual(at_tokens(p_pending, 20)["status"], "pending_eval")
                    # With evaluator, dev selection picks candidate and private gives held-out score.
                    ev = FakeEvaluator({
                        ("dev", item): {"valid": True, "score": 42.5, "details": {"n": 20}},
                        ("private", item): {"valid": True, "score": 2150.0, "details": {"elo": 2150}},
                    })
                    p_scored = analyze_cohort(arc, include_scores=True, evaluator=ev)["progress"]
                    self.assertEqual(p_scored["counts"], {"evaluated": 1})
                    self.assertEqual(p_scored["best"]["dev_score"], 42.5)
                    self.assertEqual(p_scored["best"]["value"], 2150.0)
                    self.assertEqual(at_tokens(p_scored, 10)["best"]["value"], 2150.0)

    def test_docker_eval_selects_by_dev_only_and_evaluates_private_on_dev_records(self):
        c1 = "#include <iostream>\nint main(){return 0;}\n"
        c2 = "#include <iostream>\nint main(){int x=1;return x-1;}\n"
        c3 = "#include <iostream>\nint main(){int x=2;return x-2;}\n"
        ev = FakeEvaluator({
            ("dev", c1): {"valid": True, "score": 100.0},
            ("private", c1): {"valid": True, "score": 1800.0},
            ("dev", c2): {"valid": True, "score": 90.0},     # worse on dev -> private must NOT be called
            ("dev", c3): {"valid": True, "score": 120.0},    # new dev record -> private evaluated
            ("private", c3): {"valid": True, "score": 1750.0},  # even if private dips, dev chose c3
        })
        arc = self.seal(self.cohort("ale-ahc002", [c1, c2, c3]))
        p = analyze_cohort(arc, include_scores=True, evaluator=ev)["progress"]
        self.assertEqual(ev.calls, [("dev", c1), ("private", c1), ("dev", c2), ("dev", c3), ("private", c3)])
        self.assertEqual([(e["dev_score"], e["value"]) for e in p["best_so_far"]], [(100.0, 1800.0), (120.0, 1750.0)])
        self.assertEqual(at_tokens(p, 20)["best"]["value"], 1800.0)
        self.assertEqual(at_tokens(p, 35)["best"]["value"], 1750.0)
        self.assertEqual(p["incremental"]["selection"]["net"]["gain"], 20)
        self.assertEqual(p["incremental"]["outcome"]["changes"]["worse"], 1)
        self.assertEqual(p["best"]["increment"]["outcome"]["gain"], -50)
        self.assertEqual(at_tokens(p, 20)["incremental"]["outcome"]["changes"]["worse"], 0)

    def test_selection_tie_never_queries_private_and_rating_tie_can_hide_improvement(self):
        codes = ["int main() {}" + " " * i for i in range(3)]
        archive = self.seal(self.cohort("ale-ahc002", codes))
        scores = {("dev", code): {"valid": True, "score": dev}
                  for code, dev in zip(codes, [4, 4, 5])}
        for code, cases in [(codes[0], [2, 1, 2]), (codes[2], [5, 1, 1])]:
            scores["private", code] = {"valid": True, "score": 23, "details": {
                "quality_metric": "total_score", "total_score": sum(cases), "case_values": cases}}
        ev = FakeEvaluator(scores)
        p = analyze_cohort(archive, include_scores=True, evaluator=ev)["progress"]
        self.assertNotIn(("private", codes[1]), ev.calls)
        self.assertEqual(p["incremental"]["selection_improvements"], 1)
        self.assertEqual(p["incremental"]["outcome"]["changes"]["equal"], 1)
        self.assertEqual(p["incremental"]["quality"]["net"]["gain"], 2)
        self.assertEqual(p["best"]["increment"]["cases"],
                         {"better": 1, "equal": 1, "worse": 1, "unavailable": 0})

    def test_runtime_only_score_gain_is_separate_from_quality(self):
        codes = ["x = 0", "x = 1"]
        archive = self.seal(self.cohort("adrs-llm-sql", codes))
        ev = FakeEvaluator({(split, code): {"valid": True, "score": 50 + i / 1000,
                            "details": {"quality_metric": "prefix_hit_pct", "prefix_hit_pct": 48.0}}
                            for i, code in enumerate(codes) for split in ("dev", "private")})
        p = analyze_cohort(archive, include_scores=True, evaluator=ev)["progress"]
        self.assertEqual(p["incremental"]["outcome"]["net"]["gain_exact"], "1/1000")
        for field in ("quality", "dev_quality"):
            self.assertEqual(p["incremental"][field]["net"]["gain_sign"], 0)
            self.assertEqual(p["incremental"][field]["changes"]["equal"], 1)

    def test_feasibility_and_missing_results_are_not_zero_or_improvements(self):
        codes = [f"x = {i}" for i in range(5)]
        archive = self.seal(self.cohort("adrs-cloudcast", codes))
        scores = {("dev", c): {"valid": True, "score": i} for i, c in enumerate(codes)}
        scores["dev", codes[0]] = {"valid": False}
        for c, v in zip(codes[1:], [None, 0, None, 10]):
            scores["private", c] = {"valid": v is not None, "score": v}
        p = analyze_cohort(archive, include_scores=True, evaluator=FakeEvaluator(scores))["progress"]
        summary = p["incremental"]
        self.assertEqual([summary[key]["tokens"] for key in ("first_submission", "first_feasible",
                                                             "first_scored", "last_record")], [10, 20, 30, 50])
        self.assertIsNone(at_tokens(p, 10)["incremental"]["selection_improvements"])
        self.assertEqual(at_tokens(p, 20)["incremental"]["selection_improvements"], 0)
        self.assertIsNone(at_tokens(p, 20)["incremental"]["first_scored"])
        self.assertEqual(summary["selection_improvements"], 3)
        self.assertEqual(summary["outcome"]["changes"]["unavailable"], 3)
        self.assertIsNone(summary["outcome"]["net"])
        self.assertIsNone(p["best"]["increment"]["outcome"])

    def test_verdict_requires_finite_numeric_score_and_boolean_status(self):
        code = code_samples()["adrs-llm-sql"]
        arc = self.seal(self.cohort("adrs-llm-sql", [code]))
        for bad in ({"valid": True, "score": float("nan")}, {"valid": True, "score": float("inf")},
                    {"valid": True, "score": 0, "details": {"case_values": [float("nan")]}},
                    {"valid": True, "score": 0, "details": {"quality_metric": "missing"}},
                    {"valid": True, "score": True}, {"valid": True, "score": "0"},
                    {"valid": True, "score": None}, {"valid": False, "score": 0}, {"valid": 1, "score": 2}):
            for split in ("dev", "private"):
                ev = FakeEvaluator({("dev", code): {"valid": True, "score": 0}, (split, code): bad})
                with self.subTest(split=split, bad=bad), self.assertRaises(ValueError):
                    analyze_cohort(arc, include_scores=True, evaluator=ev)

    def test_held_out_failure_is_not_a_score_or_a_fallback_to_previous_winner(self):
        code = code_samples()["adrs-llm-sql"]
        next_code = code + "\n"
        arc = self.seal(self.cohort("adrs-llm-sql", [code, next_code]))
        ev = FakeEvaluator({("dev", code): {"valid": True, "score": -1},
                            ("private", code): {"valid": True, "score": 0},
                            ("dev", next_code): {"valid": True, "score": 0},
                            ("private", next_code): {"valid": False, "score": None, "error": "invalid"}})
        p = analyze_cohort(arc, include_scores=True, evaluator=ev)["progress"]
        self.assertEqual(at_tokens(p, 10)["best"]["value"], 0)
        self.assertEqual(at_tokens(p, 20)["status"], "invalid_score")
        self.assertFalse(p["best"]["held_out_valid"])
        self.assertIsNone(p["best"]["value"])

    def test_interleaved_collective_curve_includes_spend_by_non_submitters(self):
        s = io.BytesIO()
        with patch("swarmorg.progress.time.monotonic", side_effect=range(100, 120)):
            log = ProgressLog(s, "open-erdos-autocorrelation", 100)
            first = {"candidate": json.dumps({"weights": [1] * 100 + [0] * 100})}
            better = {"candidate": json.dumps({"weights": [1] * 200})}
            log.response("A", 1, 50)
            log.response("B", 1, 100)
            log.observe("A", 1, first)
            log.observe("B", 1, first)
            log.response("A", 2, 20)
            log.observe("A", 2, better)
            log.response("B", 2, 30)
            log.observe("B", 2, {"candidate": "not json"})
            log.response("A", 3, 10)
            log.observe("A", 3, {"candidate": json.dumps({"weights": [1] * 160 + [0] * 40})})
        s.seek(0)
        p = score_progress(s)
        self.assertEqual(p["counts"], {"computed": 3, "duplicate": 1, "invalid": 1})
        self.assertEqual([(e["value"], e["responses"], e["tokens"], e["elapsed_ms"]) for e in p["best_so_far"]],
                         [(4, 2, 150, 3000), (2, 3, 170, 6000)])
        self.assertEqual(p["best"]["value"], 2)
        self.assertEqual(at_tokens(p, 149)["status"], "no_result")
        self.assertEqual(at_tokens(p, 150)["best"]["value"], 4)
        self.assertEqual(at_tokens(p, 170)["best"]["value"], 2)
        self.assertEqual(at_tokens(p, 211)["status"], "not_reached")

    def test_missing_usage_never_imputed_as_free_progress(self):
        s = io.BytesIO()
        log = ProgressLog(s, "open-heilbronn-triangle", time.monotonic())
        log.response("A", 1, 0)
        log.observe("A", 1, {"candidate_error": "Oversized candidate"})
        log.response("B", 1, 22)
        log.observe("B", 1, {"candidate": json.dumps(constructions()["open-heilbronn-triangle"])})
        s.seek(0)
        p = score_progress(s)
        self.assertEqual(p["counts"], {"invalid": 1, "computed": 1})
        self.assertEqual((p["known_tokens"], p["missing_usage_responses"]), (0, 1))
        self.assertIsNone(p["best"]["tokens"])
        self.assertEqual(at_tokens(p, 10)["status"], "unknown_usage")

    def test_trailing_missing_usage_preserves_earlier_token_checkpoints(self):
        s = io.BytesIO()
        log = ProgressLog(s, "open-erdos-autocorrelation", time.monotonic())
        log.response("A", 1, 100)
        log.observe("A", 1, {"candidate": json.dumps({"weights": [1] * 200})})
        log.response("B", 1, 20)
        log.response("B", 2, 0)  # missing usage after 120 reported tokens
        p = score_progress(io.BytesIO(s.getvalue()))
        self.assertIsNone(p["tokens"])
        self.assertEqual((p["known_tokens"], p["missing_usage_responses"]), (120, 1))
        self.assertEqual(at_tokens(p, 99)["status"], "no_result")
        self.assertEqual(at_tokens(p, 110)["status"], "scored")
        self.assertEqual(at_tokens(p, 110)["best"]["value"], 2.0)
        self.assertEqual(at_tokens(p, 120)["status"], "scored")
        self.assertEqual(at_tokens(p, 121)["status"], "unknown_usage")
        log.observe("B", 2, {"candidate": json.dumps({"weights": [1] * 100 + [0] * 100})})
        p2 = score_progress(io.BytesIO(s.getvalue()))
        self.assertEqual(at_tokens(p2, 119)["status"], "scored")
        self.assertEqual(at_tokens(p2, 120)["status"], "unknown_usage")

    def test_analyzer_corrects_all_limited_flag_without_mutating_evidence(self):
        src = self.cohort("open-cap-set", [])
        path = src / "summary.json"
        summary = json.loads(path.read_bytes())
        summary.update(reason="all_finished", finished={"A": "context_limit", "B": "length"})
        path.write_text(json.dumps(summary))
        archive = self.seal(src)
        original = archive.read_bytes()
        row = analyze_cohort(archive, include_scores=True)
        self.assertFalse(row["complete"])
        self.assertEqual(row["reason"], "all_participants_limited")
        self.assertEqual(archive.read_bytes(), original)

    def test_shared_project_never_substitutes_for_registered_candidates(self):
        task = "open-heilbronn-triangle"
        src = self.cohort(task, [])
        data = json.dumps(constructions()[task]).encode()
        with tarfile.open(src / "project.tar.gz", "w:gz") as project:
            item = tarfile.TarInfo("project/candidate.json")
            item.size = len(data)
            project.addfile(item, io.BytesIO(data))
        row = analyze_cohort(src, include_scores=True)
        self.assertIsNone(row["progress"]["best"])
        self.assertNotIn("scores", row)
        (src / JOURNAL).unlink()
        with self.assertRaisesRegex(ValueError, "progress evidence"):
            analyze_cohort(src, include_scores=True)

        reg = src / "registration.json"
        reg.write_text(json.dumps({"schema": "other", "task": task, "population": 2, "model_alias": "fixture"}))
        archive = self.seal(src)
        original = archive.read_bytes()
        self.assertNotIn("progress", analyze_cohort(archive))
        with self.assertRaisesRegex(ValueError, "original analyzer"):
            analyze_cohort(archive, include_scores=True)
        self.assertEqual(archive.read_bytes(), original)

    def test_unknown_progress_objective_is_rejected(self):
        header = {"schema": PROTOCOL, "task": "unknown", "objective": {}}
        with self.assertRaisesRegex(ValueError, "current objective"):
            score_progress(io.BytesIO(json.dumps(header).encode()))
