from io import BytesIO
import json
import os
import unittest
from unittest.mock import patch

from swarmorg import axonhub_agent, scale_report as sr


def event(score, pos=1, actor="a", turn=1):
    return dict(key=str(score), value=float(score), exact=str(score), status="computed",
                actor=actor, turn=turn, responses=pos, tokens=pos * 5, elapsed_ms=pos * 10,
                candidate_sha256=f"hash{score}-{pos}")


def make(n, *points, direction="maximize"):
    return dict(population=n, model="astra", seed=1, task="example", objective={}, gateway={},
                direction=direction, image="same", responses=n * 20, tokens=n * 100, elapsed_ms=n * 200,
                candidates=points, best_so_far=points, best=points[-1] if points else None)


class ScaleReportTests(unittest.TestCase):
    def test_effective_transport_settings_are_registered(self):
        with patch.dict(os.environ, {"OPENAI_BASE_URL": "https://example.invalid/v1",
                                    "SWARMORG_MAX_RETRIES": "12", "SWARMORG_REQUEST_TIMEOUT": "240",
                                    "SWARMORG_HTTP2": "0"}, clear=True):
            p = axonhub_agent.pilot_profile("astra")
            self.assertEqual(p["http_attempts"], 12)
            self.assertEqual(p["request_timeout_seconds"], 240)
            self.assertFalse(p["http2_enabled"])
            os.environ["SWARMORG_REQUEST_TIMEOUT"] = "inf"
            with self.assertRaises(ValueError):
                axonhub_agent.pilot_profile("astra")

    def test_larger_beats_16(self):
        a = make(16, event(100))
        b = make(32, event(70), event(200, 321))
        result = sr.block([a, b])
        ab = result["comparisons"][0]
        self.assertEqual(ab["full"]["outcome"], "win")
        for axis in ("tokens", "responses", "elapsed_ms"):
            self.assertEqual(ab[axis]["outcome"], "loss")
        self.assertEqual(ab["better_records"], 1)
        self.assertEqual(ab["better_record_authors"], 1)
        self.assertEqual(ab["better_bounds"], 1)
        self.assertEqual(ab["better_candidates"], 1)
        self.assertEqual(result["common"]["responses"]["cap"], 320)

    def test_sensitivity_and_exact_ties(self):
        a = make(16, event(10000), direction="minimize")
        b = make(32, event(9999), direction="minimize")
        ab = sr.block([a, b])["comparisons"][0]
        self.assertTrue(ab["full"]["gain_at_least_1bp"])
        self.assertFalse(ab["full"]["gain_at_least_10bp"])
        self.assertEqual(sr._change(a["best"], a["best"], "minimize")["outcome"], "tie")

    def test_missing_and_unmatched(self):
        a, b = make(16), make(32, event(20))
        b["tokens"] = None
        ab = sr.block([a, b])["comparisons"][0]
        self.assertEqual(ab["full"]["outcome"], "larger_only")
        self.assertEqual(ab["tokens"]["outcome"], "missing_usage")
        for rows in ([a], [a, a], [a, dict(b, image="other")]):
            with self.assertRaises(ValueError):
                sr.block(rows)

    def test_prefix_plateau_and_late_entry(self):
        run = make(16, event(50, 65), event(100, 129))
        run["candidates"] += (event(99, 220),)
        p = sr.prefixes(run, 16)
        self.assertEqual([p[t-1]["status"] for t in (4, 8, 12, 16)],
                         ["first_later", "improved", "continued_flat", "no_later_verified_candidate"])
        self.assertEqual(p[7]["later_verified"], 2)
        self.assertEqual(p[7]["remaining"]["gain"], 50)
        self.assertFalse(sr.prefixes(dict(run, responses=221), 16)[-1]["reached"])
        self.assertEqual(sr.prefixes(make(16), 16)[-1]["status"], "no_verified_result")

    def test_author_prefix_handles_duplicate_by_slower_member(self):
        run = make(2, event(60, 2, turn=2))
        body = [dict(actor="a", turn=1, response_tokens=1), dict(actor="a", turn=2, response_tokens=1),
                dict(actor="a", turn=2, candidate_sha256="hash60-2"),
                dict(actor="b", turn=1, response_tokens=1), dict(actor="b", turn=1, candidate_sha256="hash60-2")]
        log = BytesIO(b"{}\n" + b"\n".join(json.dumps(row).encode() for row in body))
        out = sr.by_turn(dict(run, responses=3), log, 2)
        self.assertEqual(out["author_prefix"][0]["best"]["actor"], "b")
        self.assertEqual(out["turn_histogram"], {1: 1, 2: 1})
        self.assertEqual(out["verified_authors"], 2)
        self.assertEqual(out["group_tokens"], [2, 3])
        self.assertEqual(out["author_tokens"], [2, 3])

    def test_ranking_keeps_ties_and_missing_scores(self):
        from fractions import Fraction
        from swarmorg.research_scoring import Candidate

        self.assertEqual(sr._ranking([event(1), event(2)], "maximize"), ((32,), (16,)))
        self.assertEqual(sr._ranking([event(1), event(2)], "minimize"), ((16,), (32,)))
        self.assertIsNone(sr._ranking([event(1), None], "maximize"))
        s1 = {**Candidate(Fraction(49, 162), square_root=True).score(), "actor": "a", "turn": 1, "candidate_sha256": "h1"}
        s2 = {**Candidate(Fraction(1, 2), square_root=True).score(), "actor": "b", "turn": 2, "candidate_sha256": "h2"}
        self.assertEqual(sr._ranking([sr._short(s1), sr._short(s2)], "maximize"), ((32,), (16,)))
        grp = [make(16, s1), make(32, s2)]
        for r, b in zip(grp, (s1, s2), strict=True):
            r["group_tokens"] = r["author_tokens"] = [10]
            r["response_prefix"] = r["author_prefix"] = [dict(best=sr._short(b))]
        sens = sr.turn_sensitivity(grp, 1)
        self.assertEqual((sens[0]["same_ranking"], sens[0]["at_final"]), (1, 2))
        with self.assertRaises(ValueError):
            sr.block([])

    def test_equal_best_is_separate_from_equal_ranking(self):
        group = [make(n, event(k)) for n, k in zip(sr.SIZES, (3, 1), strict=True)]
        for run, early in zip(group, (2, 1), strict=True):
            run["group_tokens"] = run["author_tokens"] = [10]
            run["response_prefix"] = run["author_prefix"] = [dict(best=event(early))]
        group[0]["author_tokens"] = None
        a, b = sr.turn_sensitivity(group, 1)
        self.assertEqual((a["same_winners"], a["same_ranking"], a["at_final"]), (1, 1, 1))
        self.assertEqual(a["tokens"], 20)
        self.assertIsNone(b["tokens"])

    def test_schur_control_has_no_effect_on_measured_scores(self):
        group = [dict(make(16, event(k)), task="schur-7") for k in (800, 1093, 1094)]
        group.append(dict(make(32), task="schur-7"))
        self.assertEqual(sr.schur_reference(group),
                         dict(length=1093, runs=4, above=1, equal=1, below=1, unverified=1))
        self.assertEqual(group[0]["best"]["value"], 800)

    def test_requires_complete_matrix_and_priority(self):
        with patch.object(sr.evidence, "archive_targets", return_value=[]):
            with self.assertRaisesRegex(ValueError, "Missing 12"):
                sr.report(None)
        with patch.object(sr.evidence, "archive_targets", return_value=["fake"]), patch.object(
                sr, "_score_archive", return_value={"id": "x", "gateway": {}}):
            with self.assertRaisesRegex(ValueError, "priority"):
                sr.report(None)
