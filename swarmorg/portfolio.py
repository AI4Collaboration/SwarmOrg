"""One set of deliverables, a single team score and public acceptance milestones."""
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path

from swarmorg.increments import baseline_for
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import checked_verdict
from swarmorg.tasks import PROJECT

KEY = "portfolio"
REPOSITORY = f"{PROJECT}/shared.git"
WORKER_MB = 4096


def manifest(tasks, config):
    """Bind thresholds and paths to the exact catalog. No agent-to-task mapping."""
    if (not isinstance(tasks, list) or len(tasks) < 2 or any(not isinstance(t, str) or t not in OBJECTIVES for t in tasks)
            or len(set(tasks)) != len(tasks)):
        raise ValueError("A portfolio requires at least two distinct catalog tasks")
    if not isinstance(config, dict) or set(config) != {
        "workers", "delivery_delay_seconds", "max_pending_per_member", "release_seconds", "targets",
        "freeze_on_acceptance"
    }:
        raise ValueError("Invalid portfolio configuration")
    for field in ("workers", "max_pending_per_member"):
        if type(config[field]) is not int or config[field] < 1:
            raise ValueError(f"Expected a positive integer for portfolio.{field}")
    delay = config["delivery_delay_seconds"]
    if type(delay) not in (int, float) or not 0 <= delay < math.inf:
        raise ValueError("Expected a finite nonnegative evaluation delivery delay")
    if type(config["freeze_on_acceptance"]) is not bool:
        raise ValueError("freeze_on_acceptance must be a boolean")
    targets = config["targets"]
    if not isinstance(targets, dict) or targets.keys() - set(tasks):
        raise ValueError("Override targets only for tasks in this portfolio")
    releases = config["release_seconds"]
    if (not isinstance(releases, dict) or releases.keys() - set(tasks)
            or any(type(s) is not int or s < 0 for s in releases.values())
            or all(releases.get(task, 0) for task in tasks)):
        raise ValueError("Project release times must be nonnegative integer seconds with at least one project open")
    projects = {}
    for task in tasks:
        spec = OBJECTIVES[task]
        original = spec.metadata()
        ref = baseline_for(task, original["task_sha256"])
        try:
            target = Fraction(str(targets.get(task, ref["target"])))
            if target <= 0 or not math.isfinite(float(target)) or not float(target):
                raise ValueError
        except (ValueError, ZeroDivisionError, OverflowError) as exc:
            raise ValueError(f"Expected a finite positive target for {task}") from exc
        projects[task] = {
            "objective": original, "path": f"/workspace/{task}{Path(spec.candidate_path).suffix}",
            "target": str(target), "metric": ref["metric"], "reference_cases": ref.get("reference_cases"),
            "release_seconds": releases.get(task, 0),
        }
    return {"schema": "swarmorg-portfolio-v1", "direction": "maximize", "metric": "mean_normalized_quality",
            "settings": {**config, "targets": targets.copy(), "release_seconds": releases.copy()}, "projects": projects}


