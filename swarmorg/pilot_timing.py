"""Operator-only clocks for size comparisons. Never included in prompts or tool replies."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from math import ceil, isfinite
from statistics import median
from time import monotonic_ns

from swarmorg.portfolio import population_role, separate_check


def summary(values):
    xs = sorted(values)
    return {"n": len(xs), "median": median(xs) if xs else None,
            "p90": xs[ceil(.9 * len(xs)) - 1] if xs else None}


_current = ContextVar("swarmorg_step", default=None)
_admission = ContextVar("swarmorg_admission", default=None)
_heartbeat = ContextVar("swarmorg_heartbeat", default=None)
_WAITS = ("model_slot_ms", "shared_slot_ms", "rpm_ms", "tpm_ms", "retry_ms")


def heartbeat() -> None:
    """Keep the cohort idle watchdog alive while an external adapter receives streamed tokens."""
    if (cb := _heartbeat.get()) is not None:
        cb()


def record_admission(model, shared):
    """Sample process-wide concurrency at each send observed by this step."""
    row = _current.get()
    if row is None:
        return
    for name, window in (("model", model), ("shared", shared)):
        peak, floor = f"peak_{name}_inflight", f"min_{name}_limit"
        row[peak] = max(row.get(peak, 0), window.stats["inflight"])
        row[floor] = min(row.get(floor, window.limit), window.limit)


def record_api(request_ms, *, status, throttle_ms=0, prompt_tokens=None, completion_tokens=None,
               reasoning_tokens=None, cached_tokens=None, cache_write_tokens=None, total_tokens=None, cost_usd=None,
               requested_tier=None, service_tier=None, cancelled=False):
    """Optional adapter hook. Report one actual HTTP attempt, its backoff in ms, and optional usage."""
    step = _current.get()
    if step is None:
        return
    if (any(type(x) not in (int, float) or not isfinite(x) or x < 0 for x in (request_ms, throttle_ms))
            or status is not None and (type(status) is not int or not 100 <= status <= 599)):
        raise ValueError("Expected nonnegative finite timings and an HTTP status or None")
    if cost_usd is not None and (type(cost_usd) not in (int, float) or not isfinite(cost_usd) or cost_usd < 0):
        raise ValueError("Expected nonnegative finite cost_usd")
    tokens = dict(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                  reasoning_tokens=reasoning_tokens, cached_tokens=cached_tokens,
                  cache_write_tokens=cache_write_tokens, total_tokens=total_tokens)
    for name, value in tokens.items():
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"Expected nonnegative integer {name}")
    if prompt_tokens is not None:
        if cached_tokens is not None and cached_tokens > prompt_tokens:
            raise ValueError("cached_tokens cannot exceed prompt_tokens")
        if cache_write_tokens is not None and cache_write_tokens > prompt_tokens:
            raise ValueError("cache_write_tokens cannot exceed prompt_tokens")
    if completion_tokens is not None and reasoning_tokens is not None and reasoning_tokens > completion_tokens:
        raise ValueError("reasoning_tokens cannot exceed completion_tokens")
    attempt = dict(request_ms=request_ms, status=status, throttle_ms=throttle_ms)
    if cancelled:
        attempt["cancelled"] = True
    if requested_tier:
        attempt["requested_tier"] = requested_tier
    if isinstance(service_tier, str) and service_tier:
        attempt["service_tier"] = service_tier
    for name, value in tokens.items():
        if value is not None:
            attempt[name] = value
    if cost_usd is not None:
        attempt["cost_usd"] = float(cost_usd)
    step["attempts"].append(attempt)


def current_usage() -> dict | None:
    """Aggregate optional token and spend fields reported during the active step."""
    step = _current.get()
    if step is None or not step["attempts"]:
        return None
    atts = step["attempts"]
    token_keys = ("prompt_tokens", "completion_tokens", "reasoning_tokens",
                  "total_tokens", "cached_tokens", "cache_write_tokens")
    metered = [a for a in atts if any(k in a for k in token_keys)]
    usage = {}
    if metered:
        if all("prompt_tokens" in a for a in metered):
            usage["prompt_tokens"] = sum(a["prompt_tokens"] for a in metered)
        if all("completion_tokens" in a for a in metered):
            usage["completion_tokens"] = sum(a["completion_tokens"] for a in metered)
        if all("total_tokens" in a for a in metered):
            usage["total_tokens"] = sum(a["total_tokens"] for a in metered)
        elif "prompt_tokens" in usage and "completion_tokens" in usage:
            usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        details = {}
        for key in ("cached_tokens", "cache_write_tokens"):
            if all(key in a for a in metered):
                details[key] = sum(a[key] for a in metered)
        if details:
            usage["prompt_tokens_details"] = details
        if any("reasoning_tokens" in a for a in metered):
            usage["completion_tokens_details"] = {
                "reasoning_tokens": sum(a.get("reasoning_tokens", 0) for a in metered),
            }
    responded = [a for a in atts if a["status"] is not None]
    if any("cost_usd" in a for a in atts) and responded and all("cost_usd" in a for a in responded):
        usage["cost"] = sum(a.get("cost_usd", 0.0) for a in atts)
    return usage or None


@contextmanager
def step_scope(on_stream_output=None):
    """Ensure `record_api`, `current_usage`, and stream heartbeats work in `_Adapter`."""
    hb_tok = _heartbeat.set(on_stream_output) if on_stream_output is not None else None
    step_tok = _current.set({"attempts": []}) if _current.get() is None else None
    try:
        yield
    finally:
        if step_tok is not None:
            _current.reset(step_tok)
        if hb_tok is not None:
            _heartbeat.reset(hb_tok)


class AdmissionWatch:
    """One cohort's live waits, independent of whether step telemetry is enabled."""

    def __init__(self):
        self.waiters = 0
        self.last_exit = 0.0

    @contextmanager
    def track(self):
        token = _admission.set(self)
        try:
            yield
        finally:
            _admission.reset(token)


