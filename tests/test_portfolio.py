"""Persistent projects, public evaluation, offline replay and real sandbox regressions."""
import asyncio
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from fractions import Fraction
import gzip
import io
import json
from pathlib import Path
import tarfile
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from swarmorg import portfolio, run
from swarmorg.analyze import analyze_cohort
from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.comms import MessageBus
from swarmorg.evaluation_queue import EvaluationQueue, evaluate_public
from swarmorg.progress import ProgressLog, score_progress, at_tokens
from swarmorg.sandbox import SwarmOrgSandbox
from swarmorg.tasks import PROJECT, TASKS
from tests._docker import docker_test

CAP = "open-cap-set"
GIRTH = "open-extremal-girth5"
MIN = "open-erdos-autocorrelation"
CODE = "adrs-cant-be-late"
ALE = "ale-ahc002"
A, B = "Research01", "Research02"
CAP1 = '{"vectors":["00000000"]}'
CAP2 = '{"vectors":["00000000","00000001"]}'
EDGE = '{"edges":[[0,1]]}'


def config(*tasks):
    cfg = run.load_config()
    cfg["portfolio_tasks"] = list(tasks or (CAP, GIRTH))
    cfg["portfolio"]["delivery_delay_seconds"] = 0
    return cfg


def inputs(cfg):
    return portfolio.build_inputs(run._portfolio(cfg), 2, turns=50, timeout=30, seconds=7200)


