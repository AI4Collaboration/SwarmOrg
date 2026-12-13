"""Cost and time regressions. No network or model credentials required."""
import asyncio
import gzip
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from swarmorg.client import ChatClient, FatalProviderError, RunBudget
from swarmorg.comms import MessageBus
from swarmorg.run import (
    _cohort_id, _preflight, archive_cohort, build_suite_plan, execute_matrix,
    load_config, main, resolve_api_key, run_cohort, select_models,
)


def answer(*, command=None, reason="stop"):
    message = {"role": "assistant", "content": "Done."}
    if command:
        message["tool_calls"] = [{"id": "call", "function": {
            "name": "bash", "arguments": json.dumps({"command": command}),
        }}]
    return {
        "choices": [{"message": message, "finish_reason": reason}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 7}},
    }


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = load_config()
        self.cfg["api_base"] = "http://localhost/v1"
        self.model = select_models(self.cfg, custom_models=["mock"])[0]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sandbox = self.enterContext(patch("swarmorg.run.SwarmOrgSandbox")).return_value
        self.sandbox.start.return_value = {}
        self.sandbox.export_final.return_value = {}
        self.sandbox.kill_actor = AsyncMock()
        self.sandbox.exec_command = AsyncMock()

    def plan(self, suite="main", populations=None, tasks=None, repeats=1):
        return build_suite_plan(suite=suite, models=[self.model], tasks=tasks, populations=populations, cfg=self.cfg, repeats=repeats)

    async def run_one(self, chat, population=1):
        return await run_cohort(task_id="open-circle-packing", population=population, model_cfg=self.model,
                                cfg=self.cfg, api_key="mock", out_dir=self.root / "test",
                                client=Mock(chat_completion=chat))

    def client(self, **kwargs):
        client = ChatClient(api_base=self.cfg["api_base"], model_id="mock", api_key="mock", **kwargs)
        self.addAsyncCleanup(client.close)
        return client

    def test_focused_and_filtered_plans(self):
        focused = self.plan("focused")
        full = self.plan("all")
        self.assertEqual(len(focused), 22)
        self.assertEqual({r["population"] for r in focused}, {16, 64, 128})
        self.assertEqual({r["task"] for r in focused if r["population"] == 128},
                         {"navier-stokes-3d-possible", "open-circle-packing"})
        self.assertLess({r["cohort_id"] for r in focused}, {r["cohort_id"] for r in full})
        self.assertEqual(len(self.plan("all", [16, 16])), 10)
        with self.assertRaises(ValueError):
            self.plan("ablations", [16])
        with self.assertRaises(ValueError):
            self.plan("main", [0])
        self.cfg["scheduler"]["max_agents_per_model"] = 32
        with self.assertRaises(ValueError):
            self.plan("main", [64])
        self.cfg["max_output_tokens"] //= 2
        self.assertNotEqual(self.plan("focused", [16])[0]["cohort_id"], focused[0]["cohort_id"])

    def test_invalid_limits_and_stale_plans_are_rejected_before_execution(self):
        for key, value in (("command_timeout_seconds", float("nan")), ("max_run_tokens", .9),
                           ("max_turns_per_agent", 4.5), ("max_attempts", True),
                           ("api_base", "https://example.org/v1?private=value")):
            with self.subTest(key=key), patch.dict(self.cfg, {key: value}), self.assertRaises(ValueError):
                self.plan()
        rows = self.plan("solo")
        self.cfg["max_turns_per_agent"] += 1
        with self.assertRaisesRegex(ValueError, "Settings changed"):
            list(_preflight(rows, self.cfg, self.root))

    def test_other_task_and_alias_cannot_mix_old_protocol_into_v4(self):
        row = self.plan("solo", tasks=["open-cap-set"])[0]
        old = _cohort_id(self.cfg, "other", "open-collatz", 64, "native", schema="swarmorg-v3")
        src = self.root / "other/n64" / old
        src.mkdir(parents=True)
        (src / "registration.json").write_text('{"schema":"swarmorg-v3"}')
        for kind in ("raw", "old manifest"):
            if kind == "old manifest":
                manifest = archive_cohort(src, src.parent)
                manifest.pop("protocol")
                src.with_suffix(".archive.json").write_text(json.dumps(manifest))
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "separate --out"):
                list(_preflight([row], self.cfg, self.root))

    def test_alias_change_cannot_replay_existing_attempt(self):
        row = self.plan("solo")[0]
        (self.root / "original/n1" / row["cohort_id"]).mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "another alias"):
            list(_preflight([row], self.cfg, self.root))

    def test_private_messages_and_cursor(self):
        sender, reader, third = ["Research01", "Research02", "Research03"]
        bus = MessageBus([sender, reader, third])
        bus.send_message(sender, "R02", "private")
        bus.send_message(sender, "#lab", "one")
        bus.send_message(sender, "all", "two")
        self.assertFalse(bus.read_messages(third, scope="unknown")["ok"])
        first = bus.read_messages(third, limit=1)
        self.assertEqual(first["messages"][0]["body"], "one")
        self.assertEqual(first["remaining_unread"], 1)
        second = bus.read_messages(third, after_seq=first["next_after_seq"])
        self.assertEqual(second["messages"][0]["body"], "two")
        self.assertFalse(bus.unread_badge(third))
        self.assertEqual(bus.read_messages(third, unread_only=False)["returned"], 2)
        self.assertEqual(bus.read_messages(reader)["returned"], 3)

    def test_remote_model_from_environment_needs_opt_in(self):
        with patch.dict("os.environ", OPENAI_MODEL="org/other", OPENAI_BASE_URL="https://example.org/v1"), \
             patch("sys.argv", ["swarmorg-run", "--execute", "--suite", "solo"]), \
             patch("sys.stderr", new_callable=io.StringIO) as err, \
             patch("swarmorg.run.resolve_api_key") as key, self.assertRaises(SystemExit):
            main()
        self.assertIn("--allow-paid", err.getvalue())
        key.assert_not_called()

    def test_gemini_key_is_scoped_to_the_official_endpoint(self):
        base = "https://generativelanguage.googleapis.com/v1beta/openai"
        with patch.dict("os.environ", {"GEMINI_API_KEY": " fixture-google ", "OPENAI_API_KEY": "fixture-other"}, clear=True):
            self.assertEqual(resolve_api_key(api_base=base + "/"), "fixture-google")
            self.assertEqual(resolve_api_key(api_base="https://openrouter.ai/api/v1"), "fixture-other")
            self.assertEqual(resolve_api_key(api_base="http://localhost/v1"), "not-required")
            for bad in (base.replace("https:", "http:"), base.replace(".com/", ".com:8443/"), base + "/other"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    resolve_api_key(api_base=bad)
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "fixture-router"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY"):
                resolve_api_key(api_base=base)
            explicit = self.root / "fixture.key"
            explicit.write_text("fixture-file")
            self.assertEqual(resolve_api_key(explicit, api_base=base), "fixture-file")
            with patch.dict("os.environ", {"GEMINI_API_KEY_FILE": str(explicit)}):
                self.assertEqual(resolve_api_key(api_base=base), "fixture-file")
        with patch.dict("os.environ", {"GEMINI_API_KEY": "fixture-google"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "Missing API key"):
                resolve_api_key(api_base="https://generativelanguage.googleapis.com.example.org/v1beta/openai")

    def test_google_cli_passes_the_bound_key_to_the_requested_models(self):
        base = "https://generativelanguage.googleapis.com/v1beta/openai/"
        models = ["gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"]
        args = ["swarmorg-run", "--base-url", base, "--model", *models, "--suite", "solo",
                "--tasks", "open-collatz", "--out", str(self.root), "--execute", "--allow-paid"]
        with patch.dict("os.environ", {"GEMINI_API_KEY": "fixture-google"}, clear=True), \
             patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO) as stdout, \
             patch("swarmorg.run.execute_matrix", return_value={"total": 3, "completed": 3, "stop": "", "usage": {}}) as run:
            self.assertEqual(main(), 0)
        self.assertNotIn("fixture-google", stdout.getvalue())
        params = run.await_args.kwargs
        self.assertEqual(params["api_key"], "fixture-google")
        self.assertEqual(params["cfg"]["api_base"], base)
        self.assertEqual([r["model_cfg"]["model_id"] for r in params["rows"]], models)

    def test_served_id_keeps_pacing_and_remap_does_not_inherit_free_status(self):
        entry = self.cfg["models"]["deepseek"]
        direct = select_models(self.cfg, custom_models=[entry["model_id"]])[0]
        self.assertEqual(direct["max_inflight"], entry["max_inflight"])
        self.assertEqual(direct["tpm_limit"], entry["tpm_limit"])
        with self.assertRaisesRegex(ValueError, "oss_only"):
            select_models(self.cfg, ["deepseek"], model_map={"deepseek": "other/paid"})

    async def test_missing_price_stops_run_when_cap_is_enabled(self):
        client = self.client(max_run_cost_usd=1)
        client._client.post = AsyncMock(return_value=httpx.Response(200, json=answer()))
        with self.assertRaisesRegex(FatalProviderError, "usage.cost"):
            await client.chat_completion({})
        with self.assertRaises(FatalProviderError):
            await client.chat_completion({})
        client._client.post.assert_awaited_once()

    async def test_sandbox_closed_on_failed_start(self):
        self.sandbox.start.side_effect = RuntimeError("startup failed")
        with self.assertRaisesRegex(RuntimeError, "startup failed"):
            await self.run_one(AsyncMock())
        self.sandbox.close.assert_called_once()

    async def test_cancellation_waits_for_start_before_cleanup(self):
        starting, release = threading.Event(), threading.Event()
        events = []

        def start():
            starting.set()
            release.wait(3)
            events.append("started")

        self.sandbox.start.side_effect = start
        self.sandbox.close.side_effect = lambda: events.append("closed")
        task = asyncio.create_task(self.run_one(AsyncMock()))
        self.assertTrue(await asyncio.to_thread(starting.wait, 2))
        task.cancel()
        await asyncio.sleep(0)
        self.sandbox.close.assert_not_called()
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(events, ["started", "closed"])

    async def test_interruption_records_partial_attempt_and_queued_work(self):
        self.cfg["scheduler"]["cohort_concurrency"] = 1
        rows = self.plan("solo", tasks=["open-circle-packing"], repeats=2)
        waiting = asyncio.Event()

        async def stalled(*args, **kwargs):
            waiting.set()
            await asyncio.Future()

        with patch.object(httpx.AsyncClient, "send", side_effect=stalled):
            task = asyncio.create_task(execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root))
            await asyncio.wait_for(waiting.wait(), 3)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        index = json.loads((self.root / "index.json").read_text())
        self.assertEqual(index["stop"], "interrupted")
        self.assertEqual(index["usage"]["mock"]["requests"], 1)
        self.assertEqual([r["status"] for r in index["runs"]], ["incomplete", "not_started"])
        src = self.root / "mock/n1" / rows[0]["cohort_id"]
        self.assertEqual(json.loads((src / "summary.json").read_text())["reason"], "cancelled")
        self.assertTrue((src / "transcripts/Research01.json.gz").is_file())

    async def test_sealing_recovery_without_inference_or_overwriting_attempts(self):
        rows = self.plan("solo", tasks=["open-circle-packing"])
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            with patch("swarmorg.run.archive_cohort", side_effect=OSError("storage full")):
                result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(result["runs"][0]["status"], "archive_error")
            src = Path(result["runs"][0]["path"])
            partial = src.with_name(f".{src.name}.tar.gz.partial")
            partial.write_bytes(b"old")
            previous = (self.root / "index.json").read_bytes()
            for status in ("archived", "skipped_archived"):
                res = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
                self.assertEqual(res["runs"][0]["status"], status)
                self.assertEqual(res["usage"], {})
            post.assert_awaited_once()
        self.assertTrue(src.is_dir())
        self.assertEqual(partial.read_bytes(), b"old")
        self.assertEqual([p.read_bytes() for p in (self.root / "invocations").glob("*.json")], [previous])
        archive = Path(res["runs"][0]["path"])
        with archive.open("ab") as fh:
            fh.write(b"corruption")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            list(_preflight(rows, self.cfg, self.root))

    async def test_scheduler_limits_model_and_global_capacity_and_orders_repeats(self):
        cfg = self.cfg
        cfg["scheduler"].update(max_agents_per_model=4, max_concurrent_agents=6, cohort_concurrency=2)
        cfg["archiving"]["enabled"] = False
        rows = build_suite_plan(suite="main", models=select_models(cfg, custom_models=["a", "b"]),
                                tasks=["open-collatz", "open-cap-set", "open-circle-packing"],
                                populations=[1, 2, 4], repeats=2, cfg=cfg)
        running = {"a": [], "b": []}
        seen = {"a": [], "b": []}
        peak = 0

        async def run(*, population, model_cfg, task_id, repeat, **kw):
            nonlocal peak
            alias = model_cfg["alias"]
            active = running[alias]
            active.append(population)
            seen[alias].append((repeat, population, task_id))
            peak = max(peak, sum(map(sum, running.values())))
            self.assertLessEqual(len(active), 2)
            self.assertLessEqual(sum(active), 4)
            await asyncio.sleep(0)
            active.remove(population)
            return {"complete": True}

        with patch("swarmorg.run.run_cohort", side_effect=run), patch("sys.stdout", new_callable=io.StringIO):
            result = await execute_matrix(rows=rows, cfg=cfg, api_key="mock", out_root=self.root)
        self.assertEqual(result["completed"], len(rows))
        self.assertEqual(peak, 6)
        for alias in seen:
            self.assertEqual(seen[alias], [(r["repeat"], r["population"], r["task"])
                                           for r in rows if r["alias"] == alias])

    async def test_length_stop_is_not_complete(self):
        summary = await self.run_one(AsyncMock(return_value=answer(reason="length")))
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["finished"], {"Research01": "length"})

    async def test_no_follow_up_after_final_answer(self):
        chat = AsyncMock(return_value=answer())
        summary = await self.run_one(chat, 16)
        self.assertTrue(summary["complete"])
        self.assertEqual(chat.await_count, 16)
        self.assertEqual(set(summary["finished"].values()), {"final_answer"})
        self.assertEqual(summary["usage"]["Research01"]["tokens"], 15)
        self.assertEqual(summary["usage"]["Research01"]["cached_tokens"], 7)
        with self.assertRaises(FileExistsError):
            await self.run_one(chat)

    async def test_only_identical_consecutive_tool_results_stop(self):
        self.cfg.update(max_tool_output_chars=20, max_identical_tool_turns=3)
        chat = AsyncMock(return_value=answer(command="cat result"))
        self.sandbox.exec_command.side_effect = [
            {"exit_code": 0, "stdout": letter * 32} for letter in "ABCCC"
        ]
        summary = await self.run_one(chat)
        self.assertEqual(summary["finished"]["Research01"], "repeated_tools")
        self.assertEqual(chat.await_count, 5)
        reg = json.loads((self.root / "test/registration.json").read_text())
        self.assertEqual(reg["schema"], "swarmorg-v4")
        msgs = json.loads(gzip.decompress((self.root / "test/transcripts/Research01.json.gz").read_bytes()))
        last_tool = json.loads(msgs[-1]["content"])
        self.assertTrue(last_tool["output_truncated"])
        self.assertEqual(last_tool["turn"], "5/40")
        from swarmorg.tasks import build_cohort_inputs
        env_txt = build_cohort_inputs("open-circle-packing", 1, max_turns=40, command_timeout=30)["startup"]["Research01"]["/workspace/environment.txt"]
        self.assertIn("up to 40 turns", env_txt)
        self.assertIn("times out after 30 seconds", env_txt)

    async def test_deadline_cancels_straggler_and_keeps_partial_evidence(self):
        self.cfg["cohort_seconds"] = 0.06

        async def stalled(req):
            if "Research01," in req["messages"][0]["content"]:
                await asyncio.Event().wait()
            return answer()

        summary = await asyncio.wait_for(self.run_one(stalled, 2), timeout=2)
        self.assertEqual(summary["reason"], "time_limit")
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["finished"], {"Research01": "cancelled", "Research02": "final_answer"})
        self.assertEqual(len(list((self.root / "test/transcripts").glob("*.json.gz"))), 2)
        self.sandbox.close.assert_called_once()

    async def test_timeout_and_exhausted_transport_retries(self):
        client = self.client(request_timeout=0.02, max_retries=1)

        async def stall(*args, **kwargs):
            await asyncio.Event().wait()

        client._client.send = AsyncMock(side_effect=stall)
        summary = await asyncio.wait_for(self.run_one(client.chat_completion), timeout=2)
        self.assertFalse(summary["complete"])
        self.assertEqual(client.stats["requests"], 1)
        self.assertEqual(client._inflight_est, 0)

    async def test_concurrent_unsupported_parameters(self):
        client = self.client(max_retries=2)
        barrier = asyncio.Barrier(2)

        async def reply(url, content):
            if "reasoning_effort" in json.loads(content):
                await barrier.wait()
                return httpx.Response(400, text="unsupported reasoning_effort")
            return httpx.Response(200, json=answer())

        client._client.post = reply
        await asyncio.gather(*(client.chat_completion({"reasoning_effort": "medium"}) for _ in range(2)))
        self.assertEqual(client.stats["requests"], 4)
        self.assertEqual(client.stats["retries"], 2)

    async def test_budget_checked_after_queue_and_shared_between_models(self):
        budget = RunBudget(max_tokens=15)
        first, second = self.client(budget=budget, max_inflight=1), self.client(budget=budget)
        first._client.post = AsyncMock(return_value=httpx.Response(200, json=answer()))
        second._client.post = AsyncMock()
        results = await asyncio.gather(first.chat_completion({}), first.chat_completion({}), return_exceptions=True)
        self.assertIsInstance(results[1], FatalProviderError)
        with self.assertRaises(FatalProviderError):
            await second.chat_completion({})
        self.assertEqual(first.stats["tokens"], 15)
        self.assertEqual(first.stats["cached_tokens"], 7)
        first._client.post.assert_awaited_once()
        second._client.post.assert_not_awaited()

    async def test_auth_rejection_stops_queue(self):
        self.cfg["scheduler"]["cohort_concurrency"] = 1
        rows = self.plan("solo", tasks=["open-collatz", "open-cap-set"])
        with patch.object(httpx.AsyncClient, "send", return_value=httpx.Response(403)) as send:
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        send.assert_awaited_once()
        self.assertEqual({r["status"] for r in result["runs"]}, {"incomplete", "not_started"})
        self.sandbox.start.assert_called_once()

    async def test_completed_retry_skips_and_orphans_survive(self):
        rows = self.plan("solo", tasks=["open-circle-packing"])
        dest = self.root / "mock/n1"
        first = dest / rows[0]["cohort_id"]
        first.mkdir(parents=True)
        marker = first / "summary.json"
        marker.write_text('{"complete": false}')
        orphan = dest / f"{first.name}-attempt-02.tar.gz"
        orphan.write_bytes(b"partial")
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            for expected in ("archived", "skipped_archived"):
                result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
                self.assertEqual(result["runs"][0]["status"], expected)
                self.assertTrue(result["runs"][0]["path"].endswith("-attempt-03.tar.gz"))
        post.assert_awaited_once()
        self.assertFalse(json.loads(marker.read_text())["complete"])
        self.assertEqual(orphan.read_bytes(), b"partial")

    async def test_native_default_reasoning_and_repeats_reuse_seed_one(self):
        self.assertEqual(self.cfg["thinking_level"], "none")
        one = self.plan("solo", tasks=["open-circle-packing"], repeats=1)
        three = self.plan("solo", tasks=["open-circle-packing"], repeats=3)
        self.assertEqual([r["repeat"] for r in three], [1, 2, 3])
        self.assertEqual(three[0]["cohort_id"], one[0]["cohort_id"])
        self.assertEqual(three[1]["cohort_id"], f"{one[0]['cohort_id']}-r2")
        self.assertEqual(three[2]["cohort_id"], f"{one[0]['cohort_id']}-r3")
        with self.assertRaises(ValueError):
            self.plan("solo", tasks=["open-circle-packing"], repeats=0)

        seen_reqs = []

        async def record_chat(req):
            seen_reqs.append(dict(req))
            return answer()

        with patch.object(ChatClient, "chat_completion", side_effect=record_chat):
            first = await execute_matrix(rows=one, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual([r["status"] for r in first["runs"]], ["archived"])
            two = self.plan("solo", tasks=["open-circle-packing"], repeats=2)
            second = await execute_matrix(rows=two, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual([r["status"] for r in second["runs"]], ["skipped_archived", "archived"])
        self.assertEqual(len(seen_reqs), 2)
        for req in seen_reqs:
            self.assertNotIn("reasoning", req)
            self.assertNotIn("reasoning_effort", req)

    async def test_empty_assistant_message_retries_but_length_does_not(self):
        client = self.client(max_retries=2)
        empty = {"choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}], "usage": {"total_tokens": 5}}
        truncated = {"choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}], "usage": {"total_tokens": 5}}
        client._client.post = AsyncMock(side_effect=[
            httpx.Response(200, json=empty),
            httpx.Response(200, json=answer()),
            httpx.Response(200, json=truncated),
        ])
        with patch("swarmorg.client.asyncio.sleep", new=AsyncMock()):
            res1 = await client.chat_completion({})
            res2 = await client.chat_completion({})
        self.assertEqual(res1["choices"][0]["message"]["content"], "Done.")
        self.assertEqual(res2["choices"][0]["finish_reason"], "length")
        self.assertEqual(client.stats["requests"], 3)
        self.assertEqual(client.stats["retries"], 1)