def build_inputs(objective, population, *, turns, timeout, seconds):
    if type(population) is not int or population < 2:
        raise ValueError("A swarm requires at least two participants")
    actors = [f"Research{i:02d}" for i in range(1, population + 1)]
    cfg = objective["settings"]
    # Local transports start new Git processes and strip command-scoped settings.
    # Trust only the provisioned remote, even when several UIDs write to it.
    files = {"/workspace/.gitconfig": f"[safe]\n\tdirectory = {REPOSITORY}\n[core]\n\thooksPath = /dev/null\n"}
    brief = [
        "Deliver the projects below by the common deadline. Each contributes equally to the team score.",
        "Submit a version with submit_evaluation(task). It copies your file now, even if you edit it later.",
        "Only evaluations delivered by the deadline count. The best public quality per project is retained.",
        "A project is accepted when its public result reaches its target.",
        ("When all projects are accepted the delivery is final. Later tests cannot change the score."
         if cfg["freeze_on_acceptance"] else "Accepted work can still improve the score until the deadline."),
        "The public team score uses the listed metrics. For code, the selected version is tested again",
        "on unseen cases offline and that quality replaces its public result for final scoring.",
        "For quality x and target t, set d=(x-t)/t when maximizing and d=(t-x)/t when minimizing.",
        "A valid result earns 50 + 50*d/(1+abs(d)) points. Missing or invalid results earn zero.",
        "The single team score is the average across all listed projects. See environment.txt for tools.",
    ]
    for task, project in objective["projects"].items():
        spec = OBJECTIVES[task]
        path = project["path"]
        cases = project["reference_cases"]
        metric = project["metric"]
        unit = f" (scaled to {cases} cases)" if cases else ""
        if metric in ("dev_score", "exact"):
            metric = spec.metric
        target = project["target"]
        if "/" in target:
            target = f"{float(Fraction(target)):.12g} (exactly {target})"
        release = project["release_seconds"]
        if release >= seconds:
            raise ValueError("All projects must open before the deadline")
        source = f"Available after {release}s via project_status(task=\"{task}\")" if release else f"Instructions in {task}.md"
        brief.append(f"\n{task} — {spec.title}\n{spec.direction} {metric}{unit}, target {target}\n"
                     f"{source}. Submit {path}.")
        if not release:
            files[f"/workspace/{task}.md"] = spec.instructions(submit_path=path)
    files["/workspace/task.md"] = "\n".join(brief) + "\n"
    files["/workspace/environment.txt"] = (
        f"Private working directory /workspace. All members can read and write {PROJECT}.\n"
        f"Shared offline Git remote {REPOSITORY}. Clone with git clone --no-local {REPOSITORY} work.\n"
        f"Participant addresses {actors[0]} through {actors[-1]}. Messaging supports peers, all and #channels.\n"
        "Python 3, g++ (C++20) and standard shell tools are installed. Each command runs in a fresh shell.\n"
        "Background processes end with the command. No internet, package installation or live user.\n"
        f"The public evaluation queue has {cfg['workers']} worker(s). Each member can have "
        f"{cfg['max_pending_per_member']} pending jobs. Results arrive {cfg['delivery_delay_seconds']:g} seconds "
        "after computation. Identical versions share a job. project_status shows progress and job results.\n"
        "Tool calls in one response run in order. Waiting uses one turn and no further inference until it returns. "
        "Acceptance does not change the deadline or turn budget. A final answer ends your participation.\n"
    )
    common = (
        "Work together to deliver the projects in /workspace/task.md. Your team receives one score.\n"
        f"The deadline is {seconds:g} seconds from the start. You have up to {turns} turns. "
        f"Each bash command times out after {timeout:g} seconds.\n"
        f"/workspace is private. {PROJECT} is shared. See /workspace/environment.txt for available resources.\n"
        "A final answer ends your participation.\n\n"
    )
    opening = {"startup": files, "repository": REPOSITORY, "objective": objective, "comms_mode": "native"}
    return {"task_id": KEY, "domain": "Multiple projects", "objective": objective, "population": population,
            "actors": actors, "comms_mode": "native", "startup": {a: files.copy() for a in actors},
            "prompts": {a: [common + f"You are {a}, one of {population} participants."] for a in actors},
            "project_artifacts": {}, "initial_project_sha256": {}, "repository": REPOSITORY,
            "opening_sha256": sha256(json.dumps(opening, sort_keys=True).encode()).hexdigest()}


