"""One team objective. Offline references never select a public incumbent."""
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
import io
import json
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch

from swarmorg import portfolio, settings
from swarmorg.evidence import validate_report
from swarmorg.progress import PROTOCOL, ProgressLog, at_tokens, score_progress
from swarmorg.tasks import TASKS

CODE = "adrs-cant-be-late"
MATH = "open-erdos-autocorrelation"
SQL = "adrs-llm-sql"
ALE = "ale-ahc002"


def manifest(*keys):
    return portfolio.manifest(list(keys), settings.load_config()["portfolio"])


def result(value):
    return {"valid": True, "score": value}


def evaluator(*values):
    bot = Mock(edition="sealed", manifest_sha256="split-A", image_id="image")
    bot.evaluate.side_effect = values
    return bot


def log(obj):
    buf = io.BytesIO()
    journal = ProgressLog(buf, "portfolio", time.monotonic(), objective=obj)
    for i, value in enumerate([11, 10, 12], 1):
        text = str(value)
        journal.response("a", i, 10)
        journal.event("queued", job_id=f"j{i}", actor="a", turn=i, project=CODE,
                      text=text, candidate_sha256=sha256(text.encode()).hexdigest())
        for phase in ("started", "computed"):
            journal.event(phase, job_id=f"j{i}")
        journal.event("delivered", job_id=f"j{i}", verdict=result(value))
    return buf.getvalue()


