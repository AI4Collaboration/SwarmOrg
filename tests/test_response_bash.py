"""Portfolio response budgets with a simulated clock and no provider or container."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from swarmorg import portfolio_study, run, settings


class ResponseBashTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = settings.load_config()
        self.cfg["portfolio_tasks"] = json.loads(Path("examples/portfolio-bundles.json").read_bytes())[0]
        self.model = run.select_models(self.cfg)[0]

    def test_opt_in_is_registered_and_fingerprinted_only_for_portfolios(self):
        path = self.root / "override.json"
        path.write_text('{"response_bash_seconds": 31.5}')
        cfg = settings.load_config(path)
        with self.assertRaisesRegex(ValueError, "requires a portfolio"):
            run.cohort_tools(cfg)
        cfg["portfolio_tasks"] = self.cfg["portfolio_tasks"]
        inputs = portfolio_study.materials(cfg, 2)
        env = "/workspace/environment.txt"
        self.assertIn("share 31.5 seconds", inputs["startup"]["Research01"][env])
        self.assertNotIn("seconds of wall time", portfolio_study.materials(self.cfg, 2)["startup"]["Research01"][env])

        def record(c):
            return run._registration(inputs, c, self.model, {}, run.cohort_tools(c), 1)

        original, capped = record(self.cfg), record(cfg)
        self.assertNotIn("response_bash_seconds", original)
        self.assertEqual(capped["response_bash_seconds"], 31.5)
        self.assertIn("31.5 seconds", run.cohort_tools(cfg)[0]["function"]["description"])
        self.assertEqual(run.cohort_tools(cfg)[1:], run.cohort_tools(self.cfg)[1:])
        self.assertEqual(capped["prompt_sha256"], original["prompt_sha256"])
        for field in ("tools_sha256", "matrix_sha256"):
            self.assertNotEqual(capped[field], original[field])
            self.assertNotEqual(capped[field], record(dict(cfg, response_bash_seconds=35))[field])
        for value in (None, False, True, "1", 0, -1, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "response_bash_seconds"):
                settings.validate_limits(dict(cfg, response_bash_seconds=value))

    async def test_ordered_calls_only_charge_bash_and_reset_per_actor_per_response(self):
        self.cfg.update(command_timeout_seconds=30, response_bash_seconds=35)
        clock = self.enterContext(patch("swarmorg.run.time", wraps=time))
        clock.monotonic.return_value = 0
        sb = self.enterContext(patch("swarmorg.run.SwarmOrgSandbox")).return_value
        sb.start.return_value = sb.export_final.return_value = {}
        sb.kill_actor = AsyncMock()
        executed = []

        async def execute(actor, cmd, *, timeout, turn, candidate_path):
            executed.append((actor, cmd, timeout))
            if cmd == "first":
                clock.monotonic.return_value += 5.75
                return {"exit_code": 0}
            clock.monotonic.return_value += timeout
            return {"exit_code": 124, "timed_out": True, "stderr": f"log\n[command timed out after {int(timeout)}s]"}

        async def wait(actor, turn, name, args):
            clock.monotonic.return_value += args["seconds"]
            return {"ok": True}

        sb.exec_command = execute
        self.enterContext(patch("swarmorg.evaluation_queue.EvaluationQueue.dispatch", side_effect=wait))
        replies = {}

        async def respond(req):
            actor = req["messages"][0]["content"].split("You are ")[1].split(",")[0]
            turn = sum(m["role"] == "assistant" for m in req["messages"])
            replies[actor] = [json.loads(m["content"]) for m in req["messages"] if m["role"] == "tool"]
            commands = [["first", "wait", "second", "skip", "list_channels"], ["fresh"], []][turn]
            calls = [{"id": f"{turn}-{i}", "function": {
                "name": cmd if cmd in ("wait", "list_channels") else "bash",
                "arguments": json.dumps({"seconds": 60} if cmd == "wait" else {"command": cmd})}}
                for i, cmd in enumerate(commands)]
            msg = {"role": "assistant", "content": "Done", "tool_calls": calls}
            return {"model": self.model["model_id"], "usage": {"total_tokens": 1},
                    "choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}]}

        result = await run.run_cohort(task_id="portfolio", cfg=self.cfg, population=2, model_cfg=self.model,
                                      api_key="unused", out_dir=self.root / "run", client=Mock(chat_completion=respond))
        self.assertTrue(result["complete"], result)
        for actor in ("Research01", "Research02"):
            self.assertEqual([(c, t) for a, c, t in executed if a == actor],
                             [("first", 30), ("second", 29.25), ("fresh", 30)])
            first, waited, second, skipped, channels, fresh = replies[actor]
            self.assertTrue(waited["ok"] and channels["ok"])
            self.assertEqual(first["exit_code"], 0)
            self.assertIn("after 30s", fresh["stderr"])
            self.assertIn("log", second["stderr"])
            self.assertIn("exhausted", second["stderr"])
            self.assertIn("skipped", skipped["stderr"])
            self.assertNotIn("timed_out", skipped)
            self.assertEqual(result["usage"][actor]["bash_timeouts"], 2)
