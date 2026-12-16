"""Host-side response/candidate history and offline, evidence-bound adjudication."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import time
from typing import BinaryIO

from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import Candidate, parse_candidate, unique_fields


PROTOCOL = "swarmorg-v5"
JOURNAL = "progress.jsonl"


def checked_outcome(summary: dict) -> dict:
    """Apply the same completion rule at collection, resume and offline replay."""
    stops = summary.get("finished")
    if (summary.get("complete") is True and stops
            and all(s in ("length", "context_limit", "content_filter") for s in stops.values())):
        # Older v5 runners reported these as all_finished, even with zero responses.
        return {**summary, "complete": False, "reason": "all_participants_limited"}
    return summary


class ProgressLog:
    """One writer on the cohort event loop. No grading or feedback during collection."""

    def __init__(self, stream: BinaryIO, task: str, start: float):
        self.stream = stream
        self.start = start
        self.last = {}
        self._write({"schema": PROTOCOL, "task": task, "objective": OBJECTIVES[task].metadata()})

    def _write(self, event: dict):
        event["elapsed_ms"] = int((time.monotonic() - self.start) * 1000)
        self.stream.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")

    def response(self, actor: str, turn: int, tokens: int, *, metrics: dict | None = None):
        # A missing usage report must not look like a zero-cost step.
        self._write({"actor": actor, "turn": turn, "response_tokens": tokens or None,
                     **({"metrics": metrics} if metrics is not None else {})})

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


_PARTICIPANT = re.compile(r"(?<![a-z0-9])Research([0-9]{1,3})(?![a-z0-9])", re.IGNORECASE)


def _review_text(proof: str) -> str:
    """Hide participant numbers in the review copy, preserving repeated references."""
    aliases = {}

    def replace(match):
        number = int(match[1])
        return aliases.setdefault(number, f"[contributor {len(aliases) + 1}]")

    return _PARTICIPANT.sub(replace, proof)


class ReviewPackets:
    """Trusted operator files, never read from a participant workspace or project."""

    def __init__(self, directory: Path, *, export: bool = False):
        self.directory = directory
        self.export = export
        if export:
            directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        elif not directory.is_dir():
            raise ValueError(f"Missing review directory: {directory}")

    def decision(self, archive: str, task: str, digest: str, candidate: Candidate) -> dict:
        if not re.fullmatch("[0-9a-f]{64}", archive) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Review requires a sealed archive and a candidate digest")
        if candidate.proof is None:
            raise ValueError("Review requires a proof")
        path = self.directory / f"{archive}-{digest}.json"
        if not self.export and not path.exists():
            return {"status": "pending"}
        evidence = {
            "archive_sha256": archive, "candidate_sha256": digest, "task": task,
            "statement": OBJECTIVES[task].task, "bound": str(candidate.key),
            "proof_format": "contributor-aliases-v1", "proof": _review_text(candidate.proof),
        }
        if self.export:
            packet = {**evidence, "decision": "pending", "reviewer": "", "reason": ""}
            with path.open("x", encoding="utf-8") as f:
                json.dump(packet, f, ensure_ascii=False, indent=2)
                f.write("\n")
            return {"status": "pending"}
        raw = path.read_bytes()
        packet = json.loads(raw, object_pairs_hook=unique_fields)
        if isinstance(packet, dict) and "proof_format" not in packet:
            # Old decisions must still match the exact original unmasked proof.
            del evidence["proof_format"]
            evidence["proof"] = candidate.proof
        if (not isinstance(packet, dict) or packet.keys() != evidence.keys() | {"decision", "reviewer", "reason"}
                or any(packet[k] != v for k, v in evidence.items())):
            raise ValueError(f"Review evidence mismatch: {path}")
        decision = packet["decision"]
        if decision == "pending":
            return {"status": "pending"}
        if decision not in ("accepted", "rejected") or not all(
            isinstance(packet[k], str) and packet[k].strip() for k in ("reviewer", "reason")
        ):
            raise ValueError(f"Incomplete or invalid review: {path}")
        return {"status": decision, "reviewer": packet["reviewer"], "reason": packet["reason"],
                "review_sha256": sha256(raw).hexdigest()}


def score_progress(stream: BinaryIO, *, reviews: ReviewPackets | None = None, archive: str = "") -> dict:
    """Replay in host observation order, not filesystem timestamp or review order."""
    header = json.loads(stream.readline())
    task = header.get("task")
    spec = OBJECTIVES.get(task)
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
            candidate = parse_candidate(task, text)
        except ValueError as exc:
            event.update(status="invalid", reason=str(exc))
            counts["invalid"] += 1
            continue
        if candidate.proof is not None:
            event.update(status="pending", claimed_bound=str(candidate.key))
            if reviews is not None:
                event.update(reviews.decision(archive, task, digest, candidate))
        else:
            event.update(status="computed")
        counts[event["status"]] += 1
        if event["status"] not in ("computed", "accepted"):
            continue
        event.update(candidate.score())
        if best_key is None or (candidate.key > best_key if spec.direction == "maximize" else candidate.key < best_key):
            best_key = candidate.key
            curve.append(event)
    return {
        "task": task, **spec.metadata(), "responses": responses, "tokens": tokens,
        "known_tokens": known_tokens, "missing_usage_responses": missing_usage,
        "counts": dict(counts), "candidates": events, "best_so_far": curve,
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
    pending = any(c["tokens"] is not None and c["tokens"] <= budget and c["status"] == "pending"
                  for c in progress["candidates"])
    best = next((c for c in reversed(progress["best_so_far"])
                 if c["tokens"] is not None and c["tokens"] <= budget), None)
    if pending:
        return {**checkpoint, "status": "pending_review", **({"accepted_best": best} if best else {})}
    return {**checkpoint, "best": best, "status": "scored" if best else "no_result"}
