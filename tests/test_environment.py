"""Public agent boundary. Deterministic fixtures only, with no model or gateway."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from swarmorg import environment, portfolio_study, run, settings
from swarmorg.analyze import analyze_cohort
from tests._docker import docker_test

SHORT = "examples/portfolio-short.json"


class AgentInterface(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", OPENAI_BASE_URL="unusable", OPENAI_API_KEY_FILE="/missing"))
        for method in ("resolve_api_key", "make_client"):
            self.enterContext(patch.object(settings, method, side_effect=AssertionError("No gateway")))

    def test_preview_matches_native_inputs_without_credentials_or_docker(self):
        cfg = settings.load_config(SHORT)
        for tasks in json.loads(Path("examples/portfolio-bundles.json").read_bytes()):
            native = dict(cfg, portfolio_tasks=tasks, interaction_arm="interactive")
            with patch.object(run, "_memory_plan", side_effect=AssertionError("No Docker")):
                opening = environment.preview(tasks=tasks, config=SHORT)
            self.assertEqual(set(opening), {"member", "prompt", "tools"})
            self.assertEqual(opening["prompt"], portfolio_study.materials(native, 8)["prompts"][opening["member"]][0])
            self.assertEqual([{"type": "function", "function": dict(name=name, **schema)}
                              for name, schema in opening["tools"].items()], run.cohort_tools(native))
            self.assertEqual(list(opening["tools"]["send"]["parameters"]["properties"]), ["to", "body"])
            self.assertEqual(opening["tools"]["read"]["parameters"]["properties"], {})
            solo = environment.preview(tasks=tasks, config=SHORT, population=1)
            self.assertNotIn("send", solo["tools"])
            self.assertNotIn("read", solo["tools"])
            self.assertNotIn("shared.git", json.dumps(solo))

    async def test_no_reuse_or_output_on_bad_input(self):
        opts = dict(tasks=["open-cap-set", "open-extremal-girth5"], config=SHORT)
        with patch.object(run, "_memory_plan", side_effect=AssertionError("No Docker")):
            with self.assertRaises(FileExistsError):
                await environment.run(None, **opts, out=self.root)
            for size in (False, 0, -1, 1.5):
                with self.assertRaisesRegex(ValueError, "population"):
                    await environment.run(None, **opts, population=size, out=self.root / "unused")
            self.assertFalse((self.root / "unused").exists())

    async def test_adapter_routing_and_queue_messages_without_docker(self):
        import gzip
        from unittest.mock import AsyncMock
        config = self.root / "unit.json"
        config.write_text('{"portfolio":{"delivery_delay_seconds":0},"max_turns_per_agent":3}')
        cap = "open-cap-set"
        opts = dict(tasks=[cap, "open-extremal-girth5"], config=config, population=2)
        posted = asyncio.Event()
        turns = {}

        def make_agent(member, prompt, tools):
            turns[member] = []

            async def step(replies):
                turns[member].append(replies)
                n = len(turns[member])
                if n == 1:
                    if member == "Research01":
                        return [("send", {"to": "Research02", "body": "unit-dm"}),
                                ("submit_evaluation", {"task": cap})]
                    await asyncio.wait_for(posted.wait(), 5)
                    return [("read", {})]
                if member == "Research01" and n == 2:
                    posted.set()
                    return [("wait", {"seconds": 5, "job_id": replies[1]["job_id"]})]
                return "Done."
            return step

        with patch.object(run, "SwarmOrgSandbox") as sb_cls, \
             patch.object(run, "sandbox_budget_mb", return_value=16384):
            sb = sb_cls.return_value
            sb.start.return_value = {"image_id": "fixture", "public_sha256": "public"}
            sb.snapshot = AsyncMock(return_value={"ok": True, "candidate": '{"vectors":["00000000"]}'})
            sb.kill_actor = AsyncMock()
            def export_final(out_dir):
                (out_dir / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
                (out_dir / "project.tar.gz").write_bytes(gzip.compress(bytes(64)))
                return {"project_open_count": 0, "project_close_write_count": 0}
            sb.export_final.side_effect = export_final
            out = self.root / "unit-run"
            summary = await environment.run(make_agent, **opts, out=out)
        self.assertTrue(summary["complete"], summary["errors"])
        self.assertTrue(turns["Research01"][-1][0]["job"]["valid"])
        self.assertEqual(turns["Research02"][-1][0]["messages"],
                         [dict(sender="Research01", recipients=["Research02"], body="unit-dm")])

    @docker_test
    async def test_scripted_members_same_sandbox_queue_messages_and_deadlines(self):
        config = self.root / "test.json"
        config.write_text('{"portfolio":{"delivery_delay_seconds":0},"max_turns_per_agent":3}')
        cap = "open-cap-set"
        opts = dict(tasks=[cap, "open-extremal-girth5"], config=config, population=3)
        opening = environment.preview(**opts)
        posted = asyncio.Event()
        turns = {}

        def make_agent(member, prompt, tools):
            self.assertNotIn(member, turns)
            self.assertEqual(prompt, opening["prompt"].replace(opening["member"], member))
            self.assertEqual(tools, opening["tools"])
            tools["send"]["parameters"]["properties"].clear()  # A local framework can rewrite its own copy.
            turns[member] = []

            async def step(replies):
                turns[member].append(replies)
                n = len(turns[member])
                if n == 1:
                    self.assertEqual(replies, [])
                    if member == "Research01":
                        return [("bash", {"command": """echo '{"vectors":["00000000"]}' > open-cap-set.json"""}),
                                ("send", {"to": "Research02", "body": "private"}),
                                ("submit_evaluation", {"task": cap})]
                    await asyncio.wait_for(posted.wait(), 5)
                    return [("read", {})]
                if member == "Research01" and n == 2:
                    posted.set()
                    self.assertEqual(replies[0]["exit_code"], 0)
                    self.assertTrue(replies[1]["ok"])
                    return [("wait", {"seconds": 5, "job_id": replies[2]["job_id"]})]
                return "Done."

            return step

        out = self.root / "fixture"
        summary = await environment.run(make_agent, **opts, out=out)
        self.assertTrue(summary["complete"], summary["errors"])
        self.assertEqual([len(turns[f"Research{i:02d}"]) for i in (1, 2, 3)], [3, 2, 2])
        self.assertTrue(turns["Research01"][-1][0]["job"]["valid"])
        self.assertEqual(turns["Research02"][-1][0]["messages"],
                         [dict(sender="Research01", recipients=["Research02"], body="private")])
        self.assertEqual(turns["Research03"][-1][0]["messages"], [])
        self.assertNotRegex(json.dumps(turns), r"_clock|_message_ids|m000001|external-agent|service_tier")
        reg = json.loads((out / "registration.json").read_bytes())
        self.assertTrue(reg["external_agent"])
        self.assertNotIn("service_tier", reg)
        self.assertEqual(reg["cache_hints"], [])
        report = analyze_cohort(out, audit_turns=True, include_scores=True)
        self.assertTrue(report["complete"])
        self.assertEqual(report["model_identity"], "external")
        self.assertIsNone(report["progress"]["tokens"])
