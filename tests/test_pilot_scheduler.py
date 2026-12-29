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
    def test_stage_capacity_reserves_graders_and_only_suggests_complete_prefixes(self):
        from swarmorg.portfolio_pilot import _build, DEFAULT

        plan, configs = _build(DEFAULT)
        capacity = scheduler.stage_capacity(plan["cells"], configs, 31530, 31530)
        self.assertEqual(capacity["largest_fitting_stage"], 16)
        self.assertEqual(capacity["by_population"][64], dict(required_mib=36864, workspace_mib=4096,
                                                             grading_mib=32768, graders=8, fits=False))
        for pool, members, expected in [(49152, None, 64), (49152, 12, 8), (9000, None, None)]:
            cap = scheduler.stage_capacity(plan["cells"], configs, 49152, pool, members)
            self.assertEqual(cap["largest_fitting_stage"], expected)

    def test_auto_fills_gaps_and_sizes_steps_for_uneven_completion(self):
        cells = [dict(model="terra", population=n, bundle=1, graders=2, id=str(i))
                 for i, n in enumerate((128, 64, 128, 8))]
        sizes = dict(budget_mb=32*1024, per_cohort_mb={8: 8*1024, 64: 12*1024, 128: 16*1024})
        with patch.object(scheduler.run, "_memory_plan", return_value=sizes), \
                patch.object(scheduler.os, "cpu_count", return_value=2):
            host = scheduler.TeamQueue(cells, {c["id"]: {} for c in cells})
            capped = scheduler.TeamQueue(cells, {c["id"]: {} for c in cells}, max_active_members=136)
        self.assertEqual(host.forecast()["peak_members"], 192)
        # If the 64 finishes first, two 128s overlap. The wave forecast misses this.
        self.assertEqual(host.auto_inflight, 256)
        a, _ = host.take([], no_delay)
        b, _ = host.take([a], no_delay)
        c, _ = host.take([a], no_delay)
        self.assertEqual([x["id"] for x in (a, b, c)], ["0", "1", "2"])
        self.assertEqual(capped.auto_inflight, 136)
        d, _ = capped.take([], no_delay)
        e, _ = capped.take([d], no_delay)
        self.assertEqual([d["population"], e["population"]], [128, 8])
        self.assertEqual(capped.take([d, e], no_delay), (None, None))
        self.assertEqual(capped.take([], no_delay)[0]["id"], "1")

    async def test_retry_releases_memory_and_reenters_only_after_cooldown(self):
        # Either team fits alone. A sleeping retry used to reserve the whole pool.
        host = queue(parallel=2, memory_gib=16)
        entered, cooled = asyncio.Event(), asyncio.Event()
        started = []

        async def pause(seconds):
            self.assertEqual(seconds, 125)
            await entered.wait()
            cooled.set()

        async def worker(cell):
            name = cell["id"]
            started.append(name)
            if len(started) == 1:
                return 125
            if len(started) == 2:
                self.assertEqual(name, "b-8")
                entered.set()
                await cooled.wait()
            if name == "a-8":
                self.assertTrue(cooled.is_set())

        with patch.object(asyncio, "sleep", pause):
            await asyncio.wait_for(scheduler.dispatch(host, worker, no_delay), 2)
        self.assertCountEqual(started, [*host.cost, "a-8"])

    def test_single_auto_slot_can_run_a_ready_model_during_a_route_cooldown(self):
        host = queue(parallel=None, memory_gib=16)
        self.assertEqual(host.parallel, 1)
        ready, _ = host.take([], lambda model: 30 if model == "a" else 0)
        self.assertEqual(ready["id"], "b-8")

    async def test_explicit_serial_retry_preserves_schedule(self):
        host = queue(parallel=1)
        started = []

        async def worker(cell):
            started.append(cell["id"])
            return 0 if len(started) == 1 else None

        await asyncio.wait_for(scheduler.dispatch(host, worker, no_delay), 2)
        self.assertEqual(started, ["a-8", "a-8", "a-128", "b-8", "b-128", "c-8", "c-128"])

    def test_budget_uses_the_whole_team_including_grading_with_no_change_to_sandbox(self):
        small = queue(parallel=6, memory_gib=20)
        self.assertEqual(small.member_ceiling, 128)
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
    def test_large_auto_pools_follow_demand_and_keep_explicit_lower_limits(self):
        limits = scheduler.StepLimits(["terra"], 512, 0, [], client_limit=512)
        self.assertEqual(limits.local["terra"].ceiling, 512)
        for configured, cap, expected in ((128, 256, 128), (256, 32, 32), (768, 768, 512)):
            limits = scheduler.StepLimits(["terra"], 512, 0, [f"terra={configured},90"], client_limit=cap)
            self.assertEqual(limits.settings("terra"),
                             dict(max_inflight=512, rpm=0, model_max_inflight=expected, model_rpm=90))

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
