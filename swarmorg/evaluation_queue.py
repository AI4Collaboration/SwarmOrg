"""Cohort-local public evaluation and interruptible, model-free waiting."""
import asyncio
from collections import Counter
from hashlib import sha256
import json
import math
from pathlib import Path
import secrets
import time

from swarmorg.portfolio import Board, WORKER_MB, measure
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import checked_verdict, parse_candidate, unique_fields


def queue_tools(objective):
    job = {"type": "string", "description": "Job identifier returned by submit_evaluation."}
    project = {"type": "string", "enum": list(objective["projects"])}
    return [
        {"name": "submit_evaluation",
         "description": "Submit an immutable copy of your project file for asynchronous public evaluation.",
         "parameters": {"type": "object", "properties": {"task": project},
                        "required": ["task"]}},
        {"name": "project_status",
         "description": "See the team's results. Specify a task for its brief or a job_id for its result.",
         "parameters": {"type": "object", "properties": {"job_id": job, "task": project}}},
        {"name": "wait",
         "description": "Pause until a project opens, a message or result arrives, or the specified seconds elapse. "
                        "With job_id, wait for that job instead of general updates.",
         "parameters": {"type": "object", "properties": {"job_id": job, "seconds": {"type": "number", "exclusiveMinimum": 0}},
                        "required": ["seconds"]}},
    ]


async def evaluate_public(task, text, sandbox):
    """No private mount, no actor filesystem, no execution of submitted programs on the host."""
    try:
        candidate = await asyncio.to_thread(parse_candidate, task, text)
    except ValueError as exc:
        return {"valid": False, "error": str(exc)[:500]}
    if candidate.code is None:
        return {"valid": True, **candidate.score()}
    name = "swarmorg-eval-" + secrets.token_hex(12)
    worker = sha256(Path(__file__).with_name("eval_worker.py").read_bytes()).hexdigest()
    cmd = ["docker", "run", "--name", name, "--rm", "--init", "-i", "--network=none", "--read-only",
           "--user", "65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
           f"--memory={WORKER_MB}m", "--pids-limit=128", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m",
           sandbox["image_id"], "python3", "-I", "-B", "/opt/swarmorg/benchmarks/eval_worker.py",
           "--batch", "--split", "dev", "--public-manifest", sandbox["public_sha256"], "--worker-sha256", worker]
    process = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        payload = json.dumps({"task": task, "split": "dev", "code": candidate.code}).encode() + b"\n"
        async with asyncio.timeout(180):
            out, err = await process.communicate(payload)
        if process.returncode:
            raise RuntimeError(f"Public evaluator failed: {err[-500:].decode(errors='replace')}")
        return checked_verdict(json.loads(out, object_pairs_hook=unique_fields))
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
            cleanup = await asyncio.create_subprocess_exec("docker", "rm", "-f", name,
                                                           stdout=asyncio.subprocess.DEVNULL,
                                                           stderr=asyncio.subprocess.DEVNULL)
            await cleanup.wait()


