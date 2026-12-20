"""One independent Claude Code subscription rollout (preview by default)."""
import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import time

from swarmorg import evidence, run, settings
from swarmorg.client import RunBudget


SDK = Path(__file__).with_name("claude_sdk")
SYSTEM = "You are an assistant. Use only the provided tools."
SUITE = "claude-code-subscription"
ENV_KEYS = ("HOME", "USER", "PATH", "LOGNAME", "LANG", "TMPDIR", "LC_ALL")


def plan(cfg, alias, task, population):
    model, = settings.select_models(cfg, [alias])
    if model["alias"] not in ("haiku", "opus") or not model["catalog_id"].startswith("anthropic/claude-"):
        raise ValueError("Select haiku or opus from the Claude catalog")
    if population not in cfg["focused"]["populations"]:
        raise ValueError("Select a regular focused population")
    run.build_suite_plan(cfg=cfg, models=[model], tasks=[task], populations=[population], repeats=1)
    native = model["catalog_id"].removeprefix("anthropic/").replace(".", "-")
    return {"suite": SUITE, "model": native, "alias": model["alias"], "catalog_id": model["catalog_id"],
            "task": task, "population": population, "max_turns_per_agent": cfg["max_turns_per_agent"],
            "cohort_seconds": cfg["cohort_seconds"], "system_prompt": SYSTEM, "attempts": 1}


def register(reg, harness):
    sources = [Path(__file__), SDK / "bridge.mjs", SDK / "protocol.mjs", SDK / "package.json", SDK / "package-lock.json"]
    harness = {**harness, "name": SUITE, "system_prompt": SYSTEM, "thinking": "Claude Code default",
               "sources": {p.name: evidence.file_sha256(p) for p in sources}}
    identity = [reg["matrix_sha256"], harness]
    reg.update(suite=SUITE, harness=harness, swarmorg_catalog_id=reg["catalog_id"], catalog_id=reg["model"],
               matrix_sha256=hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
               pacing=None, scheduler={"cohort_concurrency": 1}, gateway_limits=None, api_base_sha256=None,
               prompt_cache="Claude Code native", cache_hints=[], thinking_level=None,
               max_retries="Claude Code native", max_attempts=1, started_unix=time.time())


class ClaudeSessions:
    """Map each private SwarmOrg conversation to one persistent native SDK query."""

    def __init__(self, inputs, reg, tools, proc):
        self.by_prompt = {p[0]: a for a, p in inputs["prompts"].items() if len(p) == 1}
        if set(self.by_prompt.values()) != set(inputs["actors"]):
            raise ValueError("Expected one unique opening per actor")
        self.reg, self.tools, self.proc = reg, tools, proc
        self.requests = {}
        self.turns = Counter()
        self.queues = {a: asyncio.Queue() for a in inputs["actors"]}
        self.budget = RunBudget()
        self.closing = False

    def send(self, **item):
        self.proc.stdin.write((json.dumps(item) + "\n").encode())

    async def read(self):
        try:
            while line := await self.proc.stdout.readline():
                event = json.loads(line)
                if event["type"] == "error":
                    raise RuntimeError(event["reason"])
                actor = event["actor"]
                if event["type"] == "tick":
                    self.requests[actor].on_stream_output()
                elif event["type"] == "turn":
                    self.queues[actor].put_nowait(event)
                else:
                    raise RuntimeError("Unknown Claude Code event")
            if not self.closing:
                raise RuntimeError("Claude Code bridge exited early")
        except Exception as exc:
            for queue in self.queues.values():
                queue.put_nowait(exc)
            raise

    def retire(self, actor):
        if not self.closing and self.proc.returncode is None and not self.proc.stdin.is_closing():
            self.send(type="retire", actor=actor)

    async def chat_completion(self, req):
        messages = req["messages"]
        actor = self.by_prompt[messages[0]["content"]]
        if req["tools"] != self.tools or req["model"] != self.reg["model"]:
            raise ValueError("Unregistered model or tools")
        if actor not in self.requests:
            if len(messages) != 1:
                raise ValueError("Expected a fresh conversation")
            self.requests[actor] = req
            asyncio.current_task().add_done_callback(lambda _: self.retire(actor))
            if len(self.requests) == len(self.queues):
                self.send(type="start", prompts={a: p for p, a in self.by_prompt.items()})
        else:
            start = len(messages)
            while start and messages[start - 1]["role"] == "tool":
                start -= 1
            if self.requests[actor] is not req or start == len(messages):
                raise ValueError("Expected tool results in the same conversation")
            self.send(type="reply", actor=actor, replies=messages[start:])
        async with asyncio.timeout(self.reg["request_timeout_seconds"]):
            await self.proc.stdin.drain()
            event = await self.queues[actor].get()
        if isinstance(event, Exception):
            raise event
        self.turns[actor] += 1
        if event["number"] != self.turns[actor]:
            raise RuntimeError("Out-of-order Claude Code response")
        return event["data"]


