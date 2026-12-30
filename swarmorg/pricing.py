"""Reference API token pricing and estimated cost accounting for SwarmOrg.

Gateway proxies such as AxonHub often omit dollar ``cost`` fields in streaming
usage payloads even when token counters (``prompt_tokens``, ``cached_tokens``,
``cache_write_tokens``, ``completion_tokens``, ``reasoning_tokens``) are exact.
``telemetry.performance`` preserves ``cost_usd: None`` whenever the provider
did not report billed cost; this module computes reproducible ``estimated_cost``
figures from verified per-1M-token reference rates (or a caller-supplied
``SWARMORG_PRICE_TABLE`` JSON override) without altering provider telemetry.

Token accounting convention (matching ``swarmorg.telemetry.usage_counts``):
  - ``prompt_tokens`` is total input tokens *including* ``cached_tokens`` and
    ``cache_write_tokens``:
      ``uncached_input = max(0, prompt_tokens - cached_tokens - cache_write_tokens)``
  - ``completion_tokens`` is total output tokens *including* ``reasoning_tokens``
    (Anthropic thinking tokens and OpenAI reasoning tokens are billed at the
    output rate and already included in ``completion_tokens``).
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
from typing import Any, BinaryIO

from swarmorg.scoring import unique_fields

PRICING_EDITION = "2026-12-official"


@dataclass(frozen=True, slots=True)
class RateTier:
    """USD per 1,000,000 tokens."""
    input: float
    cached_input: float
    cache_write: float
    output: float
    long_context_threshold: int | None = None
    long_input: float | None = None
    long_cached_input: float | None = None
    long_cache_write: float | None = None
    long_output: float | None = None

    def for_prompt(self, prompt_tokens: int | None = None) -> tuple[float, float, float, float, bool]:
        if (
            self.long_context_threshold is not None
            and prompt_tokens is not None
            and prompt_tokens > self.long_context_threshold
        ):
            return (
                self.long_input if self.long_input is not None else self.input,
                self.long_cached_input if self.long_cached_input is not None else self.cached_input,
                self.long_cache_write if self.long_cache_write is not None else self.cache_write,
                self.long_output if self.long_output is not None else self.output,
                True,
            )
        return self.input, self.cached_input, self.cache_write, self.output, False

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "input_per_1m": self.input,
            "cached_input_per_1m": self.cached_input,
            "cache_write_per_1m": self.cache_write,
            "output_per_1m": self.output,
        }
        if self.long_context_threshold is not None:
            out["long_context_threshold_tokens"] = self.long_context_threshold
            out["long_input_per_1m"] = self.long_input if self.long_input is not None else self.input
            out["long_cached_input_per_1m"] = (
                self.long_cached_input if self.long_cached_input is not None else self.cached_input
            )
            out["long_cache_write_per_1m"] = (
                self.long_cache_write if self.long_cache_write is not None else self.cache_write
            )
            out["long_output_per_1m"] = self.long_output if self.long_output is not None else self.output
        return out


# Official December 2026 list prices (USD / 1M tokens):
#   - Anthropic Claude 5.x (platform.claude.com/docs/en/about-claude/pricing):
#       Opus 5.6 / 5.5: $4 in, $0.20 cache read, $5.00 5m cache write, $20 out (flat 1M)
#       Sonnet 5.6 / 5.5: $2 in, $0.10 cache read, $2.50 5m cache write, $10 out (flat 1M)
#   - OpenAI GPT-6.x Standard Tier (developers.openai.com/api/docs/pricing):
#       GPT-6.3-Astra: <=272K $8 in / $0.40 cached / $40 out; >272K $16 in / $0.80 cached / $60 out
#       GPT-6.2-Sol / 6.1-Sol: <=272K $2 in / $0.10 cached / $10 out; >272K $4 in / $0.20 cached / $15 out
#       GPT-6.1-Terra: <=272K $1 in / $0.05 cached / $5 out; >272K $2 in / $0.10 cached / $7.50 out
DEFAULT_RATES: dict[str, RateTier] = {
    # Anthropic
    "claude-opus-5.6": RateTier(4.00, 0.20, 5.00, 20.00),
    "claude-opus-5.5": RateTier(4.00, 0.20, 5.00, 20.00),
    "claude-sonnet-5.6": RateTier(2.00, 0.10, 2.50, 10.00),
    "claude-sonnet-5.5": RateTier(2.00, 0.10, 2.50, 10.00),
    # OpenAI
    "gpt-6.3-astra": RateTier(
        8.00, 0.40, 8.00, 40.00,
        long_context_threshold=272_000, long_input=16.00, long_cached_input=0.80, long_cache_write=16.00, long_output=60.00,
    ),
    "gpt-6.2-sol": RateTier(
        2.00, 0.10, 2.00, 10.00,
        long_context_threshold=272_000, long_input=4.00, long_cached_input=0.20, long_cache_write=4.00, long_output=15.00,
    ),
    "gpt-6.1-sol": RateTier(
        2.00, 0.10, 2.00, 10.00,
        long_context_threshold=272_000, long_input=4.00, long_cached_input=0.20, long_cache_write=4.00, long_output=15.00,
    ),
    "gpt-6.1-terra": RateTier(
        1.00, 0.05, 1.00, 5.00,
        long_context_threshold=272_000, long_input=2.00, long_cached_input=0.10, long_cache_write=2.00, long_output=7.50,
    ),
    # Additional catalog families (Google, DeepSeek, Z.ai, NVIDIA, Qwen)
    "gemini-4-neon": RateTier(
        2.00, 0.20, 2.00, 12.00,
        long_context_threshold=200_000, long_input=4.00, long_cached_input=0.40, long_cache_write=4.00, long_output=18.00,
    ),
    "deepseek-v4.1-flash": RateTier(0.28, 0.028, 0.28, 0.42),
    "deepseek-v4.1-flash-1017": RateTier(0.28, 0.028, 0.28, 0.42),
    # GLM-5.3-Flash uses the former Rishit OSS reference tier until the
    # gateway publishes a separate invoice table for this deployment.
    "glm-5.3-flash": RateTier(0.60, 0.15, 0.60, 2.50),
    "nemotron-3-ultra-550b-a55b": RateTier(0.60, 0.15, 0.60, 1.80),
    "qwen4-35b-a3b": RateTier(0.06, 0.003, 0.06, 0.36),
    # Retain Lightning for historical cost reports.
    "nemotron-3.5-lightning": RateTier(0.15, 0.04, 0.15, 0.45),
}

ALIAS_TO_CANONICAL: dict[str, str] = {
    "opus": "claude-opus-5.6",
    "sonnet": "claude-sonnet-5.6",
    "astra": "gpt-6.3-astra",
    "sol": "gpt-6.2-sol",
    "terra": "gpt-6.1-terra",
    "neon": "gemini-4-neon",
    "ds-v4.1-flash": "deepseek-v4.1-flash-1017",
    "deepseek-v4.1-flash": "deepseek-v4.1-flash-1017",
    "glm-flash": "glm-5.3-flash",
    "ultra": "nemotron-3-ultra-550b-a55b",
    "nemotron-ultra": "nemotron-3-ultra-550b-a55b",
    "qwen": "qwen4-35b-a3b",
    "lightning": "nemotron-3.5-lightning",
    "nemotron-lightning": "nemotron-3.5-lightning",
}


def _finite_rate(value: Any, label: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"Expected numeric rate for {label}")
    num = float(value)
    if not math.isfinite(num) or num < 0:
        raise ValueError(f"Expected finite nonnegative rate for {label}")
    return num


def _load_overrides(price_table: dict[str, Any] | Path | str | None = None) -> dict[str, RateTier]:
    raw = price_table if price_table is not None else os.environ.get("SWARMORG_PRICE_TABLE", "").strip()
    if not raw:
        return {}
    if isinstance(raw, Path):
        data = json.loads(raw.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    elif isinstance(raw, str):
        if raw.lstrip().startswith("{"):
            data = json.loads(raw, object_pairs_hook=unique_fields)
        else:
            p = Path(raw).expanduser()
            data = (
                json.loads(p.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
                if p.is_file() else json.loads(raw, object_pairs_hook=unique_fields)
            )
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError("Unsupported SWARMORG_PRICE_TABLE override")
    if not isinstance(data, dict):
        raise ValueError("Price table override must be a JSON object mapping model names to rates")
    out: dict[str, RateTier] = {}
    for name, spec in data.items():
        if not isinstance(spec, dict):
            raise ValueError(f"Expected rate dict for {name!r}")
        inp = _finite_rate(spec["input"], f"{name}.input")
        cached = _finite_rate(spec.get("cached_input", inp * 0.1), f"{name}.cached_input")
        write = _finite_rate(spec.get("cache_write", inp), f"{name}.cache_write")
        out_rate = _finite_rate(spec["output"], f"{name}.output")
        threshold = spec.get("long_context_threshold")
        if threshold is not None and (isinstance(threshold, bool) or int(threshold) < 1):
            raise ValueError(f"Expected positive integer long_context_threshold for {name!r}")
        out[name.strip().lower()] = RateTier(
            inp, cached, write, out_rate,
            long_context_threshold=int(threshold) if threshold is not None else None,
            long_input=_finite_rate(spec["long_input"], f"{name}.long_input") if spec.get("long_input") is not None else None,
            long_cached_input=(
                _finite_rate(spec["long_cached_input"], f"{name}.long_cached_input")
                if spec.get("long_cached_input") is not None else None
            ),
            long_cache_write=(
                _finite_rate(spec["long_cache_write"], f"{name}.long_cache_write")
                if spec.get("long_cache_write") is not None else None
            ),
            long_output=_finite_rate(spec["long_output"], f"{name}.long_output") if spec.get("long_output") is not None else None,
        )
    return out


def canonical_model_key(raw_model: str | None) -> str | None:
    """Normalize aliases, provider prefixes, and date suffixes to a canonical key."""
    if not raw_model or not isinstance(raw_model, str):
        return None
    clean = raw_model.strip().lower()
    if not clean or clean == "external-agent":
        return None
    if clean in ALIAS_TO_CANONICAL:
        return ALIAS_TO_CANONICAL[clean]
    if "/" in clean:
        clean = clean.rsplit("/", 1)[-1]
    clean = clean.split(":", 1)[0]
    if ".anthropic." in clean:
        clean = clean.split(".anthropic.", 1)[1]
    elif clean.startswith("anthropic."):
        clean = clean.removeprefix("anthropic.")
    if clean in ALIAS_TO_CANONICAL:
        return ALIAS_TO_CANONICAL[clean]
    if clean in DEFAULT_RATES:
        return clean
    # Match dated snapshots like claude-opus-5-6-20261101 or gpt-6.3-astra-2026-12-01
    hyph_norm = clean.replace("-5-6", "-5.6").replace("-5-5", "-5.5")
    for candidate in sorted(DEFAULT_RATES, key=len, reverse=True):
        if clean.startswith(candidate) or hyph_norm.startswith(candidate):
            return candidate
    return clean


def resolve_cohort_model(registration: dict[str, Any], summary: dict[str, Any] | None = None) -> str | None:
    """Identify the underlying model for both native gateway and external-agent runs."""
    candidates: list[str | None] = []
    size_cell = registration.get("size_cell")
    if isinstance(size_cell, dict):
        candidates.append(size_cell.get("model"))
    if summary and isinstance(summary.get("adapter_models"), dict) and len(summary["adapter_models"]) == 1:
        candidates.append(next(iter(summary["adapter_models"])))
    if summary and isinstance(summary.get("served_models"), dict) and len(summary["served_models"]) == 1:
        served = next(iter(summary["served_models"]))
        if served != "external-agent":
            candidates.append(served)
    candidates.extend([
        registration.get("catalog_id"),
        registration.get("model"),
        registration.get("model_alias"),
    ])
    for item in candidates:
        key = canonical_model_key(item)
        if key:
            return key
    return None


def lookup_rate(
    model: str | None,
    *,
    price_table: dict[str, Any] | Path | str | None = None,
) -> tuple[str | None, RateTier | None, str]:
    """Return ``(canonical_key, RateTier | None, pricing_source)``."""
    overrides = _load_overrides(price_table)
    key = canonical_model_key(model)
    raw_lower = model.strip().lower() if isinstance(model, str) else ""
    if raw_lower and raw_lower in overrides:
        return raw_lower, overrides[raw_lower], "override"
    if key and key in overrides:
        return key, overrides[key], "override"
    if key and key in DEFAULT_RATES:
        return key, DEFAULT_RATES[key], PRICING_EDITION
    return key, None, "unpriced"


def step_cost_breakdown(usage: dict[str, Any], rate: RateTier, *, per_step_tier: bool = True) -> dict[str, Any]:
    """Compute exact non-overlapping USD components for one response or aggregate."""
    prompt = int(usage.get("prompt_tokens") or 0)
    cached = int(usage.get("cached_tokens") or 0)
    cache_write = int(usage.get("cache_write_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    reasoning = int(usage.get("reasoning_tokens") or 0)
    uncached = max(0, prompt - cached - cache_write)

    in_r, cache_r, write_r, out_r, is_long = rate.for_prompt(prompt if per_step_tier else None)
    uncached_usd = uncached * in_r / 1e6
    cache_read_usd = cached * cache_r / 1e6
    cache_write_usd = cache_write * write_r / 1e6
    output_usd = completion * out_r / 1e6
    reasoning_subset_usd = min(completion, reasoning) * out_r / 1e6
    visible_output_usd = max(0.0, output_usd - reasoning_subset_usd)
    total_usd = uncached_usd + cache_read_usd + cache_write_usd + output_usd
    baseline_no_cache_input_usd = prompt * in_r / 1e6
    cache_net_savings_usd = baseline_no_cache_input_usd - (uncached_usd + cache_read_usd + cache_write_usd)

    return {
        "uncached_input_tokens": uncached,
        "cached_tokens": cached,
        "cache_write_tokens": cache_write,
        "completion_tokens": completion,
        "reasoning_tokens": reasoning,
        "uncached_input_usd": uncached_usd,
        "cache_read_usd": cache_read_usd,
        "cache_write_usd": cache_write_usd,
        "output_usd": output_usd,
        "reasoning_subset_usd": reasoning_subset_usd,
        "visible_output_usd": visible_output_usd,
        "total_usd": total_usd,
        "cache_net_savings_usd": cache_net_savings_usd,
        "long_context": is_long,
    }


def _round_money(val: float) -> float:
    return round(val, 6)


def estimate_cohort_cost(
    registration: dict[str, Any],
    summary: dict[str, Any],
    *,
    journal_totals: dict[str, Any] | None = None,
    price_table: dict[str, Any] | Path | str | None = None,
) -> dict[str, Any]:
    """Estimate cohort & per-actor USD cost from ``summary['usage']`` (or per-turn journal)."""
    raw_hint = resolve_cohort_model(registration, summary)
    canon, rate, basis = lookup_rate(raw_hint, price_table=price_table)
    usage_by_actor = summary.get("usage") or {}
    missing_usage = sum(int(u.get("missing_usage_responses") or 0) for u in usage_by_actor.values())

    provider_cost_known = bool(usage_by_actor) and all(
        u.get("cost_reports", u.get("cost_responses", 0)) == u.get("responses", 0) and u.get("responses", 0) > 0
        for u in usage_by_actor.values()
    )
    provider_reported_usd = (
        _round_money(sum(float(u.get("cost_usd") or 0.0) for u in usage_by_actor.values()))
        if provider_cost_known else None
    )

    incomplete = any(
        key in u and u[key] != u.get("responses", 0)
        for u in usage_by_actor.values() for key in ("prompt_reports", "completion_reports")
    )
    if rate is None or missing_usage or incomplete:
        return {
            "model": canon or raw_hint,
            "pricing_basis": basis,
            "rates_per_1m": rate.as_dict() if rate is not None else None,
            "total_usd": None,
            "provider_reported_usd": provider_reported_usd,
            "missing_usage_responses": missing_usage,
        }

    if journal_totals is not None:
        agg = journal_totals
        per_actor = journal_totals.get("by_actor_usd", {})
        long_context_responses = int(journal_totals.get("long_context_responses", 0))
    else:
        per_actor = {}
        sums = {
            "uncached_input_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0,
            "completion_tokens": 0, "reasoning_tokens": 0,
            "uncached_input_usd": 0.0, "cache_read_usd": 0.0, "cache_write_usd": 0.0,
            "output_usd": 0.0, "reasoning_subset_usd": 0.0, "visible_output_usd": 0.0,
            "total_usd": 0.0, "cache_net_savings_usd": 0.0,
        }
        for actor, u in sorted(usage_by_actor.items()):
            # Actor-level fallback uses base rate (per-turn journal handles >272K steps exactly)
            part = step_cost_breakdown(u, rate, per_step_tier=False)
            per_actor[actor] = _round_money(part["total_usd"])
            for k in sums:
                sums[k] += part[k]
        agg = sums
        long_context_responses = 0

    return {
        "model": canon,
        "pricing_basis": basis,
        "tier_granularity": "per_response" if journal_totals is not None else "actor_aggregate",
        "rates_per_1m": rate.as_dict(),
        "uncached_input_tokens": int(agg["uncached_input_tokens"]),
        "cached_tokens": int(agg["cached_tokens"]),
        "cache_write_tokens": int(agg["cache_write_tokens"]),
        "completion_tokens": int(agg["completion_tokens"]),
        "reasoning_tokens": int(agg["reasoning_tokens"]),
        "uncached_input_usd": _round_money(agg["uncached_input_usd"]),
        "cache_read_usd": _round_money(agg["cache_read_usd"]),
        "cache_write_usd": _round_money(agg["cache_write_usd"]),
        "output_usd": _round_money(agg["output_usd"]),
        "reasoning_subset_usd": _round_money(agg["reasoning_subset_usd"]),
        "visible_output_usd": _round_money(agg["visible_output_usd"]),
        "total_usd": _round_money(agg["total_usd"]),
        "cache_net_savings_usd": _round_money(agg["cache_net_savings_usd"]),
        "long_context_responses": long_context_responses,
        "missing_usage_responses": missing_usage,
        "provider_reported_usd": provider_reported_usd,
        "by_actor_usd": per_actor,
    }


def replay_journal_costs(
    stream: BinaryIO,
    registration: dict[str, Any],
    summary: dict[str, Any] | None = None,
    *,
    keep_submissions: set[str] | None = None,
    price_table: dict[str, Any] | Path | str | None = None,
    track_curve: bool = True,
) -> dict[str, Any]:
    """Replay ``progress.jsonl`` to stamp exact cumulative token & USD trajectories.

    Returns:
      - ``totals``: exact per-response summed token & USD breakdown (respecting
        per-turn long-context thresholds such as >272K on OpenAI).
      - ``by_job``: ``{job_id: cumulative_snapshot}`` at portfolio delivery time.
      - ``by_candidate_index``: list of cumulative snapshots for single-task logs.
      - ``submissions``: ``{job_id: {"project": ..., "actor": ..., "turn": ..., "sha256": ..., "text": ...}}``
        for job IDs requested in ``keep_submissions``.
    """
    raw_hint = resolve_cohort_model(registration, summary)
    canon, rate, basis = lookup_rate(raw_hint, price_table=price_table)

    header_line = stream.readline()
    if not header_line:
        return {"model": canon, "pricing_basis": basis, "totals": None, "by_job": {}, "by_candidate_index": [], "submissions": {}}
    header = json.loads(header_line)
    is_portfolio = header.get("task") == "portfolio"

    sums: dict[str, Any] = {
        "uncached_input_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0,
        "completion_tokens": 0, "reasoning_tokens": 0, "prompt_tokens": 0,
        "uncached_input_usd": 0.0, "cache_read_usd": 0.0, "cache_write_usd": 0.0,
        "output_usd": 0.0, "reasoning_subset_usd": 0.0, "visible_output_usd": 0.0,
        "total_usd": 0.0, "cache_net_savings_usd": 0.0,
        "long_context_responses": 0,
    }
    by_actor_usd: dict[str, float] = {}
    cost_known = rate is not None
    responses = 0
    seen_single: set[str] = set()
    by_job: dict[str, dict[str, Any]] = {}
    by_candidate_index: list[dict[str, Any]] = []
    submissions: dict[str, dict[str, Any]] = {}

    def _snapshot(elapsed_ms: int) -> dict[str, Any]:
        return {
            "elapsed_ms": elapsed_ms,
            "responses": responses,
            "prompt_tokens": sums["prompt_tokens"],
            "uncached_input_tokens": sums["uncached_input_tokens"],
            "cached_tokens": sums["cached_tokens"],
            "cache_write_tokens": sums["cache_write_tokens"],
            "completion_tokens": sums["completion_tokens"],
            "reasoning_tokens": sums["reasoning_tokens"],
            "estimated_cost_usd": _round_money(sums["total_usd"]) if cost_known else None,
        }

    for line in stream:
        row = json.loads(line)
        if "response_tokens" in row:
            responses += 1
            actor = row["actor"]
            by_actor_usd.setdefault(actor, 0.0)
            if row["response_tokens"] is None:
                cost_known = False
                continue
            m = row.get("metrics") or {}
            prompt = int(m.get("prompt_tokens") or 0)
            completion = int(m.get("completion_tokens") or 0)
            if prompt == 0 and completion == 0 and row["response_tokens"]:
                # Legacy logs without detailed metrics: conservatively treat unknown split as unpriced
                cost_known = False
                continue
            sums["prompt_tokens"] += prompt
            if rate is not None:
                part = step_cost_breakdown(m, rate, per_step_tier=True)
                for k in (
                    "uncached_input_tokens", "cached_tokens", "cache_write_tokens",
                    "completion_tokens", "reasoning_tokens",
                    "uncached_input_usd", "cache_read_usd", "cache_write_usd",
                    "output_usd", "reasoning_subset_usd", "visible_output_usd",
                    "total_usd", "cache_net_savings_usd",
                ):
                    sums[k] += part[k]
                if part["long_context"]:
                    sums["long_context_responses"] += 1
                by_actor_usd[actor] += part["total_usd"]
            continue

        if is_portfolio:
            phase = row.get("phase")
            jid = row.get("job_id")
            if phase == "queued" and keep_submissions and jid in keep_submissions:
                submissions[jid] = {
                    "job_id": jid,
                    "project": row.get("project"),
                    "actor": row.get("actor"),
                    "turn": row.get("turn"),
                    "candidate_sha256": row.get("candidate_sha256"),
                    "text": row.get("text"),
                }
            elif phase == "delivered" and jid and track_curve:
                by_job[jid] = _snapshot(int(row["elapsed_ms"]))
        elif track_curve:
            digest = row.get("candidate_sha256")
            if row.get("text") is not None:
                if digest in seen_single:
                    continue
                seen_single.add(digest)
            by_candidate_index.append(_snapshot(int(row["elapsed_ms"])))

    sums["by_actor_usd"] = {a: _round_money(v) for a, v in sorted(by_actor_usd.items())}
    return {
        "model": canon,
        "pricing_basis": basis,
        "cost_known": cost_known,
        "totals": sums if rate is not None else None,
        "by_job": by_job,
        "by_candidate_index": by_candidate_index,
        "submissions": submissions,
    }


def attach_cost_curve(progress: dict[str, Any], journal_replay: dict[str, Any]) -> list[dict[str, Any]]:
    """Build ``progress['cost_curve']`` aligned with ``best_so_far`` without mutating ``candidates``."""
    by_job = journal_replay.get("by_job") or {}
    by_idx = journal_replay.get("by_candidate_index") or []
    is_portfolio = progress.get("task") == "portfolio"

    cand_index_by_sha: dict[tuple[Any, ...], dict[str, Any]] = {}
    if not is_portfolio:
        for idx, cand in enumerate(progress.get("candidates", ())):
            if idx < len(by_idx):
                key = (cand.get("actor"), cand.get("turn"), cand.get("candidate_sha256"), cand.get("elapsed_ms"))
                cand_index_by_sha[key] = by_idx[idx]

    curve_points: list[dict[str, Any]] = []
    for rec in progress.get("best_so_far", ()):
        if is_portfolio:
            snap = by_job.get(rec.get("job_id"))
        else:
            key = (rec.get("actor"), rec.get("turn"), rec.get("candidate_sha256"), rec.get("elapsed_ms"))
            snap = cand_index_by_sha.get(key)
        point: dict[str, Any] = {
            "elapsed_ms": rec.get("elapsed_ms"),
            "actor": rec.get("actor"),
            "turn": rec.get("turn"),
            **({"job_id": rec["job_id"], "project": rec["project"]} if is_portfolio else {}),
            "responses": rec.get("responses"),
            "tokens": rec.get("tokens"),
            "dev_score": rec.get("dev_score"),
            "value": rec.get("value"),
        }
        if snap:
            point.update({
                "prompt_tokens": snap["prompt_tokens"],
                "uncached_input_tokens": snap["uncached_input_tokens"],
                "cached_tokens": snap["cached_tokens"],
                "cache_write_tokens": snap["cache_write_tokens"],
                "completion_tokens": snap["completion_tokens"],
                "reasoning_tokens": snap["reasoning_tokens"],
                "estimated_cost_usd": snap["estimated_cost_usd"],
            })
        else:
            point["estimated_cost_usd"] = None
        curve_points.append(point)
    progress["cost_curve"] = curve_points
    return curve_points


def at_cost_usd(
    progress: dict[str, Any],
    budget_usd: float,
    *,
    total_estimated_usd: float | None,
    journal_replay: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate team score reached within ``budget_usd`` estimated spend (iso-cost scaling)."""
    checkpoint: dict[str, Any] = {"cost_usd": budget_usd, "best": None}
    if not journal_replay.get("cost_known") or total_estimated_usd is None:
        return {**checkpoint, "status": "unknown_cost"}
    # A completed cohort that finished all turns under budget_usd achieved its final score within budget_usd.

    by_job = journal_replay.get("by_job") or {}
    by_idx = journal_replay.get("by_candidate_index") or []
    is_portfolio = progress.get("task") == "portfolio"

    if is_portfolio:
        events = [
            c for c in progress.get("candidates", ())
            if (snap := by_job.get(c.get("job_id"))) is not None
            and snap["estimated_cost_usd"] is not None
            and snap["estimated_cost_usd"] <= budget_usd
        ]
        records = [
            r for r in progress.get("best_so_far", ())
            if (snap := by_job.get(r.get("job_id"))) is not None
            and snap["estimated_cost_usd"] is not None
            and snap["estimated_cost_usd"] <= budget_usd
        ]
        from swarmorg.portfolio import summarize_portfolio
        checkpoint["incremental"] = summarize_portfolio(
            progress["objective"], events, records, progress.get("normalization")
        )
    else:
        events = [
            c for idx, c in enumerate(progress.get("candidates", ()))
            if idx < len(by_idx)
            and by_idx[idx]["estimated_cost_usd"] is not None
            and by_idx[idx]["estimated_cost_usd"] <= budget_usd
        ]
        allowed_keys = {
            (c.get("actor"), c.get("turn"), c.get("candidate_sha256"), c.get("elapsed_ms"))
            for c in events
        }
        records = [
            r for r in progress.get("best_so_far", ())
            if (r.get("actor"), r.get("turn"), r.get("candidate_sha256"), r.get("elapsed_ms")) in allowed_keys
        ]
        if "incremental" in progress:
            from swarmorg.increments import summarize
            checkpoint["incremental"] = summarize(events, records, progress["direction"], progress.get("baseline"))

    best = records[-1] if records else None
    meta = {
        "spent_total_usd": total_estimated_usd,
        "finished_under_budget": total_estimated_usd <= budget_usd,
        "public_best_dev_score": best.get("dev_score") if best else None,
    }
    if any(c.get("status") == "pending_eval" for c in events):
        if "after_baseline" in checkpoint.get("incremental", {}):
            checkpoint["incremental"]["after_baseline"]["status"] = "pending_eval"
        return {**checkpoint, **meta, "status": "pending_eval"}
    if best and best.get("held_out_valid") is False:
        return {**checkpoint, **meta, "best": best, "status": "invalid_score"}
    return {
        **checkpoint,
        **meta,
        "best": best,
        "status": "scored" if best else "no_result",
    }
