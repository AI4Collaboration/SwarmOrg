"""Offline FIFO sensitivity for a sealed portfolio. Keep arrivals and service durations fixed."""
import argparse
from heapq import heapreplace
import json
from pathlib import Path

from swarmorg.analyze import analyze_cohort
from swarmorg.feedback import summary
from swarmorg.portfolio import separate_check


def replay_queue(progress, workers, *, delay_ms=None, separate_local_checks=None):
    """Include invalid jobs. The artificial delivery delay never holds a worker."""
    if type(workers) is not int or workers <= 0:
        raise ValueError("Expected a positive worker count")
    if delay_ms is not None and (type(delay_ms) is not int or delay_ms < 0):
        raise ValueError("Expected a nonnegative delivery delay in milliseconds")
    jobs = progress["candidates"]
    states = progress["portfolio"]["jobs"]
    if states.get("delivered", 0) != len(jobs) or set(states) - {"delivered"}:
        raise ValueError("Cannot infer service times for unfinished jobs")
    objective = progress.get("objective", {})
    if separate_local_checks is None:
        separate_local_checks = objective.get("settings", {}).get("separate_local_checks", False)
    if type(separate_local_checks) is not bool:
        raise ValueError("Expected a boolean for separate_local_checks")
    workers_available = [0] * min(len(jobs), workers)
    local_available = [0]
    schedule = []
    # IDs are sequential in the validated journal. Results may be delivered out of order.
    for j in sorted(jobs, key=lambda j: int(j["job_id"][1:])):
        arrival = j["queued_ms"]
        service = j["computed_ms"] - j["started_ms"]
        delay = j["elapsed_ms"] - j["computed_ms"] if delay_ms is None else delay_ms
        local = separate_local_checks and separate_check(objective["projects"][j["project"]])
        slots = local_available if local else workers_available
        start = max(arrival, slots[0])
        heapreplace(slots, start + service)
        schedule.append(dict(job_id=j["job_id"], project=j["project"], queued_ms=arrival, service_ms=service,
                             delay_ms=delay, observed_queue_ms=j["started_ms"] - arrival,
                             observed_delivery_ms=j["elapsed_ms"], queue_ms=start - arrival,
                             delivery_ms=start + service + delay))
        if "feedback" in progress:
            # A fixed reply window is a potential notification, never evidence of a read.
            replies = progress["feedback"]["reply_windows"].get(j["actor"], [])
            delivery = schedule[-1]["delivery_ms"]
            schedule[-1]["potential_later_responses"] = next((n for ms, n in replies if ms > delivery), 0)
    return schedule


def estimate(rows, budget):
    """Only the drain after the last recorded exit directly extends a fixed timeline."""
    ends = [v["exit"]["elapsed_ns"] for v in budget["agents"].values() if "exit" in v]
    out = dict(queue_ms=summary(r["queue_ms"] for r in rows),
               potential_feedback=sum(bool(r["potential_later_responses"]) for r in rows))
    if ends and len(ends) == len(budget["agents"]):
        exit_ms = max(ends) / 1e6
        for field, key in (("observed_delivery_ms", "observed_tail_ms"), ("delivery_ms", "tail_ms")):
            out[key] = max(0., max((r[field] for r in rows), default=0) - exit_ms)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2])
    parser.add_argument("--separate-local-checks", action=argparse.BooleanOptionalAction,
                        help="Override whether code-free checks have a separate serial queue")
    parser.add_argument("--delay-ms", type=int, help="Override only the simulated post-compute delivery delay")
    args = parser.parse_args()
    if min(args.workers) < 1 or args.delay_ms is not None and args.delay_ms < 0:
        parser.error("Workers must be positive and delay must be nonnegative")
    if not args.archive.is_file():
        parser.error("Expected a sealed archive file")
    report = analyze_cohort(args.archive, include_scores=True, audit_turns=True)
    if not report["complete"] or "portfolio" not in report:
        parser.error("Expected a complete portfolio")
    progress = report["progress"]
    observed = progress["objective"]["settings"].get("separate_local_checks", False)
    separate = observed if args.separate_local_checks is None else args.separate_local_checks
    schedules = {w: replay_queue(progress, w, delay_ms=args.delay_ms, separate_local_checks=separate)
                 for w in args.workers}
    estimates = {w: estimate(rows, report["turn_budget"]) for w, rows in schedules.items()}
    print(json.dumps(dict(archive_sha256=report["archive_sha256"],
                          observed_workers=progress["objective"]["settings"]["workers"],
                          observed_separate_local_checks=observed, separate_local_checks=separate,
                          override_delay_ms=args.delay_ms, estimates=estimates, schedules=schedules), indent=2))


if __name__ == "__main__":
    main()