@contextmanager
def waiting(key):
    """Charge only the actual time spent at one admission gate, including cancellation."""
    row = _current.get()
    watch = _admission.get()
    if watch is not None:
        watch.waiters += 1
    start = monotonic_ns()
    try:
        yield
    finally:
        end = monotonic_ns()
        if watch is not None:
            watch.waiters -= 1
            watch.last_exit = end / 1e9
        if row is not None and key in row:
            row[key] += (end - start) / 1e6


def _grades(rows):
    delivered = [r for r in rows if "delivered" in r]
    return dict(jobs=len(rows), cancelled=len(rows) - len(delivered),
                queue_ms=summary(j["started"] - j["queued"] for j in rows if "started" in j),
                cancelled_in_queue_ms=summary(j["cancelled"] - j["queued"] for j in rows if "started" not in j),
                compute_ms=summary(j["computed"] - j["started"] for j in rows if "computed" in j),
                delivery_delay_ms=summary(j["delivered"] - j["computed"] for j in delivered),
                total_ms=summary(j["delivered"] - j["queued"] for j in delivered),
                delivered=len(delivered), actionable=sum(j["actionable"] for j in delivered))


class PilotTiming:
    def __init__(self, objective):
        self.exact = {t for t, p in objective.get("projects", {}).items() if separate_check(p)}
        self.has_programs = any(t not in self.exact for t in objective.get("projects", {}))
        self.steps = []
        self.jobs = {}
        self.inbox = defaultdict(list)
        self.wait_ms = self.targeted_ms = self.blocked_ms = 0
        self.submits = self.rejected = 0

    @contextmanager
    def step(self, actor, turn):
        row = dict.fromkeys(_WAITS, 0.0)
        row.update(actor=actor, turn=turn, attempts=[], completed=False)
        token = _current.set(row)
        start = monotonic_ns()
        try:
            yield row
            row["completed"] = True
        finally:
            elapsed = (monotonic_ns() - start) / 1e6
            _current.reset(token)
            row["admission_ms"] = sum(row[k] for k in _WAITS)
            row["step_ms"] = elapsed
            row["adapter_ms"] = elapsed - row["admission_ms"]
            self.steps.append(row)

    def grade(self, event):
        """Use the same timestamps as the source journal, without retaining candidate text."""
        phase = event["phase"]
        if "job_id" not in event:
            return
        jid = event["job_id"]
        if phase == "queued":
            self.jobs[jid] = dict(task=event["project"], actor=event["actor"])
        job = self.jobs[jid]
        job[phase] = event["elapsed_ms"]
        if phase == "delivered":
            self.inbox[job["actor"]].append(job)

    def tool(self, actor, turn, name, args, result, start_ns, end_ns):
        # All delivered own jobs are included on the very next tool reply.
        for job in self.inbox.pop(actor, ()):
            job["shown_turn"] = turn
        if name == "submit_evaluation":
            self.submits += 1
            self.rejected += result.get("error") == "Pending job limit reached"
        if name == "wait":
            a, b = start_ns / 1e6, end_ns / 1e6
            self.wait_ms += b - a
            jid = args.get("job_id") if isinstance(args, dict) else None
            if isinstance(jid, str) and jid in self.jobs:
                job = self.jobs[jid]
                self.targeted_ms += b - a
                self.blocked_ms += max(0, min(b, job.get("started", b)) - max(a, job["queued"]))

    def report(self, turns):
        steps = self.steps
        attempts = [a for r in steps for a in r["attempts"]]
        covered = sum(bool(r["attempts"]) for r in steps)
        total = sum(r["step_ms"] for r in steps)
        api = {k: summary(r[k] for r in steps) for k in (*_WAITS, "admission_ms", "step_ms", "adapter_ms")}
        for name in ("model", "shared"):
            peak, floor = f"peak_{name}_inflight", f"min_{name}_limit"
            api[peak] = max((r[peak] for r in steps if peak in r), default=None)
            api[floor] = min((r[floor] for r in steps if floor in r), default=None)
        api.update(steps=len(steps), unfinished=sum(not r["completed"] for r in steps),
                   admission_fraction=sum(r["admission_ms"] for r in steps) / total if total else None,
                   reported_steps=covered, reported_attempts=len(attempts),
                   request_ms=summary(a["request_ms"] for a in attempts),
                   http_429=sum(a["status"] == 429 for a in attempts) if attempts else None,
                   cancelled_requests=sum(bool(a.get("cancelled")) for a in attempts) if attempts else None,
                   transport_errors=sum(a["status"] is None and not a.get("cancelled") for a in attempts)
                   if attempts else None,
                   throttle_ms=sum(a["throttle_ms"] for a in attempts) if attempts else None)
        tiered = [a for a in attempts if a.get("requested_tier") and a["status"] == 200]
        if tiered:
            api["requested_tiers"] = dict(Counter(a["requested_tier"] for a in tiered))
            api["served_tiers"] = dict(Counter(a.get("service_tier", "unknown") for a in tiered))
        projects = defaultdict(list)
        lanes = {"program": [], "exact": []}
        for job in self.jobs.values():
            job["actionable"] = ("shown_turn" in job and turns[job["actor"]] > job["shown_turn"])
            projects[job["task"]].append(job)
            lanes["exact" if job["task"] in self.exact else "program"].append(job)
        grades = {k: _grades(v) for k, v in lanes.items()}
        project_stats = {k: _grades(v) for k, v in projects.items()}
        flags = []
        if any(not a.get("service_tier") for a in tiered):
            flags.append("service_tier_unconfirmed")
        if any(a.get("service_tier") and a["service_tier"] != a["requested_tier"]
               and (a["requested_tier"], a["service_tier"]) != ("priority", "fast") for a in tiered):
            flags.append("service_tier_mismatch")
        if (api["admission_ms"]["p90"] or 0) > 1000 or (api["admission_fraction"] or 0) > .05:
            flags.append("api_admission")
        if api["http_429"] or any(a["status"] in (503, 529) and a["throttle_ms"] for a in attempts):
            flags.append("provider_throttling")
        if api["transport_errors"]:
            flags.append("transport_errors")
        if (not steps or covered < len(steps)
                or any(not any(a["status"] is not None for a in r["attempts"]) for r in steps)):
            flags.append("provider_coverage_unknown")
        if self.has_programs and not grades["program"]["jobs"]:
            flags.append("no_program_jobs")
        if any((g["queue_ms"]["p90"] or 0) > 10000 for g in (*grades.values(), *project_stats.values())):
            flags.append("grader_queue")
        if self.rejected:
            flags.append("pending_limit")
        if api["unfinished"] or any(g["cancelled"] for g in grades.values()):
            flags.append("unfinished")
        return dict(api=api, grading=grades, by_project=project_stats,
                    submissions=self.submits, pending_rejections=self.rejected,
                    wait_tool_ms=self.wait_ms, job_wait_ms=self.targeted_ms,
                    job_wait_in_queue_ms=self.blocked_ms, review=flags)


