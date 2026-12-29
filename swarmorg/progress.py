"""Host-side response/candidate history and offline, evidence-bound scoring."""
from collections import Counter
from hashlib import sha256
import json
import time
from typing import Any, BinaryIO

from swarmorg.increments import baseline_for, record_change, summarize
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import checked_verdict, parse_candidate


PROTOCOL = "swarmorg-v5"
JOURNAL = "progress.jsonl"


def checked_outcome(summary: dict) -> dict:
    """Apply the same completion rule at collection, resume and offline replay."""
    stops = summary.get("finished")
    if (summary.get("complete") is True and stops
            and all(s in ("length", "context_limit", "content_filter") for s in stops.values())):
        return {**summary, "complete": False, "reason": "all_participants_limited"}
    return summary


class ProgressLog:
    """Single event-loop writer for automatic snapshots or explicit portfolio jobs."""

    def __init__(self, stream: BinaryIO, task: str, start: float, *, objective=None, timing=None):
        self.stream = stream
        self.timing = timing
        self.start = start
        self.last = {}
        self._write({"schema": PROTOCOL, "task": task, "objective": objective or OBJECTIVES[task].metadata()})

    def event(self, phase, **fields):
        row = {"phase": phase, **fields}
        self._write(row)
        self.stream.flush()
        if self.timing:
            self.timing.grade(row)
        return row["elapsed_ms"]

    def _write(self, event: dict):
        event["elapsed_ms"] = int((time.monotonic() - self.start) * 1000)
        self.stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")

    def response(self, actor: str, turn: int, tokens: int, *, metrics: dict | None = None):
        # A missing usage report must not look like a zero-cost step.
        self._write({"actor": actor, "turn": turn, "response_tokens": tokens or None,
                     **({"metrics": metrics} if metrics is not None else {})})
        if self.timing:
            # Several slow API turns may otherwise remain invisible until the
            # next grading event or until a full I/O buffer accumulates.
            self.stream.flush()

    def observe(self, actor: str, turn: int, result: dict):
        text = result.get("candidate")
        error = result.get("candidate_error")
        if text is None and not error:
            return
        digest = sha256(text.encode()).hexdigest() if text is not None else None
        if self.last.get(actor) == (digest, error):
            return
        self.last[actor] = (digest, error)
        self._write({"actor": actor, "turn": turn, "candidate_sha256": digest, "text": text, "error": error})
        self.stream.flush()


