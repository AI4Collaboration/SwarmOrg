"""Additive operator metrics. No cache estimates or price tables enter study scores."""
from dataclasses import dataclass
import math
from typing import Any


def nonnegative(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def count(value: Any) -> int | None:
    if value is None or isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if number >= 0 else None


def _first_count(*values):
    # Never add duplicate provider aliases, nor replace a reported zero.
    return next((count(v) for v in values if v is not None), None)


def usage_counts(usage: dict) -> dict:
    """Normalize one usage sample. Report counts distinguish missing from measured zero."""
    u = usage if isinstance(usage, dict) else {}
    chat = u.get("prompt_tokens_details")
    chat = chat if isinstance(chat, dict) else {}
    inputs = u.get("input_tokens_details")
    inputs = inputs if isinstance(inputs, dict) else {}
    read = _first_count(chat.get("cached_tokens"), inputs.get("cached_tokens"),
                        u.get("prompt_cache_hit_tokens"), u.get("cache_read_input_tokens"))
    write = _first_count(chat.get("cache_write_tokens"), inputs.get("cache_write_tokens"),
                         u.get("cache_creation_input_tokens"))
    comp_details = u.get("completion_tokens_details")
    comp_details = comp_details if isinstance(comp_details, dict) else {}
    out_details = u.get("output_tokens_details")
    out_details = out_details if isinstance(out_details, dict) else {}
    reasoning = _first_count(comp_details.get("reasoning_tokens"), out_details.get("thinking_tokens"),
                             out_details.get("reasoning_tokens"), u.get("reasoning_tokens"))
    prompt = _first_count(u.get("prompt_tokens"), u.get("input_tokens"))
    completion = _first_count(u.get("completion_tokens"), u.get("output_tokens"))
    if "prompt_tokens" not in u and "input_tokens_details" not in u:
        if "input_tokens" in u and ("cache_read_input_tokens" in u or "cache_creation_input_tokens" in u):
            # Native Anthropic input_tokens excludes both reads and writes.
            # A gateway's normalized prompt_tokens already includes them.
            prompt = prompt + read + write if None not in (prompt, read, write) else None
        elif "input_tokens" not in u and "prompt_cache_hit_tokens" in u:
            miss = count(u.get("prompt_cache_miss_tokens"))
            if read is not None and miss is not None:
                prompt = read + miss
    if prompt is not None:
        if read is not None and read > prompt:
            read = None
        if write is not None and write > prompt:
            write = None
    if completion is not None and reasoning is not None and reasoning > completion:
        reasoning = None
    total = count(u.get("total_tokens"))
    if u.get("total_tokens") is None and prompt is not None and completion is not None:
        total = prompt + completion
    cost = nonnegative(u.get("cost"))
    return {
        "prompt_tokens": prompt or 0, "prompt_reports": int(prompt is not None),
        "completion_tokens": completion or 0, "completion_reports": int(completion is not None),
        "reasoning_tokens": reasoning or 0, "reasoning_reports": int(reasoning is not None),
        "tokens": total or 0,
        "cached_tokens": read or 0, "cache_read_reports": int(read is not None),
        "cache_hit_responses": int(bool(read)),
        "cache_write_tokens": write or 0, "cache_write_reports": int(write is not None),
        "cost_usd": cost or 0.0, "cost_reports": int(cost is not None),
    }


@dataclass
class AttemptTiming:
    """One HTTP send, including failed sends. Never retain stream contents."""

    start: float
    admission_ms: float
    stage: str = "request"
    first: float | None = None
    last: float | None = None

    def output(self, now: float):
        if self.first is None:
            self.first = now
        self.last = now
        if self.stage != "trailer":
            self.stage = "stream"

    def metrics(self, end: float) -> dict:
        return {
            "admission_ms": self.admission_ms,
            "http_ms": round(1000 * (end - self.start), 3),
            "ttft_ms": round(1000 * (self.first - self.start), 3) if self.first is not None else None,
            "last_output_ms": round(1000 * (self.last - self.start), 3) if self.last is not None else None,
        }

    def record_interruption(self, stats: dict, kind: str, end: float, attempt: int):
        stages = stats[f"{kind}_stages"]
        stages[self.stage] = stages.get(self.stage, 0) + 1
        stats[f"last_{kind}"] = {
            "stage": self.stage, "attempt": attempt, **self.metrics(end),
            "silent_ms": round(1000 * (end - self.last), 3) if self.last is not None else None,
        }


def timing_counts(timing: dict | None = None) -> dict:
    """Timings are only available for delivered responses, not every HTTP attempt."""
    timing = timing or {}
    first = timing.get("ttft_ms")
    return {
        "timed_responses": int(bool(timing)),
        "ttft_samples": int(first is not None), "ttft_ms_sum": first or 0.0,
        "http_ms_sum": timing.get("http_ms", 0.0), "turn_ms_sum": timing.get("turn_ms", 0.0),
        "hinted_responses": int(bool(timing.get("cache_hints"))),
    }


def actor_counts() -> dict:
    return {"responses": 0, "tools": 0, "missing_usage_responses": 0,
            "bash_calls": 0, "bash_timeouts": 0, "bash_output_floods": 0, "bash_ms_sum": 0.0,
            "bash_timed_calls": 0, **usage_counts({}), **timing_counts()}


def aggregate_usage(actors: list[dict]) -> dict:
    return {k: sum(a.get(k, 0) for a in actors) for k in actor_counts() if any(k in a for a in actors)}


def response_metrics(delta: dict, timing: dict | None) -> dict:
    """Keep missing values null in the per-response journal."""
    return {
        **(timing or {}),
        "prompt_tokens": delta["prompt_tokens"] if delta["prompt_reports"] else None,
        "completion_tokens": delta["completion_tokens"] if delta["completion_reports"] else None,
        **({"reasoning_tokens": delta["reasoning_tokens"]} if delta.get("reasoning_reports") else {}),
        "cached_tokens": delta["cached_tokens"] if delta["cache_read_reports"] else None,
        "cache_write_tokens": delta["cache_write_tokens"] if delta["cache_write_reports"] else None,
        "cost_usd": delta["cost_usd"] if delta["cost_reports"] else None,
    }


def performance(counts: dict, elapsed: float | None = None) -> dict:
    """Compute ratios from totals, not per-actor averages. Missing coverage yields None."""
    def ratio(numerator, denominator):
        return round(numerator / denominator, 6) if denominator else None

    samples = counts.get("usage_records", counts.get("responses", 0))
    # The invocation ledger includes attempts cancelled before receiving usage.
    attempts = counts.get("requests", samples)
    costs = counts.get("cost_reports")
    reads = counts.get("cache_read_reports")
    timed = counts.get("timed_responses")
    full_read = samples and reads == samples == counts.get("prompt_reports")
    result = {
        "cache_read_fraction": ratio(counts["cached_tokens"], counts["prompt_tokens"]) if full_read else None,
        "cache_hit_fraction": ratio(counts.get("cache_hit_responses", 0), reads),
        "cache_read_coverage": ratio(reads, samples) if reads is not None else None,
        "cache_write_coverage": ratio(counts["cache_write_reports"], samples) if "cache_write_reports" in counts else None,
        "cost_coverage": ratio(costs, attempts) if costs is not None else None,
        "cost_usd": counts["cost_usd"] if attempts and costs == attempts else None,
        "mean_ttft_ms": ratio(counts.get("ttft_ms_sum", 0), counts.get("ttft_samples")),
        "mean_http_ms": ratio(counts.get("http_ms_sum", 0), timed),
        "mean_turn_ms": ratio(counts.get("turn_ms_sum", 0), timed),
        "mean_bash_ms": ratio(counts.get("bash_ms_sum", 0), counts.get("bash_timed_calls")),
    }
    if elapsed and elapsed > 0:
        result["responses_per_second"] = ratio(counts.get("responses", 0), elapsed)
        result["output_tokens_per_second"] = (
            ratio(counts["completion_tokens"], elapsed) if samples and counts.get("completion_reports") == samples
            else None
        )
    return result
