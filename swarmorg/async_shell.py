"""Allow non-file tools while the member's one sandbox command is running."""
import asyncio

from swarmorg.portfolio import SHELL_YIELD_SECONDS


class AsyncShell:
    def __init__(self, service, timeline):
        self.service = service
        self.timeline = timeline
        self.pending = {}

    async def _run(self, actor, turn, start, invoke):
        # This uses the ordinary sandbox entry point and its launch-turn budget.
        result = await invoke()
        if actor in self.pending:
            self.timeline.record("shell_end", actor, turn, start_seq=start,
                                 exit_code=result["exit_code"], timed_out=result.get("timed_out", False))
            self.service.shell_finished(actor)
        return result

    def _collect(self, actor):
        turn, task = self.pending.pop(actor)
        self.service.shell_ready.discard(actor)
        return {"turn": turn, **task.result()}

    async def dispatch(self, actor, turn, start, name, invoke, *, may_yield):
        prior = None
        # Never race a second writer or snapshot a half-written submission.
        # Waiting for an earlier command is outside the new call's budget.
        if actor in self.pending and name in ("bash", "submit_evaluation"):
            await self.pending[actor][1]
            prior = self._collect(actor)

        stamps = {}
        if name == "bash" and may_yield:
            task = self.service.group.create_task(self._run(actor, turn, start, invoke))
            await asyncio.wait({task}, timeout=SHELL_YIELD_SECONDS)
            if task.done():
                result = task.result()
            else:
                self.pending[actor] = (turn, task)
                self.service.shell_running.add(actor)
                stamps["shell_yield"] = True
                result = {"ok": True}
        else:
            result = await invoke()

        if actor in self.pending:
            launch, task = self.pending[actor]
            if task.done():
                prior = self._collect(actor)
            else:
                result["shell_running"] = {"turn": launch}
        if prior is not None:
            result["shell_result"] = prior
            stamps["shell_return"] = prior["turn"]
        return result, stamps

    async def drain(self, actor):
        # No new model call after exit. Already launched work still has its
        # original command timeout and is cancelled at the cohort deadline.
        if actor in self.pending:
            _, task = self.pending[actor]
            await asyncio.gather(task, return_exceptions=True)
            self.pending.pop(actor)
            self.service.shell_ready.discard(actor)