def score_progress(stream: BinaryIO, *, evaluator: Any = None, history=None) -> dict:
    """Replay in host observation order, not filesystem timestamp.

    For `exact_math` tasks, every candidate is scored exactly in Python.
    For `docker_eval` tasks (ADRS / ALE-Bench), dev scores establish the
    monotonic selection curve (`best_so_far`) and held-out private evaluation
    runs on every dev-record setter. Private outcomes can decline.
    """
    header = json.loads(stream.readline())
    task = header.get("task")
    if task == "portfolio" and header.get("schema") == PROTOCOL:
        from swarmorg.portfolio import replay
        return replay(header["objective"], stream, evaluator, history=history)
    research = (header.get("objective") or {}).get("suite") == "research-v1"
    if research:
        from swarmorg.research_scoring import parse_candidate as parse
        from swarmorg.research_tasks import OBJECTIVES as research_tasks
        spec = research_tasks.get(task)
    else:
        spec, parse = OBJECTIVES.get(task), parse_candidate
    if not spec or header.get("schema") != PROTOCOL or header.get("objective") != spec.metadata():
        raise ValueError("Progress log does not match the current objective")
    turns = Counter()
    counts = Counter()
    events, curve, seen = [], [], set()
    best_key = None
    tokens = known_tokens = missing_usage = responses = elapsed = 0
    for line in stream:
        row = json.loads(line)
        actor, turn = row["actor"], row["turn"]
        if row["elapsed_ms"] < elapsed:
            raise ValueError("Non-monotone progress log")
        elapsed = row["elapsed_ms"]
        if "response_tokens" in row:
            turns[actor] += 1
            if turn != turns[actor]:
                raise ValueError("Missing or out-of-order response")
            responses += 1
            delta = row["response_tokens"]
            if delta is None:
                missing_usage += 1
                tokens = None
            elif tokens is not None:
                tokens += delta
                known_tokens = tokens
            continue
        if not turn or turn != turns[actor]:
            raise ValueError("Candidate without matching response")
        digest, text = row["candidate_sha256"], row["text"]
        if text is not None:
            if digest != sha256(text.encode()).hexdigest():
                raise ValueError("Candidate checksum mismatch")
            if digest in seen:
                counts["duplicate"] += 1
                continue
            seen.add(digest)
        event = {
            "candidate_sha256": digest, "actor": actor, "turn": turn, "elapsed_ms": elapsed,
            "responses": responses, "tokens": tokens,
        }
        events.append(event)
        try:
            if row["error"]:
                raise ValueError(row["error"])
            candidate = parse(task, text)
        except ValueError as exc:
            event.update(status="invalid", reason=str(exc))
            counts["invalid"] += 1
            continue

        if research or spec.verification == "exact_math":
            event.update(status="computed", **candidate.score())
            counts["computed"] += 1
            if best_key is None or (candidate.key > best_key if spec.direction == "maximize" else candidate.key < best_key):
                best_key = candidate.key
                curve.append(event)
            continue

        # docker_eval task (ADRS or ALE-Bench)
        if evaluator is None:
            event["status"] = "pending_eval"
            counts["pending_eval"] += 1
            continue
        dev = checked_verdict(evaluator.evaluate(task, "dev", candidate.code, digest=digest))
        if not dev["valid"]:
            event.update(status="invalid", reason=dev.get("error") or "Invalid dev evaluation")
            counts["invalid"] += 1
            continue
        dev_score = float(dev["score"])
        event.update(status="evaluated", dev_score=dev_score, dev_details=dev.get("details"))
        counts["evaluated"] += 1
        improved = best_key is None or (dev_score > best_key if spec.direction == "maximize" else dev_score < best_key)
        if improved:
            best_key = dev_score
            priv = checked_verdict(evaluator.evaluate(task, "private", candidate.code, digest=digest))
            if priv["valid"]:
                event.update(value=float(priv["score"]), held_out_valid=True, held_out_details=priv.get("details"))
            else:
                event.update(value=None, held_out_valid=False, held_out_error=priv.get("error") or "Held-out evaluation failed")
            curve.append(event)

    if research:
        return dict(task=task, objective=spec.metadata(), **spec.metadata(), responses=responses, elapsed_ms=elapsed,
                    tokens=tokens, known_tokens=known_tokens, missing_usage_responses=missing_usage,
                    counts=dict(counts), candidates=events, best_so_far=curve, best=curve[-1] if curve else None)
    for before, after in zip(curve, curve[1:]):
        after["increment"] = record_change(before, after, spec.direction)
    reference = baseline_for(task, header["objective"]["task_sha256"])
    incremental = summarize(events, curve, spec.direction, reference)
    if counts["pending_eval"] and reference:
        incremental["after_baseline"]["status"] = "pending_eval"
    return {
        "task": task, **spec.metadata(), "baseline": reference, "responses": responses, "tokens": tokens,
        **({"benchmark_manifest_sha256": getattr(evaluator, "manifest_sha256", None),
            "benchmark_image_id": getattr(evaluator, "image_id", None),
            "benchmark_edition": getattr(evaluator, "edition", None)}
           if evaluator is not None and spec.verification == "docker_eval" else {}),
        "known_tokens": known_tokens, "missing_usage_responses": missing_usage,
        "counts": dict(counts), "candidates": events, "best_so_far": curve,
        "incremental": incremental,
        "best": curve[-1] if curve else None,
    }


def at_tokens(progress: dict, budget: int) -> dict:
    """Only compare reached checkpoints with complete reported usage up through budget."""
    checkpoint = {"tokens": budget, "best": None}
    total = progress["tokens"]
    if total is None:
        known = progress.get("known_tokens", 0)
        has_post_gap = any(c["tokens"] is None for c in progress["candidates"])
        if budget > known or (budget == known and has_post_gap):
            return {**checkpoint, "status": "unknown_usage"}
    elif total < budget:
        return {**checkpoint, "status": "not_reached"}
    def prefix(rows):
        return [r for r in rows if r["tokens"] is not None and r["tokens"] <= budget]

    events, records = prefix(progress["candidates"]), prefix(progress["best_so_far"])
    if progress.get("task") == "portfolio":
        from swarmorg.portfolio import summarize_portfolio
        checkpoint["incremental"] = summarize_portfolio(progress["objective"], events, records,
                                                        progress.get("normalization"))
    elif "incremental" in progress:
        checkpoint["incremental"] = summarize(events, records, progress["direction"], progress.get("baseline"))
    best = records[-1] if records else None
    if any(c["status"] == "pending_eval" for c in events):
        if "after_baseline" in checkpoint.get("incremental", {}):
            checkpoint["incremental"]["after_baseline"]["status"] = "pending_eval"
        return {**checkpoint, "status": "pending_eval"}
    if best and best.get("held_out_valid") is False:
        return {**checkpoint, "best": best, "status": "invalid_score"}
    return {**checkpoint, "best": best, "status": "scored" if best else "no_result"}
