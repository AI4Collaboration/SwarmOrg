"""Synthetic clocks and recorded events only. No network, provider or agent calls."""
import asyncio
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from swarmorg.pilot_scheduler import StepLimits
from swarmorg.pilot_timing import AdmissionWatch, PilotTiming, current_usage, record_api
from swarmorg.progress import ProgressLog


def clock():
    return PilotTiming({"projects": {
        "p": {"objective": {"verification": "docker_eval"}},
        "x": {"objective": {"verification": "exact_math"}},
    }})


class PilotTimings(unittest.IsolatedAsyncioTestCase):
    async def test_rpm_is_not_provider_time_and_retries_do_not_inflate_turns(self):
        timing = clock()
        now = 0
        limits = StepLimits(["m"], 1, 1, [])

        async def sleep(delay):
            nonlocal now
            now += delay

        async def request(_):
            record_api(100, status=429, throttle_ms=500)
            record_api(400, status=200)
            await sleep(1)

        call = limits.bind(lambda *a, **kw: request, dict(model="m", seed=1, bundle=2))("A", "prompt", {})
        with patch("swarmorg.client.time", SimpleNamespace(monotonic=lambda: now)), \
                patch("swarmorg.pilot_timing.monotonic_ns", lambda: now * 10**9), patch.object(asyncio, "sleep", sleep):
            for i in (1, 2):
                with timing.step("A", i):
                    await call([])
        report = timing.report({"A": 2})
        api = report["api"]
        self.assertEqual(api["rpm_ms"]["p90"], 59000)
        self.assertEqual(api["admission_ms"]["p90"], 59000)
        self.assertEqual(api["step_ms"]["p90"], 60000)
        self.assertEqual(api["adapter_ms"]["p90"], 1000)
        self.assertEqual(api["request_ms"]["p90"], 400)
        self.assertEqual((api["steps"], api["reported_attempts"], api["http_429"], api["throttle_ms"]), (2,4,2,1000))
        self.assertIn("provider_throttling", report["review"])
        self.assertIn("api_admission", report["review"])

    async def test_inflight_and_cancellation_are_attributed_to_the_right_gate(self):
        for model in ("a", "b"):
            timing = clock()
            watch = AdmissionWatch()
            limits = StepLimits(["a", "b"], 1, 0, ["a=1"])
            started = asyncio.Event()
            now = 0

            async def hanging(_):
                started.set()
                await asyncio.Event().wait()

            async def send(m, actor):
                bound = limits.bind(lambda *a, **kw: hanging, dict(model=m, seed=1, bundle=2))
                with timing.step(actor, 1):
                    await bound(actor, "prompt", {})([])

            with watch.track(), patch("swarmorg.pilot_timing.monotonic_ns", lambda: now):
                first = asyncio.create_task(send("a", "A"))
                await asyncio.wait_for(started.wait(), 2)
                second = asyncio.create_task(send(model, "B"))
                await asyncio.sleep(0)
                self.assertEqual(watch.waiters, 1)
                now = 4000000000
                second.cancel()
                await asyncio.gather(second, return_exceptions=True)
                self.assertEqual((watch.waiters, watch.last_exit), (0, 4.0))
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
            row, = [r for r in timing.steps if r["actor"] == "B"]
            self.assertEqual(row["model_slot_ms"], 4000 if model == "a" else 0)
            self.assertEqual(row["shared_slot_ms"], 4000 if model == "b" else 0)
            self.assertEqual(row["admission_ms"], 4000)
            self.assertEqual(timing.report({})["api"]["unfinished"], 2)

    async def test_provider_coverage_isolated_by_step_and_unknown_when_missing(self):
        a, b = clock(), clock()

        async def send(t, status):
            with t.step("A", 1):
                await asyncio.sleep(0)
                if status:
                    record_api(22, status=status)

        await asyncio.gather(send(a, 429), send(b, None))
        self.assertEqual(a.report({})["api"]["http_429"], 1)
        unobserved = b.report({})
        self.assertIsNone(unobserved["api"]["http_429"])
        self.assertIsNone(unobserved["api"]["request_ms"]["p90"])
        self.assertIn("provider_coverage_unknown", unobserved["review"])
        with b.step("A", 2):
            for duration in (-1, float("inf"), True):
                with self.assertRaises(ValueError):
                    record_api(duration, status=200)
            record_api(1, status=200)
        self.assertIn("provider_coverage_unknown", b.report({})["review"])

    def test_retried_transport_fault_keeps_coverage_and_aggregates_optional_usage(self):
        retried, failed = clock(), clock()
        with retried.step("A", 1):
            record_api(45, status=None)
            record_api(120, status=200, prompt_tokens=1000, completion_tokens=200,
                       cached_tokens=800, cache_write_tokens=100, cost_usd=0.015)
            self.assertEqual(current_usage(), {
                "prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200,
                "prompt_tokens_details": {"cached_tokens": 800, "cache_write_tokens": 100},
                "cost": 0.015,
            })
            for bad in ({"prompt_tokens": -1}, {"prompt_tokens": True}, {"cached_tokens": 1200, "prompt_tokens": 1000},
                        {"cost_usd": -0.1}, {"cost_usd": float("nan")}):
                with self.assertRaises(ValueError):
                    record_api(10, status=200, **bad)
        rep = retried.report({"A": 1})
        self.assertNotIn("provider_coverage_unknown", rep["review"])
        self.assertEqual(rep["api"]["transport_errors"], 1)
        with failed.step("A", 1):
            record_api(45, status=None)
        self.assertIn("provider_coverage_unknown", failed.report({"A": 1})["review"])

    def test_job_phases_wait_overlap_pending_cap_and_late_feedback(self):
        t = clock()
        def event(jid, phase, ms, **extra):
            t.grade(dict(job_id=jid, phase=phase, elapsed_ms=ms, **extra))
        event("j1", "queued", 10, actor="A", project="p")
        event("j2", "queued", 20, actor="B", project="x")
        event("j2", "started", 21)
        event("j2", "computed", 25)
        event("j2", "delivered", 5025)
        event("j1", "started", 13010)
        event("j1", "computed", 15010)
        event("j1", "delivered", 20010)
        t.tool("A", 2, "wait", {"job_id": "j1"}, {}, 10*10**6, 20010*10**6)
        t.tool("B", 3, "submit_evaluation", {}, {"error": "Pending job limit reached"}, 0, 1000)
        t.tool("B", 3, "wait", {}, {}, 0, 900*10**6)
        event("j3", "queued", 20100, actor="A", project="p")
        event("j3", "cancelled", 25100)
        report = t.report({"A": 3, "B": 3})
        lane = report["grading"]["program"]
        self.assertEqual(lane["queue_ms"], dict(n=1, median=13000, p90=13000))
        self.assertEqual(lane["compute_ms"]["median"], 2000)
        self.assertEqual(lane["delivery_delay_ms"]["median"], 5000)
        self.assertEqual(lane["cancelled_in_queue_ms"]["p90"], 5000)
        self.assertEqual(lane["actionable"], 1)
        self.assertEqual(report["grading"]["exact"]["actionable"], 0)
        self.assertEqual(report["by_project"]["x"]["queue_ms"]["p90"], 1)
        self.assertEqual(report["wait_tool_ms"], 20900)
        self.assertEqual(report["job_wait_ms"], 20000)
        self.assertEqual(report["job_wait_in_queue_ms"], 13000)
        self.assertEqual(report["pending_rejections"], 1)
        self.assertTrue({"pending_limit", "grader_queue", "unfinished"}.issubset(report["review"]))

    def test_timing_observer_leaves_the_journal_intact(self):
        t = clock()
        with patch("swarmorg.progress.time", SimpleNamespace(monotonic=lambda: 0.4)):
            stream = io.BytesIO()
            log = ProgressLog(stream,"portfolio",0,objective={"projects": {}},timing=t)
            log.event("queued", job_id="j1", project="p", actor="A", text="private")
            log.event("notice", actor="A", turn=1)
            log.event("cancelled", job_id="j1")
        self.assertNotIn("text", t.jobs["j1"])
        self.assertEqual(t.report({})["grading"]["program"]["cancelled"], 1)
        self.assertEqual(json.loads(stream.getvalue().splitlines()[1])["text"], "private")