@docker_test
class PortfolioDockerTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_shared_read_is_attributed_to_completion_not_launch(self):
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", .1))
        cfg = config()
        cfg["portfolio"].update(async_shell=True, history_trigger="shared_open", history_event="unexplained")
        model = run.select_models(cfg)[0]
        path = inputs(cfg)["objective"]["projects"][CAP]["path"]
        published, waiting = asyncio.Event(), asyncio.Event()
        replies = {}

        async def reply(req):
            msgs = req["messages"]
            actor = msgs[0]["content"].split("You are ")[1].split(",")[0]
            turn = 1 + sum(m["role"] == "assistant" for m in msgs)
            replies[actor] = [json.loads(m["content"]) for m in msgs if m["role"] == "tool"]
            actions = []
            if actor == A:
                if turn == 1:
                    actions = [("bash", {"command": f"echo '{CAP1}' > {path} && cp {path} {PROJECT}/draft"}),
                               ("submit_evaluation", {"task": CAP}), ("wait", {"seconds": 5, "job_id": "j1"})]
                elif turn == 2:
                    published.set()
                    await asyncio.wait_for(waiting.wait(), 5)
                    actions = [("bash", {"command": f"touch {PROJECT}/go"})]
            elif turn == 1:
                await asyncio.wait_for(published.wait(), 5)
                cmd = f"until test -f {PROJECT}/go; do sleep .02; done; cat {PROJECT}/draft"
                actions = [("bash", {"command": cmd})]
            elif turn == 2:
                actions = [("project_status", {})]
            elif turn == 3:
                waiting.set()
                actions = [("wait", {"seconds": 5})]
            calls = [{"id": f"{turn}-{i}", "function": {"name": name, "arguments": json.dumps(args)}}
                     for i, (name, args) in enumerate(actions)]
            msg = {"role": "assistant", "content": "Done", "tool_calls": calls}
            return {"model": model["model_id"], "usage": {"total_tokens": 2},
                    "choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}]}

        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "async"
        result = await run.run_cohort(task_id="portfolio", cfg=cfg, population=2, model_cfg=model,
                                      api_key="unused", out_dir=out, client=Mock(chat_completion=reply))
        self.assertTrue(result["complete"], result["errors"])
        start, status, done = replies[B]
        for row in (start, status):
            self.assertEqual(row["shell_running"]["turn"], 1)
            self.assertNotIn("shared_version", row["portfolio"])
        self.assertEqual(done["shell_result"]["stdout"].strip(), CAP1)
        self.assertEqual(done["wake_reason"], "shell")
        self.assertEqual(done["portfolio"]["shared_version"]["job_id"], "j1")
        report = analyze_cohort(out, audit_turns=True, include_scores=True)
        handoff = report["progress"]["feedback"]["shared_version"]
        self.assertEqual((handoff["actor"], handoff["turn"]), (B, 3))
        rows = list(map(json.loads, (out / "timeline.jsonl").read_text().splitlines()))
        self.assertEqual(rows[handoff["open_seq"] - 1]["turn"], 1)

    async def test_shared_open_uses_actual_command_and_replays_the_discrepancy(self):
        cfg = config()
        cfg["portfolio"].update(history_trigger="shared_open", history_event="unexplained")
        cfg["max_turns_per_agent"] = 6
        model = run.select_models(cfg)[0]
        published = asyncio.Event()
        received = {}
        path = inputs(cfg)["objective"]["projects"][CAP]["path"]

        async def reply(req):
            msgs = req["messages"]
            actor = msgs[0]["content"].split("You are ")[1].split(",")[0]
            turn = 1 + sum(m["role"] == "assistant" for m in msgs)
            received[actor] = [json.loads(m["content"]) for m in msgs if m["role"] == "tool"]
            actions = []
            if actor == A and turn == 1:
                actions = [("bash", {"command": f"echo '{CAP1}' > {path} && cp {path} {PROJECT}/draft"}),
                           ("submit_evaluation", {"task": CAP}), ("wait", {"seconds": 5, "job_id": "j1"})]
            elif actor == A:
                published.set()
            elif turn == 1:
                await asyncio.wait_for(published.wait(), timeout=10)
                actions = [("bash", {"command": f"cat {PROJECT}/draft && false"}),
                           ("bash", {"command": "true"}),
                           ("bash", {"command": f"cat {PROJECT}/draft"})]
            elif turn == 2:
                actions = [("project_status", {"job_id": "j1"}), ("project_status", {})]
            msg = {"role": "assistant", "content": "Done"}
            if actions:
                msg["tool_calls"] = [{"id": f"{turn}-{i}",
                                     "function": {"name": name, "arguments": json.dumps(args)}}
                                    for i, (name, args) in enumerate(actions)]
            return {"model": model["model_id"], "choices": [{"message": msg,
                    "finish_reason": "tool_calls" if actions else "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1}}

        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "evidence"
            await run.run_cohort(task_id="portfolio", cfg=cfg, population=2, model_cfg=model,
                                 api_key="unused", out_dir=folder, client=Mock(chat_completion=reply))
            failed, idle, opened, lookup, again = received[B]
            for r in (failed, idle, lookup):
                self.assertNotIn("recent_history", r["portfolio"])
                self.assertNotIn("shared_version", r["portfolio"])
            self.assertEqual(opened["stdout"].strip(), CAP1)
            self.assertEqual(opened["recent_jobs"], [])
            self.assertEqual(opened["portfolio"]["shared_version"], dict(job_id="j1", task=CAP, path="draft"))
            self.assertTrue(lookup["job"]["valid"])
            self.assertNotIn("candidate_sha256", lookup["job"])
            self.assertEqual(again["recent_jobs"], [])
            audited = analyze_cohort(folder, include_scores=True, audit_turns=True)
            feedback = audited["progress"]["feedback"]
            h = feedback["shared_version"]
            self.assertEqual((h["submitter"], h["actor"], h["turn"], h["later_responses"]), (A, B, 1, 2))
            self.assertFalse(h["listed"])
            self.assertTrue(h["on_board"])
            self.assertEqual(h["first_lookup"]["turn"], 2)
            self.assertEqual(len(feedback["history_exposures"]), 1)
            self.assertEqual(audited["progress"]["best"]["job_id"], "j1")
            # Only the exact shell that showed the version can justify the exposure.
            journal = folder / "timeline.jsonl"
            rows = [json.loads(line) for line in journal.read_text().splitlines()]
            rows[h["open_seq"] - 1]["sha256"] = "0" * 64
            journal.write_text("".join(json.dumps(r) + "\n" for r in rows))
            with self.assertRaisesRegex(ValueError, "shared file open"):
                analyze_cohort(folder, include_scores=True, audit_turns=True)

    async def test_cross_uid_git_history_private_snapshots_and_isolated_public_worker(self):
        cfg = config(CAP, GIRTH, CODE)
        material = inputs(cfg)
        sb = SwarmOrgSandbox(material, cfg)
        self.addAsyncCleanup(asyncio.to_thread, sb.close)
        info = await asyncio.to_thread(sb.start)
        opens, closes = [], []
        sb.on_project_open, sb.on_project_close_write = opens.append, closes.append

        async def shell(actor, cmd):
            reply = await sb.exec_command(actor, "set -e\n" + cmd, turn=1, candidate_path=None)
            self.assertEqual(reply["exit_code"], 0, reply)
            self.assertNotIn("candidate", reply)
            return reply["stdout"].strip()

        clone = f"git clone --no-local {portfolio.REPOSITORY} work; cd work"
        first = await shell(A, clone + "; echo initial > file; git add file; git commit -qm first; "
                                  "git push origin main; git rev-parse HEAD")
        second = await shell(B, clone + "; grep -qx initial file; echo update >> file; git commit -qam second; "
                                   "git push origin main; git rev-parse HEAD")
        self.assertNotEqual(first, second)
        self.assertEqual(await shell(A, "cd work; git pull --ff-only -q; git log --format=%an; cat file"),
                         f"{B}\n{A}\ninitial\nupdate")
        self.assertTrue(any(e["actor"] == B and e.get("git_oid") == first for e in opens), opens[-4:])
        self.assertTrue(any(e.get("git_oid") == second for e in closes))
        path = material["objective"]["projects"][CAP]["path"]
        await shell(A, f"echo '{CAP1}' > {path}; echo shared > {PROJECT}/common")
        self.assertEqual(await shell(B, f"test ! -e {path}; cat {PROJECT}/common"), "shared")
        for _ in range(2):
            self.assertEqual((await sb.snapshot(A, CAP))["candidate"].strip(), CAP1)
        self.assertNotIn("candidate", await sb.snapshot(B, CAP))
        self.assertNotIn("candidate", await sb.snapshot(A, GIRTH))
        await shell(A, f"ln -sf task.md {path}")
        self.assertIn("candidate_error", await sb.snapshot(A, CAP))
        with self.assertRaises(KeyError):
            await sb.snapshot(A, "../task.md")
        code = 'class SpotPolicy:\n def reset(self): pass\n def step(self,*args): return "ON_DEMAND"'
        path = material["objective"]["projects"][CODE]["path"]
        await shell(A, f"cat > {path} <<'PY'\n{code}\nPY")
        stream = io.BytesIO()
        journal = ProgressLog(stream, "portfolio", time.monotonic(), objective=material["objective"])
        service = EvaluationQueue({**cfg, "objective": material["objective"], "sandbox": info},
                                  sb, journal, MessageBus([A, B]))
        journal.response(A, 1, 100)
        async with asyncio.TaskGroup() as service.group:
            ticket = await service.submit(A, 1, CODE)
            self.assertEqual(ticket["state"], "queued")
            await shell(A, f"echo 'broken revision' > {path}")
        self.assertTrue(service.jobs["j1"]["valid"])
        self.assertNotIn("held_out", str(service.jobs))
        self.assertEqual(score_progress(io.BytesIO(stream.getvalue()))["counts"]["pending_eval"], 1)
        with tempfile.TemporaryDirectory() as tmp:
            def replay():
                private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
                with BenchmarkEvaluator(private, cache_path=Path(tmp) / "fresh.json") as evaluator:
                    return score_progress(io.BytesIO(stream.getvalue()), evaluator=evaluator)

            scored = await asyncio.to_thread(replay)
            self.assertTrue(scored["best"]["held_out"]["valid"])
            self.assertGreater(scored["team_score"], 0)
            self.assertEqual(scored["best"]["candidate_sha256"], ticket["candidate_sha256"])
            await asyncio.to_thread(sb.export_final, Path(tmp))
            with tarfile.open(Path(tmp) / "project.tar.gz") as archive:
                logs = next(m for m in archive if m.name.endswith("shared.git/logs/refs/heads/main"))
                self.assertIn(f"{first} {second}", archive.extractfile(logs).read().decode())


class PortfolioTests(unittest.TestCase):
    def test_cli_opt_in_dry_run_freezes_one_portfolio_and_never_creates_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "preview"
            cmd = ["swarmorg-run", "--portfolio", "--tasks", CAP, GIRTH, "--models", "haiku",
                   "--populations", "16", "--repeats", "1", "--out", str(out)]
            with patch("sys.argv", cmd), redirect_stdout(io.StringIO()) as buffer:
                self.assertEqual(run.main(), 0)
            report = json.loads(buffer.getvalue())
            self.assertTrue(report["minimal_comms"])
            self.assertEqual(report["total_cohorts"], 1)
            self.assertEqual(report["max_agent_turns"], 16 * 50)
            self.assertEqual(set(report["objectives"]["portfolio"]["projects"]), {CAP, GIRTH})
            self.assertTrue(report["requires_allow_paid"])
            self.assertFalse(out.exists())
            for extra in (["--execute"], ["--execute", "--formal"]):
                with patch("sys.argv", cmd + extra), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    run.main()
            self.assertFalse(out.exists())

    def test_entire_catalog_flat_access_unique_filenames_and_no_assigned_work(self):
        cfg = config(*TASKS)
        material = inputs(cfg)
        self.assertEqual(material["startup"][A], material["startup"][B])
        self.assertEqual(material["prompts"][A][0].replace(A, B), material["prompts"][B][0])
        prompt = material["prompts"][A][0]
        self.assertIn("Work together", prompt)
        self.assertIn("one score", prompt)
        self.assertIn("50 turns", prompt)
        self.assertNotRegex(prompt.lower(), r"speciali[sz]|roles?|leaders?|teams? of|divide|workflow|assign")
        specs = material["objective"]["projects"]
        self.assertEqual(set(specs), set(TASKS))
        self.assertEqual(len({v["path"] for v in specs.values()}), len(TASKS))
        for task, spec in specs.items():
            desc = material["startup"][A][f"/workspace/{task}.md"]
            self.assertEqual(Path(spec["path"]).parent, Path("/workspace"))
            self.assertIn(spec["path"], desc)
            self.assertNotIn(spec["objective"]["candidate_path"], desc)
            self.assertNotIn("bash command returns", desc)
        self.assertEqual(set(run.cohort_tools(cfg)[-3]["function"]["parameters"]["properties"]["task"]["enum"]),
                         set(TASKS))

    def test_one_cell_per_population_model_and_repeat_default_unchanged(self):
        plain = run.load_config()
        cfg = config(CAP, GIRTH)
        models = run.select_models(cfg)[:1]
        rows = run.build_suite_plan(cfg=cfg, models=models, repeats=1)
        self.assertEqual([(r["population"], r["task"]) for r in rows], [(16, "portfolio"), (64, "portfolio")])
        with self.assertRaises(ValueError):
            run.build_suite_plan(cfg=cfg, models=models, populations=[128])
        normal = run.build_suite_plan(cfg=plain, models=models, repeats=1, populations=[16], tasks=[CAP, GIRTH])
        self.assertEqual([r["task"] for r in normal], [CAP, GIRTH])
        self.assertEqual([f["function"]["name"] for f in run.cohort_tools(plain)],
                         ["bash", "send_message", "read_messages", "list_channels"])
        ident = run._matrix_digest(cfg)
        self.assertNotEqual(ident, run._matrix_digest(plain))
        cfg["portfolio"]["delivery_delay_seconds"] = 9
        self.assertNotEqual(ident, run._matrix_digest(cfg))
        self.assertNotEqual(ident, run._matrix_digest(config(GIRTH, CAP)))
        cfg["ablation_mode"] = "paired"
        with self.assertRaises(ValueError):
            run._matrix_digest(cfg)

    def test_opening_tool_details_reflect_live_limits_and_scoring_cutoff(self):
        cfg = config(CAP, GIRTH)
        cfg["portfolio"].update(max_pending_per_member=4, delivery_delay_seconds=2.5, freeze_on_acceptance=True)
        material = inputs(cfg)
        prompt, = material["prompts"][A]
        self.assertIn("only previously submitted jobs can still change the score", prompt)
        self.assertNotIn("still improve after all projects are accepted", prompt)
        tools = {t["function"]["name"]: t["function"]["description"] for t in run.cohort_tools(cfg)}
        env = material["startup"][A]["/workspace/environment.txt"]
        for detail in ("4 pending jobs per member", "2.5 seconds after computation"):
            self.assertIn(detail, env)
            self.assertIn(detail, tools["submit_evaluation"])
        for detail in ("Python 3", "g++", "fresh shell"):
            self.assertIn(detail, tools["bash"])
            self.assertIn(detail, env)
        self.assertIn("/workspace/task.md", tools["project_status"])

    def test_invalid_setup_and_memory_reservation(self):
        for tasks in ([CAP], [CAP, CAP], [CAP, "other"]):
            with self.assertRaises(ValueError):
                run._portfolio(config(*tasks))
        for opt in ({"delivery_delay_seconds": -1}, {"workers": True}, {"max_pending_per_member": 0},
                    {"stagger_seconds": -1}, {"stagger_seconds": True}, {"stagger_seconds": 7200},
                    {"targets": {CAP: 0}}, {"targets": {GIRTH: "nan"}}, {"targets": {MIN: 1}},
                    {"release_seconds": {CAP: 2, GIRTH: 3}}, {"release_seconds": {CAP: 7200}}):
            cfg = config()
            cfg["portfolio"].update(opt)
            with self.assertRaises(ValueError):
                run._portfolio(cfg)
        with patch.object(run, "sandbox_budget_mb", return_value=32000):
            compute = lambda cfg: run._memory_plan(cfg, [16])["per_cohort_mb"][16]
            self.assertEqual(compute(config(CODE, CAP)) - compute(config()), portfolio.WORKER_MB)

    def test_single_normalized_score_both_directions_exact_ties_and_no_plateau(self):
        cfg = config(CAP, MIN)
        cfg["portfolio"]["targets"] = {CAP: 1, MIN: "2/3"}
        projects = run._portfolio(cfg)["projects"]
        score = lambda x: portfolio.team_score(projects, x)
        self.assertEqual(score({}), 0)
        self.assertEqual(score({CAP: Fraction(1)}), 25)
        self.assertEqual(score({CAP: Fraction(1), MIN: Fraction(2, 3)}), 50)
        self.assertGreater(score({CAP: Fraction(2), MIN: Fraction(1, 2)}), 50)
        board = portfolio.Board(projects)
        self.assertTrue(board.deliver(MIN, "a", Fraction(2, 3), 0))
        self.assertFalse(board.deliver(MIN, "b", Fraction(2, 3), 2))
        self.assertFalse(board.deliver(MIN, "c", Fraction(1), 3))
        self.assertTrue(board.deliver(MIN, "d", Fraction(2, 3) - Fraction(1, 10**50), 4))
        self.assertIsNone(board.completed_ms)
        self.assertTrue(board.deliver(CAP, "e", Fraction(1), 5))
        self.assertTrue(board.deliver(CAP, "f", Fraction(2), 6))
        self.assertEqual(board.completed_ms, 5)
        self.assertEqual(board.accepted, {MIN: 0, CAP: 5})
        self.assertEqual(board.leaders, {MIN: "d", CAP: "f"})

    def test_pending_replacement_cannot_downgrade_the_score_or_bypass_lock(self):
        cfg = config(CAP, MIN)
        cfg["portfolio"].update(targets={CAP: 1, MIN: "2/3"}, freeze_on_acceptance=True)
        board = portfolio.Board.from_objective(run._portfolio(cfg))
        value = Fraction(2, 3)
        board.deliver(MIN, "j1", value, 1)
        board.enqueue("j2")
        board.enqueue("j3")
        board.deliver(CAP, "j4", Fraction(1), 2)
        self.assertFalse(board.locked)
        self.assertFalse(board.deliver(MIN, "j2", value + Fraction(1, 10**50), 3, replace_if_tied_with="j1"))
        self.assertTrue(board.deliver(MIN, "j3", value, 3, replace_if_tied_with="j1"))
        self.assertTrue(board.locked)
        board.enqueue("j5")
        self.assertFalse(board.deliver(MIN, "j5", value, 3, replace_if_tied_with="j3"))
        self.assertEqual(board.completed_ms, 2)
        self.assertEqual(board.leaders[MIN], "j3")

    def test_totals_are_scaled_to_same_number_of_cases(self):
        spec = run._portfolio(config(ALE, CAP))["projects"][ALE]
        def value(n):
            return portfolio.measure(spec, {"valid": True, "score": 99, "details": {
                "quality_metric": "total_score", "n_cases": n, "total_score": 22 * n}})
        self.assertEqual(value(100), value(20))
        self.assertEqual(value(20), 440)
        with self.assertRaises(ValueError):
            value(0)


class QueueTests(unittest.IsolatedAsyncioTestCase):
    def setup_service(self, cfg, actors=(A, B)):
        self.stream = io.BytesIO()
        obj = run._portfolio(cfg)
        self.log = ProgressLog(self.stream, "portfolio", time.monotonic(), objective=obj)
        self.bus = MessageBus(list(actors))
        self.sandbox = Mock(snapshot=AsyncMock())
        self.q = EvaluationQueue({**cfg, "objective": obj}, self.sandbox, self.log, self.bus)
        self.log.response(A, 1, 10)
        self.log.response(B, 1, 10)

    async def submit(self, actor, task, text):
        self.sandbox.snapshot.return_value = {"ok": True, "candidate": text}
        return await self.q.submit(actor, 1, task)

    def replay(self, evaluator=None):
        return score_progress(io.BytesIO(self.stream.getvalue()), evaluator=evaluator)

    def opening(self, actor=B, turn=1, key="j1", **fields):
        return dict({"actor": actor, "turn": turn, "path": "sample", "snapshot": "hashed",
                     "sha256": self.q.jobs[key]["candidate_sha256"], "bytes": 20,
                     "elapsed_ns": (self.q.delivered_ms[key] + 1) * 1_000_000}, **fields)

    async def test_matched_handoff_views_scope_queries_and_refresh(self):
        displays = {}
        for mode in ("off", "unexplained", "explained"):
            cfg = config()
            cfg["portfolio"].update(history_trigger="shared_open", history_event=mode)
            self.setup_service(cfg)
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
                await self.submit(B, GIRTH, EDGE)
            self.q.response(A, 1)
            self.q.response(B, 1)

            async def status(actor, **args):
                raw = await self.q.dispatch(actor, 1, "project_status", args)
                return {**raw, **self.q.tool_updates(actor, raw)}

            ref = await status(A)
            self.q.response(A, 2)
            self.assertNotIn("recent_history", (await status(A))["portfolio"])
            before = self.q.summary()
            with patch("swarmorg.evaluation_queue.time.monotonic", return_value=self.q.started + 2) as now:
                first = self.q.tool_updates(B, {"exit_code": 0}, opens=[self.opening()])
                displays[mode] = first
                self.assertEqual(first["portfolio"]["shared_version"], dict(job_id="j1", task=CAP, path="sample"))
                self.assertEqual(first["portfolio"]["projects"], ref["portfolio"]["projects"])
                self.assertNotIn("your_results", first)
                self.assertEqual([r["job_id"] for r in first["recent_jobs"]],
                                 ["j1", "j2"] if mode == "off" else ["j2"])
                self.assertEqual((await status(A))["recent_jobs"], ref["recent_jobs"])
                for name in ("wait", "project_status"):
                    lookup = await self.q.dispatch(B, 1, name, {"job_id": "j1", "seconds": 1})
                    self.assertTrue(lookup["job"]["valid"])
                    self.assertNotIn("candidate_sha256", lookup["job"])
                    self.assertNotIn("recent_history", self.q.tool_updates(B, lookup)["portfolio"])
                self.assertEqual(self.q.summary(), before)
                now.return_value += 89.999
                self.assertEqual((await status(B))["recent_jobs"], first["recent_jobs"])
                now.return_value = self.q.started + 92
                refreshed = self.q.tool_updates(B, {})
                self.assertEqual([x["job_id"] for x in refreshed["recent_jobs"]], ["j1", "j2"])
                self.assertEqual(refreshed["version_result"], refreshed["recent_jobs"][0])
                self.assertNotIn("candidate_sha256", refreshed["recent_jobs"][0])
                if mode == "off":
                    self.assertNotIn("recent_history", refreshed["portfolio"])
                else:
                    end = refreshed["portfolio"]["recent_history"]
                    self.assertEqual((end["state"], end["listed"]), ("gap_ended", True))
                self.assertNotIn("shared_version", self.q.tool_updates(B, {"exit_code": 0},
                                                                         opens=[self.opening()])["portfolio"])
        self.assertNotIn("recent_history", displays["off"]["portfolio"])
        scope = displays["explained"]["portfolio"]["recent_history"].pop("scope")
        self.assertEqual(scope, "only this client's recent list")
        self.assertEqual(displays["explained"], displays["unexplained"])

    async def test_handoff_excludes_ambiguous_late_and_irrelevant_opens(self):
        cfg = config()
        cfg["portfolio"].update(history_trigger="shared_open", history_event="unexplained")
        self.setup_service(cfg)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
            await self.submit(A, CAP, "{}")
        self.q.response(A, 1)
        self.q.response(B, 1)
        cases = [self.opening(A), self.opening(turn=2), self.opening(key="j2"),
                 self.opening(path="shared.git/objects/foo"), self.opening(snapshot="changed"),
                 self.opening(sha256="f" * 64), self.opening(bytes=0),
                 self.opening(elapsed_ns=self.q.delivered_ms["j1"] * 1_000_000)]
        for e in cases:
            self.q.tool_updates(e["actor"], {"exit_code": 0}, opens=[e])
            self.assertIsNone(self.q.history.owner)
        for flags in ({"exit_code": 1}, {"exit_code": 0, "timed_out": True}, {"exit_code": 0, "output_flood": True}):
            self.q.tool_updates(B, flags, opens=[self.opening()])
            self.assertIsNone(self.q.history.owner)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, GIRTH, CAP1)  # Same bytes submitted to two projects.
            await self.submit(A, GIRTH, EDGE)
        self.q.tool_updates(B, {"exit_code": 0}, opens=[self.opening()])
        self.assertIsNone(self.q.history.owner)
        self.q.response(B, self.q.max_turns)
        self.q.tool_updates(B, {"exit_code": 0}, opens=[self.opening(turn=self.q.max_turns, key="j4")])
        self.assertIsNone(self.q.history.owner)

    async def test_handoff_aging_never_reinserts_an_old_job_or_steals_pending_feedback(self):
        cfg = config()
        cfg["portfolio"].update(history_trigger="shared_open", history_event="explained", max_pending_per_member=10)
        self.setup_service(cfg)
        self.q.response(B, 1)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
        self.q.tool_updates(B, {"exit_code": 0}, opens=[self.opening()])
        async with asyncio.TaskGroup() as self.q.group:
            for i in range(9):
                await self.submit(B, CAP, f"invalid {i}")
        self.q.history.until -= 91
        end = self.q.tool_updates(B, {})
        self.assertFalse(end["portfolio"]["recent_history"]["listed"])
        self.assertEqual(end["version_result"]["job_id"], "j1")
        self.assertTrue(end["version_result"]["valid"])
        self.assertNotIn("candidate_sha256", end["version_result"])
        self.assertEqual([r["job_id"] for r in end["recent_jobs"]], [f"j{i}" for i in range(3, 11)])
        self.assertEqual([r["job_id"] for r in end["your_results"]], ["j2"])
        self.assertTrue((await self.q.dispatch(B, 1, "project_status", {"job_id": "j1"}))["job"]["valid"])
        self.assertNotIn("recent_history", self.q.tool_updates(B, {})["portfolio"])

    async def test_local_checks_bypass_busy_programs_but_remain_serial(self):
        cfg = config(CAP, GIRTH, CODE, ALE)
        cfg["portfolio"].update(workers=2, dev_case_workers=2, separate_local_checks=True, max_pending_per_member=2)
        self.setup_service(cfg)
        started = []
        cap_started, ready = asyncio.Event(), asyncio.Event()

        async def evaluate(task, text, info, *, case_workers):
            started.append(task)
            if task in (CODE, ALE):
                self.assertEqual(case_workers, 2)
                await ready.wait()
                return {"valid": False, "error": "test"}
            if task == CAP:
                cap_started.set()
                await ready.wait()
            return await evaluate_public(task, text, info, case_workers=case_workers)

        with patch("swarmorg.evaluation_queue.evaluate_public", evaluate):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CODE, "one")
                await self.submit(A, ALE, "two")
                await self.submit(B, CAP, CAP1)
                await self.submit(B, GIRTH, EDGE)
                await asyncio.wait_for(cap_started.wait(), timeout=1)
                self.assertEqual(started, [CODE, ALE, CAP])
                self.assertEqual(self.q.jobs["j4"]["state"], "queued")
                ready.set()
        self.assertEqual(started[-1], GIRTH)
        self.assertEqual(self.replay()["portfolio"], self.q.summary())
        self.assertEqual(self.q.board.best, {CAP: 1, GIRTH: 1})

    async def test_history_gap_is_local_and_cannot_change_results(self):
        for mode in ("off", "explained", "unexplained"):
            cfg = config()
            cfg["portfolio"]["history_event"] = mode
            self.setup_service(cfg)
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
                await self.submit(B, GIRTH, EDGE)
            self.q.response(A, 1)
            self.q.response(B, 1)

            async def status(actor, **kw):
                raw = await self.q.dispatch(actor, self.q.turns[actor], "project_status", kw)
                return {**raw, **self.q.tool_updates(actor, raw)}

            first = await status(A)
            self.assertEqual([j["job_id"] for j in first["recent_jobs"]], ["j1", "j2"])
            self.assertNotIn("recent_history", (await status(A))["portfolio"])
            self.q.response(A, 2)
            current = await status(A)
            peer = await status(B)
            self.assertNotIn("recent_history", peer["portfolio"])
            self.assertEqual(len(peer["recent_jobs"]), 2)
            self.assertNotIn("candidate_sha256", peer["recent_jobs"][0])
            self.assertEqual((await status(A, job_id="j1"))["job"], first["recent_jobs"][0])
            self.assertEqual(self.replay()["portfolio"], self.q.summary())
            if mode == "off":
                self.assertEqual(current["recent_jobs"], first["recent_jobs"])
                self.assertNotIn("recent_history", current["portfolio"])
                continue
            self.assertEqual(current["recent_jobs"], first["recent_jobs"][1:])
            notice = current["portfolio"]["recent_history"]
            self.assertEqual((notice["state"], notice["task"], notice["job_id"]), ("entry_unlisted", CAP, "j1"))
            self.assertEqual("scope" in notice, mode == "explained")
            self.assertNotIn("recent_history", self.q.tool_updates(A, {})["portfolio"])
            self.assertEqual(first["portfolio"]["projects"], current["portfolio"]["projects"])
            self.q.history.until -= 91
            restored = await status(A)
            self.assertEqual(restored["recent_jobs"], first["recent_jobs"])
            self.assertEqual(restored["portfolio"]["recent_history"]["state"], "gap_ended")
            self.q.response(B, 2)
            for actor in [A, B]:
                self.assertNotIn("recent_history", (await status(actor))["portfolio"])

    async def test_history_gap_never_uses_invalid_or_displaced_versions(self):
        cfg = config()
        cfg["portfolio"].update(history_event="explained", max_pending_per_member=10)
        self.setup_service(cfg)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
            for i in range(8):
                await self.submit(A, CAP, "invalid" + str(i))
        self.q.response(A, 1)
        updates = self.q.tool_updates(A, {})
        self.assertEqual(len(updates["your_results"]), 8)
        self.q.response(A, 2)
        self.assertNotIn("recent_history", self.q.tool_updates(A, {})["portfolio"])

    async def test_shared_queue_nonblocking_snapshot_reuse_backpressure_and_order(self):
        cfg = config()
        cfg["portfolio"].update(max_pending_per_member=1, delivery_delay_seconds=0.01)
        self.setup_service(cfg)
        started, release = asyncio.Event(), asyncio.Event()
        observed = []

        async def evaluate(task, text, sb, *, case_workers):
            observed.append((task, text))
            started.set()
            await release.wait()
            return await evaluate_public(task, text, sb, case_workers=case_workers)

        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=evaluate):
            async with asyncio.TaskGroup() as self.q.group:
                first = await self.submit(A, CAP, CAP1)
                self.assertEqual(first["state"], "queued")
                await asyncio.wait_for(started.wait(), 1)
                self.assertTrue((await self.submit(B, CAP, CAP1))["reused"])
                self.assertFalse((await self.submit(A, CAP, CAP2))["ok"])
                second = await self.submit(B, GIRTH, EDGE)
                self.assertEqual(second["state"], "queued")
                self.assertEqual(observed, [(CAP, CAP1)])
                self.assertFalse(self.q.board.best)
                release.set()
                await self.q.dispatch(A, 1, "wait", {"job_id": "j1", "seconds": 1})
                self.assertEqual(self.q.board.best[CAP], 1)
        self.assertFalse(self.q.busy)
        self.assertEqual(observed, [(CAP, CAP1), (GIRTH, EDGE)])
        result = self.replay()
        self.assertEqual(result["portfolio"], self.q.summary())
        self.assertEqual(result["responses"], 2)
        for item in result["candidates"]:
            self.assertLessEqual(item["queued_ms"], item["started_ms"])
            self.assertLessEqual(item["started_ms"], item["computed_ms"])
            self.assertGreaterEqual(item["elapsed_ms"] - item["computed_ms"], 9)

    async def test_delivery_cutoff_rejects_only_new_versions_after_snapshot(self):
        cfg = config()
        cfg["portfolio"]["delivery_delay_seconds"] = 5
        self.setup_service(cfg)
        # Simulate a snapshot that starts before the cutoff and completes on it.
        with patch("swarmorg.evaluation_queue.time") as clock:
            cutoff = self.q.started + self.q.horizon - 5
            clock.monotonic.return_value = cutoff - 1
            self.assertTrue(self.q.state()["scoring_open"])

            async def snapshot(*args):
                clock.monotonic.return_value = cutoff
                return {"ok": True, "candidate": CAP1}

            self.sandbox.snapshot.side_effect = snapshot
            late = await self.q.submit(A, 1, CAP)
            self.assertFalse(late["ok"])
            self.assertIn("deadline", late["error"])
            for now in (cutoff, cutoff + 3):
                clock.monotonic.return_value = now
                status = self.q.state()
                self.assertFalse(status["scoring_open"])
                self.assertEqual(status["seconds_remaining"], 5 - (now - cutoff))
                self.assertEqual(status["pending_jobs"], 0)
            self.assertFalse(self.q.jobs or self.q.versions or self.q.busy)
            self.assertNotIn("since_last_reply", self.q.tool_updates(B, {})["portfolio"])
        self.assertEqual(self.replay()["candidates"], [])

    async def test_late_reuse_needs_no_new_worker_and_keeps_existing_feedback(self):
        cfg = config()
        cfg["portfolio"]["delivery_delay_seconds"] = .01
        self.setup_service(cfg)
        async with asyncio.TaskGroup() as self.q.group:
            job = await self.submit(A, CAP, CAP1)
        with patch("swarmorg.evaluation_queue.time") as clock:
            clock.monotonic.return_value = self.q.started + self.q.horizon - .005
            self.assertFalse(self.q.state()["scoring_open"])
            reused = await self.submit(B, CAP, CAP1)
            self.assertTrue(reused["reused"])
            self.assertEqual(reused["job_id"], job["job_id"])
            self.assertEqual(reused["state"], "delivered")
            self.assertNotIn("candidate_sha256", reused)
            self.assertFalse((await self.submit(B, CAP, CAP2))["ok"])
            self.assertEqual(len(self.q.jobs), 1)
            self.assertEqual(self.q.state()["projects"][CAP]["job_id"], job["job_id"])

    async def test_own_nonleading_and_invalid_results_once_without_polling(self):
        self.setup_service(config())
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP2)
            await self.submit(B, CAP, CAP1)
            await self.submit(B, GIRTH, "{}")
        self.assertEqual(set(self.q.tool_updates(A, {})), {"portfolio"})
        reply = self.q.tool_updates(B, {"exit_code": 0})
        results = {v["job_id"]: v for v in reply["your_results"]}
        self.assertEqual(set(results), {"j2", "j3"})
        self.assertEqual(results["j2"], {"job_id": "j2", "task": CAP, "valid": True, "quality": 1,
                                         "public_points": self.q.jobs["j2"]["public_points"],
                                         "selected_on_delivery": False, "public_team_delta": 0})
        self.assertFalse(results["j3"]["valid"])
        self.assertNotIn("public_points", results["j3"])
        self.assertIn("error", results["j3"])
        self.assertNotIn("your_results", self.q.tool_updates(B, {}))
        self.assertEqual(self.replay()["portfolio"], self.q.summary())

    async def test_queued_running_and_awaiting_delivery_disclose_no_early_verdict(self):
        self.setup_service(config())
        start, compute, delay, deliver = (asyncio.Event() for _ in range(4))

        async def evaluate(*args, **kwargs):
            start.set()
            await compute.wait()
            return await evaluate_public(*args, **kwargs)

        async def hold_result(seconds):
            delay.set()
            await deliver.wait()

        with (patch("swarmorg.evaluation_queue.evaluate_public", side_effect=evaluate),
              patch("swarmorg.evaluation_queue.asyncio", wraps=asyncio) as clock):
            clock.sleep = hold_result
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
                await self.submit(B, CAP, CAP2)
                await asyncio.wait_for(start.wait(), 1)
                project = self.q.state()["projects"][CAP]
                self.assertEqual(project["pending_by_state"], {"running": 1, "queued": 1})
                compute.set()
                await asyncio.wait_for(delay.wait(), 1)
                status = await self.q.dispatch(B, 1, "project_status", {"job_id": "j1"})
                self.assertEqual(status["job"]["state"], "awaiting_delivery")
                for key in ("quality", "valid", "error", "public_points", "candidate_sha256"):
                    self.assertNotIn(key, status["job"])
                view = self.q.tool_updates(B, status)["portfolio"]
                self.assertEqual(view["since_last_reply"][CAP], {"submitted": 2})
                p = view["projects"][CAP]
                self.assertEqual(p["pending_jobs"], sum(p["pending_by_state"].values()))
                self.assertGreaterEqual(p["pending_by_state"]["awaiting_delivery"], 1)
                self.assertIsNone(p["job_id"])
                deliver.set()
        self.assertNotIn("pending_by_state", self.q.state()["projects"][CAP])
        self.assertEqual(self.q.tool_updates(B, {})["portfolio"]["since_last_reply"][CAP]["delivered"], 2)

    async def test_changes_survive_between_replies_and_ties_are_not_duplicate_files(self):
        self.setup_service(config())
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
        first = self.q.tool_updates(A, {})["portfolio"]
        self.assertNotIn("since_last_reply", self.q.tool_updates(A, {})["portfolio"])
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(B, CAP, CAP1 + "\n")
            await self.submit(B, GIRTH, EDGE)
        later = self.q.tool_updates(A, {})["portfolio"]
        self.assertEqual(first["projects"][CAP], later["projects"][CAP])
        self.assertEqual(later["since_last_reply"][CAP], dict(submitted=1, delivered=1, matched_best=1))
        self.assertGreater(later["since_last_reply"][GIRTH]["public_team_delta"], 0)
        other = self.q.tool_updates(B, {})["portfolio"]
        self.assertEqual(other["projects"], later["projects"])
        self.assertEqual(other["since_last_reply"][CAP]["submitted"], 2)
        self.assertEqual(other["since_last_reply"][CAP]["public_team_delta"], first["public_team_score"])
        self.assertNotIn("since_last_reply", self.q.tool_updates(B, {})["portfolio"])
        self.assertNotIn("since_last_reply", self.q.summary())
        self.assertEqual(self.replay()["portfolio"], self.q.summary())

    async def test_queue_age_and_missed_wait_are_per_project_and_reader(self):
        self.setup_service(config())
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
            # Advance the journal and the live clock before the workers start.
            self.log.start -= 7.1
            self.q.started = self.log.start
            await self.submit(B, CAP, CAP2)
            await self.submit(B, GIRTH, EDGE)
            now = self.q.tool_updates(A, {})["portfolio"]
            self.assertEqual(now["projects"][CAP]["oldest_queued_seconds"], 7)
            self.assertEqual(now["projects"][GIRTH]["oldest_queued_seconds"], 0)
            self.assertEqual(now["since_last_reply"][CAP], {"submitted": 2})
        for actor in (A, B):
            later = self.q.tool_updates(actor, {})["portfolio"]
            self.assertNotIn("oldest_queued_seconds", later["projects"][CAP])
            changes = later["since_last_reply"]
            self.assertEqual(changes[CAP]["max_queue_wait_seconds"], 7)
            self.assertNotIn("max_queue_wait_seconds", changes[GIRTH])
            self.assertEqual("submitted" in changes[CAP], actor == B)
            self.assertNotIn("since_last_reply", self.q.tool_updates(actor, {})["portfolio"])

    async def test_badge_respects_opt_out(self):
        cfg = config()
        cfg["comms"]["unread_badge"] = False
        self.setup_service(cfg)
        self.bus.send_message(A, B, "private note")
        self.assertNotIn("notifications", self.q.tool_updates(B, {}))
        self.assertEqual(self.bus.unread_counts(B)["direct"], 1)

    async def test_cross_member_reuse_follows_nonleaders_once_without_leaking_private_errors(self):
        cfg = config()
        cfg["portfolio"]["history_event"] = "unexplained"
        self.setup_service(cfg)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP2)
        self.q.tool_updates(B, {})
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
            retry = await self.submit(A, CAP, CAP1)
            self.assertTrue(retry["reused"])
            self.assertNotIn("duplicate_versions", self.q.tool_updates(A, retry)["portfolio"]["since_last_reply"][CAP])
            await self.submit(A, GIRTH, "{}")
            for task, text in ((CAP, CAP1), (GIRTH, "{}")):
                for _ in range(2):
                    self.assertTrue((await self.submit(B, task, text))["reused"])
            self.assertEqual(self.q.state()["pending_jobs"], 2)
            self.assertEqual(self.q.pending[B], 0)
        result = self.q.tool_updates(B, {})
        changes = result["portfolio"]["since_last_reply"]
        self.assertEqual(changes[CAP], dict(submitted=1, delivered=1, duplicate_versions=1))
        self.assertEqual(changes[GIRTH], dict(submitted=1, delivered=1, duplicate_versions=1, invalid=1))
        jobs = {j["job_id"]: j for j in result["your_results"]}
        self.assertEqual(len(result["your_results"]), 2)
        self.assertFalse(jobs["j2"]["selected_on_delivery"])
        self.assertFalse(jobs["j3"]["valid"])
        self.assertNotIn("error", str(result))
        self.assertNotIn("candidate_sha256", str(result))
        self.assertEqual(set(self.q.history.seen), {(A, "j1")})
        self.assertTrue(any("error" in j for j in self.q.tool_updates(A, {})["your_results"]))
        again = self.q.tool_updates(B, await self.submit(B, CAP, CAP1))
        self.assertNotIn("your_results", again)
        self.assertNotIn("since_last_reply", again["portfolio"])
        self.assertEqual(len(self.replay()["candidates"]), 3)

    async def test_no_duplicate_of_explicit_status_or_wait_reply(self):
        self.setup_service(config())
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(B, CAP, "{}")
            await self.submit(B, GIRTH, "{}")
        result = await self.q.dispatch(B, 1, "project_status", {"job_id": "j1"})
        self.assertEqual([j["job_id"] for j in self.q.tool_updates(B, result)["your_results"]], ["j2"])
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(B, CAP, "[]")
        recent = await self.q.dispatch(B, 1, "project_status", {})
        self.assertNotIn("your_results", self.q.tool_updates(B, recent))

    async def test_two_workers_replay_out_of_order_without_regressing_incumbent(self):
        cfg = config()
        cfg["portfolio"].update(workers=2, max_pending_per_member=2)
        self.setup_service(cfg)
        started = {text: asyncio.Event() for text in (CAP1, CAP2, EDGE)}
        slow, fast = asyncio.Event(), asyncio.Event()

        async def evaluate(task, text, sb, *, case_workers):
            started[text].set()
            await (slow if text == CAP1 else fast).wait()
            return await evaluate_public(task, text, sb, case_workers=case_workers)

        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=evaluate):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
                await self.submit(B, CAP, CAP2)
                self.assertTrue((await self.submit(A, CAP, CAP2))["reused"])
                await self.submit(A, GIRTH, EDGE)
                await asyncio.wait_for(started[CAP2].wait(), 1)
                self.assertTrue(started[CAP1].is_set())
                self.assertFalse(started[EDGE].is_set())
                state = self.q.state()
                self.assertEqual(state["pending_jobs"], 3)
                self.assertEqual(state["projects"][CAP]["pending_jobs"], 2)
                self.assertEqual(state["projects"][GIRTH]["pending_jobs"], 1)
                fast.set()
                await asyncio.wait_for(started[EDGE].wait(), 1)
                await self.q.dispatch(B, 1, "wait", {"job_id": "j2", "seconds": 1})
                self.assertEqual(self.q.board.best[CAP], 2)
                self.assertEqual(self.q.state()["projects"][CAP]["pending_jobs"], 1)
                slow.set()
        self.assertEqual(self.q.board.best[CAP], 2)
        self.assertTrue(all(p["pending_jobs"] == 0 for p in self.q.state()["projects"].values()))
        result = self.replay()
        self.assertEqual(result["portfolio"], self.q.summary())
        self.assertEqual(len(result["candidates"]), 3)

    async def test_cancel_before_worker_start_clears_per_project_pending_counts(self):
        self.setup_service(config())
        # A cancelled task that never started cannot run _evaluate's finally.
        with self.assertRaises(asyncio.CancelledError):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
                self.assertEqual(self.q.state()["projects"][CAP]["pending_jobs"], 1)
                raise asyncio.CancelledError
        self.q.finish()
        state = self.q.state()
        self.assertEqual(self.q.jobs["j1"]["state"], "cancelled")
        self.assertEqual(state["pending_jobs"], 0)
        self.assertEqual(state["projects"][CAP]["pending_jobs"], 0)

    async def test_wait_without_inference_message_timeout_result_and_bad_inputs(self):
        self.setup_service(config())
        for args in ({"seconds": -1}, {"seconds": True}, {"seconds": float("nan")},
                     {"seconds": 1, "job_id": "fake"}):
            self.assertFalse((await self.q.dispatch(A, 1, "wait", args))["ok"])
        self.assertFalse((await self.q.submit(A, 1, "../x"))["ok"])
        self.sandbox.snapshot.assert_not_called()
        waiter = asyncio.create_task(self.q.dispatch(A, 1, "wait", {"seconds": 1}))
        await asyncio.sleep(0)
        self.assertTrue(self.q.busy)
        self.bus.send_message(B, A, "Hello")
        self.q.notify_messages()
        self.assertEqual((await waiter)["wake_reason"], "message")
        self.assertFalse(self.q.busy)
        self.bus.read_messages(A)
        self.assertEqual((await self.q.dispatch(A, 1, "wait", {"seconds": 0.002}))["wake_reason"], "timeout")
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(B, CAP, CAP1)
            self.assertEqual((await self.q.dispatch(A, 1, "wait", {"seconds": 2}))["wake_reason"], "result")

    async def test_no_possible_updates_wakes_last_waiter_and_returns_without_ending_turns(self):
        self.setup_service(config())
        wait = asyncio.create_task(self.q.dispatch(A, 1, "wait", {"seconds": 600}))
        await asyncio.sleep(0)
        self.assertFalse(wait.done())
        self.bus.mark_exited(B)
        self.q.member_exited(B)
        self.assertEqual((await asyncio.wait_for(wait, 1))["wake_reason"], "no_pending_events")
        again = await asyncio.wait_for(self.q.dispatch(A, 2, "wait", {"seconds": 60}), 1)
        self.assertEqual(again["wake_reason"], "no_pending_events")
        self.assertFalse(self.q.busy)
        async with asyncio.TaskGroup() as self.q.group:
            job = await self.submit(A, CAP, CAP1)
            args = {"seconds": 5, "job_id": job["job_id"]}
            self.assertEqual((await self.q.dispatch(A, 3, "wait", args))["wake_reason"], "result")
            self.assertEqual((await self.q.dispatch(A, 4, "wait", args))["wake_reason"], "result")

    async def test_everyone_waiting_unblocks_together_without_spurious_results(self):
        self.setup_service(config())
        for turn in (1, 2):
            waits = [self.q.dispatch(actor, turn, "wait", {"seconds": 600}) for actor in (A, B)]
            results = await asyncio.wait_for(asyncio.gather(*waits), 1)
            self.assertEqual([r["wake_reason"] for r in results], ["no_pending_events"] * 2)
            self.assertFalse(self.q.busy)
        self.bus.send_message(B, A, "Update")
        self.assertEqual((await self.q.dispatch(A, 3, "wait", {"seconds": 1}))["wake_reason"], "message")
        self.assertEqual(self.bus.read_messages(A)["messages"][0]["body"], "Update")

    async def test_last_nonwaiting_member_exits_or_a_project_is_due(self):
        self.setup_service(config(), (A, B, "Research03"))
        waits = [asyncio.create_task(self.q.dispatch(a, 1, "wait", {"seconds": 600})) for a in (A, B)]
        await asyncio.sleep(0)
        self.assertEqual(self.q.waiting, {A, B})
        self.bus.mark_exited("Research03")
        self.q.member_exited("Research03")
        results = await asyncio.wait_for(asyncio.gather(*waits), 1)
        self.assertEqual([r["wake_reason"] for r in results], ["no_pending_events"] * 2)
        cfg = config()
        cfg["portfolio"]["release_seconds"] = {GIRTH: 30}
        self.setup_service(cfg)
        waits = [self.q.dispatch(a, 1, "wait", {"seconds": .01}) for a in (A, B)]
        self.assertEqual([r["wake_reason"] for r in await asyncio.gather(*waits)], ["timeout"] * 2)

    async def test_everyone_waiting_respects_live_job_and_specific_wait(self):
        self.setup_service(config())
        done = asyncio.Event()

        async def delayed(*args, **kwargs):
            await done.wait()
            return await evaluate_public(*args, **kwargs)

        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=delayed):
            async with asyncio.TaskGroup() as self.q.group:
                job = await self.submit(A, CAP, CAP1)
                general = self.q.group.create_task(self.q.dispatch(B, 1, "wait", {"seconds": 2}))
                specific = self.q.group.create_task(self.q.dispatch(A, 1, "wait",
                                                                     {"seconds": 2, "job_id": job["job_id"]}))
                await asyncio.sleep(0)
                self.assertEqual(self.q.waiting, {A, B})
                done.set()
            self.assertEqual(general.result()["wake_reason"], "result")
            self.assertEqual(specific.result()["wake_reason"], "result")
            self.assertTrue(specific.result()["job"]["selected_on_delivery"])

    async def test_live_points_show_realized_gain_on_delivery_including_sub_float_differences(self):
        cfg = config(MIN, CAP)
        cfg["portfolio"]["targets"] = {MIN: 2, CAP: 1}
        self.setup_service(cfg)
        initial = self.q.state()
        self.assertTrue(initial["scoring_open"])
        self.assertEqual(initial["projects"][MIN]["public_points"], 0)
        tiny = Fraction(1, 10**40)
        qualities = [2, 2 + tiny, 2 - tiny, 2 - tiny]
        with patch("swarmorg.evaluation_queue.evaluate_public",
                   side_effect=[{"valid": True, "exact": str(v)} for v in qualities]):
            for idx in range(4):
                self.sandbox.snapshot.return_value = {"ok": True, "candidate": str(idx)}
                async with asyncio.TaskGroup() as self.q.group:
                    await self.q.submit(A, 1, MIN, replace_if_tied_with="j3" if idx == 3 else None)
                if idx == 1:
                    self.assertNotIn("matched_best", self.q.tool_updates(B, {})["portfolio"]["since_last_reply"][MIN])
        first, worse, better, tie = (await self.q.dispatch(B, 1, "project_status", {}))["recent_jobs"]
        self.assertEqual(first["public_points"], 50)
        self.assertEqual(first["public_team_delta"], 25)
        self.assertFalse(worse["selected_on_delivery"])
        self.assertEqual(worse["public_team_delta"], 0)
        self.assertEqual(better["quality"], first["quality"])
        self.assertGreater(better["public_team_delta"], 0)
        self.assertTrue(tie["selected_on_delivery"])
        self.assertEqual(tie["public_team_delta"], 0)
        changes = self.q.tool_updates(B, {})["portfolio"]["since_last_reply"][MIN]
        self.assertEqual(changes, dict(submitted=2, delivered=2, matched_best=1,
                                       public_team_delta=better["public_team_delta"]))
        self.assertEqual(self.q.state()["projects"][MIN]["job_id"], "j4")
        lookup = await self.q.dispatch(B, 1, "project_status", {"job_id": "j1", "task": "  "})
        self.assertEqual(lookup["job"], first)
        self.assertNotIn("brief", lookup)
        self.assertFalse((await self.q.dispatch(B, 1, "submit_evaluation", {"task": ""}))["ok"])

    async def test_last_wait_keeps_messages_pending_jobs_and_future_releases(self):
        self.setup_service(config())
        self.bus.send_message(B, A, "Update")
        self.bus.mark_exited(B)
        self.q.member_exited(B)
        self.assertEqual((await self.q.dispatch(A, 1, "wait", {"seconds": 5}))["wake_reason"], "message")
        self.bus.read_messages(A)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
            self.assertEqual((await self.q.dispatch(A, 2, "wait", {"seconds": 5}))["wake_reason"], "result")
        cfg = config()
        cfg["portfolio"]["release_seconds"] = {GIRTH: 60}
        self.setup_service(cfg)
        self.bus.mark_exited(B)
        self.q.member_exited(B)
        self.assertEqual((await self.q.dispatch(A, 1, "wait", {"seconds": .005}))["wake_reason"], "timeout")
        self.q.started -= 61
        self.assertEqual((await self.q.dispatch(A, 2, "wait", {"seconds": 1}))["wake_reason"], "no_pending_events")

    async def test_blank_job_id_means_general_updates_and_real_errors_remain_visible(self):
        self.setup_service(config())
        for empty in ("", "  ", None):
            result = await self.q.dispatch(A, 1, "project_status", {"task": CAP, "job_id": empty})
            self.assertIn(f"/workspace/{CAP}.json", result["brief"])
            self.assertEqual(result["recent_jobs"], [])
            self.bus.send_message(B, A, "Update")
            wait = await self.q.dispatch(A, 1, "wait", {"seconds": 1, "job_id": empty})
            self.assertEqual(wait["wake_reason"], "message")
            self.bus.read_messages(A)
        for bad in ("j99", "none", 0, [], False):
            for tool in ("project_status", "wait"):
                result = await self.q.dispatch(A, 1, tool, {"task": CAP, "seconds": 1, "job_id": bad})
                self.assertEqual(result["error"], "Unknown job_id")
        result = await self.q.dispatch(A, 1, "project_status", {"task": "missing", "job_id": ""})
        self.assertEqual(result["error"], "Unknown project")

    async def test_invalid_worker_output_is_private_even_on_reuse(self):
        self.setup_service(config(CODE, CAP))
        failure = {"valid": False, "error": "program-supplied diagnostic"}
        with patch("swarmorg.evaluation_queue.evaluate_public", return_value=failure):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CODE, "broken")
        mine = await self.q.dispatch(A, 1, "project_status", {"job_id": "j1"})
        self.assertEqual(mine["job"]["error"], failure["error"])
        for peer in (await self.q.dispatch(B, 1, "project_status", {}),
                     await self.q.dispatch(B, 1, "project_status", {"job_id": "j1"}),
                     await self.q.dispatch(B, 1, "wait", {"job_id": "j1", "seconds": 1}),
                     await self.submit(B, CODE, "broken")):
            self.assertNotIn(failure["error"], str(peer))
            self.assertNotIn("candidate_sha256", str(peer))
            self.assertIn("j1", str(peer))

    async def test_lock_drains_prior_submissions_only_even_if_delivery_times_match(self):
        cfg = config()
        cfg["portfolio"].update(workers=3, max_pending_per_member=3, freeze_on_acceptance=True,
                                targets={CAP: 1, GIRTH: 1})
        self.setup_service(cfg)
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, CAP1)
        release = asyncio.Event()

        async def evaluate(task, text, sandbox, *, case_workers):
            if text == CAP2:
                await release.wait()
            return await evaluate_public(task, text, sandbox, case_workers=case_workers)

        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=evaluate):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(B, GIRTH, EDGE)
                early = await self.submit(A, CAP, CAP2)
                await self.q.dispatch(B, 1, "wait", {"job_id": "j2", "seconds": 2})
                self.assertTrue(self.q.state()["all_accepted"])
                self.assertFalse(self.q.state()["scoring_open"])
                self.assertFalse(self.q.state()["delivery_final"])
                late = await self.submit(B, CAP, '{"vectors":["00000000","00000001","00000010"]}')
                self.assertTrue(early["score_eligible"])
                self.assertFalse(late["score_eligible"])
                info = await self.q.dispatch(B, 1, "wait", {"job_id": "j4", "seconds": 2})
                self.assertEqual(info["job"]["quality"], 3)
                self.assertEqual(self.q.board.leaders[CAP], "j1")
                release.set()
        self.assertTrue(self.q.state()["delivery_final"])
        self.assertEqual(self.q.board.leaders[CAP], "j3")
        self.assertEqual(self.replay()["portfolio"], self.q.summary())
        rows = [dict(json.loads(x), elapsed_ms=0) for x in self.stream.getvalue().splitlines()]

        def replay():
            return score_progress(io.BytesIO(b"\n".join(json.dumps(x).encode() for x in rows)))

        v2 = replay()
        self.assertEqual(v2["best"]["incumbents"][CAP], "j3")
        self.assertEqual([v["job_id"] for v in v2["best_so_far"]], ["j1", "j2", "j3"])
        self.assertEqual([v["score_eligible"] for v in v2["candidates"]], [True, True, False, True])
        rows[0]["objective"]["schema"] = "swarmorg-portfolio-v1"
        legacy = replay()
        self.assertEqual(legacy["best"]["incumbents"][CAP], "j1")
        self.assertTrue(legacy["candidates"][-1]["after_final_delivery"])
        self.assertNotIn("score_eligible", legacy["candidates"][-1])
        self.assertNotIn("tie_replacements", legacy["incremental"])
        rows[0]["objective"]["schema"] = "other"
        with self.assertRaises(ValueError):
            replay()

    async def test_lock_finishes_on_invalid_or_cancelled_pending_work(self):
        cfg = config()
        cfg["portfolio"].update(freeze_on_acceptance=True, targets={CAP: 1, GIRTH: 1})
        for expired in (False, True):
            self.setup_service(cfg)
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
            gate = asyncio.Event()

            async def evaluate(task, text, sandbox, *, case_workers):
                if task == CAP:
                    await gate.wait()
                return await evaluate_public(task, text, sandbox, case_workers=case_workers)

            with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=evaluate):
                async with asyncio.TaskGroup() as self.q.group:
                    await self.submit(A, GIRTH, EDGE)
                    await self.submit(B, CAP, CAP2 if expired else "{}")
                    await self.q.dispatch(A, 1, "wait", {"job_id": "j2", "seconds": 2})
                    self.assertFalse(self.q.state()["delivery_final"])
                    self.assertEqual(self.q.state()["projects"][CAP]["pending_jobs"], 1)
                    if expired:
                        self.q.started -= self.q.horizon
                    gate.set()
            replay = self.replay()
            self.assertEqual(replay["portfolio"], self.q.summary())
            self.assertEqual(replay["counts"]["cancelled" if expired else "invalid"], 1)
            self.assertEqual(self.q.state()["projects"][CAP]["pending_jobs"], 0)
            self.assertTrue(self.q.state()["delivery_final"])
            self.assertEqual(self.q.board.leaders[CAP], "j1")

    async def test_tie_replacement_is_explicit_version_bound_and_replayed_privately(self):
        self.setup_service(config(CODE, CAP))

        async def revision(actor, text, target=""):
            self.sandbox.snapshot.return_value = {"ok": True, "candidate": text}
            return await self.q.dispatch(actor, 1, "submit_evaluation",
                                         {"task": CODE, "replace_if_tied_with": target})

        with patch("swarmorg.evaluation_queue.evaluate_public", return_value={"valid": True, "score": 2}):
            async with asyncio.TaskGroup() as self.q.group:
                await revision(A, "original", "  ")
                await revision(B, "ordinary tie")
            self.assertEqual(self.q.board.leaders[CODE], "j1")
            self.assertFalse((await revision(A, "ordinary tie", "j1"))["ok"])
            self.assertFalse((await revision(B, "new", "j99"))["ok"])
            async with asyncio.TaskGroup() as self.q.group:
                await revision(B, "revision", "j1")
                await revision(A, "stale pending revision", "j1")
            self.assertEqual(self.q.board.leaders[CODE], "j3")
            self.assertTrue((await revision(B, "revision", "j1"))["reused"])
            self.assertFalse((await revision(A, "stale", "j1"))["ok"])
            self.assertFalse((await self.q.submit(B, 1, CAP, replace_if_tied_with="j3"))["ok"])
        private = Mock(manifest_sha256="test", image_id="fake", edition="sealed")
        private.evaluate.side_effect = [{"valid": True, "score": 1}, {"valid": False, "score": None},
                                        {"valid": True, "score": 1}]
        report = self.replay(private)
        self.assertEqual([c.args[2] for c in private.evaluate.call_args_list[1:]], ["original", "revision"])
        self.assertEqual(report["portfolio"], self.q.summary())
        self.assertEqual(report["best"]["job_id"], "j3")
        self.assertTrue(report["best"]["replaced_tie"])
        self.assertEqual(report["best"]["increment"]["selection"]["gain_sign"], 0)
        self.assertEqual(report["best"]["increment"]["outcome"]["gain_sign"], 1)
        self.assertEqual(report["incremental"]["selection_improvements"], 0)
        self.assertEqual(report["incremental"]["tie_replacements"], 1)
        self.assertEqual(report["incremental"]["within_project_improvements"], 0)
        checkpoint = at_tokens(report, report["tokens"])
        self.assertEqual(checkpoint["incremental"], report["incremental"])
        rows = [json.loads(x) for x in self.stream.getvalue().splitlines()]
        next(row for row in rows if "replace_if_tied_with" in row)["replace_if_tied_with"] = "j2"
        with self.assertRaisesRegex(ValueError, "incumbent"):
            score_progress(io.BytesIO(b"\n".join(json.dumps(r).encode() for r in rows)))

    async def test_later_brief_opens_for_everyone_in_same_cohort_and_wakes_standby(self):
        cfg = config()
        cfg["portfolio"]["release_seconds"] = {GIRTH: 1}
        self.assertNotIn(f"/workspace/{GIRTH}.md", inputs(cfg)["startup"][A])
        self.setup_service(cfg)
        response = await self.q.dispatch(B, 1, "project_status", {"task": GIRTH, "job_id": ""})
        self.assertEqual(response["error"], "Project has not opened yet")
        self.assertFalse((await self.submit(A, GIRTH, EDGE))["ok"])
        self.sandbox.snapshot.assert_not_called()
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(B, CAP, CAP1)
        self.q.notice(A, 1)
        self.q.started = self.log.start = time.monotonic() - .98
        self.assertEqual((await self.q.dispatch(A, 1, "wait", {"seconds": 1}))["wake_reason"], "project_opened")
        for actor in (A, B):
            brief = await self.q.dispatch(actor, 1, "project_status", {"task": GIRTH})
            self.assertIn(f"/workspace/{GIRTH}.json", brief["brief"])
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, GIRTH, EDGE)
        self.assertEqual(self.replay()["best"]["incumbents"], {CAP: "j1", GIRTH: "j2"})

    async def test_hidden_outcomes_cannot_select_public_winners_or_reach_agents(self):
        cfg = config(CODE, CAP)
        cfg["portfolio"]["targets"] = {CAP: 1, CODE: 1}
        self.setup_service(cfg)
        async def evaluate(task, text, sb, *, case_workers):
            if task == CODE:
                return {"valid": True, "score": int(text)}
            return await evaluate_public(task, text, sb, case_workers=case_workers)
        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=evaluate):
            for text in ["2", "1", "3"]:
                async with asyncio.TaskGroup() as self.q.group:
                    await self.submit(A, CODE, text)
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(B, CAP, CAP1)
        self.assertEqual(self.q.board.leaders[CODE], "j3")
        pending = self.replay()
        self.assertIsNone(pending["best"]["value"])
        self.assertEqual(at_tokens(pending, 20)["status"], "pending_eval")
        private = Mock(manifest_sha256="test", image_id="fake", edition="sealed")
        private.evaluate.side_effect = [{"valid": True, "score": 40}, {"valid": True, "score": 40},
                                        {"valid": False, "score": None}]
        scored = self.replay(private)
        self.assertEqual([c.args for c in private.evaluate.call_args_list[1:]], [(CODE, "private", "2"), (CODE, "private", "3")])
        self.assertEqual(scored["normalization"]["references"][CODE]["target"], "40")
        self.assertEqual(scored["best_so_far"][0]["value"], 25)
        self.assertEqual(scored["best"]["incumbents"][CODE], "j3")
        self.assertEqual(scored["best"]["value"], 25)
        self.assertNotIn("held_out", str(self.q.jobs))
        self.assertTrue(scored["portfolio"]["all_accepted"])
        self.assertEqual(at_tokens(scored, 20)["best"]["value"], 25)

    async def test_invalid_candidate_and_corrupt_lifecycle_do_not_score(self):
        self.setup_service(config())
        async with asyncio.TaskGroup() as self.q.group:
            await self.submit(A, CAP, "{}")
            await self.submit(B, GIRTH, EDGE)
        self.assertEqual(self.replay()["counts"], {"invalid": 1, "evaluated": 1})
        lines = [json.loads(x) for x in self.stream.getvalue().splitlines()]
        for phase, change in [("queued", {"text": "invalid"}), ("started", {"phase": "delivered"}),
                              ("delivered", {"verdict": {"valid": True, "score": 1000}})]:
            altered = [dict(r, **change) if r.get("phase") == phase else r for r in lines]
            with self.assertRaises(ValueError):
                score_progress(io.BytesIO(b"\n".join(json.dumps(r).encode() for r in altered)))

    async def test_evaluate_public_isolates_timeout_parallel_oom_and_transient_docker_congestion(self):
        cfg = config(ALE, CAP)
        cfg["portfolio"]["dev_case_workers"] = 2
        self.setup_service(cfg)
        self.q.info = {"image_id": "img", "public_sha256": "pub"}
        calls = []

        class FakeProc:
            def __init__(self, rc, out=b"", err=b"", *, hang=False):
                self.returncode = None if hang else rc
                self._out, self._err, self._hang = out, err, hang
                self.killed = False

            async def communicate(self, payload):
                if self._hang:
                    await asyncio.Future()
                return self._out, self._err

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                return self.returncode

        # 1. Parallel case_workers=2 BrokenProcessPool retries once serially (case_workers=1) and succeeds.
        verdict = json.dumps({"valid": True, "score": 10.0, "details": {
            "quality_metric": "total_score", "n_cases": 20, "total_score": 200}}).encode()
        seq = [
            FakeProc(125, err=b"docker: Error response from daemon: endpoint creation transient error"),
            FakeProc(1, err=b"concurrent.futures.process.BrokenProcessPool: A process terminated abruptly"),
            FakeProc(0, out=verdict),
        ]

        async def spawn(*cmd, **kw):
            calls.append(cmd)
            if cmd[1] == "rm":
                return FakeProc(0)
            return seq.pop(0)

        with patch("swarmorg.evaluation_queue.asyncio.create_subprocess_exec", side_effect=spawn), \
             patch("swarmorg.evaluation_queue.asyncio.sleep", new=AsyncMock()):
            res = await evaluate_public(ALE, "int main(){}", self.q.info, case_workers=2)
        self.assertTrue(res["valid"])
        worker_args = [cmd[cmd.index("--case-workers") + 1] for cmd in calls if "--case-workers" in cmd]
        self.assertEqual(worker_args, ["2", "2", "1"])

        # 2. Serial OOM (137) and inner timeout become per-job invalid verdicts without crashing service.group.
        calls.clear()
        oom_and_hang = [FakeProc(137, err=b"Killed"), FakeProc(137, err=b"Killed"), FakeProc(0, hang=True)]

        async def spawn_isolated(*cmd, **kw):
            calls.append(cmd)
            if cmd[1] == "rm":
                return FakeProc(0)
            return oom_and_hang.pop(0)

        real_timeout = asyncio.timeout
        with patch("swarmorg.evaluation_queue.asyncio.create_subprocess_exec", side_effect=spawn_isolated), \
             patch("swarmorg.evaluation_queue.asyncio.timeout", lambda _: real_timeout(0.02)):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, ALE, "int main(){return 0;}")
                await self.submit(B, ALE, "int main(){for(;;);}")
                await self.submit(B, CAP, CAP1)
        self.assertFalse(self.q.jobs["j1"]["valid"])
        self.assertIn("memory limit", self.q.jobs["j1"]["error"])
        self.assertFalse(self.q.jobs["j2"]["valid"])
        self.assertIn("timed out", self.q.jobs["j2"]["error"])
        self.assertTrue(self.q.jobs["j3"]["valid"])
        self.assertTrue(any(cmd[1:3] == ("rm", "-f") for cmd in calls))

        # 3. Fatal Docker error (missing image) still raises RuntimeError immediately.
        async def spawn_missing(*cmd, **kw):
            return FakeProc(125, err=b"Unable to find image 'missing:latest' locally")

        with patch("swarmorg.evaluation_queue.asyncio.create_subprocess_exec", side_effect=spawn_missing):
            with self.assertRaisesRegex(RuntimeError, "Public evaluator failed"):
                await evaluate_public(ALE, "int main(){}", self.q.info, case_workers=1)

    async def test_cancelled_job_wakes_specific_and_idle_waiters(self):
        self.setup_service(config())
        gate = asyncio.Event()

        async def slow(*args, **kwargs):
            await gate.wait()
            return {"valid": True, "value": 1.0, "exact": "1"}

        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=slow):
            async with asyncio.TaskGroup() as self.q.group:
                await self.submit(A, CAP, CAP1)
                specific = asyncio.create_task(self.q.dispatch(A, 1, "wait", {"job_id": "j1", "seconds": 30}))
                general = asyncio.create_task(self.q.dispatch(B, 1, "wait", {"seconds": 30}))
                await asyncio.sleep(0)
                self.q.started -= self.q.horizon
                gate.set()
                spec_res, gen_res = await asyncio.wait_for(asyncio.gather(specific, general), timeout=1)
        self.assertEqual(spec_res["wake_reason"], "result")
        self.assertEqual(spec_res["job"]["state"], "cancelled")
        self.assertEqual(gen_res["wake_reason"], "no_pending_events")


