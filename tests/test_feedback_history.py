"""Feedback visibility, fixed-arrival opportunities and interruption-safe offline scoring."""
from hashlib import sha256
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from swarmorg import evidence, portfolio, score_history, settings
from swarmorg.feedback import FeedbackAudit
from swarmorg.progress import ProgressLog, score_progress
from swarmorg.queue_replay import estimate, replay_queue

TASK = "adrs-cant-be-late"
MATH = "open-cap-set"


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.audit = FeedbackAudit()
        self.budget = {"cohort_seconds": 2, "max_turns_per_agent": 8, "agents": {"a": {"turns": 5}, "b": {"turns": 6}}}

        def job(i, turn, ms, **kw):
            return dict(actor="a", job_id=f"j{i}", project=TASK, turn=turn, queued_ms=ms-30, started_ms=ms-20,
                        computed_ms=ms-10, elapsed_ms=ms, **kw)
        jobs = [job(1, 1, 40, public_quality="1"), job(2, 2, 80, public_quality="2"), job(3, 3, 120),
                job(4, 4, 160, public_quality="2", replaced_tie=True), job(5, 5, 200, public_quality="3")]
        self.p = dict(candidates=jobs, portfolio={"jobs": {"delivered": 5}},
                      best_so_far=[j for j in jobs if "public_quality" in j])

    def observe(self, actor, turn, ms, leader=None, **extra):
        self.audit.observe(actor, turn, ms * 1_000_000,
                           dict(portfolio={"projects": {TASK: {"job_id": leader}}}, **extra))

    def test_exposure_requires_a_reply_and_new_turn(self):
        self.observe("b", 1, 41, "j1")
        self.observe("a", 2, 44, "j1", job={"state": "queued", "job_id": "j2"})
        self.observe("a", 2, 45, "j1")
        self.observe("a", 4, 138, "j2", your_results=[dict(job_id="j3", task=TASK, valid=False)])
        self.observe("a", 5, 166, "j4")
        result = self.audit.timing(self.p, self.budget)
        self.assertEqual(result["first_delivery_ms"], 40)
        self.assertEqual(result["first_actionable_own_ms"], 44)
        self.assertEqual(result["jobs"][0]["viewers"], 2)
        self.assertEqual(result["jobs"][0]["owner_reply"]["remaining_ms"], 1956)
        self.assertEqual(result["jobs"][0]["remaining_at_delivery_ms"], 1960)
        self.assertEqual(result["jobs"][0]["owner_reply"]["turns_left"], 6)
        self.assertEqual(result["jobs"][0]["owner_reply"]["later_responses"], 3)
        self.assertEqual(result["owner_not_shown"], 1)
        self.assertEqual(result["owner_no_later_response"], 1)
        self.assertFalse(result["jobs"][1]["after_own_feedback"])  # Previous call in the same response.
        self.assertEqual(result["subsequent_versions"], 3)
        self.assertEqual(result["actionable_owner_replies"], 3)
        self.assertEqual(result["replies_before_revision"], 3)
        self.assertEqual([r["next_own_job"] for r in result["jobs"]], ["j3", "j5", "j5", None, None])
        self.assertEqual(result["subsequent_valid"], 2)
        self.assertEqual(result["subsequent_strict"], 1)
        self.assertFalse(result["jobs"][3]["strict_public_update"])
        self.assertEqual(result["jobs"][2]["owner_reply"]["reply_ms"], 138)
        self.p["feedback"] = result
        replayed = replay_queue(self.p, 1)
        self.assertEqual(replayed[0]["potential_later_responses"], 3)
        self.assertEqual(replayed[-1]["potential_later_responses"], 0)
        earlier = replay_queue(self.p, 1, delay_ms=0)
        self.assertEqual(earlier[-1]["delivery_ms"], replayed[-1]["delivery_ms"] - 10)
        self.assertEqual(earlier[0]["observed_delivery_ms"], 40)
        self.assertEqual(earlier[0]["queue_ms"], replayed[0]["queue_ms"])
        for invalid in (-1, True):
            with self.assertRaises(ValueError):
                replay_queue(self.p, 1, delay_ms=invalid)

    def test_revision_order_uses_submission_not_delivery_and_matches_submitter_and_task(self):
        self.observe("a", 2, 44, "j1")
        first, _, other, changed, same = self.p["candidates"]
        other["actor"] = "b"
        changed["project"] = MATH
        self.assertEqual(self.audit.timing(self.p, self.budget)["jobs"][0]["next_own_job"], "j5")
        changed.update(project=TASK, turn=5, queued_ms=same["queued_ms"])
        self.p["candidates"][-2:] = [same, changed]
        self.assertEqual(self.audit.timing(self.p, self.budget)["jobs"][0]["next_own_job"], "j4")

    def test_history_exposure_requires_registration_and_a_prior_owner_receipt(self):
        self.p["objective"] = {"settings": {}}
        self.observe("a", 2, 44, "j1")
        event = dict(job_id="j1", state="entry_unlisted", task=TASK)
        view = dict(portfolio={"projects": {}, "recent_history": event})
        self.audit.observe("a", 3, 90_000_000, view)
        with self.assertRaises(ValueError):
            self.audit.timing(self.p, self.budget)
        self.p["objective"]["settings"]["history_event"] = "unexplained"
        self.assertEqual(self.audit.timing(self.p, self.budget)["history_exposures"][0]["later_responses"], 2)
        self.audit.observe("b", 3, 100_000_000, view)
        with self.assertRaises(ValueError):
            self.audit.timing(self.p, self.budget)

    def test_handoff_audit_separates_assignment_display_refresh_and_opportunity(self):
        self.budget["cohort_seconds"] = 180
        self.p["objective"] = {"settings": {"history_trigger": "shared_open", "history_event": "unexplained"}}
        self.p["candidates"][0]["candidate_sha256"] = "a" * 64
        self.assertIsNone(self.audit.timing(self.p, self.budget)["shared_version"])
        self.audit.command_opens[10] = [dict(seq=9, actor="b", turn=2, path="v", bytes=5,
                                             sha256="a" * 64, elapsed_ns=50_000_000)]
        ref = dict(job_id="j1", task=TASK)
        opened = dict(exit_code=0, recent_jobs=[], portfolio=dict(projects={}, shared_version=dict(ref, path="v"),
                      recent_history=dict(ref, state="entry_unlisted")))
        self.audit.observe("b", 2, 60_000_000, opened, seq=10)
        partial = self.audit.timing(self.p, self.budget)["shared_version"]
        self.assertEqual((partial["submitter"], partial["later_responses"], partial["refresh"]), ("a", 4, None))
        refresh = dict(version_result=dict(ref, state="delivered", valid=True), recent_jobs=[],
                       portfolio=dict(projects={}, recent_history=dict(ref, state="gap_ended", listed=False)))
        self.audit.observe("b", 6, 90_060_000_000, refresh, seq=25)
        complete = self.audit.timing(self.p, self.budget)
        self.assertFalse(complete["shared_version"]["refresh"]["listed"])
        self.assertIsNone(complete["shared_version"]["first_lookup"])
        self.assertEqual(complete["shared_version"]["refresh"]["later_responses"], 0)
        self.assertEqual(complete["jobs"][0]["first_reply_ms"], 90060)
        self.assertIsNone(complete["jobs"][0]["owner_reply"])
        self.audit.refresh["reply_ms"] -= 5000
        with self.assertRaisesRegex(ValueError, "Invalid history refresh"):
            self.audit.timing(self.p, self.budget)

    def test_control_handoff_excludes_preplanned_and_peer_lookups(self):
        self.p["objective"] = {"settings": {"history_trigger": "shared_open", "history_event": "off"}}
        self.p["candidates"][0]["candidate_sha256"] = "a" * 64
        self.audit.command_opens[10] = [dict(seq=9, actor="b", turn=2, path="v", bytes=5,
                                             sha256="a" * 64, elapsed_ns=50_000_000)]
        row = dict(job_id="j1", task=TASK, state="delivered", valid=True)
        ref = dict(job_id="j1", task=TASK, path="v")
        self.audit.observe("b", 2, 60_000_000, dict(exit_code=0, recent_jobs=[row],
                           portfolio=dict(projects={}, shared_version=ref)), seq=10)
        self.observe("b", 2, 61, job=row, ok=True)
        self.observe("a", 2, 62, job=row, ok=True)
        result = self.audit.timing(self.p, self.budget)
        self.assertIsNone(result["shared_version"]["first_lookup"])
        self.assertEqual(result["history_exposures"], [])
        self.observe("b", 3, 66, job=row, ok=True)
        self.assertEqual(self.audit.timing(self.p, self.budget)["shared_version"]["first_lookup"]["turn"], 3)

    def test_local_queue_replay_preserves_capacity_and_registered_default(self):
        obj = portfolio.manifest([TASK, MATH], dict(settings.load_config()["portfolio"], separate_local_checks=True))
        self.p["objective"] = obj
        a, b, c, d, e = self.p["candidates"]
        a.update(started_ms=10, computed_ms=200, elapsed_ms=210)
        b.update(project=MATH, started_ms=50, computed_ms=150, elapsed_ms=160)
        c["project"] = MATH
        separate = replay_queue(self.p, 1, delay_ms=5)
        self.assertEqual([j["delivery_ms"] for j in separate], [205, 155, 165, 215, 225])
        shared = replay_queue(self.p, 1, separate_local_checks=False, delay_ms=5)
        self.assertEqual(shared[1]["delivery_ms"], 305)
        with self.assertRaises(ValueError):
            portfolio.manifest([TASK, MATH], dict(obj["settings"], separate_local_checks=1))

    def test_tail_only_counts_deliveries_after_last_actor_exit(self):
        rows = [dict(observed_delivery_ms=180, delivery_ms=140, potential_later_responses=0, queue_ms=32)]
        self.assertNotIn("tail_ms", estimate(rows, self.budget))
        for a, stamp in zip(("a", "b"), (100, 145)):
            self.budget["agents"][a]["exit"] = dict(elapsed_ns=stamp * 1_000_000)
        result = estimate(rows, self.budget)
        self.assertEqual(result["observed_tail_ms"], 35)
        self.assertEqual(result["tail_ms"], 0)

    def test_non_leading_job_lookup_and_no_project_leakage(self):
        self.p["candidates"][-1]["project"] = MATH
        self.observe("a", 3, 123, recent_jobs=[dict(job_id="j2", task=TASK, state="delivered", valid=True)])
        r = self.audit.timing(self.p, self.budget)
        self.assertEqual(r["first_own_reply_ms"], 123)
        self.assertFalse(r["jobs"][-1]["after_own_feedback"])
        self.assertEqual(r["subsequent_strict"], 0)
        self.assertEqual(r["subsequent_versions"], 1)

    def test_no_delivery_inference_from_inflight_or_other_member(self):
        self.observe("b", 3, 70, "j1")
        self.observe("a", 2, 73, job={"state": "running", "job_id": "j2"})
        result = self.audit.timing(self.p, self.budget)
        self.assertEqual(result["owner_not_shown"], 5)
        self.assertIsNone(result["first_own_reply_ms"])
        self.assertEqual(result["subsequent_valid"], 0)

    def test_reject_premature_or_invalid_receipt(self):
        for ms, jid in ((39, "j1"), (55, "j9"), (125, "j3")):
            self.audit = FeedbackAudit()
            self.observe("a", 2, ms, jid)
            with self.assertRaisesRegex(ValueError, "feedback"):
                self.audit.timing(self.p, self.budget)


class ScoreHistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ev = SimpleNamespace(edition="calibration", image_id="container", manifest_sha256="private",
                                  public_sha256="public", worker_sha256="worker", evaluate=Mock())
        self.obj = portfolio.manifest([TASK, MATH], settings.load_config()["portfolio"])
        buf = io.BytesIO()
        log = ProgressLog(buf, "portfolio", time.monotonic(), objective=self.obj)
        for i, val in enumerate([5, 4, 6, 6], 1):
            log.response("a", i, 10)
            jid = f"j{i}"
            text = f"code {i}"
            log.event("queued", actor="a", turn=i, job_id=jid, project=TASK, text=text,
                      candidate_sha256=sha256(text.encode()).hexdigest(),
                      **({"replace_if_tied_with": "j3"} if i == 4 else {}))
            for phase in ("started", "computed"):
                log.event(phase, job_id=jid)
            log.event("delivered", job_id=jid, verdict=self.good(val))
        self.log = buf.getvalue()

    @staticmethod
    def good(v):
        return {"valid": True, "score": v, "details": {"case_values": [v-1, v+1]}}

    def open(self):
        return score_history.History(self.root, "a"*64, self.ev, True)

    def replay(self, history):
        return score_progress(io.BytesIO(self.log), evaluator=history, history=history)

    def test_resume_record_setters_including_private_failure_and_tie(self):
        h = self.open()
        self.ev.evaluate.side_effect = [self.good(8), self.good(10), RuntimeError("interrupted")]
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.replay(h)
        self.assertFalse((h.path / "index.json").exists())
        self.assertEqual([f.name for f in h.path.glob("record-*")], ["record-j1.json"])
        before = (h.path / "record-j1.json").stat().st_mtime_ns
        self.ev.evaluate.reset_mock()
        self.ev.evaluate.side_effect = [{"valid": False, "score": None, "error": "deadline"}, self.good(8)]
        h = self.open()
        scored = self.replay(h)
        self.assertEqual(self.ev.evaluate.call_count, 2)
        self.assertEqual(h.finish(scored)["records"], 3)
        self.assertEqual(scored["team_score"], 25)
        self.assertEqual(scored["incremental"]["tie_replacements"], 1)
        self.assertEqual((h.path / "record-j1.json").stat().st_mtime_ns, before)
        self.assertFalse((h.path / "record-j2.json").exists())
        r = score_history.read(h.path / "record-j3.json")
        self.assertEqual(r["record"]["held_out"]["error"], "deadline")
        self.assertIsNone(r["final_quality"])
        self.assertEqual(r["public_verdict"]["details"]["case_values"], [5, 7])
        self.assertEqual(r["final_target"], "8")
        self.assertEqual(r["record"]["previous_project_job"], "j1")
        self.assertEqual(r["record"]["public_case_support"]["better"], 2)
        self.ev.evaluate.side_effect = AssertionError("Unexpected repeat grading")
        self.assertEqual(self.replay(self.open()), scored)
        self.assertNotIn("code 1", "".join(f.read_text() for f in h.path.glob("*.json")))

    def test_no_cross_manifest_or_worker_or_image_reuse(self):
        h = self.open()
        self.ev.evaluate.return_value = self.good(8)
        d = sha256(b"input").hexdigest()
        for field in ("manifest_sha256", "worker_sha256", "public_sha256", "image_id", "edition"):
            setattr(self.ev, field, "changed")
            self.assertNotEqual(h.path, self.open().path)
            self.open().evaluate(TASK, "private", "input", digest=d)
        self.assertEqual(self.ev.evaluate.call_count, 5)
        with self.assertRaises(ValueError):
            h.evaluate(TASK, "private", "different", digest=d)
        with self.assertRaises(ValueError):
            h.evaluate(TASK, "dev", "input", digest=d)

    def test_conflict_or_corruption_never_overwrites_evidence(self):
        self.ev.evaluate.return_value = self.good(8)
        h = self.open()
        self.replay(h)
        old = h.path / "record-j1.json"
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            score_history.store(old, {"basis": "other"})
        self.assertEqual(score_history.read(old)["basis"], h.key)
        with self.assertRaisesRegex(ValueError, "overwrite"):
            evidence.report_path(old)
        f = next(h.path.glob("grade-*.json"))
        data = json.loads(f.read_bytes())
        data["verdict"]["score"] = 500
        f.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Damaged"):
            self.replay(self.open())