def overview(cell, registration, result):
    """Summarize timing separately from completion. Keep a row even for missing evidence."""
    row = {k: cell[k] for k in ("model", "bundle", "population", "graders")}
    row["population_role"] = population_role(cell["population"])
    report = result.get("timing")
    if not report:
        return dict(row, review=["timing_missing"])
    api = report["api"]
    code = report["grading"]["program"]
    stops = Counter(result.get("finished", {}).values())
    limits = [reason for reason in ("length", "context_limit") if stops[reason]]
    actors = result.get("usage", {}).values()
    previews = sum(actor.get("bash_output_previews", 0) for actor in actors)
    incomplete = sum(actor.get("bash_output_incomplete", 0) for actor in actors)
    if incomplete:
        limits.append("bash_output_incomplete")
    return dict(row, limits=registration.get("pilot_limits"), review=[*report["review"], *limits],
                output_limit_stops=stops["length"], context_limit_stops=stops["context_limit"],
                bash_output_previews=previews, bash_output_incomplete=incomplete,
                steps=api["steps"], reported_steps=api["reported_steps"], http_429=api["http_429"],
                reported_attempts=api.get("reported_attempts"), transport_errors=api.get("transport_errors"),
                peak_model_inflight=api.get("peak_model_inflight"), peak_shared_inflight=api.get("peak_shared_inflight"),
                min_model_limit=api.get("min_model_limit"), min_shared_limit=api.get("min_shared_limit"),
                cancelled_requests=api.get("cancelled_requests"),
                requested_tiers=api.get("requested_tiers"), served_tiers=api.get("served_tiers"),
                throttle_ms=api["throttle_ms"], admission_fraction=api["admission_fraction"],
                admission_p90_ms=api["admission_ms"]["p90"], adapter_p90_ms=api["adapter_ms"]["p90"],
                request_p90_ms=api["request_ms"]["p90"], program_jobs=code["jobs"],
                program_queue_p90_ms=code["queue_ms"]["p90"], compute_p90_ms=code["compute_ms"]["p90"],
                delivery_p90_ms=code["delivery_delay_ms"]["p90"], actionable=code["actionable"],
                exact_queue_p90_ms=report["grading"]["exact"]["queue_ms"]["p90"],
                pending_rejections=report["pending_rejections"], job_wait_in_queue_ms=report["job_wait_in_queue_ms"])