class SplitNormalization(unittest.TestCase):
    def test_pinned_programs_for_catalog_are_host_only(self):
        obj = manifest(*TASKS)
        materials = portfolio.build_inputs(obj, 2, turns=15, timeout=30, seconds=900, inline_brief=True)
        for task, project in obj["projects"].items():
            if project["metric"] == "exact":
                continue
            code, ref = portfolio.reference_program(task, project)
            self.assertEqual(sha256(code.encode()).hexdigest(), ref["candidate_sha256"])
            self.assertNotIn(code, json.dumps(materials))
            self.assertNotIn(ref["candidate_sha256"], json.dumps(materials))
            with patch.object(Path, "read_bytes", autospec=True, side_effect=self.corrupt_source):
                with self.assertRaisesRegex(ValueError, "digest mismatch"):
                    portfolio.reference_program(task, project)

    @staticmethod
    def corrupt_source(path):
        if path.parent.name == "reference_programs":
            return b"stale program"
        with path.open("rb") as f:
            return f.read()

    def test_exact_math_custom_targets_and_missing_project(self):
        cfg = settings.load_config()["portfolio"]
        cfg["targets"] = {MATH: "1/3", CODE: "11"}
        obj = portfolio.manifest([CODE, MATH], cfg)
        old = deepcopy(obj)
        book, audit = portfolio.outcome_projects(obj["projects"], evaluator(result(7)))
        self.assertEqual(old, obj)
        self.assertEqual(audit["references"][MATH]["target"], "1/3")
        self.assertEqual(portfolio.team_score(book, {CODE: 7}), 25)
        self.assertEqual(portfolio.team_score(book, {CODE: 7, MATH: Fraction(1, 3)}), 50)
        self.assertGreater(portfolio.team_score(book, {CODE: 7, MATH: Fraction(1, 4)}), 50)
        self.assertEqual(portfolio.team_score(old["projects"], {CODE: 11}), 25)

    def test_baseline_tails_include_exact_small_gains_and_failed_replacements(self):
        obj = portfolio.manifest([CODE, MATH], settings.load_config()["portfolio"])
        tiny = Fraction(1, 10**80)
        rows = [dict(job_id=str(i), public_quality=str(v)) for i, v in enumerate([2, 1, 1 - tiny])]
        math = dict(obj["projects"][MATH], target="1")
        report = portfolio.project_progress(math, {"target": "1"}, rows)
        self.assertEqual(report["first_confirmed"], "1")
        self.assertEqual(report["after_confirmed"]["better"], 1)
        self.assertGreater(Fraction(report["after_confirmed"]["net_points_exact"]), 0)
        rows = [dict(job_id="a", public_quality="11", held_out=result(8)),
                dict(job_id="b", public_quality="11", held_out={"valid": False}, replaced_tie=True),
                dict(job_id="c", public_quality="12", held_out=result(8))]
        report = portfolio.project_progress(dict(obj["projects"][CODE], target="11"), {"target": "8"}, rows)
        self.assertEqual(report["strict_after_public"], 1)
        self.assertEqual(report["after_confirmed"],
                         dict(strict_updates=1, better=1, worse=0, equal=0, net_points_exact="0"))
        rows[0]["held_out"] = result(6)
        report = portfolio.project_progress(dict(obj["projects"][CODE], target="11"), {"target": "8"}, rows)
        self.assertEqual(report["first_confirmed"], "c")
        self.assertEqual(report["after_confirmed"]["strict_updates"], 0)

    def test_scale_invariance_and_private_reversal_do_not_change_public_selection(self):
        cfg = settings.load_config()["portfolio"]
        cfg["targets"] = {CODE: "11"}
        raw = log(portfolio.manifest([CODE, MATH], cfg))
        pending = score_progress(io.BytesIO(raw))
        self.assertIsNone(pending["team_score"])
        self.assertIsNone(pending["normalization"]["references"][CODE]["target"])
        for scale in (1, 7):
            ev = evaluator(*(result(v * scale) for v in (4, 8, 4)))
            report = score_progress(io.BytesIO(raw), evaluator=ev)
            self.assertEqual([call.args[2] for call in ev.evaluate.call_args_list[1:]], ["11", "12"])
            self.assertEqual(ev.evaluate.call_count, 3)
            self.assertTrue(all(call.args[:2] == (CODE, "private") for call in ev.evaluate.call_args_list))
            self.assertEqual(report["portfolio"], pending["portfolio"])
            self.assertEqual(report["best"]["incumbents"], {CODE: "j3"})
            self.assertEqual(report["team_score"], 25)
            self.assertEqual(at_tokens(report, 20)["best"]["value"], 37.5)
            self.assertEqual(report["incremental"]["within_project_improvements"], 1)
            projects = report["incremental"]["project_progress"]
            self.assertEqual(projects[MATH]["status"], "no_result")
            self.assertEqual(projects[CODE]["first_public"], "j1")
            self.assertEqual(projects[CODE]["first_confirmed"], "j1")
            self.assertEqual(projects[CODE]["after_confirmed"],
                             dict(strict_updates=1, better=0, worse=1, equal=0, net_points_exact="-25"))
            earlier = at_tokens(report, 20)["incremental"]["project_progress"][CODE]
            self.assertEqual(earlier["after_confirmed"]["strict_updates"], 0)
            self.assertEqual(earlier["after_confirmed"]["net_points_exact"], "0")
            ungraded = pending["incremental"]["project_progress"][CODE]
            self.assertEqual(ungraded["status"], "pending_eval")
            self.assertEqual(ungraded["strict_after_public"], 1)
            self.assertIsNone(ungraded["after_confirmed"])
            self.assertEqual(report["best"]["increment"]["outcome"]["gain_sign"], -1)
            self.assertEqual(report["best"]["increment"]["selection"]["gain_sign"], 1)
            self.assertEqual(report["benchmark_manifest_sha256"], "split-A")
            self.assertEqual(report["normalization"]["references"][CODE]["target"], str(4 * scale))

    def test_metrics_match_for_both_reference_and_submission(self):
        def metric(name, x, **extra):
            return dict(result(999), details={"quality_metric": name, name: x, **extra})
        projects = manifest(ALE, SQL)["projects"]
        book, refs = portfolio.outcome_projects(projects, evaluator(
            metric("total_score", 123, n_cases=100), metric("prefix_hit_pct", 27.5)))
        self.assertEqual(refs["references"][ALE]["target"], "123/5")
        self.assertEqual(refs["references"][SQL]["target"], "55/2")
        scores = {ALE: portfolio.measure(projects[ALE], metric("total_score", 246, n_cases=200)),
                  SQL: portfolio.measure(projects[SQL], metric("prefix_hit_pct", 27.5))}
        self.assertEqual(portfolio.team_score(book, scores), 50)
        with self.assertRaisesRegex(ValueError, "quality metric"):
            portfolio.outcome_projects(projects, evaluator(metric("unrelated", 50)))

    def test_broken_baseline_never_falls_back_to_public_target(self):
        for v in [result(-1), result(0), result(float("inf")), {"valid": False, "score": None}]:
            with self.subTest(v=v), self.assertRaises(ValueError):
                portfolio.outcome_projects(manifest(CODE, MATH)["projects"], evaluator(v))
        with self.assertRaisesRegex(ValueError, "incompatible"):
            bad = manifest(CODE, MATH)["projects"]
            bad[CODE]["metric"] = "total_score"
            portfolio.outcome_projects(bad, evaluator(result(9)))

    def test_refuse_mixed_report_denominators(self):
        row = dict(protocol=PROTOCOL, model="m", task="portfolio", N=2, repeat=1, complete=True)
        meta = dict(benchmark_edition="sealed", benchmark_manifest_sha256="A",
                    normalization={"schema": portfolio.NORMALIZATION, "references": {"p": {"target": "4"}}})
        first = dict(row, progress=meta)
        validate_report([first, dict(first, repeat=2)])
        for mismatch in ({"benchmark_manifest_sha256": "B"}, {"benchmark_edition": "calibration"},
                         {"normalization": None}, {"normalization": {"schema": "other"}}):
            with self.assertRaisesRegex(ValueError, "Mixed portfolio"):
                validate_report([first, dict(row, repeat=2, progress={**meta, **mismatch})])