class EvaluationQueue:
    """All mutations occur on the cohort event loop. Each job belongs to its TaskGroup."""

    def __init__(self, registration, sandbox, progress, bus):
        self.cfg = registration["objective"]["settings"]
        self.board = Board(registration["objective"]["projects"], freeze=self.cfg["freeze_on_acceptance"])
        self.info = registration["sandbox"]
        self.sandbox, self.progress, self.bus = sandbox, progress, bus
        self.group = None
        self.workers = asyncio.Semaphore(self.cfg["workers"])
        self.jobs, self.versions = {}, {}
        self.pending = Counter()
        self.wake = {a: asyncio.Event() for a in bus.actors}
        self.waiting = set()
        self.started = progress.start
        self.last_activity = self.started
        self.horizon = registration["cohort_seconds"]
        self.after_completion = Counter()
        self.turns, self.informed = {}, {}

    @property
    def busy(self):
        return bool(self.waiting or self.pending.total())

    def notify_messages(self):
        for actor in self.waiting:
            if self.bus.unread_badge(actor):
                self.wake[actor].set()

    def state(self):
        elapsed = time.monotonic() - self.started
        state = self.board.status()
        for task, project in self.board.projects.items():
            if (delay := project["release_seconds"] - elapsed) > 0:
                state["projects"][task]["opens_in_seconds"] = math.ceil(delay)
        return {**state, "pending_jobs": self.pending.total(),
                "seconds_remaining": max(0, math.ceil(self.horizon - elapsed))}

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
            if job["state"] in ("queued", "running"):
                job["state"] = "cancelled"
                self.progress.event("cancelled", job_id=job["job_id"])
        self.pending.clear()

    def _availability_error(self, task):
        if not isinstance(task, str) or task not in self.board.projects:
            return {"ok": False, "error": "Unknown project"}
        if time.monotonic() - self.started < self.board.projects[task]["release_seconds"]:
            return {"ok": False, "error": "Project has not opened yet"}

    async def submit(self, actor, turn, task):
        if error := self._availability_error(task):
            return error
        snap = await self.sandbox.snapshot(actor, task)
        if not snap.get("ok"):
            raise RuntimeError(snap.get("error", "Snapshot failed"))
        if "candidate" not in snap:
            return {"ok": False, "error": snap.get("candidate_error", "Project file not found")}
        text = snap["candidate"]
        digest = sha256(text.encode()).hexdigest()
        if existing := self.versions.get((task, digest)):
            return {"ok": True, "reused": True, **self.jobs[existing]}
        if self.pending[actor] >= self.cfg["max_pending_per_member"]:
            return {"ok": False, "error": "Pending job limit reached"}
        jid = f"j{len(self.jobs) + 1}"
        self.versions[task, digest] = jid
        job = self.jobs[jid] = {"job_id": jid, "task": task, "state": "queued", "candidate_sha256": digest}
        self.progress.event("queued", job_id=jid, actor=actor, turn=turn, project=task,
                            candidate_sha256=digest, text=text)
        self.pending[actor] += 1
        self.group.create_task(self._evaluate(job, actor, text))
        return {"ok": True, **job}

    async def _evaluate(self, job, actor, text):
        jid, task = job["job_id"], job["task"]
        try:
            async with self.workers:
                job["state"] = "running"
                self.progress.event("started", job_id=jid)
                result = await evaluate_public(task, text, self.info)
                self.progress.event("computed", job_id=jid)
            # Occupy a worker only for computation, not the controlled delivery delay.
            await asyncio.sleep(self.cfg["delivery_delay_seconds"])
            value = measure(self.board.projects[task], result) if result["valid"] else None
            when = self.progress.event("delivered", job_id=jid, verdict=result)
            job.update(state="delivered", valid=result["valid"])
            if value is not None:
                job.update(quality=float(value), quality_exact=str(value))
                self.board.deliver(task, jid, value, when)
            else:
                job["error"] = str(result.get("error", "Invalid submission"))[:500]
            for signal in self.wake.values():
                signal.set()
        finally:
            # A delivery can happen between the watchdog's final two samples
            # even when all participants have already exited.
            self.last_activity = time.monotonic()
            self.pending[actor] -= 1
            if job["state"] != "delivered":
                job["state"] = "cancelled"
                self.progress.event("cancelled", job_id=jid)

    async def dispatch(self, actor, turn, name, args):
        if name == "submit_evaluation":
            return await self.submit(actor, turn, args.get("task"))
        jid = args.get("job_id")
        if jid is not None and (not isinstance(jid, str) or jid not in self.jobs):
            return {"ok": False, "error": "Unknown job_id"}
        result = {"ok": True}
        if name == "project_status" and "task" in args:
            task = args["task"]
            if error := self._availability_error(task):
                return error
            result["brief"] = OBJECTIVES[task].instructions(submit_path=self.board.projects[task]["path"])
        if name == "wait":
            seconds = args.get("seconds")
            if type(seconds) not in (int, float) or not 0 < seconds <= self.horizon:
                return {"ok": False, "error": f"Expected seconds in (0, {self.horizon}]"}
            result["wake_reason"] = await self._wait(actor, seconds, jid)
        if jid:
            result["job"] = self.jobs[jid].copy()
        else:
            result["recent_jobs"] = [j.copy() for j in list(self.jobs.values())[-8:]]
        self.wake[actor].clear()
        return result

    async def _wait(self, actor, seconds, jid):
        signal = self.wake[actor]
        elapsed = time.monotonic() - self.started
        delay = min((p["release_seconds"] - elapsed for p in self.board.projects.values()
                     if p["release_seconds"] > elapsed), default=math.inf)
        opening = not jid and delay <= seconds
        self.waiting.add(actor)
        try:
            async with asyncio.timeout(delay if opening else seconds):
                while True:
                    if jid and self.jobs[jid]["state"] == "delivered":
                        return "result"
                    if not jid and self.bus.unread_badge(actor):
                        return "message"
                    if jid:
                        signal.clear()
                    await signal.wait()
                    if not jid:
                        signal.clear()
                        return "message" if self.bus.unread_badge(actor) else "result"
        except TimeoutError:
            return "project_opened" if opening else "timeout"
        finally:
            self.last_activity = time.monotonic()
            self.waiting.discard(actor)
