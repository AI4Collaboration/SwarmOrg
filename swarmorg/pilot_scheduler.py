"""Admission for external agents. Limits are local to one pilot process."""
import argparse
import asyncio
from collections import Counter, deque
from contextlib import AsyncExitStack
from functools import partial
import os
import re

from swarmorg import run
from swarmorg.client import RequestWindow
from swarmorg.pilot_timing import waiting


def positive(value):
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise argparse.ArgumentTypeError("expected a positive integer")
    return int(value)


def parallel_option(value):
    if isinstance(value, str) and value.strip().lower() == "auto":
        return None
    return positive(value)


def host_options(parser):
    parser.add_argument("--parallel", type=parallel_option, default=None,
                        help="Maximum simultaneous teams (default: auto from host CPUs and RAM)")
    parser.add_argument("--memory-gib", type=positive, help="Lower the shared sandbox and grading memory ceiling")
    parser.add_argument("--max-active-members", type=positive,
                        help="Maximum simultaneous active participants across running teams")
    parser.add_argument("--max-population", type=positive,
                        help="Highest team size to probe, execute or require in --check")


class StepLimits:
    """One rolling window per model plus a shared window across all active teams."""

    def __init__(self, models, max_inflight, rpm, overrides):
        self.shared = RequestWindow(max_inflight=max_inflight, rpm_limit=rpm)
        self.local = {}
        for value in overrides:
            name, _, limits = value.partition("=")
            match = re.fullmatch(r"([1-9][0-9]*)(?:,([1-9][0-9]*))?", limits)
            if not match or name not in models or name in self.local:
                raise ValueError("Use --model-limit MODEL=INFLIGHT[,RPM] once per registered model")
            self.local[name] = RequestWindow(max_inflight=int(match[1]), rpm_limit=int(match[2] or 0))
        for name in models:
            if name not in self.local:
                self.local[name] = RequestWindow(max_inflight=max_inflight)

    def settings(self, model):
        local = self.local[model]
        return dict(max_inflight=self.shared.ceiling, rpm=self.shared.rpm_limit,
                    model_max_inflight=local.ceiling, model_rpm=local.rpm_limit)

    def delay(self, model):
        return max(self.shared.delay(0), self.local[model].delay(0))

    def bind(self, factory, cell):
        def make(member, prompt, tools, *, model, seed, bundle):
            step = factory(member, prompt, tools, model=model, seed=seed, bundle=bundle)

            async def limited(results):
                local = self.local[model]
                async with AsyncExitStack() as model_slot:
                    with waiting("model_slot_ms"):
                        await model_slot.enter_async_context(local)
                    while True:
                        if delay := self.delay(model):
                            with waiting("rpm_ms"):
                                await asyncio.sleep(delay)
                            continue
                        async with AsyncExitStack() as shared_slot:
                            with waiting("shared_slot_ms"):
                                await shared_slot.enter_async_context(self.shared)
                            # Another waiter may have used the last RPM slot.
                            # Check and charge both windows without yielding.
                            if self.delay(model):
                                continue
                            local.start(0)
                            self.shared.start(0)
                            try:
                                return await step(results)
                            finally:
                                self.shared.finish(0)
                                local.finish(0)

            return limited

        return partial(make, model=cell["model"], seed=cell["seed"], bundle=cell["bundle"])