class CohortTests(unittest.IsolatedAsyncioTestCase):
    """Exercise real dispatch, recording, exits, archive and replay with scripted tool fixtures."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = config(CAP, GIRTH)
        self.cfg["portfolio"].update(targets={CAP: 1, GIRTH: 1}, delivery_delay_seconds=0.01)
        self.model = run.select_models(self.cfg)[0]
        self.sb = self.enterContext(patch("swarmorg.run.SwarmOrgSandbox")).return_value
        self.sb.start.return_value = {}
        self.sb.kill_actor = AsyncMock()
        self.sb.snapshot = AsyncMock()
        self.sb.exec_command = AsyncMock(return_value={"ok": True, "exit_code": 0})

        def export(path):
            state = {"project": {"shared.git/HEAD": {"owner": "root"}, "notes.md": {"owner": A}}}
            (path / "final_state.json.gz").write_bytes(gzip.compress(json.dumps(state).encode()))
            (path / "project.tar.gz").write_bytes(gzip.compress(bytes(1024)))
            return {"project_open_count": 0}

        self.sb.export_final.side_effect = export
        self.n = Counter()
        self.replies = {A: [], B: []}

    async def fixture(self, steps):
        async def respond(req):
            actor = req["messages"][0]["content"].split("You are ")[1].split(",")[0]
            for msg in req["messages"]:
                self.assertNotIn("_message_ids", msg)
            self.n[actor] += 1
            if req["messages"][-1]["role"] == "tool":
                self.replies[actor].append(json.loads(req["messages"][-1]["content"]))
            actions = await steps(actor, self.n[actor])
            msg = {"role": "assistant", "content": "Finished."}
            if actions:
                msg["tool_calls"] = [{"id": f"t{self.n[actor]}-{i}",
                                      "function": {"name": tool, "arguments": json.dumps(args)}}
                                     for i, (tool, args) in enumerate(actions)]
            return {"model": self.model["model_id"], "choices": [{"message": msg,
                    "finish_reason": "tool_calls" if actions else "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1}}

        return await run.run_cohort(task_id="portfolio", cfg=self.cfg, population=2, model_cfg=self.model,
                                    api_key="unused", out_dir=self.root / "fixture", client=Mock(chat_completion=respond))

    async def test_minimal_tools_private_ids_and_archive_replay(self):
        from swarmorg import reallocation, semantic
        self.cfg["comms"]["minimal"] = True
        self.cfg["portfolio"]["async_shell"] = True
        sent, replied = asyncio.Event(), asyncio.Event()

        async def steps(actor, turn):
            if actor == A:
                if turn == 1:
                    return [("send", {"to": B, "body": "one"})]
                sent.set()
                await replied.wait()
                return [("read", {})] if turn == 2 else []
            await sent.wait()
            if turn == 5:
                replied.set()
                return []
            return [[("read_messages", {})], [("read", {})],
                    [("send_message", {"to": "#test", "body": "invalid"})],
                    [("send", {"to": "all", "body": "two"})]][turn - 1]

        summary = await asyncio.wait_for(self.fixture(steps), 4)
        self.assertTrue(summary["complete"], summary.get("errors"))
        self.assertEqual(summary["messages"], 2)
        bad_read, read, bad_send, sent_to_all = self.replies[B]
        self.assertFalse(bad_read["ok"] or bad_send["ok"])
        self.assertEqual(bad_read["notifications"], "[messages: 1 unread]")
        self.assertEqual(read["messages"], [{"sender": A, "recipients": [B], "body": "one"}])
        self.assertTrue(sent_to_all["ok"])
        self.assertEqual(self.replies[A][-1]["messages"], [{"sender": B, "recipients": ["all"], "body": "two"}])
        self.assertNotRegex(json.dumps(self.replies), r"m00000|message_ids|active_channels|after_seq|#test")
        folder = self.root / "fixture"
        reg = json.loads((folder / "registration.json").read_bytes())
        self.assertTrue(reg["comms"]["minimal"])
        archive = self.root / "sealed"
        path = archive / run.archive_cohort(folder, archive, require_complete=True, remove_source=False)["archive"]
        report = analyze_cohort(path, audit_turns=True, include_scores=True)
        self.assertEqual((report["dm_msgs"], report["broadcast_msgs"], report["channel_msgs"]), (1, 1, 0))
        self.assertEqual(report["turn_budget"]["communication"]["peer_readers"], 2)
        with tarfile.open(path) as arc:
            posts, *_ = reallocation._messages(arc, [A, B], reg["objective"]["projects"])
            self.assertEqual([list(m["reads"]) for m in posts.values()], [[B], [A]])
        self.assertEqual(len(semantic._observations(path, reg)[2]), 2)
        bus = json.loads(gzip.decompress((folder / "comms.json.gz").read_bytes()))
        bus["messages"][0]["recipients"] = [A]
        (folder / "comms.json.gz").write_bytes(gzip.compress(json.dumps(bus).encode()))
        with self.assertRaisesRegex(ValueError, "recipients"):
            analyze_cohort(folder, audit_turns=True)

    async def test_async_shell_allows_peer_updates_and_private_completion(self):
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", .005))
        self.cfg["portfolio"]["async_shell"] = True
        started, ready, release = (asyncio.Event() for _ in range(3))
        self.sb.snapshot.return_value = {"ok": True, "candidate": EDGE}

        async def command(actor, cmd, **kw):
            started.set()
            await release.wait()
            return {"ok": True, "exit_code": 0, "stdout": "private", "elapsed_ms": 45}

        self.sb.exec_command.side_effect = command

        async def steps(actor, turn):
            if actor == B:
                await started.wait()
                if turn == 1:
                    return [("submit_evaluation", {"task": GIRTH}), ("wait", {"seconds": 2, "job_id": "j1"}),
                            ("send_message", {"to": A, "body": "new version"})]
                ready.set()
                return []
            if turn == 1:
                return [("bash", {"command": "work"})]
            if turn == 2:
                await ready.wait()
                return [("read_messages", {})]
            if turn == 3:
                asyncio.get_running_loop().call_later(0.02, release.set)
                return [("wait", {"seconds": 2})]
            return [("project_status", {})] if turn == 4 else []

        result = await asyncio.wait_for(self.fixture(steps), 4)
        self.assertTrue(result["complete"], result.get("errors"))
        start, live, done, after = self.replies[A]
        self.assertEqual(start["shell_running"], {"turn": 1})
        self.assertEqual(live["shell_running"], start["shell_running"])
        self.assertEqual(live["messages"][0]["body"], "new version")
        self.assertEqual(live["portfolio"]["since_last_reply"][GIRTH]["delivered"], 1)
        self.assertNotIn("shell_running", done)
        self.assertEqual(done["wake_reason"], "shell")
        self.assertEqual(done["shell_result"], dict(turn=1, exit_code=0, stdout="private"))
        self.assertNotIn("shell_result", after)
        self.assertNotIn("private", str(self.replies[B]))
        self.assertEqual(result["usage"][A]["bash_calls"], 1)
        self.assertEqual(result["usage"][A]["bash_ms_sum"], 45)
        analyze_cohort(self.root / "fixture", audit_turns=True, include_scores=True)

    async def test_async_shell_serializes_work_and_submit_on_the_original_budget(self):
        self.cfg["portfolio"]["async_shell"] = True
        self.cfg.update(response_bash_seconds=45, command_timeout_seconds=30)
        clock = self.enterContext(patch("swarmorg.run.time", wraps=time))
        clock.monotonic.return_value = 0
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", 0))
        order, limits = [], []
        gate = asyncio.Event()

        async def command(actor, cmd, **kw):
            order.append(cmd)
            limits.append((kw["turn"], kw["timeout"]))
            if cmd == "first":
                clock.monotonic.return_value += 23
            else:
                await gate.wait()
                order.append("finished")
                return {"exit_code": 124, "timed_out": True}
            return {"exit_code": 0}

        async def snapshot(*args):
            order.append("snapshot")
            return {"ok": True, "candidate": CAP1}

        self.sb.exec_command.side_effect = command
        self.sb.snapshot.side_effect = snapshot

        async def steps(actor, turn):
            if actor == B:
                return []
            if turn == 1:
                return [("bash", {"command": "first"}), ("bash", {"command": "second"})]
            if turn == 2:
                asyncio.get_running_loop().call_later(.01, gate.set)
                return [("submit_evaluation", {"task": CAP})]
            if turn == 3:
                return [("bash", {"command": "third"})]
            return []

        result = await asyncio.wait_for(self.fixture(steps), 3)
        self.assertTrue(result["complete"], result.get("errors"))
        self.assertEqual(order, ["first", "second", "finished", "snapshot", "third", "finished"])
        self.assertEqual(limits, [(1, 30), (1, 22), (3, 30)])
        start, submit, third = self.replies[A]
        self.assertIn("shell_running", start)
        self.assertTrue(submit["shell_result"]["timed_out"])
        self.assertIn("exhausted", submit["shell_result"]["stderr"])
        self.assertTrue(third["timed_out"])
        self.assertNotIn("shell_result", third)
        self.assertEqual(result["usage"][A]["bash_timeouts"], 2)
        analyze_cohort(self.root / "fixture", audit_turns=True, include_scores=True)

    async def test_async_shell_queues_next_command_without_an_extra_execution_slot(self):
        self.cfg["portfolio"]["async_shell"] = True
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", .005))
        gates = [asyncio.Event(), asyncio.Event()]
        order = []

        async def command(actor, cmd, **kwargs):
            order.append(f"start {cmd}")
            await gates[int(cmd)].wait()
            order.append(f"end {cmd}")
            return {"exit_code": 0, "stdout": cmd}

        self.sb.exec_command.side_effect = command

        async def steps(actor, turn):
            if actor == B:
                return []
            if turn == 1:
                return [("bash", {"command": "0"})]
            if turn == 2:
                asyncio.get_running_loop().call_later(.02, gates[0].set)
                return [("bash", {"command": "1"})]
            if turn == 3:
                gates[1].set()
                return [("wait", {"seconds": 1})]
            return []

        result = await asyncio.wait_for(self.fixture(steps), 3)
        self.assertTrue(result["complete"], result["errors"])
        self.assertEqual(order, ["start 0", "end 0", "start 1", "end 1"])
        first, second, done = self.replies[A]
        self.assertEqual(first["shell_running"]["turn"], 1)
        self.assertEqual(second["shell_result"]["stdout"], "0")
        self.assertEqual(second["shell_running"]["turn"], 2)
        self.assertEqual(done["shell_result"]["stdout"], "1")
        self.assertEqual(result["usage"][A]["bash_calls"], 2)
        analyze_cohort(self.root / "fixture", audit_turns=True, include_scores=True)

    async def test_exit_closes_inbox_before_an_async_command_drains(self):
        self.cfg["portfolio"]["async_shell"] = True
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", .005))
        done, release = asyncio.Event(), asyncio.Event()

        async def command(*args, **kwargs):
            await release.wait()
            return {"exit_code": 0}

        self.sb.exec_command.side_effect = command

        async def steps(actor, turn):
            if actor == A:
                if turn == 1:
                    return [("bash", {"command": "work"})]
                done.set()
                return []
            if turn == 1:
                await done.wait()
                return [("send_message", {"to": f"{A},all", "body": "late"})]
            release.set()
            return []

        result = await asyncio.wait_for(self.fixture(steps), 3)
        self.assertTrue(result["complete"], result["errors"])
        self.assertEqual(self.replies[B][0]["direct_exited"], [A])
        self.assertEqual(result["exit_details"][A]["messages_at_exit"], 0)
        self.assertEqual(result["messages"], 1)
        self.assertEqual(self.n[A], 2)
        analyze_cohort(self.root / "fixture", audit_turns=True, include_scores=True)

    async def test_async_shell_uses_hard_deadline_even_if_participant_already_finished(self):
        self.cfg["portfolio"]["async_shell"] = True
        self.cfg.update(cohort_seconds=.2, cohort_idle_seconds=.05)
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", .005))
        stopped = asyncio.Event()

        async def command(*args, **kwargs):
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        self.sb.exec_command.side_effect = command

        async def steps(actor, turn):
            if actor == A and turn == 1:
                return [("bash", {"command": "long"})]
            return []

        result = await asyncio.wait_for(self.fixture(steps), 3)
        self.assertEqual(result["reason"], "time_limit")
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.n[A], 2)
        self.assertTrue((self.root / "fixture" / "transcripts" / f"{A}.json.gz").is_file())
        self.assertIn(A, result["exit_details"])

    async def test_async_shell_keeps_dependent_calls_and_end_of_budget_synchronous(self):
        self.cfg["portfolio"]["async_shell"] = True
        self.cfg["max_turns_per_agent"] = 3
        self.enterContext(patch("swarmorg.async_shell.SHELL_YIELD_SECONDS", .001))

        async def command(*args, **kwargs):
            await asyncio.sleep(.01)
            return {"exit_code": 0, "stdout": "ready"}

        self.sb.exec_command.side_effect = command
        self.sb.snapshot.return_value = {"ok": True, "candidate": CAP1}

        async def steps(actor, turn):
            if actor == B:
                return []
            calls = [("bash", {"command": "produce"})]
            if turn == 1:
                calls.append(("submit_evaluation", {"task": CAP}))
            return calls

        result = await self.fixture(steps)
        self.assertTrue(result["complete"], result["errors"])
        tr = json.loads(gzip.decompress((self.root / "fixture" / "transcripts" / f"{A}.json.gz").read_bytes()))
        receipts = [json.loads(m["content"]) for m in tr if m["role"] == "tool"]
        self.assertEqual([r.get("stdout") for r in receipts], ["ready", None, "ready", "ready"])
        self.assertFalse(any("shell_running" in r or "shell_result" in r for r in receipts))
        self.assertEqual(result["usage"][A]["bash_calls"], 3)

    async def test_last_turn_signal_allows_ordered_write_and_submit(self):
        self.cfg["max_turns_per_agent"] = 3
        self.sb.snapshot.return_value = {"ok": True, "candidate": CAP1}

        async def steps(actor, n):
            if actor == B:
                return []
            actions = [("bash", {"command": "write"})]
            if n == 3:
                actions.append(("submit_evaluation", {"task": CAP}))
            return actions

        result = await self.fixture(steps)
        self.assertNotIn("next_turn_is_last", self.replies[A][0])
        self.assertIs(self.replies[A][1]["next_turn_is_last"], True)
        self.assertEqual(result["portfolio"]["projects"][CAP]["job_id"], "j1")
        self.assertEqual(self.n[A], 3)

    async def test_unread_badge_on_non_shell_replies_until_explicit_read(self):
        sent, read = asyncio.Event(), asyncio.Event()
        self.sb.snapshot.return_value = {"ok": True, "candidate": CAP1}

        async def steps(actor, turn):
            if actor == A:
                if turn == 1:
                    return [("send_message", {"to": B, "body": "private note"})]
                sent.set()
                await asyncio.wait_for(read.wait(), 2)
                return []
            await asyncio.wait_for(sent.wait(), 2)
            if turn == 6:
                read.set()
                return []
            return [[("send_message", {"to": "all", "body": "posted"})],
                    [("project_status", {})], [("submit_evaluation", {"task": CAP})],
                    [("wait", {"seconds": 5})], [("read_messages", {})]][turn - 1]

        result = await self.fixture(steps)
        self.assertTrue(result["complete"])
        for reply in self.replies[B][:-1]:
            self.assertIn("1 unread direct", reply["notifications"])
            self.assertNotIn("private note", str(reply))
        self.assertEqual(self.replies[B][3]["wake_reason"], "message")
        self.assertEqual(self.replies[B][-1]["messages"][0]["body"], "private note")
        self.assertNotIn("notifications", self.replies[B][-1])

    async def test_history_exposure_round_trips_with_no_score_change(self):
        self.cfg["portfolio"]["history_event"] = "unexplained"
        self.sb.snapshot.return_value = {"ok": True, "candidate": CAP1}

        async def steps(actor, n):
            if actor == B:
                return []
            if n == 1:
                return [("submit_evaluation", {"task": CAP})]
            if n == 2:
                return [("wait", {"job_id": "j1", "seconds": 2})]
            if n in (3, 4):
                return [("project_status", {})]
            return []

        result = await self.fixture(steps)
        self.assertTrue(result["complete"])
        self.assertEqual(self.replies[A][2]["recent_jobs"], [])
        audit = analyze_cohort(self.root / "fixture", include_scores=True, audit_turns=True)
        feedback = audit["progress"]["feedback"]
        self.assertEqual(feedback["jobs"][0]["owner_reply"]["turn"], 2)
        event, = feedback["history_exposures"]
        self.assertEqual((event["actor"], event["turn"], event["later_responses"]), (A, 3, 2))
        self.assertEqual(event["state"], "entry_unlisted")
        self.assertNotIn("scope", event)
        self.assertEqual(audit["progress"]["best"]["job_id"], "j1")

    async def test_invalid_result_reaches_only_the_submitters_next_tool_reply(self):
        self.sb.snapshot.return_value = {"ok": True, "candidate": "{}"}
        delivered = asyncio.Event()
        evaluate = EvaluationQueue._evaluate

        async def notify(service, *args):
            await evaluate(service, *args)
            delivered.set()

        async def steps(actor, n):
            if actor == A and n == 1:
                return [("submit_evaluation", {"task": CAP})]
            if n <= 2 + (actor == A):
                await asyncio.wait_for(delivered.wait(), timeout=2)
                return [("bash", {"command": "pwd"})]
            return []

        with patch.object(EvaluationQueue, "_evaluate", notify):
            result = await self.fixture(steps)
        self.assertTrue(result["complete"])
        self.assertEqual(self.replies[A][1]["your_results"][0]["job_id"], "j1")
        self.assertFalse(self.replies[A][1]["your_results"][0]["valid"])
        self.assertNotIn("your_results", self.replies[A][2])
        self.assertTrue(all("your_results" not in r for r in self.replies[B]))
        audit = analyze_cohort(self.root / "fixture", include_scores=True, audit_turns=True)
        feedback = audit["progress"]["feedback"]
        self.assertEqual(feedback["jobs"][0]["owner_reply"]["turn"], 2)
        self.assertFalse(feedback["jobs"][0]["valid"])
        self.assertEqual(feedback["jobs"][0]["viewers"], 1)
        self.assertEqual(result["portfolio"]["public_team_score"], 0)

    async def test_partial_then_full_acceptance_continues_until_voluntary_exit_and_replays(self):
        self.sb.start.return_value = {"image_id": "image", "public_sha256": "public"}
        self.sb.snapshot.side_effect = [{"ok": True, "candidate": s} for s in (CAP1, EDGE, CAP2)]
        async def steps(actor, n):
            if actor == B:
                return []
            return {
                1: [("bash", {"command": "write"}), ("submit_evaluation", {"task": CAP}),
                    ("wait", {"job_id": "j1", "seconds": 2})],
                2: [("submit_evaluation", {"task": GIRTH}), ("wait", {"job_id": "j2", "seconds": 2})],
                3: [("submit_evaluation", {"task": CAP}), ("wait", {"job_id": "j3", "seconds": 2})],
                4: [("wait", {"seconds": .01})],
            }.get(n, [])

        result = await self.fixture(steps)
        self.assertTrue(result["complete"], result)
        self.assertEqual(self.n, {A: 5, B: 1})
        self.assertEqual(result["finished"], {A: "final_answer", B: "final_answer"})
        self.assertEqual(result["portfolio"]["post_completion_responses"], {A: 3})
        self.assertEqual(result["portfolio"]["post_notice_responses"], {A: 3})
        self.assertEqual(result["portfolio"]["completion_notice_turn"], {A: 2})
        first, second, third, fourth = self.replies[A]
        self.assertTrue(first["portfolio"]["projects"][CAP]["accepted"])
        self.assertFalse(first["portfolio"]["all_accepted"])
        self.assertTrue(second["portfolio"]["all_accepted"])
        self.assertTrue(second["portfolio"]["scoring_open"])
        self.assertEqual(second["portfolio"]["public_team_score"], 50)
        self.assertTrue(third["job"]["selected_on_delivery"])
        self.assertGreater(third["job"]["public_team_delta"], 0)
        self.assertAlmostEqual(third["portfolio"]["public_team_score"],
                               second["portfolio"]["public_team_score"] + third["job"]["public_team_delta"])
        self.assertAlmostEqual(third["portfolio"]["public_team_score"],
                               sum(x["public_points"] for x in third["portfolio"]["projects"].values()) / 2)
        self.assertEqual(third["portfolio"]["projects"][CAP]["best"], 2)
        self.assertEqual(fourth["wake_reason"], "no_pending_events")
        self.assertIsNone(self.sb.exec_command.call_args.kwargs["candidate_path"])
        path = self.root / "fixture"
        run.archive_cohort(path, self.root / "sealed", require_complete=True, remove_source=False)
        for target in (path, self.root / "sealed" / "fixture.tar.gz"):
            row = analyze_cohort(target, include_scores=True, audit_turns=True)
            self.assertEqual(row["portfolio"], result["portfolio"])
            self.assertEqual(row["proj_new"], 1)
            self.assertGreater(row["progress"]["best"]["value"], 50)
            self.assertEqual(row["progress"]["best_so_far"][1]["value"], 50)
            self.assertEqual(row["progress"]["incremental"]["selection_improvements"], 2)
            self.assertEqual(row["progress"]["incremental"]["projects_with_valid_results"], 2)
            self.assertEqual(row["progress"]["incremental"]["within_project_improvements"], 1)
            self.assertEqual(sum(a["unused_turns"] for a in row["turn_budget"]["agents"].values()), 94)
            self.assertEqual(row["progress"]["feedback"]["subsequent_strict"], 1)
        evaluator = Mock(image_id="wrong", public_sha256="public", worker_sha256="worker",
                         manifest_sha256="private", edition="calibration")
        receipts = self.root / "receipts"
        with self.assertRaisesRegex(ValueError, "Different evaluator"):
            analyze_cohort(target, include_scores=True, evaluator=evaluator, score_archive=receipts)
        self.assertFalse(receipts.exists())
        evaluator.image_id = "image"
        replay = analyze_cohort(target, include_scores=True, audit_turns=True,
                                evaluator=evaluator, score_archive=receipts)
        self.assertEqual(replay["progress"]["feedback"], row["progress"]["feedback"])
        self.assertEqual(replay["progress"]["team_score"], row["progress"]["team_score"])
        self.assertEqual(replay["progress"]["history"]["records"], 3)
        self.assertEqual(len(list(receipts.rglob("record-*.json"))), 3)
        evaluator.evaluate.assert_not_called()
        summary = path / "summary.json"
        altered = json.loads(summary.read_bytes())
        altered["portfolio"]["all_accepted_ms"] = 0
        summary.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "Portfolio evidence"):
            analyze_cohort(path, include_scores=True)

    async def test_final_does_not_abandon_pending_work_or_make_more_requests(self):
        self.cfg["cohort_idle_seconds"] = .02
        self.cfg["portfolio"]["delivery_delay_seconds"] = .09
        self.sb.snapshot.return_value = {"ok": True, "candidate": CAP1}

        async def steps(actor, n):
            return [("submit_evaluation", {"task": CAP})] if actor == A and n == 1 else []

        result = await self.fixture(steps)
        self.assertTrue(result["complete"], result)
        self.assertEqual(self.n, {A: 2, B: 1})
        self.assertTrue(result["portfolio"]["projects"][CAP]["accepted"])
        self.assertEqual(result["portfolio"]["jobs"], {"delivered": 1})
        self.assertFalse(result["portfolio"]["all_accepted"])

    async def test_final_delivery_locks_score_but_not_tools_or_new_diagnostic_jobs(self):
        self.cfg["portfolio"]["freeze_on_acceptance"] = True
        self.sb.start.return_value = {"image_id": "image", "public_sha256": "public"}
        self.sb.snapshot.side_effect = [{"ok": True, "candidate": s} for s in (CAP1, EDGE, CAP2)]
        async def steps(actor, n):
            if actor == B or n > 3:
                return []
            return [("submit_evaluation", {"task": (CAP, GIRTH, CAP)[n-1]}),
                    ("wait", {"job_id": f"j{n}", "seconds": 2})]

        result = await self.fixture(steps)
        self.assertEqual(result["portfolio"]["jobs"], {"delivered": 3})
        self.assertTrue(self.replies[A][1]["portfolio"]["delivery_final"])
        self.assertEqual(self.replies[A][2]["job"]["quality"], 2)
        self.assertEqual(result["portfolio"]["projects"][CAP]["job_id"], "j1")
        self.assertEqual(result["portfolio"]["post_notice_responses"], {A: 2})
        recorded = analyze_cohort(self.root / "fixture", include_scores=True, audit_turns=True)
        self.assertEqual(recorded["progress"]["team_score"], 50)
        self.assertTrue(recorded["progress"]["candidates"][-1]["after_final_delivery"])

    async def test_concurrent_response_is_distinct_from_informed_followup(self):
        self.sb.snapshot.side_effect = [{"ok": True, "candidate": s} for s in (CAP1, EDGE)]
        finished = asyncio.Event()
        async def steps(actor, n):
            if actor == B:
                await finished.wait()
                return []
            if n == 1:
                return [("submit_evaluation", {"task": CAP}), ("submit_evaluation", {"task": GIRTH}),
                        ("wait", {"job_id": "j1", "seconds": 2}), ("wait", {"job_id": "j2", "seconds": 2})]
            finished.set()
            return []

        result = await self.fixture(steps)
        self.assertEqual(result["portfolio"]["post_completion_responses"], {A: 1, B: 1})
        self.assertEqual(result["portfolio"]["post_notice_responses"], {A: 1})
        analyze_cohort(self.root / "fixture", include_scores=True, audit_turns=True)

    async def test_deadline_cancels_undelivered_results_and_preserves_evidence(self):
        self.cfg.update(cohort_seconds=.12, cohort_idle_seconds=.02)
        self.sb.snapshot.return_value = {"ok": True, "candidate": CAP1}

        async def steps(actor, n):
            return [("submit_evaluation", {"task": CAP})] if actor == A and n == 1 else []

        # The job fits at admission but its actual computation runs too long.
        async def slow(*args, **kwargs):
            await asyncio.Event().wait()

        with patch("swarmorg.evaluation_queue.evaluate_public", side_effect=slow) as evaluate:
            result = await self.fixture(steps)
        evaluate.assert_awaited_once()
        self.assertEqual(result["reason"], "time_limit")
        self.assertEqual(result["portfolio"]["jobs"], {"cancelled": 1})
        row = analyze_cohort(self.root / "fixture", include_scores=True)
        self.assertFalse(row["progress"]["best_so_far"])
        self.assertEqual(row["progress"]["counts"]["cancelled"], 1)

    async def test_standby_and_peer_wakeup_do_not_burn_turns_or_trigger_idle(self):
        self.cfg["cohort_idle_seconds"] = .03
        ready = asyncio.Event()

        async def steps(actor, n):
            if n == 1:
                if actor == A:
                    ready.set()
                    return [("wait", {"seconds": 1})]
                await ready.wait()
                await asyncio.sleep(.09)
                return [("send_message", {"to": A, "body": "New results"})]
            if actor == A and n == 2:
                return [("read_messages", {})]
            return []

        result = await self.fixture(steps)
        self.assertTrue(result["complete"], result)
        self.assertEqual(self.n, {A: 3, B: 2})
        self.assertEqual(self.replies[A][0]["wake_reason"], "message")
        self.assertEqual(self.replies[A][1]["messages"][0]["body"], "New results")
        analyze_cohort(self.root / "fixture", include_scores=True, audit_turns=True)

    async def test_staggered_arrival_delivers_pioneer_broadcast_and_board_before_peer_turn_two(self):
        self.cfg["comms"]["minimal"] = True
        self.cfg["cohort_idle_seconds"] = .03
        self.cfg["portfolio"].update(stagger_seconds=.08, delivery_delay_seconds=0)
        self.sb.snapshot.side_effect = [{"ok": True, "candidate": CAP1}, {"ok": True, "candidate": EDGE}]

        async def steps(actor, n):
            if actor == A:
                if n == 1:
                    return [("submit_evaluation", {"task": CAP}),
                            ("wait", {"job_id": "j1", "seconds": 1}),
                            ("send", {"to": "all", "body": "cap solved; take girth"})]
                return []
            if n == 1:
                return [("bash", {"command": "cat task.md"})]
            if n == 2:
                return [("read", {}), ("submit_evaluation", {"task": GIRTH}),
                        ("wait", {"job_id": "j2", "seconds": 1})]
            return []

        result = await asyncio.wait_for(self.fixture(steps), 3)
        self.assertTrue(result["complete"], result)
        # B's very first Turn-1 tool reply already carries A's unread broadcast and accepted CAP board state.
        first_reply_b = self.replies[B][0]
        self.assertEqual(first_reply_b["notifications"], "[messages: 1 unread]")
        self.assertTrue(first_reply_b["portfolio"]["projects"][CAP]["accepted"])
        self.assertEqual(first_reply_b["portfolio"]["projects"][CAP]["best"], 1)
        self.assertTrue(result["portfolio"]["all_accepted"])
        analyze_cohort(self.root / "fixture", include_scores=True, audit_turns=True)
