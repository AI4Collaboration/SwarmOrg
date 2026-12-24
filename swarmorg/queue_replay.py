"""Offline FIFO sensitivity for a sealed portfolio. Keep arrivals and service durations fixed."""
import argparse
from heapq import heapreplace
import json
from pathlib import Path

from swarmorg.analyze import analyze_cohort


def replay_queue(progress, workers):
    """Include invalid jobs. The artificial delivery delay never holds a worker."""
    if type(workers) is not int or workers <= 0:
        raise ValueError("Expected a positive worker count")
    jobs = progress["candidates"]
    states = progress["portfolio"]["jobs"]
    if states.get("delivered", 0) != len(jobs) or set(states) - {"delivered"}:
        raise ValueError("Cannot infer service times for unfinished jobs")
    slots = [0] * min(len(jobs), workers)
    schedule = []
    # IDs are sequential in the validated journal. Results may be delivered out of order.
    for j in sorted(jobs, key=lambda j: int(j["job_id"][1:])):
        arrival = j["queued_ms"]
        service = j["computed_ms"] - j["started_ms"]
        delay = j["elapsed_ms"] - j["computed_ms"]
        start = max(arrival, slots[0])
        heapreplace(slots, start + service)
        schedule.append(dict(job_id=j["job_id"], project=j["project"], queued_ms=arrival, service_ms=service,
                             delay_ms=delay, observed_queue_ms=j["started_ms"] - arrival,
                             observed_delivery_ms=j["elapsed_ms"], queue_ms=start - arrival,
                             delivery_ms=start + service + delay))
    return schedule


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2])
    args = parser.parse_args()
    if not args.archive.is_file():
        parser.error("Expected a sealed archive file")
    report = analyze_cohort(args.archive, include_scores=True, audit_turns=True)
    if not report["complete"] or "portfolio" not in report:
        parser.error("Expected a complete portfolio")
    progress = report["progress"]
    print(json.dumps(dict(archive_sha256=report["archive_sha256"],
                          observed_workers=progress["objective"]["settings"]["workers"],
                          schedules={w: replay_queue(progress, w) for w in args.workers}), indent=2))


if __name__ == "__main__":
    main()
