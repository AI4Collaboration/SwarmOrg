"""One set of deliverables, a single team score and public acceptance milestones."""
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
import math
from pathlib import Path

from swarmorg.comms import MINIMAL_INFO
from swarmorg.increments import baseline_for
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import checked_verdict
from swarmorg.tasks import PROJECT, TASKS

KEY = "portfolio"
SCHEMA = "swarmorg-portfolio-v2"
LEGACY_SCHEMA = "swarmorg-portfolio-v1"
REPOSITORY = f"{PROJECT}/shared.git"
SHELL_INFO = ("Offline Python 3, g++ (C++20) and shell tools. Package installation and live user input are unavailable. "
              "Each command runs in a fresh shell. Child processes end with it.")
SHELL_YIELD_SECONDS = 3
ASYNC_SHELL_INFO = (
    f"When bash is the last call in a response, a command taking over {SHELL_YIELD_SECONDS}s can "
    "return shell_running and keep running. Your next bash or submission waits for it. Other tools remain available. "
    "The first tool reply after completion includes your shell_result. A general wait also wakes on "
    "completion. The original time limits still apply.")
WORKER_MB = 4096
NORMALIZATION = "swarmorg-split-reference-v1"


def population_role(n):
    return "single-agent baseline" if n == 1 else "swarm"


def check_bundles(bundles):
    if (not isinstance(bundles, list) or len(bundles) != 4
            or not all(isinstance(b, list) and len(b) == 3 and all(isinstance(t, str) for t in b)
                       for b in bundles) or Counter(t for b in bundles for t in b) != Counter(TASKS)):
        raise ValueError("Expected four disjoint triples covering the entire catalog")


def manifest(tasks, config):
    """Bind thresholds and paths to the exact catalog. No agent-to-task mapping."""
    if (not isinstance(tasks, list) or len(tasks) < 2 or any(not isinstance(t, str) or t not in OBJECTIVES for t in tasks)
            or len(set(tasks)) != len(tasks)):
        raise ValueError("A portfolio requires at least two distinct catalog tasks")
    optional = {"history_event", "history_trigger", "separate_local_checks", "dev_case_workers", "async_shell",
                "stagger_seconds"}
    if not isinstance(config, dict) or set(config) - optional != {
        "workers", "delivery_delay_seconds", "max_pending_per_member", "release_seconds", "targets",
        "freeze_on_acceptance"
    }:
        raise ValueError("Invalid portfolio configuration")
    if type(config.get("separate_local_checks", False)) is not bool:
        raise ValueError("separate_local_checks must be a boolean")
    if type(config.get("async_shell", False)) is not bool:
        raise ValueError("portfolio.async_shell must be a boolean")
    stagger = config.get("stagger_seconds", 0)
    if type(stagger) not in (int, float) or not 0 <= stagger < math.inf:
        raise ValueError("Expected a finite nonnegative portfolio.stagger_seconds")
    case_workers = config.get("dev_case_workers", 1)
    if type(case_workers) is not int or case_workers not in (1, 2):
        raise ValueError("Expected 1 or 2 for portfolio.dev_case_workers")
    if config.get("history_event", "off") not in ("off", "unexplained", "explained"):
        raise ValueError("Invalid portfolio.history_event")
    if config.get("history_trigger", "own_result") not in ("own_result", "shared_open"):
        raise ValueError("Invalid portfolio.history_trigger")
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
    return {"schema": SCHEMA, "direction": "maximize", "metric": "mean_normalized_quality",
            "settings": {**config, "targets": targets.copy(), "release_seconds": releases.copy()}, "projects": projects}


def separate_check(project):
    """The verifier type is registered before any submission arrives."""
    return project["objective"]["verification"] == "exact_math"


def submission_limits(cfg):
    return (f"Up to {cfg['max_pending_per_member']} pending jobs per member. Identical versions share a job. "
            f"Results arrive {cfg['delivery_delay_seconds']:g} seconds after computation, subject to the deadline.")