@asynccontextmanager
async def sessions(inputs, reg, tools, out_dir):
    node, claude = shutil.which("node"), shutil.which("claude")
    if not node or not claude:
        raise RuntimeError("Install Node.js and Claude Code before execution")
    native = out_dir / "native"
    native.mkdir(mode=0o700)
    # Never inherit provider credentials, gateway routing, NODE_OPTIONS or shell hooks.
    env = {k: os.environ[k] for k in ENV_KEYS if k in os.environ}
    with (native / "bridge.stderr").open("xb") as err:
        proc = await asyncio.create_subprocess_exec(
            node, str(SDK / "bridge.mjs"), cwd=native, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=err, limit=8 * 1024 * 1024)
    reader = None
    try:
        client = ClaudeSessions(inputs, reg, tools, proc)
        client.send(type="init", bin=claude, model=reg["model"], system=SYSTEM, actors=inputs["actors"],
                    tools=tools, logDir=str(native), maxTurns=reg["max_turns_per_agent"], maxTokens=reg["max_output_tokens"])
        line = await asyncio.wait_for(proc.stdout.readline(), reg["request_timeout_seconds"])
        ready = json.loads(line) if line else {}
        if ready.get("type") == "error":
            raise RuntimeError(ready["reason"])
        if ready.get("type") != "ready" or ready.get("count") != len(inputs["actors"]):
            raise RuntimeError("Claude Code preflight failed. Check SDK install, login, plan limits and MCP tools.")
        register(reg, ready["harness"])
        reader = asyncio.create_task(client.read())
        yield client
    finally:
        if reader:
            client.closing = True
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 15)
        except TimeoutError:
            proc.kill()
            await proc.wait()
        if reader:
            await reader
            if proc.returncode:
                raise RuntimeError("Claude Code bridge failed")


async def collect(cfg, selection, root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    out = root / "raw" / SUITE
    model = {"alias": selection["alias"], "catalog_id": selection["catalog_id"], "model_id": selection["model"]}
    try:
        summary = await run.run_cohort(
            task_id=selection["task"], population=selection["population"], model_cfg=model,
            cfg=cfg, api_key="", out_dir=out, session_factory=sessions,
            sandbox_budget=run.sandbox_budget_mb(cfg, docker=True))
        if summary["complete"]:
            evidence.require_complete_source(out, summary)
            for actor in summary["finished"]:
                path = out / "native" / f"{actor}.jsonl"
                if not path.is_file() or path.is_symlink() or not path.stat().st_size:
                    raise RuntimeError(f"Missing native events for {actor}")
    except BaseException:
        # A late SDK failure can arrive after the host has exported its final state.
        path = out / "summary.json"
        if path.is_file() and (saved := json.loads(path.read_bytes())).get("complete"):
            saved.update(complete=False, reason="subscription_evidence_error")
            evidence.write_json(path, saved)
        raise
    finally:
        if out.exists():
            manifest = evidence.archive_cohort(out, root / "archives", remove_source=False)
    if not summary["complete"]:
        raise RuntimeError(f"Incomplete rollout ({summary['reason']}). Preserved attempt in {root}")
    archive = root / "archives" / manifest["archive"]
    evidence.verified_archive_digest(archive, require_complete=True)
    math = run.OBJECTIVES[selection["task"]].verification == "exact_math"
    review = run.analyze_cohort(archive, include_scores=math, audit_turns=True)
    evidence.write_json(root / "review.json", review)
    return archive


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--model", required=True, choices=["haiku", "opus"])
    parser.add_argument("--task", required=True, choices=run.TASKS)
    parser.add_argument("--population", required=True, type=int)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--allow-subscription", action="store_true")
    args = parser.parse_args(argv)
    if args.execute != args.allow_subscription:
        parser.error("Execution requires both --execute and --allow-subscription")
    cfg = settings.load_config()
    cfg.update(api_base="", prompt_cache="off")
    root = args.out.expanduser().resolve()
    if root.is_relative_to(run.REPO) or any((p / ".git").exists() for p in (root, *root.parents)):
        parser.error("Choose an output directory outside Git")
    if root.exists():
        parser.error("Choose a fresh output directory for each attempt")
    try:
        selection = plan(cfg, args.model, args.task, args.population)
    except ValueError as exc:
        parser.error(str(exc))
    if args.execute:
        print(asyncio.run(collect(cfg, selection, root)))
    else:
        print(json.dumps({**selection, "dry_run": True, "out": str(root)}, indent=2))


if __name__ == "__main__":
    main()
