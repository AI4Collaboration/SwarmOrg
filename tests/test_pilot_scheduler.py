"""No inference. Advance quota clocks explicitly and synchronize workers with events."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from swarmorg import pilot_scheduler as scheduler


def queue(parallel=2, memory_gib=None, max_active_members=None):
    cells = [dict(model=m, population=n, bundle=1, graders=2, id=f"{m}-{n}") for m in "abc" for n in [8, 128]]
    sizes = dict(budget_mb=48*1024, per_cohort_mb={8: 10*1024, 128: 16*1024})
    with patch.object(scheduler.run, "_memory_plan", return_value=sizes):
        return scheduler.TeamQueue(cells, {c["id"]: {} for c in cells},
                                   parallel=parallel, memory_gib=memory_gib,
                                   max_active_members=max_active_members)


def no_delay(model):
    return 0


class TeamTests(unittest.IsolatedAsyncioTestCase):
    def test_budget_uses_the_whole_team_including_grading_with_no_change_to_sandbox(self):
        small = queue(parallel=6, memory_gib=20)
        self.assertEqual(small.sandbox_budget, 48*1024)
        self.assertEqual(small.forecast(), dict(parallel=6, pool_mib=20*1024, peak_teams=2, peak_members=128,
                                               peak_reserved_mib=20*1024, equal_duration_waves=5))
        self.assertEqual(queue(parallel=1).forecast()["equal_duration_waves"], 6)
        self.assertEqual(queue(parallel=6, memory_gib=100).forecast()["pool_mib"], 48*1024)
        with self.assertRaisesRegex(ValueError, "16384 MiB"):
            queue(memory_gib=15)
        capped = queue(parallel=6, max_active_members=136)
        self.assertLessEqual(capped.forecast()["peak_members"], 136)
        with self.assertRaisesRegex(ValueError, "max-active-members"):
            queue(parallel=6, max_active_members=64)

    async def test_replenishes_without_batch_barrier_or_exceeding_memory(self):
        release = asyncio.Event()
        active = set()
        started = []
        host = queue(parallel=2, memory_gib=25)

        async def run(cell):
            name = cell["id"]
            active.add(name)
            started.append(name)
            self.assertLessEqual(len(active), 2)
            self.assertLessEqual(sum(host.cost[k] for k in active), host.pool)
            if name == "a-8":
                await release.wait()
            if name == "c-8":
                self.assertEqual(active, {"a-8", "c-8"})
                release.set()
            active.remove(name)

        await asyncio.wait_for(scheduler.dispatch(host, run, no_delay), 3)
        self.assertEqual(started[:3], ["a-8", "b-8", "c-8"])
        self.assertCountEqual(started, host.cost.keys())

    async def test_delay_does_not_start_a_team_clock_or_block_other_models(self):
        host = queue()
        started = []

        async def run(cell):
            started.append(cell["id"])

        wait = {"a": 40}

        async def advance(seconds):
            self.assertEqual(seconds, 40)
            self.assertEqual(len(started), 4)
            wait.clear()

        with patch.object(asyncio, "sleep", advance):
            await scheduler.dispatch(host, run, lambda m: wait.get(m, 0))
        self.assertEqual(started[-2:], ["a-8", "a-128"])

    async def test_failure_drains_sibling_without_admitting_more_teams(self):
        ready = asyncio.Event()
        started = []
        complete = []

        async def run(cell):
            started.append(cell["id"])
            if cell["model"] == "a":
                await ready.wait()
                raise ValueError("partial attempt")
            ready.set()
            for _ in range(5):
                await asyncio.sleep(0)
            complete.append(cell["id"])

        with self.assertRaisesRegex(ValueError, "partial attempt"):
            await asyncio.wait_for(scheduler.dispatch(queue(), run, no_delay), 3)
        self.assertEqual(started, ["a-8", "b-8"])
        self.assertEqual(complete, ["b-8"])

    async def test_operator_cancellation_waits_for_both_cleanups(self):
        started = []
        closed = []
        two = asyncio.Event()

        async def run(cell):
            started.append(cell["id"])
            if len(started) == 2:
                two.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                closed.append(cell["id"])

        task = asyncio.create_task(scheduler.dispatch(queue(), run, no_delay))
        await asyncio.wait_for(two.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertCountEqual(closed, ["a-8", "b-8"])


def bind(limits, model, step):
    return limits.bind(lambda *a, **kw: step, dict(model=model, seed=1, bundle=1))("A", "task", {})


class StepTests(unittest.IsolatedAsyncioTestCase):
    async def test_rolling_limit_is_shared_across_teams_and_model_limit_is_independent(self):
        limits = scheduler.StepLimits(["a", "b"], 8, 3, ["a=2,1"])
        now = 0
        starts = []

        async def step(label):
            starts.append((label, now))

        async def advance(seconds):
            nonlocal now
            self.assertGreater(seconds, 0)
            now += seconds

        with patch("swarmorg.client.time", SimpleNamespace(monotonic=lambda: now)), patch.object(asyncio, "sleep", advance):
            await bind(limits, "a", step)("a1")
            now = 10
            self.assertEqual(limits.delay("a"), 50)
            self.assertEqual(limits.delay("b"), 0)
            for label in ("b1", "b2", "b3", "a2"):
                await bind(limits, label[0], step)(label)
        self.assertEqual(starts, [("a1", 0), ("b1", 10), ("b2", 10), ("b3", 60), ("a2", 70)])

    async def test_last_rpm_slot_is_rechecked_after_waiting_for_shared_concurrency(self):
        limits = scheduler.StepLimits(["a", "b"], 1, 2, [])
        now = 0
        starts = []

        async def step(label):
            starts.append((label, now))
            if label == 1:
                await yield_loop(0)

        yield_loop = asyncio.sleep

        async def advance(seconds):
            nonlocal now
            now += seconds

        with patch("swarmorg.client.time", SimpleNamespace(monotonic=lambda: now)), patch.object(asyncio, "sleep", advance):
            await asyncio.gather(*(bind(limits, m, step)(i) for i, m in enumerate("abb", 1)))
        self.assertEqual(starts, [(1, 0), (2, 0), (3, 60)])

    async def test_failed_and_cancelled_steps_release_slots_but_retain_charges(self):
        limits = scheduler.StepLimits(["m"], 1, 3, ["m=1,3"])
        ready = asyncio.Event()

        async def step(action):
            if action == "raise":
                raise RuntimeError("error")
            if action == "wait":
                ready.set()
                await asyncio.Event().wait()
            return action

        call = bind(limits, "m", step)
        with self.assertRaisesRegex(RuntimeError, "error"):
            await call("raise")
        task = asyncio.create_task(call("wait"))
        await asyncio.wait_for(ready.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await asyncio.wait_for(call("ok"), 3), "ok")
        for w in (limits.local["m"], limits.shared):
            self.assertEqual(w.stats["inflight"], 0)
            self.assertGreater(w.delay(0), 0)