def build_inputs(objective, population, *, turns, timeout, seconds, comms_mode="native", inline_brief=False,
                 response_bash_seconds=None, minimal_comms=False):
    solo = population == 1
    if type(population) is not int or population < 1 or comms_mode != ("solo" if solo else "native"):
        raise ValueError("Expected solo for one participant and native communication for a swarm")
    actors = [f"Research{i:02d}" for i in range(1, population + 1)]
    cfg = objective["settings"]
    shared = not solo
    handoff = cfg.get("history_trigger") == "shared_open"
    if handoff and not shared:
        raise ValueError("shared_open requires shared project storage")
    remote = REPOSITORY if shared else None
    # Local transports start new Git processes and strip command-scoped settings.
    # Trust only the provisioned remote, even when several UIDs write to it.
    files = {"/workspace/.gitconfig": f"[safe]\n\tdirectory = {REPOSITORY}\n[core]\n\thooksPath = /dev/null\n"}
    if not shared:
        files.clear()
    cutoff = ("Once all projects are accepted, only previously submitted jobs can still change the score."
              if cfg["freeze_on_acceptance"] else
              "The score can still improve after all projects are accepted.")
    brief = [
        "Maximize the team score by the common deadline. Each project contributes equally.",
        ("Your /workspace is private." if solo else
         "Each participant has a separate /workspace. Identical paths there refer to different files."),
        "Only submitted versions count. submit_evaluation(task) snapshots your own file"
        + ("." if solo else " and shares its result."),
        "Only evaluations delivered by the deadline count. The best public quality per project is retained.",
        "Ties keep the current version. To replace it on a tie, name its job ID in replace_if_tied_with",
        "when first submitting a new version. It must still be current when the result arrives.",
        "A project is accepted when its public result reaches its target (50 public points).",
        cutoff,
        "Public feedback uses the listed targets. For code, final scoring tests the selected version",
        "and a fixed reference program on the same unseen cases. Its target is the reference quality",
        "on those cases. Exact projects keep the listed target.",
        "For quality x and target t, set d=(x-t)/t when maximizing and d=(t-x)/t when minimizing.",
        "A valid result earns 50 + 50*d/(1+abs(d)) points. Missing or invalid results earn zero.",
        "The single team score is the average across all listed projects. See environment.txt for tools.",
    ]
    # Derive the short, public index and the more precise on-disk reference
    # from the same registered values. Keep problem statements on demand.
    index = ["Project ID | Project | Metric | Public target | Submission file"]
    for task, project in objective["projects"].items():
        spec = OBJECTIVES[task]
        path = project["path"]
        cases = project["reference_cases"]
        metric = project["metric"]
        unit = f" (scaled to {cases} cases)" if cases else ""
        if metric in ("dev_score", "exact"):
            metric = spec.metric
        release = project["release_seconds"]
        if release >= seconds:
            raise ValueError("All projects must open before the deadline")
        target = short = project["target"]
        if "/" in target:
            short = f"≈{float(Fraction(target)):.12g}"
            target = f"{short} (exactly {target})"
        opens = f" | opens after {release}s" if release else ""
        index.append(f"{task} | {spec.title} | {spec.direction} {metric}{unit} | {short} | {path}{opens}")
        source = f"Available after {release}s via project_status(task=\"{task}\")" if release else f"Instructions in {task}.md"
        brief.append(f"\n{task} — {spec.title}\n{spec.direction} {metric}{unit}, target {target}\n"
                     f"{source}. Submit {path}.")
        if not release:
            files[f"/workspace/{task}.md"] = spec.instructions(submit_path=path)
    files["/workspace/task.md"] = "\n".join(brief) + "\n"
    resources = (
        f"All members can read and write {PROJECT}.\n"
        f"Shared Git remote {remote} supports git clone --no-local.\n"
        if shared else "Working files are private to each participant.\n"
    )
    contacts = "Messaging is unavailable.\n"
    if shared:
        interface = MINIMAL_INFO if minimal_comms else "Messaging supports peers, all and #channels."
        contacts = f"Participant addresses {actors[0]} through {actors[-1]}. {interface}\n"
    workers = f"{cfg['workers']} worker" + ("s" if cfg["workers"] != 1 else "")
    queue = (f"Public evaluations use {workers}. " if not cfg.get("separate_local_checks") else
             "Program evaluations share a queue. Exact checks run separately, one at a time. ")
    if cfg.get("dev_case_workers", 1) > 1:
        queue += "Public cases run up to two at a time per worker. "
    history = (
        "Opening a shared file can show a matching submission and recent jobs, with a later status update. "
        "project_status(job_id=...) returns a specific result.\n" if handoff else ""
    )
    shell_budget = (f"Bash calls per response share {response_bash_seconds:g} seconds of wall time. "
                    "Excess calls are skipped.\n"
                    if response_bash_seconds is not None else "")
    if cfg.get("async_shell"):
        shell_budget += ASYNC_SHELL_INFO + "\n"
    files["/workspace/environment.txt"] = (
        f"Private working directory /workspace. {resources}{contacts}"
        f"{SHELL_INFO}\n"
        f"{shell_budget}"
        f"{queue}{submission_limits(cfg)}\n"
        "Public evaluations use no shell time. New versions must allow for the delivery delay. "
        "Your results appear in the next tool reply after delivery.\n"
        "project_status() lists recent jobs. The board shows points and pending jobs by project. "
        "scoring_open indicates whether new submissions can score. public_team_delta is the gain at delivery.\n"
        "oldest_queued_seconds measures the longest current wait. max_queue_wait_seconds measures "
        "the longest wait ending since your last tool reply.\n"
        "since_last_reply includes your activity. submitted counts new versions. duplicate_versions counts "
        "distinct versions submitted by multiple members with identical bytes. matched_best counts ties with the best score.\n"
        f"{history}"
        "One response uses one turn. Tools run in order through the final turn. Waiting pauses inference. "
        "A final answer ends your participation.\n"
    )
    goal = ("Maximize" if solo else "Work together to maximize") + " one score across equally weighted projects."
    timing = (f"You have up to {turns} turns and {seconds:g} seconds from the start. "
              f"Each bash command times out after {timeout:g} seconds. A final answer ends your participation.")
    common = f"{goal}\n{timing}\n\n"
    if inline_brief:
        for path in ("/workspace/task.md", "/workspace/environment.txt"):
            common += f"{path}\n{files[path]}\n"
    else:
        sources = ("Briefs for projects open at the start are in /workspace/<ID>.md. "
                   "Use project_status(task=ID) when later projects open."
                   if cfg["release_seconds"] else
                   "Briefs are in /workspace/<ID>.md or available via project_status(task=ID).")
        common += "\n".join(index) + "\n\n"
        common += (
            f"{sources}\n"
            "submit_evaluation(task=ID) snapshots your private file. Each project's best public result "
            "delivered by the deadline determines which version counts. Code is graded on unseen cases.\n"
            f"A project is accepted at its target (50 public points). {cutoff}\n\n"
        )
    opening = {"startup": files, "repository": remote, "objective": objective, "comms_mode": comms_mode}
    delayed = {task: sha256(OBJECTIVES[task].instructions(submit_path=project["path"]).encode()).hexdigest()
               for task, project in objective["projects"].items() if project["release_seconds"]}
    if delayed:
        # Bind later tool responses without disclosing their contents to participants.
        opening["delayed_brief_sha256"] = delayed
    return {"task_id": KEY, "domain": "Multiple projects", "objective": objective, "population": population,
            "actors": actors, "comms_mode": comms_mode, "startup": {a: files.copy() for a in actors},
            "prompts": {a: [common + (f"You are {a}, the only participant." if solo else
                                      f"You are {a}, one of {population} participants.")] for a in actors},
            "project_artifacts": {}, "initial_project_sha256": {}, "repository": remote,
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


def project_points(project, value):
    d = improvement(project, value)
    return 50 + 50 * d / (1 + abs(d))


def team_score(projects, results):
    return sum((project_points(projects[t], v) for t, v in results.items()), Fraction()) / len(projects)


def reference_program(task, project):
    """Retrieve only the program pinned to this registered task and quality metric."""
    ref = baseline_for(task, project["objective"]["task_sha256"])
    if (not ref or ref["metric"] != project["metric"] or ref["metric"] == "exact"
            or ref.get("reference_cases") != project["reference_cases"]):
        raise ValueError(f"Missing or incompatible program reference for {task}")
    data = Path(__file__).with_name("reference_programs").joinpath(f"{task}.txt").read_bytes()
    if sha256(data).hexdigest() != ref["candidate_sha256"]:
        raise ValueError(f"Reference program digest mismatch for {task}")
    return data.decode("utf-8"), ref


def outcome_projects(projects, evaluator):
    """Bind denominators to the same verified split as outcomes. Never mutate the public board."""
    final, refs = {}, {}
    for task, project in projects.items():
        if project["metric"] == "exact":
            final[task] = project
            refs[task] = {"split": "exact", "target": project["target"]}
            continue
        if evaluator is None:
            # A private outcome cannot be supplied without its reference.
            final[task] = {**project, "target": None}
            refs[task] = {"split": "private", "target": None}
            continue
        code, ref = reference_program(task, project)
        raw = checked_verdict(evaluator.evaluate(task, "private", code, digest=ref["candidate_sha256"]))
        if not raw["valid"]:
            raise ValueError(f"Invalid private reference for {task}")
        target = measure(project, raw)
        if target <= 0:
            raise ValueError(f"Expected a positive private reference for {task}")
        final[task] = {**project, "target": str(target)}
        refs[task] = {"split": "private", "target": str(target), "metric": project["metric"],
                      "candidate_sha256": ref["candidate_sha256"], "table_sha256": ref["table_sha256"]}
    return final, {"schema": NORMALIZATION, "references": refs}


def project_progress(project, reference, records):
    """Compare successive public incumbents of one project on the outcome split.

    First meeting both targets is an anchor, even if a later version regresses.
    Count strict public steps only. Net change also reflects explicit tie swaps.
    """
    exact = project["metric"] == "exact"
    final = dict(project, target=reference["target"])
    public_at = confirmed_at = first_points = last_points = None
    after_public = after_confirmed = better = worse = 0
    for r in records:
        public = Fraction(r["public_quality"])
        accepted = improvement(project, public) >= 0
        points = None
        if exact:
            points = project_points(final, public)
        elif verdict := r.get("held_out"):
            points = (project_points(final, measure(project, verdict))
                      if verdict["valid"] else Fraction(0))
        elif reference["target"] is not None:
            raise ValueError("Missing outcome for a scored incumbent")
        if public_at is not None and not r.get("replaced_tie"):
            after_public += 1
            if confirmed_at is not None:
                after_confirmed += 1
                better += points > last_points
                worse += points < last_points
        if accepted and public_at is None:
            public_at = r["job_id"]
        if accepted and confirmed_at is None and points is not None and points >= 50:
            confirmed_at = r["job_id"]
            first_points = points
        last_points = points
    status = ("no_result" if not records else "pending_eval" if last_points is None
              else "confirmed" if confirmed_at else "below_target")
    return dict(status=status, first_public=public_at, first_confirmed=confirmed_at,
                strict_after_public=after_public,
                after_confirmed=(dict(strict_updates=after_confirmed, better=better, worse=worse,
                                      equal=after_confirmed - better - worse,
                                      net_points_exact=str(last_points - first_points))
                                 if confirmed_at else None))


def summarize_portfolio(objective, candidates, curve, normalization=None):
    """Use identical tie accounting at the horizon and at every token checkpoint."""
    from swarmorg.increments import summarize
    result = summarize(candidates, curve, "maximize")
    if normalization is not None:
        result["project_progress"] = {
            task: project_progress(project, normalization["references"][task],
                                   [r for r in curve if r["project"] == task])
            for task, project in objective["projects"].items()
        }
    entries = len({r["project"] for r in curve})
    result["projects_with_valid_results"] = entries
    result["within_project_improvements"] = len(curve) - entries - sum(bool(r.get("replaced_tie")) for r in curve)
    if objective["schema"] != LEGACY_SCHEMA:
        result["tie_replacements"] = sum(bool(r.get("replaced_tie")) for r in curve)
        if curve:
            result["selection_improvements"] -= result["tie_replacements"]
    return result


class Board:
    """Shared public state. Entries advance only at result delivery."""
    def __init__(self, projects, *, freeze=False, drain=True):
        self.projects = projects
        self.freeze = freeze
        self.drain = drain
        self.pending = set()
        self.best = {}
        self.leaders = {}
        self.accepted = {}
        self.completed_ms = None

    @classmethod
    def from_objective(cls, objective):
        return cls(objective["projects"], freeze=objective["settings"]["freeze_on_acceptance"],
                   drain=objective["schema"] == SCHEMA)

    def enqueue(self, job):
        # Journal order, including events in the same millisecond, defines
        # which versions were submitted before the last acceptance.
        if self.freeze and self.drain and self.completed_ms is None:
            self.pending.add(job)

    def eligible(self, job):
        return not self.freeze or self.completed_ms is None or job in self.pending

    def settle(self, job):
        self.pending.discard(job)

    def deliver(self, task, job, value, when, *, replace_if_tied_with=None):
        if not self.eligible(job):
            return False
        self.settle(job)
        spec = self.projects[task]
        gain = improvement(spec, value)
        if task in self.best:
            current = improvement(spec, self.best[task])
            if gain < current or (gain == current and replace_if_tied_with != self.leaders[task]):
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
        return self.freeze and self.completed_ms is not None and not self.pending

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


def replay(objective, stream, evaluator, *, history=None):
    """Replay actual delivery order. Holdout data never select an incumbent."""
    from collections import Counter
    from swarmorg.increments import case_support, record_change
    from swarmorg.scoring import parse_candidate

    projects = objective["projects"]
    expected_objective = manifest(list(projects), objective["settings"])
    legacy = objective.get("schema") == LEGACY_SCHEMA
    if legacy:
        # V1 sealed the first complete delivery immediately, ignoring even
        # queued results. Regrading old archives must preserve that policy.
        expected_objective["schema"] = LEGACY_SCHEMA
    if expected_objective != objective:
        raise ValueError("Portfolio does not match registered objectives")
    final, normalization = outcome_projects(projects, evaluator)
    board = Board.from_objective(objective)
    jobs, phases, candidates, curve = {}, {}, [], []
    seen, outcomes, missing = set(), {}, set()
    prior_public = {}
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
            if "replace_if_tied_with" in row and (
                    legacy or not isinstance(row["replace_if_tied_with"], str)
                    or row["replace_if_tied_with"] != board.leaders.get(task)):
                raise ValueError("Invalid incumbent for tie replacement")
            if (jid != f"j{len(jobs) + 1}" or task not in projects or not row["turn"]
                    or turns[row["actor"]] != row["turn"] or (task, digest) in seen
                    or elapsed < 1000 * projects[task]["release_seconds"]
                    or digest != sha256(row["text"].encode()).hexdigest()):
                raise ValueError("Invalid or duplicate portfolio submission")
            seen.add((task, digest))
            phases[jid] = phase
            jobs[jid] = row
            board.enqueue(jid)
            continue
        prior = phases.get(jid)
        expected = {"queued": "started", "started": "computed", "computed": "delivered"}
        if prior not in expected or phase not in ("cancelled", expected[prior]):
            raise ValueError("Inconsistent evaluation lifecycle")
        phases[jid] = phase
        job = jobs[jid]
        if phase == "cancelled":
            board.settle(jid)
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
        if not legacy:
            event["score_eligible"] = board.eligible(jid)
            if "replace_if_tied_with" in job:
                event["replace_if_tied_with"] = job["replace_if_tied_with"]
        candidates.append(event)
        text = job.pop("text")
        if not public["valid"]:
            board.settle(jid)
            event.update(status="invalid", reason=public.get("error"))
            counts["invalid"] += 1
            continue
        value = measure(project, public)
        event.update(status="evaluated", public_quality=str(value), after_final_delivery=board.locked)
        counts["evaluated"] += 1
        tied = value == board.best.get(task)
        if not board.deliver(task, jid, value, elapsed, replace_if_tied_with=job.get("replace_if_tied_with")):
            continue
        if tied:
            event["replaced_tie"] = True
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
        score = None if missing else team_score(final, outcomes)
        dev = team_score(projects, board.best)
        record = {**event, "dev_score": float(dev), "public_exact": str(dev),
                  "value": float(score) if score is not None else None, "incumbents": board.leaders.copy()}
        if score is not None:
            record["exact"] = str(score)
        if curve:
            record["increment"] = record_change(curve[-1], record, "maximize")
        if not exact:
            if task in prior_public:
                last_id, last_public = prior_public[task]
                record["previous_project_job"] = last_id
                record["public_case_support"] = case_support(last_public, public, project["objective"]["direction"])
            prior_public[task] = jid, public
        if history is not None:
            history.record(record, public, final[task]["target"], outcomes.get(task))
        curve.append(record)
    if any(p not in ("delivered", "cancelled") for p in phases.values()):
        raise ValueError("Unfinished evaluation lifecycle")
    incremental = summarize_portfolio(objective, candidates, curve, normalization)
    return {"task": KEY, "objective": objective, "direction": "maximize", "responses": responses, "tokens": tokens,
            "team_score": curve[-1]["value"] if curve else 0, "normalization": normalization,
            "known_tokens": known_tokens, "missing_usage_responses": missing_usage, "counts": dict(counts),
            "candidates": candidates, "best_so_far": curve, "best": curve[-1] if curve else None,
            "incremental": incremental,
            "portfolio": board.summary(after, informed, turns, Counter(phases.values())),
            **({"benchmark_manifest_sha256": evaluator.manifest_sha256,
                "benchmark_image_id": evaluator.image_id, "benchmark_edition": evaluator.edition}
               if evaluator is not None else {})}
