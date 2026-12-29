"""Turn ablations are separate, symmetric, metered and resumable."""
from copy import deepcopy
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from swarmorg import ablation, evidence, paired, run, settings
from swarmorg.tasks import TASKS
from tests.test_runner import answer


class TurnAblationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "experiment"
        self.cfg = settings.load_config()
        self.cfg.update(api_base="http://localhost/v1", prompt_cache="axonhub")
        self.aliases = ["terra", "sol"]

    def plan(self, **kwargs):
        return ablation.plan_arms(self.cfg, self.root, self.aliases, **kwargs)

    def test_main_catalog_unchanged_and_all_tasks_matched(self):
        original = deepcopy(self.cfg)
        formal = run._matrix_digest(self.cfg)
        plan, arms = self.plan()
        self.assertEqual(set(arms), {50, 60})
        self.assertEqual(len(plan["pairs"]), 180)
        self.assertEqual(len({p["pair_id"] for p in plan["pairs"]}), 180)
        self.assertEqual({p["task"] for p in plan["pairs"]}, set(TASKS))
        self.assertEqual({p["N"] for p in plan["pairs"]}, {16, 64, 128})
        self.assertEqual({p["repeat"] for p in plan["pairs"]}, {1, 2, 3})
        self.assertNotEqual(*plan["matrix_sha256"].values())
        self.assertTrue(all(p["cohort_ids"]["50"] != p["cohort_ids"]["60"] for p in plan["pairs"]))
        self.assertEqual({**arms[50].cfg, "max_turns_per_agent": 60}, arms[60].cfg)
        self.assertNotIn(formal, plan["matrix_sha256"].values())
        self.assertEqual(self.cfg, original)
        self.assertEqual(original["max_turns_per_agent"], 50)
        self.assertEqual(len(settings.select_models(original)), 7)
        with self.assertRaises(ValueError):
            settings.select_models(original, ["terra"])
        # Confirm that a study model's baseline cannot satisfy a formal cell.
        main, _ = ablation.plan_arms(self.cfg, self.root, ["haiku"], populations=[16], repeats=1)
        self.assertNotEqual(main["matrix_sha256"]["50"], formal)

    def test_dry_run_is_read_only_and_the_smoke_task_is_selectable(self):
        for task in TASKS:
            argv = ["ablation", "--smoke", "--models", *self.aliases, "--out", str(self.root), "--tasks", task]
            with patch("sys.argv", argv), patch("sys.stdout", new_callable=io.StringIO) as output, \
                    patch.object(settings, "resolve_api_key") as key, patch.object(run, "SwarmOrgSandbox") as sb:
                self.assertEqual(ablation.main(), 0)
            preview = json.loads(output.getvalue())
            self.assertEqual(preview["total_pairs"], 2)
            self.assertEqual({p["task"] for p in preview["pairs"]}, {task})
            self.assertEqual([v["max_agent_turns"] for v in preview["state"].values()], [200, 240])
            key.assert_not_called()
            sb.assert_not_called()
            self.assertFalse(self.root.exists())

    def test_reject_asymmetric_and_accidental_selections(self):
        for kwargs in [dict(repeats=2), dict(populations=[64]), dict(tasks=list(TASKS[:2]))]:
            with self.assertRaises(ValueError):
                self.plan(smoke=True, **kwargs)
        bad = self.root.parent / "change.json"
        bad.write_text('{"turn_ablation":{"arms":[40,100]}}')
        with self.assertRaisesRegex(ValueError, "turn_ablation"):
            settings.load_config(bad)
        self.cfg["max_turns_per_agent"] = 49
        with self.assertRaises(ValueError):
            self.plan()

    async def test_consent_and_no_mixed_roots_before_live_access(self):
        plan, arms = self.plan(smoke=True)
        with patch.object(settings, "resolve_api_key") as key:
            with self.assertRaisesRegex(ValueError, "allow-paid"):
                await ablation.execute(self.root, plan, arms, allow_paid=False)
            self.assertFalse(self.root.exists())
            self.root.mkdir()
            (self.root / "index.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "empty ablation root"):
                await ablation.execute(self.root, plan, arms, allow_paid=True)
            (self.root / "index.json").unlink()
            evidence.write_json(self.root / "plan.json", plan)
            different, other = self.plan(smoke=True, tasks=["ale-ahc006"])
            with self.assertRaisesRegex(ValueError, "selection"):
                await ablation.execute(self.root, different, other, allow_paid=True)
            for turns, arm in arms.items():
                arm.root.mkdir()
                evidence.write_json(arm.root / "index.json", {
                    "protocol": run.PROTOCOL, "matrix_sha256": plan["matrix_sha256"][str(turns)],
                    "sandbox_image_id": f"image-{turns}"})
            with self.assertRaisesRegex(ValueError, "image changed"):
                await ablation.execute(self.root, plan, arms, allow_paid=True)
            key.assert_not_called()

    async def test_shared_limits_apply_across_arms_and_do_not_start_second_after_stop(self):
        self.cfg["max_run_tokens"] = 20
        plan, arms = self.plan(populations=[16], tasks=["open-cap-set"], repeats=1)

        async def capped(*, invocation, **kwargs):
            shared_budget = invocation.budget
            self.assertEqual(shared_budget.max_tokens, 20)
            shared_budget.stop("spend limit")
            return {"stop": shared_budget.stopped}

        with patch.object(run.SwarmOrgSandbox, "resolve_image", return_value="fixture"), \
                patch.object(run, "execute_matrix", side_effect=capped) as execute:
            result = await ablation.execute(self.root, plan, arms, allow_paid=True)
        self.assertEqual(execute.await_count, 1)
        self.assertEqual(list(result), [50])

    def mock_sandbox(self):
        sandbox_cls = self.enterContext(patch.object(run, "SwarmOrgSandbox"))
        sandbox_cls.resolve_image.return_value = "fixture"
        sandbox = sandbox_cls.return_value
        sandbox.start.return_value = {"image_id": "fixture"}
        sandbox.exec_command = AsyncMock(return_value={"exit_code": 0})
        sandbox.kill_actor = AsyncMock()
        self.enterContext(patch.object(run, "sandbox_budget_mb", return_value=16384))

        def export(folder):
            (folder / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (folder / "project.tar.gz").write_bytes(gzip.compress(bytes(1024)))
            return {"project_open_count": 0, "project_close_write_count": 0}

        sandbox.export_final.side_effect = export
        return sandbox

    def test_cli_explicit_spend_limits_cannot_silently_disable_metering(self):
        for flag in ("--max-run-tokens", "--max-run-cost-usd"):
            argv = ["ablation", "--models", "terra", "--out", str(self.root), flag, "0"]
            with self.assertRaises(SystemExit), patch("sys.argv", argv), patch("sys.stderr", new_callable=io.StringIO):
                ablation.main()
        self.assertFalse(self.root.exists())

    async def test_model_pacing_survives_sequential_arms_with_separate_clients(self):
        self.cfg["models"]["opus"]["rpm_limit"] = 1
        self.aliases = ["opus"]
        plan, arms = self.plan(smoke=True)
        self.assertFalse(ablation._fits_concurrently(arms[50].cfg, plan))
        invocation = run.Invocation(settings.make_budget(self.cfg))
        clients = []
        for arm in arms.values():
            client = invocation.client(arm.cfg, arm.rows[0]["model_cfg"], "fixture")
            clients.append(client)
            self.addAsyncCleanup(client.close)
        first, second = clients
        first.pacing.start(1)
        first.pacing.finish(1)
        self.assertIsNot(first.stats, second.stats)
        self.assertGreater(second.pacing.delay(1), 0)

    async def test_parallel_arms_stop_on_combined_usage(self):
        self.cfg["max_run_tokens"] = 45
        self.cfg["gateway_limits"].update(max_inflight=1, initial_inflight=1)
        plan, arms = self.plan(smoke=True)
        self.mock_sandbox()
        self.assertTrue(ablation._fits_concurrently(arms[50].cfg, plan))
        calls = []

        async def send(client, request, **kwargs):
            model = json.loads(request.content)["model"]
            calls.append(model)
            return httpx.Response(200, json=answer(model=model))

        with patch.object(httpx.AsyncClient, "send", send):
            results = await ablation.execute(self.root, plan, arms, allow_paid=True)
        self.assertEqual(len(results), 2)
        self.assertEqual(len(calls), 3)  # 15 reported tokens each, one in flight.
        self.assertTrue(any(r["stop"] == "Run token limit reached" for r in results.values()))

    async def test_mock_gateway_turns_independent_sessions_and_idempotent_resume(self):
        plan, arms = self.plan(smoke=True)
        self.mock_sandbox()
        sessions, received = set(), []
        async def send(client, request, **kwargs):
            req = json.loads(request.content)
            self.assertEqual(len(req["messages"]), 1)
            self.assertIn("AH-Trace-Id", request.headers)
            sessions.add(request.headers["AH-Thread-Id"])
            received.append((req["model"], req["messages"][0]["content"]))
            return httpx.Response(200, json=answer(model=req["model"]))

        with patch.object(httpx.AsyncClient, "send", send):
            for _ in range(2):
                results = await ablation.execute(self.root, plan, arms, allow_paid=True)
                self.assertEqual([r["completed"] for r in results.values()], [2, 2])
        self.assertEqual(len(sessions), 8)
        self.assertEqual(len(received), 8)
        for turns in [50, 60]:
            for alias in self.aliases:
                expected_id = self.cfg["turn_ablation"]["extra_models"][alias]["model_id"]
                self.assertEqual(sum(model == expected_id and f"up to {turns} turns" in message
                                     for model, message in received), 2)
        self.assertEqual(paired.compare(self.root)["counts"], {"matched": 2})
        self.assertEqual(len(list(self.root.rglob("*.archive.json"))), 4)
        # The aggregate reports alone cannot replace a lost seal.
        next((self.root / "t50").rglob("*.tar.gz")).unlink()
        self.assertEqual(paired.compare(self.root)["counts"], {"matched": 1, "unmatched": 1})

    async def test_real_turn_loop_hits_each_distinct_limit(self):
        self.aliases = ["sol"]
        plan, arms = self.plan(smoke=True, tasks=["adrs-cloudcast"])
        sandbox = self.mock_sandbox()

        async def respond(req):
            turn = 1 + sum(m["role"] == "assistant" for m in req["messages"])
            return answer(model=req["model"], command=f"echo {turn}", reason="tool_calls")

        with patch.object(run.ChatClient, "chat_completion", side_effect=respond):
            await ablation.execute(self.root, plan, arms, allow_paid=True)
        pair, = paired.compare(self.root)["pairs"]
        for t in [50, 60]:
            arm = pair["observed"][str(t)]
            self.assertEqual((arm["responses"], arm["median_turns"], arm["stopped_by_cap"]), (2*t, t, 2))
        self.assertEqual(sandbox.exec_command.await_count, 220)
        self.assertEqual([v["turns_above_baseline"] for v in pair["observed"].values()], [0, 20])