class TeamQueue:
    """Rotate between models. Preserve each model's registered order and the serial schedule."""

    def __init__(self, cells, configs, *, parallel=None, memory_gib=None, max_active_members=None):
        cells = list(cells)
        self.max_active_members = max_active_members
        self.queues = {}
        self.cost = {}
        if max_active_members is not None:
            widest = max((c["population"] for c in cells), default=0)
            if widest > max_active_members:
                raise ValueError(f"N={widest} exceeds --max-active-members {max_active_members}")
        # Within one bundle, evaluation workers can scale with N. Size the actual
        # registration for each capacity before admitting any team.
        # A queue is one admission decision. Snapshot the Docker/cgroup ceiling
        # once per host fraction while sizing every grader allocation separately.
        budgets = {}
        groups = {}
        for c in cells:
            groups.setdefault((c["bundle"], c["graders"]), []).append(c)
        for block in sorted(groups.values(), key=lambda rows: -max(c["population"] for c in rows)):
            cfg = configs[block[0]["id"]]
            fraction = cfg.get("sandbox", {}).get("host_memory_fraction")
            memory = run._memory_plan(cfg, [c["population"] for c in block], docker=True,
                                      budget_mb=budgets.get(fraction))
            budgets[fraction] = memory["budget_mb"]
            for c in block:
                self.cost[c["id"]] = memory["per_cohort_mb"][c["population"]]
        # A lower pool ceiling must never shrink an individual team's allocation.
        self.sandbox_budget = min(budgets.values())
        self.pool = min(self.sandbox_budget, memory_gib * 1024) if memory_gib else self.sandbox_budget
        largest = max(self.cost, key=self.cost.get)
        if self.cost[largest] > self.pool:
            raise ValueError(f"{largest} needs {self.cost[largest]} MiB, above the {self.pool} MiB pool")
        if parallel is None:
            min_cost = min(self.cost.values(), default=self.pool)
            cpu_slots = max(1, (os.cpu_count() or 4) // 2)
            mem_slots = max(1, self.pool // max(1, min_cost))
            parallel = min(len(cells) or 1, 16, max(1, min(cpu_slots, mem_slots)))
        self.parallel = parallel
        for cell in cells:
            key = cell["model"] if self.parallel > 1 else None
            self.queues.setdefault(key, deque()).append(cell)

    def take(self, active, delay):
        if len(active) >= self.parallel:
            return None, None
        free = self.pool - sum(self.cost[c["id"]] for c in active)
        free_members = (None if self.max_active_members is None
                        else self.max_active_members - sum(c["population"] for c in active))
        counts = Counter(c["model"] for c in active)
        wake = None
        for key in sorted(self.queues, key=lambda k: counts[k]):
            cell = self.queues[key][0]
            if self.cost[cell["id"]] > free:
                continue
            if free_members is not None and cell["population"] > free_members:
                continue
            if wait := delay(cell["model"]):
                wake = min(wake, wait) if wake is not None else wait
                continue
            queue = self.queues.pop(key)
            queue.popleft()
            if queue:
                self.queues[key] = queue
            return cell, None
        return None, wake

    def forecast(self):
        """Forecast waves and peak active members without permanently draining the queue."""
        saved = {k: deque(v) for k, v in self.queues.items()}
        waves = peak = members = reserved = 0
        try:
            while self.queues:
                batch = []
                while True:
                    cell, _ = self.take(batch, lambda model: 0)
                    if cell is None:
                        break
                    batch.append(cell)
                waves += 1
                peak = max(peak, len(batch))
                members = max(members, sum(c["population"] for c in batch))
                reserved = max(reserved, sum(self.cost[c["id"]] for c in batch))
        finally:
            self.queues = saved
        return dict(parallel=self.parallel, pool_mib=self.pool, peak_teams=peak, peak_members=members,
                    peak_reserved_mib=reserved, equal_duration_waves=waves)


async def dispatch(queue, worker, delay):
    """Refill on completion. A failed attempt stops admission and lets active siblings finish."""
    active = {}
    try:
        while queue.queues or active:
            while True:
                cell, wake = queue.take(active.values(), delay)
                if cell is None:
                    break
                active[asyncio.create_task(worker(cell))] = cell
            if not active:
                await asyncio.sleep(wake)
                continue
            done, _ = await asyncio.wait(active, timeout=wake, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                active.pop(task)
                task.result()
    except asyncio.CancelledError:
        for task in active:
            task.cancel()
        raise
    finally:
        await asyncio.gather(*active, return_exceptions=True)