def measure(project, result):
    """Compare on a common public/private scale without averaging incompatible raw scores."""
    metric = project["metric"]
    if metric == "exact":
        return Fraction(result["exact"])
    verdict = checked_verdict(result)
    if not verdict["valid"]:
        raise ValueError("Cannot score an invalid solution")
    if metric == "dev_score":
        return Fraction(str(verdict["score"]))
    details = verdict.get("details") or {}
    if details.get("quality_metric") != metric:
        raise ValueError("Wrong portfolio quality metric")
    value = Fraction(str(details[metric]))
    if n := project["reference_cases"]:
        count = details.get("n_cases")
        if type(count) is not int or count < 1:
            raise ValueError("Missing case count")
        value *= Fraction(n, count)
    return value


def improvement(project, value):
    d = value / Fraction(project["target"]) - 1
    return d if project["objective"]["direction"] == "maximize" else -d


def team_score(projects, results):
    total = Fraction()
    for task, value in results.items():
        d = improvement(projects[task], value)
        total += 50 + 50 * d / (1 + abs(d))
    return total / len(projects)


class Board:
    """Shared public state. Entries advance only at result delivery."""
    def __init__(self, projects, *, freeze=False):
        self.projects = projects
        self.freeze = freeze
        self.best = {}
        self.leaders = {}
        self.accepted = {}
        self.completed_ms = None

    def deliver(self, task, job, value, when):
        if self.locked:
            return False
        spec = self.projects[task]
        gain = improvement(spec, value)
        if task in self.best and gain <= improvement(spec, self.best[task]):
            return False
        self.best[task] = value
        self.leaders[task] = job
        if gain >= 0 and task not in self.accepted:
            self.accepted[task] = when
            if len(self.accepted) == len(self.projects):
                self.completed_ms = when
        return True

    @property
    def locked(self):
        return self.freeze and self.completed_ms is not None

    def status(self):
        return {"projects": {t: {"best": float(self.best[t]) if t in self.best else None,
                                "job_id": self.leaders.get(t), "accepted": t in self.accepted}
                             for t in self.projects},
                "public_team_score": float(team_score(self.projects, self.best)),
                "all_accepted": self.completed_ms is not None, "delivery_final": self.locked}

    def summary(self, after, informed, turns, states):
        return {**self.status(), "accepted_ms": self.accepted, "all_accepted_ms": self.completed_ms,
                "post_completion_responses": dict(after), "completion_notice_turn": dict(informed),
                "post_notice_responses": {a: turns[a] - t for a, t in informed.items()}, "jobs": dict(states)}


