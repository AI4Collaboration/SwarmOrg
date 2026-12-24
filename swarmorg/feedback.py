"""Operator-only joins of public deliveries, tool replies and later work."""
from bisect import bisect_right
from collections import defaultdict
from math import ceil
from statistics import median


def summary(values):
    xs = sorted(values)
    return {"n": len(xs), "median": median(xs) if xs else None,
            "p90": xs[ceil(.9 * len(xs)) - 1] if xs else None}


class FeedbackAudit:
    def __init__(self):
        self.first = {}
        self.history = {}
        self.replies = defaultdict(list)

    def observe(self, actor, turn, elapsed_ns, result):
        """A tool result can contain a leader, explicit lookup, or a submitter notification."""
        board = result.get("portfolio")
        if not board:
            return
        ms = elapsed_ns // 1_000_000
        self.replies[actor].append((ms, turn))
        if event := board.get("recent_history"):
            self.history.setdefault((actor, event["state"]), dict(actor=actor, turn=turn, reply_ms=ms, **event))
        for project, leader in board["projects"].items():
            if jid := leader.get("job_id"):
                self.first.setdefault((actor, jid), (ms, turn, project, True))
        for row in (result, result.get("job", {}), *result.get("recent_jobs", []),
                    *result.get("your_results", [])):
            if row.get("state") == "delivered" or ("state" not in row and "valid" in row and "job_id" in row):
                self.first.setdefault((actor, row["job_id"]), (ms, turn, row["task"], row["valid"]))

    def timing(self, progress, budget):
        cap = budget["max_turns_per_agent"]
        actual = {a: v["turns"] for a, v in budget["agents"].items()}
        horizon = budget.get("cohort_seconds")

        def remaining(ms):
            return max(0, horizon * 1000 - ms) if horizon is not None else None

        jobs = {j["job_id"]: j for j in progress["candidates"]}
        observed = defaultdict(list)
        for (actor, jid), (ms, turn, task, valid) in self.first.items():
            j = jobs.get(jid)
            if (not j or task != j["project"] or valid is not ("public_quality" in j)
                    or (actor == j["actor"] and turn < j["turn"])
                    or ms < j["elapsed_ms"] or not 1 <= turn <= actual[actor] <= cap):
                raise ValueError("Inconsistent public feedback evidence")
            observed[jid].append(dict(actor=actor, turn=turn, reply_ms=ms,
                                      turns_left=cap - turn, remaining_ms=remaining(ms),
                                      later_responses=actual[actor] - turn))
        rows, first = [], {}
        records = {r["job_id"]: r for r in progress["best_so_far"]}
        entered = set()
        for jid, j in jobs.items():
            actor, task = j["actor"], j["project"]
            exposures = observed[jid]
            owner = next((e for e in exposures if e["actor"] == actor), None)
            if owner:
                key = actor, task
                if key not in first or owner["turn"] < first[key]["turn"]:
                    first[key] = dict(owner, project=task, job_id=jid)
            strict = jid in records and task in entered and not records[jid].get("replaced_tie")
            if jid in records:
                entered.add(task)
            rows.append(dict(job_id=jid, project=task, actor=actor, turn=j["turn"],
                             valid="public_quality" in j, strict_public_update=strict,
                             queue_ms=j["started_ms"] - j["queued_ms"],
                             compute_ms=j["computed_ms"] - j["started_ms"],
                             delay_ms=j["elapsed_ms"] - j["computed_ms"],
                             delivery_ms=j["elapsed_ms"], remaining_at_delivery_ms=remaining(j["elapsed_ms"]),
                             eligible=j.get("score_eligible", not j.get("after_final_delivery", False)),
                             viewers=len(exposures),
                             first_reply_ms=min((e["reply_ms"] for e in exposures), default=None),
                             owner_reply=owner))
        # Attribute each new version once, even if several results arrived together.
        # A second tool call in the same assistant response was already chosen.
        for r in rows:
            f = first.get((r["actor"], r["project"]))
            r["after_own_feedback"] = bool(f and r["turn"] > f["turn"])
        # Reverse the join for a per-delivery denominator. Several observations
        # can precede the same revision. Ignore calls planned in the same turn.
        submissions = defaultdict(list)
        for j in jobs.values():
            submissions[j["actor"], j["project"]].append((j["turn"], j["queued_ms"], int(j["job_id"][1:])))
        for group in submissions.values():
            group.sort()
        for r in rows:
            r["next_own_job"] = None
            if (owner := r["owner_reply"]) and owner["later_responses"]:
                group = submissions[r["actor"], r["project"]]
                idx = bisect_right(group, owner["turn"], key=lambda x: x[0])
                if idx < len(group):
                    r["next_own_job"] = f"j{group[idx][2]}"
        owners = [r["owner_reply"] for r in rows if r["owner_reply"]]
        later = [r for r in rows if r["after_own_feedback"]]
        # Last reply per turn suffices to bound opportunities under fixed-arrival replay.
        windows = {actor: [(ms, actual[actor] - t) for t, ms in {t: ms for ms, t in replies}.items()
                           if t < actual[actor]] for actor, replies in self.replies.items()}
        history = [h.copy() for h in self.history.values()]
        if history:
            mode = progress["objective"]["settings"].get("history_event", "off")
            states = [h["state"] for h in history]
            if (mode == "off" or states not in (["entry_unlisted"], ["entry_unlisted", "gap_ended"])
                    or len({(h["actor"], h["job_id"]) for h in history}) != 1
                    or any(("scope" in h) != (mode == "explained") for h in history)):
                raise ValueError("Unregistered recent history exposure")
        for h in history:
            j = jobs.get(h["job_id"])
            prior = self.first.get((h["actor"], h["job_id"]))
            if (not j or j["actor"] != h["actor"] or j["project"] != h["task"] or not prior or not prior[3]
                    or not prior[1] < h["turn"] <= actual[h["actor"]] or prior[0] > h["reply_ms"]):
                raise ValueError("Inconsistent recent history exposure")
            h["later_responses"] = actual[h["actor"]] - h["turn"]
        return dict(schema="swarmorg-feedback-v1", reply_windows=windows, jobs=rows,
                    history_exposures=history,
                    first_own_by_project=list(first.values()),
                    queue_ms=summary(r["queue_ms"] for r in rows),
                    first_delivery_ms=min((r["delivery_ms"] for r in rows), default=None),
                    first_valid_delivery_ms=min((r["delivery_ms"] for r in rows if r["valid"]), default=None),
                    first_own_reply_ms=min((e["reply_ms"] for e in owners), default=None),
                    first_actionable_own_ms=min((e["reply_ms"] for e in owners if e["later_responses"]), default=None),
                    owner_turns_left=summary(e["turns_left"] for e in owners),
                    owner_not_shown=len(rows) - len(owners),
                    actionable_owner_replies=sum(bool(e["later_responses"]) for e in owners),
                    replies_before_revision=sum(bool(r["next_own_job"]) for r in rows),
                    owner_no_later_response=sum(not e["later_responses"] for e in owners),
                    subsequent_versions=len(later), subsequent_valid=sum(r["valid"] for r in later),
                    subsequent_strict=sum(r["strict_public_update"] for r in later))
