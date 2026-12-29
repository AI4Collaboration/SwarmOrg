"""Cohort-local public evaluation and interruptible, model-free waiting."""
import asyncio
from bisect import bisect_right
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from itertools import islice
import json
import math
from pathlib import Path
import secrets
import time

from swarmorg.portfolio import Board, WORKER_MB, measure, project_points, separate_check, submission_limits
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import checked_verdict, parse_candidate, unique_fields

RECENT_LIMIT = 8


def _recent_keys(jobs):
    if len(jobs) <= RECENT_LIMIT:
        return list(jobs)
    out = list(islice(reversed(jobs), RECENT_LIMIT))
    out.reverse()
    return out


@lru_cache(maxsize=1)
def _worker_sha256() -> str:
    return sha256(Path(__file__).with_name("eval_worker.py").read_bytes()).hexdigest()


def shared_match(actor, opens, jobs, owners, delivered_ms, *, by_digest=None):
    """Match the earliest unambiguous open in this command, using only past evidence."""
    recent = set(_recent_keys(jobs))
    for event in opens:
        if (event["actor"] != actor or event.get("snapshot") != "hashed" or not event.get("bytes")
                or event["path"].startswith("shared.git/")):
            continue
        sha = event["sha256"]
        matches = (by_digest.get(sha, ()) if by_digest is not None
                   else [key for key, j in jobs.items() if j["candidate_sha256"] == sha])
        if len(matches) != 1:
            continue
        key, = matches
        # Journal delivery times have millisecond resolution. Do not infer
        # order on a tie, or count a result that arrived while the shell ran.
        if (key in recent and owners[key] != actor and jobs[key].get("valid") is True
                and delivered_ms[key] < event["elapsed_ns"] // 1_000_000):
            return {"job_id": key, "task": jobs[key]["task"], "path": event["path"]}


def _optional_id(value):
    """Providers may populate optional string arguments even when no ID is intended."""
    return None if isinstance(value, str) and not value.strip() else value


def queue_tools(objective, *, messaging=True):
    job = {"type": "string", "description": "Omit or leave empty for general updates."}
    project = {"type": "string", "enum": list(objective["projects"])}
    replace = {"type": "string", "description": "Optional current job ID to replace on an exact tie. New versions only."}
    events = "a message or result arrives" if messaging else "a result arrives"
    if objective["settings"].get("async_shell"):
        events += ", your shell command finishes"
    return [
        {"name": "submit_evaluation",
         "description": ("Queue a public evaluation of your file outside the shell budget. "
                         + submission_limits(objective["settings"])),
         "parameters": {"type": "object", "properties": {"task": project, "replace_if_tied_with": replace},
                        "required": ["task"]}},
        {"name": "project_status",
         "description": "Show team progress, a task brief or a job result. Scoring details in /workspace/task.md.",
         "parameters": {"type": "object", "properties": {"job_id": job, "task": project}}},
        {"name": "wait",
         "description": f"Pause until a project opens, {events}, or time runs out. "
                        "An idle team waiting without pending events resumes immediately. "
                        "With job_id, wait only for that result or timeout.",
         "parameters": {"type": "object", "properties": {"job_id": job, "seconds": {"type": "number", "exclusiveMinimum": 0}},
                        "required": ["seconds"]}},
    ]


def _transient_docker_error(returncode: int, out: bytes, err: bytes) -> bool:
    if returncode != 125 or out:
        return False
    msg = err.lower()
    return not any(fatal in msg for fatal in (
        b"no such image", b"unable to find image", b"unknown flag", b"invalid argument", b"invalid reference",
    ))


def _worker_oom(returncode: int, out: bytes, err: bytes) -> bool:
    return (returncode in (137, -9) or b"BrokenProcessPool" in err
            or (not out and b"MemoryError" in err))


async def _run_public_worker(task, code, sandbox, *, case_workers=1):
    worker = _worker_sha256()
    payload = json.dumps({"task": task, "split": "dev", "code": code}).encode() + b"\n"
    for attempt in range(3):
        name = "swarmorg-eval-" + secrets.token_hex(12)
        cmd = ["docker", "run", "--name", name, "--rm", "--init", "-i", "--network=none", "--read-only",
               "--user", "65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               f"--memory={WORKER_MB}m", "--pids-limit=128", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m",
               sandbox["image_id"], "python3", "-I", "-B", "/opt/swarmorg/benchmarks/eval_worker.py",
               "--batch", "--split", "dev", "--case-workers", str(case_workers),
               "--public-manifest", sandbox["public_sha256"], "--worker-sha256", worker]
        process = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            async with asyncio.timeout(180):
                out, err = await process.communicate(payload)
        except TimeoutError:
            return {"valid": False, "score": None, "error": "Public evaluation timed out after 180s"}
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
                cleanup = await asyncio.create_subprocess_exec("docker", "rm", "-f", name,
                                                               stdout=asyncio.subprocess.DEVNULL,
                                                               stderr=asyncio.subprocess.DEVNULL)
                await cleanup.wait()
        if process.returncode == 0:
            return checked_verdict(json.loads(out, object_pairs_hook=unique_fields))
        if attempt < 2 and _transient_docker_error(process.returncode, out, err):
            await asyncio.sleep(0.5 * (2 ** attempt))
            continue
        if _worker_oom(process.returncode, out, err):
            if case_workers > 1:
                return await _run_public_worker(task, code, sandbox, case_workers=1)
            return {"valid": False, "score": None, "error": "Evaluation exceeded memory limit"}
        raise RuntimeError(f"Public evaluator failed: {err[-500:].decode(errors='replace')}")
    raise RuntimeError("Public evaluator failed after transient Docker retries")


async def evaluate_public(task, text, sandbox, *, case_workers=1):
    """No private mount, no actor filesystem, no execution of submitted programs on the host."""
    try:
        candidate = await asyncio.to_thread(parse_candidate, task, text)
    except ValueError as exc:
        return {"valid": False, "error": str(exc)[:500]}
    if candidate.code is None:
        return {"valid": True, **candidate.score()}
    return await _run_public_worker(task, candidate.code, sandbox, case_workers=case_workers)


class RecentHistory:
    """Optional one-client gap in the last eight submissions. Never mutate queue data."""
    DURATION_SECONDS = 90

    def __init__(self, mode, trigger="own_result"):
        self.mode = mode
        self.shared = trigger == "shared_open"
        self.seen = {}
        self.owner = None
        self.restored = False

    def update(self, actor, turn, jobs, pending, result, updates, *, match=None, job_view=None, reply_ns=None):
        if self.restored or (self.mode == "off" and not self.shared):
            return
        # Use the timestamp sealed with the tool result, including on replay.
        now = reply_ns / 1e9 if self.shared and reply_ns is not None else time.monotonic()
        onset = self.owner is None
        if onset and self.shared:
            if not match:
                return
            self.owner, self.job = actor, match["job_id"]
            self.until = now + self.DURATION_SECONDS
            updates["portfolio"]["shared_version"] = match
        elif onset:
            # An initial delivery and the incident must reach different model turns.
            # A slow evaluation can already be outside the recent list on delivery.
            recent = _recent_keys(jobs)
            for key in recent:
                if self.seen.get((actor, key), turn) < turn:
                    self.owner = actor
                    self.job = key
                    self.until = now + self.DURATION_SECONDS
                    break
            for key in pending:
                if jobs[key]["valid"]:
                    self.seen[actor, key] = turn
        if actor != self.owner:
            return
        self.restored = now >= self.until
        # Return the same real list at the handoff and refresh in every arm,
        # including the matched control. Never manufacture a missing row.
        if self.shared and (onset or self.restored):
            updates["recent_jobs"] = [job_view(actor, k) for k in _recent_keys(jobs)]
            if self.restored:
                # A busy queue may already have rotated the entry away.
                # Recheck by ID without putting stale entries back into the list.
                updates["version_result"] = job_view(actor, self.job)
        if self.mode == "off":
            return
        if not self.restored:
            recent = updates.get("recent_jobs", result.get("recent_jobs", []))
            if any(j["job_id"] == self.job for j in recent):
                updates["recent_jobs"] = [j for j in recent if j["job_id"] != self.job]
            elif not onset:
                # No repeated alert on unrelated tool calls.
                return
        event = dict(job_id=self.job, task=jobs[self.job]["task"],
                     state="gap_ended" if self.restored else "entry_unlisted")
        if self.shared and self.restored:
            event["listed"] = any(j["job_id"] == self.job for j in updates["recent_jobs"])
        if self.mode == "explained":
            event["scope"] = "only this client's recent list"
        updates["portfolio"]["recent_history"] = event


class EvaluationQueue:
    """All mutations occur on the cohort event loop. Each job belongs to its TaskGroup."""

    def __init__(self, registration, sandbox, progress, bus):
        self.cfg = registration["objective"]["settings"]
        self.board = Board.from_objective(registration["objective"])
        self.info = registration["sandbox"]
        self.sandbox, self.progress, self.bus = sandbox, progress, bus
        self.group = None
        self.workers = asyncio.Semaphore(self.cfg["workers"])
        # Only the existing in-process, code-free verifier can bypass Docker contention.
        self.local_checks = asyncio.Semaphore(1) if self.cfg.get("separate_local_checks") else None
        self.jobs, self.versions = {}, {}
        self.by_digest = defaultdict(list)
        self.owners = {}
        self.pending = Counter()
        self._inflight = {}  # job ID -> enqueue time in the progress journal
        self._change_seq = 0
        self._task_totals = {t: Counter() for t in self.board.projects}
        self._task_waits = {t: [] for t in self.board.projects}
        self._actor_cursor = {}
        self._duplicates = set()
        self._followers = {}
        comms = registration.get("comms", {})
        self._badges = comms.get("mode") == "native" and comms.get("unread_badge", False)
        self._delivered = {a: [] for a in bus.actors}
        self.history = RecentHistory(self.cfg.get("history_event", "off"), self.cfg.get("history_trigger"))
        self.delivered_ms = {}
        self.max_turns = registration["max_turns_per_agent"] if self.history.shared else None
        self.wake = {a: asyncio.Event() for a in bus.actors}
        self.waiting = set()
        self._wait_target = {}
        self.shell_running, self.shell_ready = set(), set()
        self.active = set(bus.actors)
        self.idle_wakeups = set()
        self.started = progress.start
        self.last_activity = self.started
        self.horizon = registration["cohort_seconds"]
        self.after_completion = Counter()
        self.turns, self.informed = {}, {}

    @property
    def busy(self):
        return bool(self.waiting or self.shell_running or self.pending.total())

    def shell_finished(self, actor):
        self.shell_running.remove(actor)
        self.shell_ready.add(actor)
        self.last_activity = time.monotonic()
        if actor in self.waiting and actor not in self._wait_target:
            self.wake[actor].set()
        self._release_idle_waiters()

    def _release_idle_waiters(self):
        # Once everyone is blocked no peer can generate a message or submit
        # work. Release the whole set in one event-loop step, without choosing
        # a particular participant to act first. Real wakeups take precedence.
        if not self.active or self.active != self.waiting or self.pending.total() or self.shell_running:
            return
        elapsed = time.monotonic() - self.started
        if (any(p["release_seconds"] > elapsed for p in self.board.projects.values())
                or any(self.wake[a].is_set() for a in self.waiting)):
            return
        self.idle_wakeups.update(self.waiting)
        for a in self.waiting:
            self.wake[a].set()

    def member_exited(self, actor):
        self.active.discard(actor)
        self._release_idle_waiters()

    def notify_messages(self):
        for actor in self.waiting:
            if actor not in self._wait_target and not self.wake[actor].is_set() and self.bus.unread_badge(actor):
                self.wake[actor].set()

    def _notify_result(self, jid, actors):
        # Keep a pending signal for general waits. A specific wait only needs
        # its own result, even when many members follow the same job.
        for actor in actors:
            if self._wait_target.get(actor, jid) == jid:
                self.wake[actor].set()

    def _remaining_seconds(self, now):
        return round((self.started + self.horizon) - now, 9)

    def _time_for_new_job(self, now):
        # Even instantaneous computation needs the full delivery delay.
        # Delivery at the hard deadline is already too late.
        return now < self.started + self.horizon - self.cfg["delivery_delay_seconds"] and (
            self._remaining_seconds(now) > self.cfg["delivery_delay_seconds"]
        )

    def state(self):
        now = time.monotonic()
        elapsed = now - self.started
        state = self.board.status()
        stages = {task: Counter() for task in self.board.projects}
        for jid, queued_ms in self._inflight.items():
            job = self.jobs[jid]
            task = job["task"]
            stages[task][job["state"]] += 1
            if job["state"] == "queued":
                # Insertion order gives the oldest still waiting for a slot.
                age = (int(elapsed * 1000) - queued_ms) // 1000
                state["projects"][task].setdefault("oldest_queued_seconds", age)
        for task, project in self.board.projects.items():
            best = self.board.best.get(task)
            state["projects"][task]["pending_jobs"] = stages[task].total()
            if stages[task]:
                state["projects"][task]["pending_by_state"] = dict(stages[task])
            state["projects"][task]["public_points"] = (
                float(project_points(project, best)) if best is not None else 0
            )
            if (delay := project["release_seconds"] - elapsed) > 0:
                state["projects"][task]["opens_in_seconds"] = math.ceil(delay)
        # With a frozen board, queued jobs can still settle after the cutoff.
        # Keep the live UI fields out of the sealed Board.summary schema.
        state["scoring_open"] = self._time_for_new_job(now) and not (
            self.board.freeze and self.board.completed_ms is not None
        )
        return {**state, "pending_jobs": self.pending.total(),
                "seconds_remaining": max(0, math.ceil(self._remaining_seconds(now)))}

    def _record(self, task, *, wait_seconds=0, **counts):
        # O(1) prefix-sum updates per project, independent of cohort population N.
        self._change_seq += 1
        if counts:
            self._task_totals[task].update(counts)
        if wait_seconds:
            self._task_waits[task].append((self._change_seq, wait_seconds))

    def _consume_changes(self, actor):
        prev_seq, prev_totals = self._actor_cursor.get(actor, (0, None))
        if prev_seq == self._change_seq:
            return None
        changes = {}
        snap = {}
        for task, cur in self._task_totals.items():
            if cur:
                snap[task] = cur.copy()
            old = prev_totals.get(task) if prev_totals else None
            row = {}
            for k, v in cur.items():
                diff = v - (old[k] if old else 0)
                if diff:
                    row[k] = float(diff) if k == "public_team_delta" else diff
            waits = self._task_waits[task]
            if waits and waits[-1][0] > prev_seq:
                idx = bisect_right(waits, (prev_seq, math.inf))
                if idx < len(waits):
                    row["max_queue_wait_seconds"] = max(w for _, w in waits[idx:])
            if row:
                changes[task] = row
        self._actor_cursor[actor] = (self._change_seq, snap)
        return changes or None

    def tool_updates(self, actor, result, *, opens=(), reply_ns=None):
        """Deliver compact changes since this member's previous tool reply."""
        updates = {"portfolio": self.state()}
        # The native bash adapter already supplies this badge. A status,
        # message or submission receipt must not silently drop it.
        if self._badges and "notifications" not in result and (badge := self.bus.unread_badge(actor)):
            updates["notifications"] = badge
        if changes := self._consume_changes(actor):
            updates["portfolio"]["since_last_reply"] = changes
        pending = self._delivered[actor]
        turn = self.turns.get(actor, 0)
        match = None
        if self.history.shared and self.history.owner is None and opens and 0 < turn < self.max_turns:
            prior = result.get("shell_result", {})
            for launch, output in ((prior.get("turn"), prior), (turn, result)):
                if output.get("exit_code") == 0 and not output.get("timed_out") and not output.get("output_flood"):
                    match = shared_match(actor, (e for e in opens if e["turn"] == launch),
                                         self.jobs, self.owners, self.delivered_ms, by_digest=self.by_digest)
                    if match:
                        break
        # A duplicate follows the public result but is not an original submission.
        own = [jid for jid in pending if self.owners[jid] == actor]
        self.history.update(actor, turn, self.jobs, own, result, updates,
                            match=match, job_view=self._job_view, reply_ns=reply_ns)
        if not pending:
            return updates
        shown = {s["job_id"] for s in updates["portfolio"]["projects"].values()}
        recent = updates.get("recent_jobs", result.get("recent_jobs", []))
        for view in (result, result.get("job", {}), *recent):
            if view.get("state") == "delivered":
                shown.add(view["job_id"])
        fields = ("job_id", "task", "valid", "quality", "public_points",
                  "selected_on_delivery", "public_team_delta", "error")
        missing = (self._job_view(actor, jid) for jid in pending if jid not in shown)
        extra = [{k: job[k] for k in fields if k in job} for job in missing]
        pending.clear()
        if extra:
            updates["your_results"] = extra
        return updates

    def response(self, actor, turn):
        self.turns[actor] = turn
        if self.board.completed_ms is not None:
            self.after_completion[actor] += 1

    def notice(self, actor, turn):
        # Count only turns *after* a tool reply has exposed team completion.
        # Concurrent requests may have started before the last delivery.
        self.wake[actor].clear()
        if self.board.completed_ms is not None and actor not in self.informed:
            self.progress.event("notice", actor=actor, turn=turn)
            self.informed[actor] = turn

    def summary(self):
        return self.board.summary(self.after_completion, self.informed, self.turns,
                                  Counter(j["state"] for j in self.jobs.values()))

    def finish(self):
        # A task can be cancelled before its coroutine even reaches its finally block.
        for job in self.jobs.values():
            if job["state"] in ("queued", "running", "awaiting_delivery"):
                self.board.settle(job["job_id"])
                job["state"] = "cancelled"
                self.progress.event("cancelled", job_id=job["job_id"])
        self.pending.clear()
        self._inflight.clear()
        self._followers.clear()

    def _availability_error(self, task):
        if not isinstance(task, str) or task not in self.board.projects:
            return {"ok": False, "error": "Unknown project"}
        if time.monotonic() - self.started < self.board.projects[task]["release_seconds"]:
            return {"ok": False, "error": "Project has not opened yet"}

    def _job_view(self, actor, jid):
        job = self.jobs[jid].copy()
        if self.owners[jid] != actor:
            # Evaluator errors may quote arbitrary output from the submitted
            # program. The common scoreboard must not double as a message bus.
            job.pop("error", None)
            job.pop("candidate_sha256", None)
        return job

    def _recent_view(self, actor):
        return [self._job_view(actor, key) for key in _recent_keys(self.jobs)]

    async def submit(self, actor, turn, task, *, replace_if_tied_with=None):
        if error := self._availability_error(task):
            return error
        snap = await self.sandbox.snapshot(actor, task)
        if not snap.get("ok"):
            raise RuntimeError(snap.get("error", "Snapshot failed"))
        if "candidate" not in snap:
            return {"ok": False, "error": snap.get("candidate_error", "Project file not found")}
        text = snap["candidate"]
        digest = sha256(text.encode()).hexdigest()
        target = _optional_id(replace_if_tied_with)
        if existing := self.versions.get((task, digest)):
            if target is not None and self.jobs[existing].get("replace_if_tied_with") != target:
                return {"ok": False, "job_id": existing, "error": "This version has already been submitted. "
                        "Only new versions can specify a tie replacement"}
            if self.owners[existing] != actor:
                # Count each byte-identical version once across members.
                # Neither retries nor independent ties constitute a duplicate.
                if existing not in self._duplicates:
                    self._duplicates.add(existing)
                    self._record(task, duplicate_versions=1)
                if existing in self._inflight:
                    self._followers.setdefault(existing, set()).add(actor)
            return {"ok": True, "reused": True, **self._job_view(actor, existing)}
        # Snapshotting may itself cross the cutoff. Existing versions above
        # need no new evaluation and keep their original delivery time.
        if not self._time_for_new_job(time.monotonic()):
            return {"ok": False, "error": "Too little time remains to deliver a new evaluation before the deadline."}
        if target is not None and target != self.board.leaders.get(task):
            return {"ok": False, "error": "Expected this project's current job ID in replace_if_tied_with, "
                    "or an empty string for a standard submission"}
        revision = {"replace_if_tied_with": target} if target is not None else {}
        if self.pending[actor] >= self.cfg["max_pending_per_member"]:
            return {"ok": False, "error": "Pending job limit reached"}
        jid = f"j{len(self.jobs) + 1}"
        self.versions[task, digest] = jid
        self.by_digest[digest].append(jid)
        self.owners[jid] = actor
        self.board.enqueue(jid)
        job = self.jobs[jid] = {"job_id": jid, "task": task, "state": "queued", "candidate_sha256": digest,
                                "score_eligible": self.board.eligible(jid), **revision}
        self._inflight[jid] = self.progress.event("queued", job_id=jid, actor=actor, turn=turn, project=task,
                                                  candidate_sha256=digest, text=text, **revision)
        self.pending[actor] += 1
        self._record(task, submitted=1)
        self.group.create_task(self._evaluate(job, actor, text))
        return {"ok": True, **job}

    async def _evaluate(self, job, actor, text):
        jid, task = job["job_id"], job["task"]
        try:
            slots = self.workers
            if self.local_checks is not None and separate_check(self.board.projects[task]):
                slots = self.local_checks
            async with slots:
                job["state"] = "running"
                started_ms = self.progress.event("started", job_id=jid)
                if wait_seconds := (started_ms - self._inflight[jid]) // 1000:
                    self._record(task, wait_seconds=wait_seconds)
                result = await evaluate_public(task, text, self.info, case_workers=self.cfg.get("dev_case_workers", 1))
                self.progress.event("computed", job_id=jid)
            # Occupy a worker only for computation, not the controlled delivery delay.
            job["state"] = "awaiting_delivery"
            await asyncio.sleep(self.cfg["delivery_delay_seconds"])
            value = measure(self.board.projects[task], result) if result["valid"] else None
            if time.monotonic() - self.started >= self.horizon:
                return
            when = self.progress.event("delivered", job_id=jid, verdict=result)
            self.delivered_ms[jid] = when
            job.update(state="delivered", valid=result["valid"])
            changes = {"delivered": 1}
            if value is not None:
                project = self.board.projects[task]
                points = project_points(project, value)
                before = self.board.best.get(task)
                selected = self.board.deliver(task, jid, value, when,
                                              replace_if_tied_with=job.get("replace_if_tied_with"))
                # Measure the realized change in delivery order. Subtract
                # exact fractions before converting for display, including
                # when the two qualities round to the same float.
                previous = project_points(project, before) if before is not None else 0
                delta = (points - previous) / len(self.board.projects) if selected else 0
                if delta:
                    changes["public_team_delta"] = delta
                if before == value:
                    changes["matched_best"] = 1
                job.update(quality=float(value), quality_exact=str(value), public_points=float(points),
                           selected_on_delivery=selected, public_team_delta=float(delta))
            else:
                changes["invalid"] = 1
                self.board.settle(jid)
                job["error"] = str(result.get("error", "Invalid submission"))[:500]
            self._record(task, **changes)
            self._delivered[actor].append(jid)
            for follower in self._followers.get(jid, ()):
                self._delivered[follower].append(jid)
            self._notify_result(jid, self.active)
        finally:
            # A delivery can happen between the watchdog's final two samples
            # even when all participants have already exited.
            self.last_activity = time.monotonic()
            self.pending[actor] -= 1
            del self._inflight[jid]
            self._followers.pop(jid, None)
            if job["state"] != "delivered":
                self.board.settle(jid)
                job["state"] = "cancelled"
                self.progress.event("cancelled", job_id=jid)
                self._release_idle_waiters()
                self._notify_result(jid, self.waiting)

    async def dispatch(self, actor, turn, name, args):
        if name == "submit_evaluation":
            return await self.submit(actor, turn, args.get("task"),
                                     replace_if_tied_with=args.get("replace_if_tied_with"))
        jid = _optional_id(args.get("job_id"))
        if jid is not None and (not isinstance(jid, str) or jid not in self.jobs):
            return {"ok": False, "error": "Unknown job_id",
                    "hint": "Omit job_id or leave it empty for general updates."}
        result = {"ok": True}
        task = _optional_id(args.get("task"))
        if name == "project_status" and task is not None:
            if error := self._availability_error(task):
                return error
            result["brief"] = OBJECTIVES[task].instructions(submit_path=self.board.projects[task]["path"])
        if name == "wait":
            seconds = args.get("seconds")
            if type(seconds) not in (int, float) or not 0 < seconds <= self.horizon:
                return {"ok": False, "error": f"Expected seconds in (0, {self.horizon}]"}
            result["wake_reason"] = await self._wait(actor, seconds, jid)
        if jid:
            result["job"] = self._job_view(actor, jid)
        else:
            result["recent_jobs"] = self._recent_view(actor)
        self.wake[actor].clear()
        return result

    async def _wait(self, actor, seconds, jid):
        signal = self.wake[actor]
        elapsed = time.monotonic() - self.started
        delay = min((p["release_seconds"] - elapsed for p in self.board.projects.values()
                     if p["release_seconds"] > elapsed), default=math.inf)
        opening = not jid and delay <= seconds
        self.waiting.add(actor)
        if jid:
            self._wait_target[actor] = jid
        try:
            async with asyncio.timeout(delay if opening else seconds):
                while True:
                    if jid and self.jobs[jid]["state"] in ("delivered", "cancelled"):
                        return "result"
                    if not jid and self.bus.unread_badge(actor):
                        return "message"
                    if not jid and actor in self.shell_ready:
                        return "shell"
                    if jid:
                        signal.clear()
                    else:
                        self._release_idle_waiters()
                    await signal.wait()
                    if not jid:
                        signal.clear()
                        if self.bus.unread_badge(actor):
                            return "message"
                        if actor in self.shell_ready:
                            return "shell"
                        return "no_pending_events" if actor in self.idle_wakeups else "result"
        except TimeoutError:
            return "project_opened" if opening else "timeout"
        finally:
            self.last_activity = time.monotonic()
            self.waiting.discard(actor)
            self._wait_target.pop(actor, None)
            self.idle_wakeups.discard(actor)