def replay(objective, stream, evaluator):
    """Replay actual delivery order. Holdout data never select an incumbent."""
    from collections import Counter
    from swarmorg.increments import record_change, summarize
    from swarmorg.scoring import parse_candidate

    projects = objective["projects"]
    if manifest(list(projects), objective["settings"]) != objective:
        raise ValueError("Portfolio does not match registered objectives")
    board = Board(projects, freeze=objective["settings"]["freeze_on_acceptance"])
    jobs, phases, candidates, curve = {}, {}, [], []
    seen, outcomes, missing = set(), {}, set()
    turns, counts, after, informed = Counter(), Counter(), Counter(), {}
    elapsed = responses = known_tokens = tokens = missing_usage = 0
    for line in stream:
        row = json.loads(line)
        if row["elapsed_ms"] < elapsed:
            raise ValueError("Non-monotone portfolio journal")
        elapsed = row["elapsed_ms"]
        if "response_tokens" in row:
            actor = row["actor"]
            turns[actor] += 1
            if turns[actor] != row["turn"]:
                raise ValueError("Missing or out-of-order response")
            if board.completed_ms is not None:
                after[actor] += 1
            responses += 1
            if row["response_tokens"] is None:
                tokens = None
                missing_usage += 1
            elif tokens is not None:
                tokens += row["response_tokens"]
                known_tokens = tokens
            continue
        if row["phase"] == "notice":
            actor = row["actor"]
            if board.completed_ms is None or actor in informed or not row["turn"] or turns[actor] != row["turn"]:
                raise ValueError("Invalid completion notice")
            informed[actor] = row["turn"]
            continue
        phase, jid = row["phase"], row["job_id"]
        if phase == "queued":
            task, digest = row["project"], row["candidate_sha256"]
            if (jid != f"j{len(jobs) + 1}" or task not in projects or not row["turn"]
                    or turns[row["actor"]] != row["turn"] or (task, digest) in seen
                    or elapsed < 1000 * projects[task]["release_seconds"]
                    or digest != sha256(row["text"].encode()).hexdigest()):
                raise ValueError("Invalid or duplicate portfolio submission")
            seen.add((task, digest))
            phases[jid] = phase
            jobs[jid] = row
            continue
        prior = phases.get(jid)
        expected = {"queued": "started", "started": "computed", "computed": "delivered"}
        if prior not in expected or phase not in ("cancelled", expected[prior]):
            raise ValueError("Inconsistent evaluation lifecycle")
        phases[jid] = phase
        job = jobs[jid]
        if phase == "cancelled":
            counts["cancelled"] += 1
            continue
        if phase != "delivered":
            job[phase + "_ms"] = elapsed
            continue
        task = job["project"]
        project = projects[task]
        exact = project["objective"]["verification"] == "exact_math"
        public = row["verdict"]
        if exact:
            try:
                expected_score = parse_candidate(task, job["text"]).score()
            except ValueError:
                expected_score = None
            if ((expected_score is None and public.get("valid") is not False)
                    or (expected_score is not None and public != {"valid": True, **expected_score})):
                raise ValueError("Inconsistent exact verdict")
        elif public.get("valid") is not False:
            checked_verdict(public)
        event = {k: job[k] for k in ("actor", "turn", "candidate_sha256", "project", "job_id",
                                     "started_ms", "computed_ms")}
        event.update(queued_ms=job["elapsed_ms"], elapsed_ms=elapsed, responses=responses, tokens=tokens)
        candidates.append(event)
        text = job.pop("text")
        if not public["valid"]:
            event.update(status="invalid", reason=public.get("error"))
            counts["invalid"] += 1
            continue
        value = measure(project, public)
        event.update(status="evaluated", public_quality=str(value), after_final_delivery=board.locked)
        counts["evaluated"] += 1
        if not board.deliver(task, jid, value, elapsed):
            continue
        if exact:
            outcomes[task] = value
        elif evaluator is None:
            missing.add(task)
            event["status"] = "pending_eval"
            counts["pending_eval"] += 1
        else:
            private = checked_verdict(evaluator.evaluate(task, "private", text, digest=job["candidate_sha256"]))
            event["held_out"] = private
            if private["valid"]:
                outcomes[task] = measure(project, private)
            else:
                outcomes.pop(task, None)
        score = None if missing else team_score(projects, outcomes)
        dev = team_score(projects, board.best)
        record = {**event, "dev_score": float(dev), "public_exact": str(dev),
                  "value": float(score) if score is not None else None, "incumbents": board.leaders.copy()}
        if score is not None:
            record["exact"] = str(score)
        if curve:
            record["increment"] = record_change(curve[-1], record, "maximize")
        curve.append(record)
    if any(p not in ("delivered", "cancelled") for p in phases.values()):
        raise ValueError("Unfinished evaluation lifecycle")
    return {"task": KEY, "objective": objective, "direction": "maximize", "responses": responses, "tokens": tokens,
            "team_score": curve[-1]["value"] if curve else 0,
            "known_tokens": known_tokens, "missing_usage_responses": missing_usage, "counts": dict(counts),
            "candidates": candidates, "best_so_far": curve, "best": curve[-1] if curve else None,
            "incremental": summarize(candidates, curve, "maximize"),
            "portfolio": board.summary(after, informed, turns, Counter(phases.values())),
            **({"benchmark_manifest_sha256": evaluator.manifest_sha256,
                "benchmark_image_id": evaluator.image_id, "benchmark_edition": evaluator.edition}
               if evaluator is not None else {})}
