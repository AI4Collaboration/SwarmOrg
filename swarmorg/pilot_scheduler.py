"""Admission for external agents. Limits are local to one pilot process."""
import argparse
import asyncio
from collections import Counter, deque
from contextlib import AsyncExitStack
from functools import partial
import os
import re

from swarmorg import run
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


def stage_capacity(cells, configs, budget, pool, max_active_members=None):
    """Find the largest --max-population prefix that fits without changing any team."""
    sizes = {}
    for cell in cells:
        n = cell["population"]
        cfg = configs[cell["id"]]
        total = run.cohort_memory_mb(cfg, n, budget)
        if n in sizes and total <= sizes[n]["required_mib"]:
            continue
        workspace = run.compute_container_memory_mb(cfg, n, budget_mb=budget)
        fits = total <= pool and (max_active_members is None or n <= max_active_members)
        sizes[n] = dict(required_mib=total, workspace_mib=workspace, grading_mib=total - workspace,
                        graders=cell["graders"], fits=fits)
    stage = None
    for n in sorted(sizes):
        if not sizes[n]["fits"]:
            break
        stage = n
    return dict(by_population=dict(sorted(sizes.items())), largest_fitting_stage=stage,
                required_mib=max(r["required_mib"] for r in sizes.values()))


class StepLimits:
    """One rolling window per model plus a shared window across all active teams."""

    @staticmethod
    def validate_overrides(models, max_inflight, rpm, overrides):
        if type(max_inflight) is not int or max_inflight < 1 or type(rpm) is not int or rpm < 0:
            raise ValueError("Expected positive inflight limits and nonnegative integer RPM/TPM limits")
        settings = {}
        for value in overrides:
            name, _, limits = value.partition("=")
            match = re.fullmatch(r"([1-9][0-9]*)(?:,([1-9][0-9]*))?", limits)
            if not match or name not in models or name in settings:
                raise ValueError("Use --model-limit MODEL=INFLIGHT[,RPM] once per registered model")
            settings[name] = int(match[1]), int(match[2] or 0)
        return settings

    def __init__(self, models, max_inflight, rpm, overrides, *, client_limit=None):
        from swarmorg.client import RequestWindow, RunBudget

        settings = self.validate_overrides(models, max_inflight, rpm, overrides)
        self.shared = RequestWindow(max_inflight=max_inflight, rpm_limit=rpm)
        self.budget = RunBudget(gateway=self.shared)
        self.local = {}
        for name in models:
            ceiling, rate = settings.get(name, (max_inflight, 0))
            if client_limit is not None:
                ceiling = min(ceiling, max_inflight, client_limit)
            self.local[name] = RequestWindow(max_inflight=ceiling, rpm_limit=rate)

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
    """Rotate between models. Auto can fill free capacity behind a blocked team."""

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
        self.auto = parallel is None
        self.serial = parallel == 1
        if self.auto:
            min_cost = min(self.cost.values(), default=self.pool)
            cpu_slots = os.cpu_count() or 1
            mem_slots = max(1, self.pool // max(1, min_cost))
            parallel = min(len(cells), cpu_slots, mem_slots)
        self.parallel = parallel
        # Equal-duration waves can miss overlapping large teams. Provision enough
        # slots for any overlap, without allocating connections ahead of demand.
        self.member_ceiling = self._max_members(cells)
        self.auto_inflight = max(128, self.member_ceiling)
        for cell in cells:
            key = None if self.serial else cell["model"]
            self.queues.setdefault(key, deque()).append(cell)

    def _max_members(self, cells):
        """Minimum memory for each reachable (team count, member count)."""
        slots = min(self.parallel, len(cells), self.pool // max(1, min(self.cost.values())))
        costs = [{0: 0}] + [{} for _ in range(slots)]
        for i, cell in enumerate(cells):
            for count in range(min(slots, i + 1), 0, -1):
                for members, mib in costs[count - 1].items():
                    size = members + cell["population"]
                    if self.max_active_members is not None and size > self.max_active_members:
                        continue
                    total = mib + self.cost[cell["id"]]
                    if total < costs[count].get(size, self.pool + 1):
                        costs[count][size] = total
        return max(size for row in costs for size in row)

    def retry(self, cell):
        key = None if self.serial else cell["model"]
        self.queues.setdefault(key, deque()).appendleft(cell)

    def take(self, active, delay):
        if len(active) >= self.parallel:
            return None, None
        free = self.pool - sum(self.cost[c["id"]] for c in active)
        free_members = (None if self.max_active_members is None
                        else self.max_active_members - sum(c["population"] for c in active))
        counts = Counter(c["model"] for c in active)
        wake = None
        for key in sorted(self.queues, key=lambda k: counts[k]):
            queue = self.queues[key]
            choices = queue if self.auto else (queue[0],)
            index = next((i for i, c in enumerate(choices)
                          if self.cost[c["id"]] <= free
                          and (free_members is None or c["population"] <= free_members)), None)
            if index is None:
                continue
            cell = queue[index]
            if wait := delay(cell["model"]):
                wake = min(wake, wait) if wake is not None else wait
                continue
            self.queues.pop(key)
            del queue[index]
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
    """A worker may return a retry delay. Cooling teams occupy no host resources."""
    active = {}
    cooling = {}
    try:
        while queue.queues or active or cooling:
            wake = None
            # An explicitly serial run preserves the full schedule, including retries.
            while not (cooling and queue.serial):
                cell, wake = queue.take(active.values(), delay)
                if cell is None:
                    break
                active[asyncio.create_task(worker(cell))] = cell
            if not active and not cooling:
                await asyncio.sleep(wake)
                continue
            done, _ = await asyncio.wait(active.keys() | cooling.keys(), timeout=wake,
                                         return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if task in cooling:
                    task.result()
                    queue.retry(cooling.pop(task))
                else:
                    cell = active.pop(task)
                    if (pause := task.result()) is not None:
                        cooling[asyncio.create_task(asyncio.sleep(pause))] = cell
    except asyncio.CancelledError:
        for task in active:
            task.cancel()
        raise
    finally:
        for task in cooling:
            task.cancel()
        await asyncio.gather(*active, *cooling, return_exceptions=True)
