"""Cost and time regressions. No network or model credentials required."""
import asyncio
from collections import Counter
import gzip
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from swarmorg import run
from swarmorg.analyze import analyze_cohort, main as analyze
from swarmorg.client import ChatClient, ContextLengthError, FatalProviderError, RunBudget
from swarmorg.comms import MessageBus
from swarmorg.progress import JOURNAL, score_progress
from swarmorg.run import (
    PROTOCOL, _matrix_digest, _preflight, archive_cohort, build_suite_plan, execute_matrix,
    load_config, main, resolve_api_key, run_cohort, select_models,
)


def answer(*, command=None, reason="stop", model="mock"):
    message = {"role": "assistant", "content": "Done."}
    if command:
        message["tool_calls"] = [{"id": "call", "function": {
            "name": "bash", "arguments": json.dumps({"command": command}),
        }}]
    return {
        "model": model,
        "choices": [{"message": message, "finish_reason": reason}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 7}},
    }


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = load_config()
        self.cfg["api_base"] = "http://localhost/v1"
        self.cfg["models"] = {"mock": {"model_id": "mock", "free_oss": True, "max_inflight": 1}}
        self.model = select_models(self.cfg)[0]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sandbox = self.enterContext(patch("swarmorg.run.SwarmOrgSandbox")).return_value
        self.sandbox.start.return_value = {}
        self.memory = self.enterContext(patch("swarmorg.run.sandbox_budget_mb", return_value=48 * 1024))

        def export(out_dir):
            (out_dir / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (out_dir / "project.tar.gz").write_bytes(gzip.compress(bytes(1024)))
            return {"project_open_count": 0}

        self.sandbox.export_final.side_effect = export
        self.sandbox.kill_actor = AsyncMock()
        self.sandbox.exec_command = AsyncMock()

    def plan(self, populations=(16,), tasks=None, repeats=1):
        return build_suite_plan(models=[self.model], tasks=tasks, populations=populations, cfg=self.cfg, repeats=repeats)

    async def run_one(self, chat, population=2, task_id="open-cap-set"):
        return await run_cohort(task_id=task_id, population=population, model_cfg=self.model,
                                cfg=self.cfg, api_key="mock", out_dir=self.root / "test",
                                client=Mock(chat_completion=chat))

    def client(self, **kwargs):
        client = ChatClient(api_base=self.cfg["api_base"], model_id="mock", api_key="mock", **kwargs)
        self.addAsyncCleanup(client.close)
        return client

    def test_focused_and_filtered_plans(self):
        focused = self.plan(None)
        self.assertEqual(len(focused), 30)
        self.assertEqual({r["population"] for r in focused}, {16, 64, 128})
        self.assertEqual({r["task"] for r in focused if r["population"] == 128},
                         {"open-heilbronn-triangle", "open-cap-set",
                          "adrs-cant-be-late", "adrs-txn-scheduling",
                          "ale-ahc002", "ale-ahc004"})
        self.assertEqual(self.plan([16, 16]), focused[:12])
        for sizes in ([1], [16, 32], [0]):
            with self.subTest(sizes=sizes), self.assertRaises(ValueError):
                self.plan(sizes)
        with self.assertRaisesRegex(ValueError, "No matching"):
            self.plan([128], tasks=["adrs-cloudcast"])
        with self.assertRaisesRegex(ValueError, "Unknown task"):
            self.plan([16], tasks=["unknown-task"])
        self.cfg["scheduler"]["max_agents_per_model"] = 32
        with self.assertRaises(ValueError):
            self.plan([64])
        self.cfg["max_output_tokens"] //= 2
        self.assertNotEqual(self.plan()[0]["cohort_id"], focused[0]["cohort_id"])

    def test_invalid_limits_and_stale_plans_are_rejected_before_execution(self):
        for key, value in (("command_timeout_seconds", float("nan")), ("max_run_tokens", .9),
                           ("max_turns_per_agent", 4.5), ("max_attempts", True),
                           ("api_base", "https://example.org/v1?private=value")):
            with self.subTest(key=key), patch.dict(self.cfg, {key: value}), self.assertRaises(ValueError):
                self.plan()
        rows = self.plan()
        self.cfg["max_turns_per_agent"] += 1
        with self.assertRaisesRegex(ValueError, "Settings changed"):
            list(_preflight(rows, self.cfg, self.root))

    def test_unverified_inputs_cannot_mix_with_the_same_protocol(self):
        row = self.plan(tasks=["open-extremal-girth5"])[0]
        src = self.root / "other/n64/open-cap-set-n64-123456789abc"
        src.mkdir(parents=True)
        (src / "registration.json").write_text(json.dumps({"schema": PROTOCOL}))
        for kind in ("raw", "old manifest"):
            if kind == "old manifest":
                archive_cohort(src, src.parent)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "separate --out"):
                list(_preflight([row], self.cfg, self.root))

    async def test_matrix_identity_allows_subsets_but_not_mixed_deployments_or_inputs(self):
        cfg = load_config()
        cfg["api_base"] = "https://gateway.invalid/v1"
        full = build_suite_plan(cfg=cfg, models=select_models(cfg))
        subset = build_suite_plan(cfg=cfg, models=select_models(cfg, ["haiku"]), populations=[16], repeats=1)
        self.assertEqual(subset, [r for r in full if r["alias"] == "haiku" and r["population"] == 16 and r["repeat"] == 1])
        model = subset[0]["model_cfg"]["model_id"]
        with patch.object(ChatClient, "chat_completion", return_value=answer(model=model)):
            await execute_matrix(rows=subset[:1], cfg=cfg, api_key="fixture", out_root=self.root, allow_paid=True)
        cfg["scheduler"]["cohort_concurrency"] = 1
        self.assertEqual(next(_preflight(full, cfg, self.root))[0], "skipped_archived")
        for change in ({"model_map": {"neon": "gateway/neon"}}, {"api_base": "https://other.invalid/v1"},
                       {"command_timeout_seconds": 31}):
            other = {**cfg, **change}
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "separate --out"):
                rows = build_suite_plan(cfg=other, models=select_models(other, ["opus"]))
                list(_preflight(rows, other, self.root))
        with patch("swarmorg.run.BASH_TOOL", {"name": "bash", "description": "changed"}), \
             self.assertRaisesRegex(ValueError, "separate --out"):
            list(_preflight(subset, cfg, self.root))
        manifest, = self.root.rglob("*.archive.json")
        data = json.loads(manifest.read_bytes())
        del data["files"]["timeline.jsonl"]
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "Missing timeline"):
            list(_preflight(subset, cfg, self.root))

    def test_alias_change_cannot_replay_existing_attempt(self):
        row = self.plan()[0]
        (self.root / "original/n16" / row["cohort_id"]).mkdir(parents=True)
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

    def test_default_cli_is_the_full_catalog_and_ignores_ambient_model(self):
        with patch.dict("os.environ", {"OPENAI_MODEL": "unrelated/chat"}, clear=True), \
             patch("sys.argv", ["swarmorg-run", "--out", str(self.root)]), \
             patch("sys.stdout", new_callable=io.StringIO) as stdout, \
             patch("swarmorg.run.resolve_api_key") as key, patch("swarmorg.run.execute_matrix") as run:
            self.assertEqual(main(), 0)
        key.assert_not_called()
        run.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))
        plan = json.loads(stdout.getvalue())
        self.assertEqual((plan["suite"], plan["repeats"], plan["total_cohorts"]), ("focused", 3, 990))
        self.assertEqual(plan["max_agent_turns"], 2_851_200)
        self.assertEqual((plan["max_turns_per_agent"], plan["cohort_seconds"], plan["cohort_idle_seconds"]),
                         (50, 7200, 600))
        self.assertEqual((plan["command_timeout_seconds"], plan["request_timeout_seconds"]), (30, 300))
        self.assertEqual(plan["terminal_deadlines"], {})
        self.assertEqual(plan["pending_cohorts"], 990)
        self.assertIsNone(plan["api_base"])
        self.assertTrue(plan["requires_allow_paid"])
        self.assertEqual(len({r["cohort_id"] for r in plan["rows"]}), 990)
        self.assertEqual(Counter(r["population"] for r in plan["rows"]), {16: 396, 64: 396, 128: 198})
        self.assertEqual(Counter(r["repeat"] for r in plan["rows"]), {1: 330, 2: 330, 3: 330})
        self.assertEqual(Counter(r["alias"] for r in plan["rows"]), {name: 90 for name in load_config()["models"]})
        self.assertEqual(Counter(plan["objectives"][r["task"]]["verification"] for r in plan["rows"]),
                         {"exact_math": 330, "docker_eval": 660})
        self.assertEqual(Counter(plan["objectives"][r["task"]]["domain"] for r in plan["rows"]),
                         {"Math & Combinatorics": 330, "Systems & Scheduling": 330, "Heuristic Algorithms": 330})
        self.assertTrue(all(r["suite"] == "focused" and r["comms_mode"] == "native" for r in plan["rows"]))

    def test_execution_requires_an_explicit_scope_and_separate_output_roots(self):
        for flags in ([], ["--formal"], ["--pilot", "check", "--formal"],
                      ["--pilot", "check", "--out", str(self.root / PROTOCOL)],
                      ["--formal", "--populations", "64", "--out", str(self.root / "swarmorg-pilot-n64-n128-t50")]):
            args = ["swarmorg-run", "--base-url", "http://localhost/v1", "--execute", "--allow-paid", *flags]
            with self.subTest(flags=flags), patch("sys.argv", args), patch("sys.stderr", new_callable=io.StringIO), \
                    patch("swarmorg.run.resolve_api_key") as key, self.assertRaises(SystemExit):
                main()
            key.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_pilot_rejects_partial_rosters_and_budget_overrides_before_spend(self):
        override = self.root / "options.json"
        override.write_text('{"max_identical_tool_turns": 2}')
        timeout = self.root / "timeout.json"
        timeout.write_text('{"request_timeout_seconds": 1}')
        for extra in (["--models", "haiku"], ["--tasks", "open-cap-set"], ["--populations", "128"],
                      ["--repeats", "1"], ["--max-turns", "12"], ["--cohort-seconds", "300"],
                      ["--config", str(override)], ["--config", str(timeout)], ["--no-analyze"]):
            args = ["swarmorg-run", "--pilot", "check", "--base-url", "http://localhost/v1",
                    "--execute", "--allow-paid", *extra]
            with self.subTest(extra=extra), patch("sys.argv", args), patch("sys.stderr", new_callable=io.StringIO), \
                    patch("swarmorg.run.resolve_api_key") as key, self.assertRaises(SystemExit):
                main()
            key.assert_not_called()

    def test_pilot_cannot_expand_without_sealed_checks_for_every_model_and_size(self):
        out = self.root / "pilot"
        cfg = load_config()
        sizes = cfg["pilot"]["populations"]
        run.SwarmOrgSandbox.resolve_image.return_value = "fixture"
        self.sandbox.start.return_value = {"image_id": "fixture"}
        counts = Counter()

        async def send(client, request, **kwargs):
            model = json.loads(request.content)["model"]
            counts[model] += 1
            return httpx.Response(200, json=answer(model=model))

        def launch(stage):
            args = ["swarmorg-run", "--pilot", stage, "--out", str(out), "--base-url", "http://localhost/v1",
                    "--execute", "--allow-paid"]
            with patch.dict("os.environ", {}, clear=True), patch("sys.argv", args), \
                    patch("sys.stdout", new_callable=io.StringIO), patch("sys.stderr", new_callable=io.StringIO), \
                    patch.object(httpx.AsyncClient, "send", send):
                return main()

        with self.assertRaises(SystemExit):
            launch("complete")
        self.assertFalse(counts)
        self.assertEqual(launch("check"), 0)
        self.assertEqual(len(counts), 11)
        self.assertEqual(set(counts.values()), {sum(sizes)})
        ledger = out / "index.json"
        original = ledger.read_bytes()
        entry = json.loads(original)
        self.assertEqual(entry["completed"], 22)
        for invalid in ({"usage": {}}, {"stop": "interrupted"},
                        {"usage": {a: {**u, "usage_records": max(sizes)} for a, u in entry["usage"].items()}},
                        {"usage": {"haiku": {**entry["usage"]["haiku"], "missing_usage_responses": 1}}},
                        {"usage": {"haiku": {**entry["usage"]["haiku"], "usage_records": sum(sizes) + 1,
                                             "missing_usage_responses": 1, "missing_usage_causes": {"response": 1}}}},
                        {"usage": {"haiku": {**entry["usage"]["haiku"], "missing_usage_responses": 1,
                                             "missing_usage_causes": {"TimeoutError": 1}}}}):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                ledger.write_text(json.dumps({**entry, **invalid}))
                launch("complete")
        ledger.unlink()
        with self.assertRaises(SystemExit):
            launch("complete")
        ledger.write_bytes(original)
        with patch("swarmorg.run.analyze_cohort", return_value={"pilot_stage": "complete"}), \
                self.assertRaises(SystemExit):
            launch("complete")
        # A second receipt for the smaller swarm cannot stand in for the larger one.
        with patch("swarmorg.run.analyze_cohort", side_effect=lambda path, **kw: {
                **analyze_cohort(path, **kw), "N": min(sizes)}), self.assertRaises(SystemExit):
            launch("complete")
        # A single recovered mid-stream timeout with 100% metered delivered responses still passes.
        recovered = {**entry, "usage": {**entry["usage"], "haiku": {
            **entry["usage"]["haiku"], "usage_records": sum(sizes) + 1,
            "missing_usage_responses": 1, "missing_usage_causes": {"TimeoutError": 1},
        }}}
        ledger.write_text(json.dumps(recovered))
        self.assertEqual(set(counts.values()), {sum(sizes)})
        self.assertEqual(launch("complete"), 0)
        self.assertEqual(launch("complete"), 0)
        self.assertEqual(set(counts.values()), {9 * sum(sizes)})
        report = json.loads((out / "analysis.json").read_bytes())
        self.assertEqual(Counter(r["pilot_stage"] for r in report), {"check": 22, "complete": 176})
        self.assertEqual(Counter((r["model"], r["N"]) for r in report),
                         {(alias, n): 9 for alias in cfg["models"] for n in sizes})
        self.assertTrue(all(len(r["turn_budget"]["agents"]) == r["N"] for r in report))

    def test_gateway_limits_are_separate_from_agent_counts_and_per_model_limits(self):
        args = ["swarmorg-run", "--models", "ultra", "lightning", "--tasks", "open-cap-set",
                "--populations", "128", "--repeats", "1", "--out", str(self.root)]

        def preview(*flags):
            with patch("sys.argv", args + list(flags)), patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(main(), 0)
                return json.loads(output.getvalue())

        plan = preview("--gateway-max-inflight", "28", "--gateway-initial-inflight", "10",
                       "--gateway-rpm-limit", "360", "--gateway-tpm-limit", "1000000",
                       "--max-inflight", "16", "--rpm-limit", "240", "--tpm-limit", "700000")
        self.assertEqual(plan["gateway_limits"], {"max_inflight": 28, "initial_inflight": 10,
                                                  "rpm_limit": 360, "tpm_limit": 1000000})
        self.assertEqual(plan["sandbox_memory"], {"budget_mb": 49152, "per_cohort_mb": {"128": 12288}})
        self.assertEqual(plan["total_cohorts"], 2)
        self.assertEqual(plan["matrix_sha256"], preview()["matrix_sha256"])
        custom = preview("--max-turns", "12", "--cohort-seconds", "300")
        self.assertEqual((custom["max_turns_per_agent"], custom["cohort_seconds"]), (12, 300))
        self.assertEqual(custom["max_agent_turns"], 2 * 128 * 12)
        self.assertNotEqual(custom["matrix_sha256"], plan["matrix_sha256"])
        for m in plan["models"]:
            self.assertEqual(m["pacing"], {"max_inflight": 16, "rpm_limit": 240, "tpm_limit": 700000})
        with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
            preview("--gateway-max-inflight", "0")

    async def test_matrix_clients_fill_but_share_one_gateway_limit(self):
        self.cfg["gateway_limits"]["max_inflight"] = 5
        self.cfg["models"] = {k: {"model_id": k, "max_inflight": 3, "free_oss": True} for k in ("a", "b")}
        self.cfg["archiving"]["enabled"] = False
        rows = build_suite_plan(cfg=self.cfg, models=select_models(self.cfg), tasks=["open-cap-set"],
                                populations=[16], repeats=1)
        active = 0
        full = asyncio.Event()

        async def send(request, **kwargs):
            nonlocal active
            active += 1
            if active == 5:
                full.set()
            await full.wait()
            active -= 1
            return httpx.Response(200, json=answer(model=json.loads(request.content)["model"]))

        with patch.object(httpx.AsyncClient, "send", side_effect=send):
            index = await asyncio.wait_for(execute_matrix(rows=rows, cfg=self.cfg, api_key="mock",
                                                         out_root=self.root), timeout=3)
        self.assertEqual(index["completed"], 2)
        self.assertEqual(index["peak_active_agents"], 32)
        self.assertEqual(index["gateway_concurrency"]["peak_inflight"], 5)
        for stats in index["usage"].values():
            self.assertEqual(stats["requests"], 16)
            self.assertLessEqual(stats["concurrency"]["peak_inflight"], 3)

    def test_execution_requires_both_gateway_and_spend_consent(self):
        for options, expected in ((["--allow-paid"], "--base-url"),
                                  (["--base-url", "https://gateway.invalid/v1"], "--allow-paid")):
            with self.subTest(options=options), patch.dict("os.environ", {}, clear=True), \
                 patch("sys.argv", ["swarmorg-run", "--pilot", "check", "--execute", *options]), \
                 patch("sys.stderr", new_callable=io.StringIO) as err, \
                 patch("swarmorg.run.resolve_api_key") as key, self.assertRaises(SystemExit):
                main()
            self.assertIn(expected, err.getvalue())
            key.assert_not_called()

    def test_gateway_credential_precedence(self):
        base = "https://gateway.invalid/v1"
        key_file = self.root / "gateway.key"
        key_file.write_text("fixture-file")
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "OPENAI_API_KEY"):
                resolve_api_key(api_base=base)
            self.assertEqual(resolve_api_key(api_base="http://localhost/v1"), "not-required")
            with patch.dict("os.environ", OPENAI_API_KEY="fixture-env"):
                self.assertEqual(resolve_api_key(api_base=base), "fixture-env")
                self.assertEqual(resolve_api_key(key_file, api_base=base), "fixture-file")
                with patch.dict("os.environ", OPENAI_API_KEY_FILE=str(key_file)):
                    self.assertEqual(resolve_api_key(api_base=base), "fixture-file")

    def test_one_gateway_for_all_families_with_explicit_deployment_mapping(self):
        base = "https://gateway.invalid/v1"
        roster = load_config()["models"]
        result = {"total": 22, "completed": 22, "stop": "", "usage": {}, "runs": []}
        mapping = self.root / "map.json"
        mapping.write_text('{"neon":"gateway/neon-deployment"}')
        args = ["swarmorg-run", "--pilot", "check", "--model-map", str(mapping), "--execute", "--allow-paid"]
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fixture-gateway", "OPENAI_BASE_URL": base}, clear=True), \
             patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO) as stdout, \
             patch("swarmorg.run.execute_matrix", return_value=result) as run:
            self.assertEqual(main(), 0)
        self.assertNotIn("fixture-gateway", stdout.getvalue())
        params = run.await_args.kwargs
        self.assertEqual(params["api_key"], "fixture-gateway")
        self.assertEqual(params["cfg"]["api_base"], base)
        self.assertEqual(params["out_root"], Path("../swarmorg-pilot-n64-n128-t50").resolve())
        self.assertEqual(Counter(row["population"] for row in params["rows"]), {64: 11, 128: 11})
        selected = {row["alias"]: row["model_cfg"] for row in params["rows"]}
        self.assertEqual(selected.keys(), roster.keys())
        self.assertEqual(selected["neon"]["model_id"], "gateway/neon-deployment")
        self.assertEqual(selected["neon"]["catalog_id"], "google/gemini-4-neon")

    def test_filters_do_not_add_models_or_collapse_distinct_deployments(self):
        cfg = load_config()
        self.assertEqual(select_models(cfg, ["neon"]), select_models(cfg, ["google/gemini-4-neon"]))
        with self.assertRaises(ValueError):
            select_models(cfg, ["other/chat"])
        for mapping in ({"unknown": "other/chat"}, {"neon": ""}, {"neon": "google/gemini-4-hydrogen"},
                        {"neon": "gemini-4-hydrogen"}, {"neon": "gateway/hydrogen"},
                        {"neon": "anthropic/unlisted"}, {"neon": "openai/unlisted"}, {"neon": "Qwen/unlisted"},
                        {"neon": "x-ai/grok"}, {"neon": "gateway/Qwen3"}, {"neon": "gpt-unlisted"},
                        {"neon": "gateway/a", "haiku": "gateway/A"}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                select_models({**cfg, "model_map": mapping})

    def test_duplicate_config_or_model_map_keys_fail_before_launch(self):
        for flag, content in (("--model-map", '{"neon":"a","neon":"b"}'),
                              ("--config", '{"gateway_limits":{"max_inflight":1,"max_inflight":512}}')):
            with self.subTest(flag=flag):
                source = self.root / "options.json"
                source.write_text(content)
                args = ["swarmorg-run", flag, str(source), "--execute", "--allow-paid"]
                with patch("sys.argv", args), patch("sys.stderr", new_callable=io.StringIO) as errors, \
                        patch("swarmorg.run.execute_matrix") as execute, self.assertRaises(SystemExit):
                    main()
                self.assertIn("Duplicate JSON field", errors.getvalue())
                execute.assert_not_called()

    async def test_mapping_changes_request_but_not_accepted_response_ids(self):
        cfg = load_config()
        cfg.update(api_base=self.cfg["api_base"], model_map={"neon": "gateway/deployment-42"})
        model, = select_models(cfg, ["neon"])
        rows = build_suite_plan(cfg=cfg, models=[model], populations=[16], tasks=["open-cap-set"], repeats=1)
        for i, reported in enumerate(("google/gemini-4-neon", "gemini-4-neon")):
            args = dict(rows=rows, cfg=cfg, api_key="fixture", allow_paid=True, out_root=self.root / str(i))
            with self.subTest(reported=reported), patch.object(
                ChatClient, "chat_completion", return_value=answer(model=reported)
            ) as send:
                result = await execute_matrix(**args)
                self.assertEqual(result["completed"], 1)
                self.assertEqual({call.args[0]["model"] for call in send.await_args_list}, {"gateway/deployment-42"})
                archive = Path(result["runs"][0]["path"])
                row = analyze_cohort(archive)
                self.assertEqual(row["model_identity"], "matched")
                self.assertEqual(row["served_models"], {reported: 16})
                self.assertEqual((await execute_matrix(**args))["runs"][0]["status"], "skipped_archived")
                self.assertEqual(send.await_count, 16)

    async def test_misrouted_or_missing_model_stops_matrix_before_tool_dispatch(self):
        self.cfg["model_map"] = {"mock": "gateway/opaque"}
        self.cfg["scheduler"]["cohort_concurrency"] = 1
        self.model = select_models(self.cfg)[0]
        rows = self.plan(tasks=["open-cap-set", "open-heilbronn-triangle"])
        call = answer(command="untrusted")["choices"][0]["message"]["tool_calls"]
        for i, reported in enumerate((None, "", "other", "gateway/opaque", "mock-extra", ["other", "mock"])):
            if isinstance(reported, list):
                chunks = [{"model": reported[0], "choices": [{"delta": {"tool_calls": call}}]},
                          {"model": reported[1], "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                           "usage": {"total_tokens": 15}}]
                response = httpx.Response(200, headers={"content-type": "text/event-stream"},
                                          content="".join(f"data: {json.dumps(c)}\n\n" for c in chunks))
            else:
                data = answer(command="untrusted", model=reported)
                if reported is None:
                    del data["model"]
                response = httpx.Response(200, json=data)
            out = self.root / str(i)
            with self.subTest(reported=reported), patch.object(httpx.AsyncClient, "send", return_value=response) as send:
                index = await execute_matrix(rows=rows, cfg=self.cfg, api_key="fixture", out_root=out, allow_paid=True)
                send.assert_awaited_once()
                self.assertEqual(index["completed"], 0)
                self.assertIn("Model identity error", index["stop"])
                self.assertEqual([r["status"] for r in index["runs"]], ["incomplete", "not_started"])
                self.assertEqual(index["runs"][0]["summary"]["reason"], "model_identity_error")
                self.assertEqual(index["usage"]["mock"]["tokens"], 15)
                self.assertFalse(list(out.rglob("*.archive.json")))
                self.sandbox.exec_command.assert_not_awaited()

    async def test_model_identity_reason_survives_peer_cancellation_during_cleanup(self):
        async def cleanup(actor):
            # Real Docker cleanup yields: a queued peer can raise FatalProviderError first.
            await asyncio.Event().wait()

        self.sandbox.kill_actor.side_effect = cleanup
        rows = self.plan(tasks=["open-cap-set"])
        response = httpx.Response(200, json=answer(model="unexpected"))
        with patch.object(httpx.AsyncClient, "send", return_value=response) as send:
            result = await asyncio.wait_for(execute_matrix(rows=rows, cfg=self.cfg, api_key="fixture",
                                                           out_root=self.root), timeout=3)
        send.assert_awaited_once()
        self.sandbox.kill_actor.assert_awaited_once()
        self.assertEqual(result["runs"][0]["summary"]["reason"], "model_identity_error")

    async def test_resume_checks_model_evidence_before_reuse(self):
        rows = self.plan(tasks=["open-cap-set"])
        self.cfg["archiving"]["enabled"] = False
        with patch.object(ChatClient, "chat_completion", return_value=answer()):
            index = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        source = Path(index["runs"][0]["path"])
        summary = source / "summary.json"
        original = json.loads(summary.read_bytes())
        for reported in ({"mock": 15}, {"mock": 15, "wrong": 1}, {}, {"wrong": 16}):
            summary.write_text(json.dumps({**original, "served_models": reported}))
            with self.subTest(reported=reported), self.assertRaisesRegex(ValueError, "Expected mock"):
                list(_preflight(rows, self.cfg, self.root))
        manifest = archive_cohort(source, source.parent)
        arc = source.parent / manifest["archive"]
        self.assertFalse(analyze_cohort(arc)["complete"])
        self.assertEqual(analyze_cohort(arc)["model_identity"], "unverified")
        with self.assertRaisesRegex(ValueError, "Cannot verify model"):
            list(_preflight(rows, self.cfg, self.root))
        del manifest["model_report"]
        source.with_name(source.name + ".archive.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Cannot verify model"):
            list(_preflight(rows, self.cfg, self.root))

    async def test_changed_id_after_a_valid_turn_prevents_new_tools_and_sealing(self):
        self.cfg["models"]["mock"]["model_id"] = "provider/study"
        self.model = select_models(self.cfg)[0]
        self.sandbox.exec_command.return_value = {"exit_code": 0}

        async def reply(req):
            if len(req["messages"]) == 1:
                return answer(command="first", model="provider/study")
            return answer(command="second", model="study")

        result = await self.run_one(reply)
        self.assertFalse(result["complete"])
        self.assertEqual(result["reason"], "model_identity_error")
        self.assertIn("study", result["served_models"])
        self.assertTrue(self.sandbox.exec_command.await_count)
        self.assertEqual({call.args[1] for call in self.sandbox.exec_command.await_args_list}, {"first"})

    def test_pacing_overrides_preserve_catalog_and_reject_retired_settings(self):
        path = self.root / "config.json"
        path.write_text('{"models":{"neon":{"rpm_limit":120,"max_inflight":16}}}')
        models = select_models(load_config(path))
        self.assertEqual(len(models), 11)
        self.assertEqual(next(m["rpm_limit"] for m in models if m["alias"] == "neon"), 120)
        for override in ({"models": {"other": {}}}, {"models": {"neon": {"model_id": "other"}}},
                         {"models": {"haiku": {"free_oss": True}}}, {"oss_only": False},
                         {"default_models": ["haiku"]}, {"focused": {"populations": [1]}},
                         {"pilot": {"populations": [128], "tasks": ["open-heilbronn-triangle", "open-cap-set"]}}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                path.write_text(json.dumps(override))
                load_config(path)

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
        rows = self.plan(tasks=["open-heilbronn-triangle"], repeats=2)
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
        src = self.root / "mock/n16" / rows[0]["cohort_id"]
        self.assertEqual(json.loads((src / "summary.json").read_text())["reason"], "cancelled")
        self.assertTrue((src / "transcripts/Research01.json.gz").is_file())

    async def test_automatic_startup_retry_keeps_partial_but_does_not_retry_unknown_errors(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"])
        self.sandbox.start.side_effect = [TimeoutError("transient startup failure"), {}]
        with patch.object(RunBudget, "_wait", new_callable=AsyncMock) as wait, \
                patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(post.await_count, 16)
        wait.assert_awaited_once()
        first = self.root / "mock/n16" / rows[0]["cohort_id"]
        self.assertFalse((first / "registration.json").exists())
        self.assertIn("transient startup failure", (first / "summary.json").read_text())
        self.assertTrue(result["runs"][0]["path"].endswith("-attempt-02.tar.gz"))

        self.sandbox.start.side_effect = None
        with patch.object(RunBudget, "_wait", new_callable=AsyncMock) as wait, \
                patch.object(ChatClient, "chat_completion", side_effect=RuntimeError("transport exhausted")):
            result = await execute_matrix(rows=self.plan(tasks=["open-cap-set"]), cfg=self.cfg,
                                          api_key="mock", out_root=self.root)
        self.assertEqual(result["runs"][0]["status"], "incomplete")
        wait.assert_not_called()
        self.assertEqual(self.sandbox.start.call_count, 3)

    async def test_transient_gateway_exhaustion_schedules_fresh_attempt_then_reuses_seal(self):
        self.cfg.update(max_retries=2, max_attempts=2)
        rows = self.plan(tasks=["open-cap-set"])
        args = dict(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        failures = 0

        async def send(request, **kwargs):
            nonlocal failures
            if "Research01," in json.loads(request.content)["messages"][0]["content"] and failures < 2:
                failures += 1
                return httpx.Response(502, headers={"Retry-After": "21"})
            return httpx.Response(200, json=answer())

        with patch.object(httpx.AsyncClient, "send", side_effect=send) as wire, \
             patch("swarmorg.client.random.uniform", return_value=0), \
             patch.object(RunBudget, "_wait", new_callable=AsyncMock) as wait:
            result = await execute_matrix(**args)
            self.assertEqual([call.args[0] for call in wait.await_args_list], [21, 21])
            self.assertEqual(result["usage"]["mock"]["requests"], wire.await_count)
            self.assertEqual(result["usage"]["mock"]["retries"], 1)
            self.assertEqual(result["completed"], 1)
            self.assertEqual(len(result["runs"]), 1)
            self.assertTrue(result["runs"][0]["path"].endswith("-attempt-02.tar.gz"))
            retry, = result["retry_history"]
            self.assertEqual((retry["reason"], retry["attempt"]), ("transient_error", 1))
            first = Path(retry["path"])
            original = (first / "summary.json").read_bytes()
            self.assertFalse(json.loads(original)["complete"])
            self.assertTrue((first / "transcripts/Research01.json.gz").is_file())
            wire.reset_mock()
            resumed = await execute_matrix(**args)
            wire.assert_not_awaited()
            self.assertEqual(resumed["runs"][0]["status"], "skipped_archived")
            self.assertEqual((first / "summary.json").read_bytes(), original)

    async def test_rpc_timeout_retries_are_bounded_and_leave_all_attempts(self):
        self.sandbox.exec_command.side_effect = TimeoutError()
        rows = self.plan(tasks=["open-cap-set"])
        with patch.object(ChatClient, "chat_completion", return_value=answer(command="work")), \
             patch.object(RunBudget, "_wait", new_callable=AsyncMock) as wait:
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual([c.args[0] for c in wait.await_args_list], [15, 30])
        self.assertEqual(result["completed"], 0)
        self.assertEqual(len(result["retry_history"]), 2)
        self.assertEqual(result["runs"][0]["status"], "incomplete")
        self.assertTrue(result["runs"][0]["path"].endswith("-attempt-03"))
        self.assertEqual(len(list(self.root.rglob("registration.json"))), 3)
        self.assertFalse(list(self.root.rglob("*.archive.json")))

    async def test_no_automatic_replay_on_rejection_spend_stop_or_export_failure(self):
        for i, (code, payload, expected) in enumerate((
            (400, {"error": {"message": "Unsupported schema field content_filter"}}, "request_rejected"),
            (429, {"error": {"code": "insufficient_quota"}}, "provider_rejected"),
            (502, {"usage": {"total_tokens": 100}}, "provider_rejected"),
            (502, {}, "export_error"),
        )):
            with self.subTest(expected=expected), \
                 patch.object(httpx.AsyncClient, "send", return_value=httpx.Response(code, json=payload)):
                self.cfg.update(max_retries=1, max_run_tokens=100)
                if expected == "export_error":
                    self.sandbox.export_final.side_effect = OSError("storage full")
                result = await execute_matrix(rows=self.plan(tasks=["open-cap-set"]), cfg=self.cfg,
                                              api_key="mock", out_root=self.root / str(i))
                self.assertEqual(result["runs"][0]["summary"]["reason"], expected)
                self.assertEqual(result["retry_history"], [])
                # A shared cooldown may pause siblings even with no retry.
                self.assertEqual(result["usage"]["mock"]["retries"], 0)
                self.assertFalse(list((self.root / str(i)).rglob("*-attempt-*")))

    async def test_cooling_model_yields_capacity_and_does_not_end_the_queue_early(self):
        self.cfg["scheduler"].update(max_concurrent_agents=128, max_agents_per_model=128)
        self.cfg["archiving"]["enabled"] = False
        self.cfg["models"] = {name: {"model_id": name, "free_oss": True} for name in ("a", "b")}
        rows = [r for r in build_suite_plan(cfg=self.cfg, models=select_models(self.cfg), repeats=2,
                                            tasks=["open-cap-set"])
                if (r["alias"], r["population"], r["repeat"]) in {("a", 128, 1), ("a", 128, 2), ("b", 16, 1)}]
        starts, cooling = [], []

        async def cohort(*, client, **kwargs):
            starts.append(client.model_id)
            if len(starts) == 1:
                client.pacing.overload(0, 60)
                cooling.append(client.pacing)
            return {"complete": True}

        async def resume(budget, delay):
            self.assertEqual(starts, ["a", "b"])
            cooling[0].cooldown = 0

        with patch("swarmorg.run.run_cohort", side_effect=cohort), patch.object(RunBudget, "_wait", resume):
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(starts, ["a", "b", "a"])
        self.assertEqual(result["completed"], 3)

    async def test_exhausted_request_windows_delay_the_next_sandbox(self):
        self.cfg["archiving"]["enabled"] = False
        self.cfg["scheduler"]["cohort_concurrency"] = 1
        self.cfg["models"]["mock"]["rpm_limit"] = 1
        self.cfg["gateway_limits"]["tpm_limit"] = 100
        rows = self.plan(tasks=["open-cap-set"], repeats=2)
        starts = []

        async def cohort(*, client, **kwargs):
            starts.append(clock.monotonic())
            client.pacing.start(100)
            client.pacing.finish(100)
            client.gateway.record(100)
            return {"complete": True}

        async def advance(budget, delay):
            self.assertEqual(starts, [10])
            clock.monotonic.return_value += 60

        with patch("swarmorg.client.time") as clock, patch("swarmorg.run.run_cohort", side_effect=cohort), \
                patch.object(RunBudget, "_wait", advance):
            clock.monotonic.return_value = 10
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(starts, [10, 70])
        self.assertEqual(result["completed"], 2)

    async def test_sealing_recovery_without_inference_or_overwriting_attempts(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"])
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
            self.assertEqual(post.await_count, 16)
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
        cfg["models"] = {name: {"model_id": name, "free_oss": True} for name in ("a", "b")}
        cfg["scheduler"].update(max_agents_per_model=128, max_concurrent_agents=192, cohort_concurrency=2)
        cfg["archiving"]["enabled"] = False
        rows = build_suite_plan(cfg=cfg, models=select_models(cfg), repeats=2,
                                tasks=["open-cap-set", "open-extremal-girth5", "open-heilbronn-triangle"])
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
            self.assertLessEqual(sum(active), 128)
            await asyncio.sleep(0)
            active.remove(population)
            return {"complete": True}

        with patch("swarmorg.run.run_cohort", side_effect=run), patch("sys.stdout", new_callable=io.StringIO):
            result = await execute_matrix(rows=rows, cfg=cfg, api_key="mock", out_root=self.root)
        self.assertEqual(result["completed"], len(rows))
        self.assertEqual(peak, 192)
        for alias in seen:
            self.assertEqual(seen[alias], [(r["repeat"], r["population"], r["task"])
                                           for r in rows if r["alias"] == alias])

    async def test_scheduler_packs_mixed_queue_heads_before_smaller_rows(self):
        cfg = self.cfg
        cfg["models"] = {name: {"model_id": name, "free_oss": True} for name in ("a", "b", "c")}
        cfg["scheduler"]["max_concurrent_agents"] = 192
        cfg["archiving"]["enabled"] = False
        rows = [r for r in build_suite_plan(cfg=cfg, models=select_models(cfg), repeats=1, tasks=["open-cap-set"])
                if r["population"] == {"a": 16, "b": 64, "c": 128}[r["alias"]]]
        starts = []

        async def run(*, population, **kwargs):
            starts.append(population)
            await asyncio.sleep(0)
            return {"complete": True}

        with patch("swarmorg.run.run_cohort", side_effect=run):
            index = await execute_matrix(rows=rows, cfg=cfg, api_key="mock", out_root=self.root)
        self.assertEqual(starts, [128, 64, 16])
        self.assertEqual(index["peak_active_agents"], 192)

    async def test_host_admission_packs_whole_swarms_without_overcommitting_memory(self):
        self.memory.return_value = 12 * 1024
        cfg = self.cfg
        cfg["archiving"]["enabled"] = False
        sizes = {"a": 128, "b": 128, "c": 64, "d": 16, "e": 16, "f": 16}
        cfg["models"] = {alias: {"model_id": alias, "free_oss": True} for alias in sizes}
        rows = [r for r in build_suite_plan(cfg=cfg, models=select_models(cfg), repeats=1, tasks=["open-cap-set"])
                if r["population"] == sizes[r["alias"]]]
        active = 0
        starts = []

        async def cohort(*, population, sandbox_budget, **kwargs):
            nonlocal active
            need = {16: 2048, 64: 4096, 128: 8192}[population]
            self.assertEqual(sandbox_budget, 12288)
            active += need
            self.assertLessEqual(active, sandbox_budget)
            starts.append(population)
            await asyncio.sleep(0)
            active -= need
            return {"complete": True}

        with patch("swarmorg.run.run_cohort", side_effect=cohort):
            index = await execute_matrix(rows=rows, cfg=cfg, api_key="mock", out_root=self.root)
        self.assertEqual(starts[:2], [128, 64])
        self.assertCountEqual(starts, sizes.values())
        self.assertEqual(index["completed"], len(rows))
        self.assertEqual(index["sandbox_memory"]["peak_reserved_mb"], 12288)
        self.assertEqual(index["sandbox_memory"]["reserved_mb"], 0)

    async def test_one_oversized_pending_cohort_fails_before_any_dispatch(self):
        self.memory.return_value = 6 * 1024
        rows = self.plan([16, 128], tasks=["open-cap-set"])
        with self.assertRaisesRegex(ValueError, "N=128 needs 8192 MiB"):
            await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.sandbox.start.assert_not_called()
        self.assertFalse((self.root / "index.json").exists())

    async def test_live_index_updates_during_long_running_cohort(self):
        rows = self.plan(tasks=["open-cap-set"])
        self.cfg["scheduler"]["status_interval_seconds"] = 0.02
        published = asyncio.Event()
        write = run._write_json

        def observe(path, data):
            write(path, data)
            if path.name == "index.json" and not published.is_set() and data["gateway_concurrency"]["inflight"]:
                current = json.loads(path.read_bytes())
                self.assertEqual(current["completed"], 0)
                self.assertEqual(current["active_agents"], 16)
                self.assertEqual(current["usage"]["mock"]["requests"], 1)
                self.assertGreater(current["sandbox_memory"]["reserved_mb"], 0)
                published.set()

        async def send(*args, **kwargs):
            await published.wait()
            return httpx.Response(200, json=answer())

        with patch("swarmorg.run._write_json", side_effect=observe), patch.object(httpx.AsyncClient, "send", side_effect=send):
            result = await asyncio.wait_for(execute_matrix(rows=rows, cfg=self.cfg, api_key="mock",
                                                         out_root=self.root), timeout=3)
        self.assertEqual((result["completed"], result["active_agents"]), (1, 0))
        self.assertEqual(result["gateway_concurrency"]["inflight"], 0)

    async def test_archive_work_does_not_hold_the_only_swarm_slot(self):
        self.cfg["scheduler"]["max_concurrent_agents"] = 16
        self.cfg["archiving"]["concurrency"] = 1
        rows = self.plan(tasks=["open-cap-set"], repeats=2)
        first_started, second_started = threading.Event(), threading.Event()
        events = []

        async def run(*, repeat, **kwargs):
            if repeat == 2:
                self.assertTrue(await asyncio.to_thread(first_started.wait, 2))
                second_started.set()
            return {"complete": True}

        def compress(src, dest, **kwargs):
            events.append(("start", src.name))
            if src.name == rows[0]["cohort_id"]:
                first_started.set()
                self.assertTrue(second_started.wait(2))
            events.append(("finish", src.name))
            return {"archive": src.name + ".tar.gz", "archive_bytes": 1}

        with patch("swarmorg.run.run_cohort", side_effect=run), patch("swarmorg.run.archive_cohort", side_effect=compress):
            index = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(index["completed"], 2)
        self.assertEqual(index["peak_active_agents"], 16)
        self.assertEqual(events, [(op, r["cohort_id"]) for r in rows for op in ("start", "finish")])

    async def test_length_and_context_limits_stop_only_that_actor_and_keep_cohort_complete(self):
        self.cfg["models"]["mock"]["model_id"] = "gateway/served-v1"
        self.model = select_models(self.cfg)[0]

        async def reply(req):
            if "Research01," in req["messages"][0]["content"]:
                return {**answer(command="echo truncated", reason="length"), "model": "gateway/served-v1"}
            if "Research02," in req["messages"][0]["content"]:
                raise ContextLengthError("context_length_exceeded")
            return {**answer(), "model": "gateway/served-v1"}

        summary = await self.run_one(reply, population=3)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["reason"], "all_finished")
        self.assertEqual(summary["finished"], {
            "Research01": "length", "Research02": "context_limit", "Research03": "final_answer",
        })
        self.assertEqual(summary["served_models"], {"gateway/served-v1": 2})
        self.sandbox.exec_command.assert_not_awaited()  # Truncated tool calls are never executed.

    async def test_whole_n128_rejected_is_not_sealed_and_only_explicit_resume_retries(self):
        rows = self.plan([128], tasks=["open-cap-set"])
        args = dict(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        reject = httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})
        with patch.object(httpx.AsyncClient, "send", return_value=reject) as send:
            index = await execute_matrix(**args)
        self.assertEqual(send.await_count, 128)
        self.assertEqual(index["completed"], 0)
        job, = index["runs"]
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(job["summary"]["reason"], "all_participants_limited")
        self.assertEqual(Counter(job["summary"]["finished"].values()), {"context_limit": 128})
        src = Path(job["path"])
        original = (src / "summary.json").read_bytes()
        self.assertTrue((src / JOURNAL).is_file())
        self.assertFalse(list(self.root.rglob("*.archive.json")))
        self.assertEqual(next(_preflight(rows, self.cfg, self.root))[0], "pending")
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            resumed = await execute_matrix(**args)
            self.assertTrue(resumed["runs"][0]["path"].endswith("-attempt-02.tar.gz"))
            self.assertEqual((await execute_matrix(**args))["runs"][0]["status"], "skipped_archived")
        self.assertEqual(post.await_count, 128)
        self.assertEqual((src / "summary.json").read_bytes(), original)

    async def test_all_truncated_or_filtered_outputs_are_not_successes(self):
        chat = AsyncMock(side_effect=[answer(command="incomplete", reason="length"),
                                     answer(reason="content_filter")])
        summary = await self.run_one(chat)
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["reason"], "all_participants_limited")
        self.sandbox.exec_command.assert_not_awaited()

    async def test_single_actor_content_filter_error_stops_only_that_actor_and_metadata_packs_first(self):
        from swarmorg.client import ContentFilterError
        import tarfile

        async def reply(req):
            if "Research01," in req["messages"][0]["content"]:
                raise ContentFilterError("Request blocked.")
            return answer()

        summary = await self.run_one(reply, population=3)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["finished"], {
            "Research01": "content_filter", "Research02": "final_answer", "Research03": "final_answer",
        })
        src = next(self.root.rglob("summary.json")).parent
        manifest = archive_cohort(src, self.root / "packed", remove_source=False, require_complete=True)
        with tarfile.open(self.root / "packed" / manifest["archive"], "r:gz") as tf:
            names = [m.name.lstrip("./") for m in tf.getmembers()]
        self.assertEqual(names[:5], ["registration.json", "summary.json", "final_state.json.gz", "comms.json.gz", JOURNAL])

    def test_all_limited_false_completion_never_reused_or_silently_replayed(self):
        row = self.plan(tasks=["open-cap-set"])[0]
        src = self.root / "mock/n16" / row["cohort_id"]
        src.mkdir(parents=True)
        (src / "registration.json").write_text(json.dumps({"schema": PROTOCOL, "matrix_sha256": _matrix_digest(self.cfg)}))
        (src / "summary.json").write_text(json.dumps({
            "complete": True, "reason": "all_finished", "finished": {"a": "length", "b": "context_limit"},
        }))
        with self.assertRaisesRegex(ValueError, "All participants were limited"):
            list(_preflight([row], self.cfg, self.root))
        manifest = archive_cohort(src, src.parent)
        self.assertFalse(manifest.pop("cohort_complete"))
        sidecar = src.with_name(src.name + ".archive.json")
        sidecar.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "no completed cohort"):
            list(_preflight([row], self.cfg, self.root))

    async def test_unpaired_archive_recovery_and_manifest_link_rollback(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"])
        src = self.root / "direct_src"
        src.mkdir()
        (src / "summary.json").write_text('{"complete": true}')
        real_link = os.link
        calls = 0

        def fail_second_link(a, b):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("ENOSPC on manifest")
            return real_link(a, b)

        with patch("swarmorg.run.os.link", side_effect=fail_second_link):
            with self.assertRaisesRegex(OSError, "ENOSPC"):
                archive_cohort(src, self.root / "direct_dest")
        self.assertFalse((self.root / "direct_dest/direct_src.tar.gz").exists())
        self.assertFalse((self.root / "direct_dest/direct_src.archive.json").exists())

        # Simulate a hard kill leaving an unpaired .tar.gz alongside a complete cohort directory.
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            self.cfg["archiving"]["enabled"] = False
            first = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(first["completed"], 1)
            cid = rows[0]["cohort_id"]
            orphan = self.root / "mock/n16" / f"{cid}.tar.gz"
            orphan.write_bytes(b"unpaired-orphan")
            self.cfg["archiving"]["enabled"] = True
            recovered = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(recovered["completed"], 1)
            self.assertEqual(recovered["runs"][0]["status"], "archived")
            self.assertTrue(recovered["runs"][0]["path"].endswith("-attempt-02.tar.gz"))
            self.assertEqual(orphan.read_bytes(), b"unpaired-orphan")
            skipped = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(skipped["runs"][0]["status"], "skipped_archived")
            self.assertEqual(post.await_count, 16)

    async def test_scratch_dir_change_recovers_completed_runs_and_blocks_missing_unarchived_scratch(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg["archiving"]["scratch_dir"] = str(scratch)
        rows = self.plan(tasks=["open-heilbronn-triangle"])
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            with patch("swarmorg.run.archive_cohort", side_effect=OSError("disk full")):
                failed = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(failed["runs"][0]["status"], "archive_error")
            # Switching back to scratch_dir=None must still find and seal the completed scratch run.
            self.cfg["archiving"]["scratch_dir"] = None
            sealed = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(sealed["runs"][0]["status"], "archived")
            self.assertEqual(post.await_count, 16)

        # If an unarchived completed run's scratch directory disappeared, fail closed instead of re-running.
        out2 = Path(self.enterContext(tempfile.TemporaryDirectory()))
        missing_scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg2 = {**self.cfg, "archiving": {**self.cfg["archiving"], "scratch_dir": str(missing_scratch)}}
        rows2 = build_suite_plan(models=[self.model], tasks=["open-cap-set"], populations=[16], cfg=cfg2, repeats=1)
        with patch.object(ChatClient, "chat_completion", return_value=answer()):
            with patch("swarmorg.run.archive_cohort", side_effect=OSError("disk full")):
                await execute_matrix(rows=rows2, cfg=cfg2, api_key="mock", out_root=out2)
        shutil.rmtree(missing_scratch)
        cfg2["archiving"]["scratch_dir"] = None
        with self.assertRaisesRegex(ValueError, "missing unarchived cohort"):
            list(_preflight(rows2, cfg2, out2))
        # The mount path may exist again without the results it used to contain.
        old_root = Path(json.loads((out2 / "index.json").read_bytes())["scratch_roots"][0])
        old_root.mkdir(parents=True)
        with patch.object(ChatClient, "chat_completion") as post, self.assertRaisesRegex(ValueError, "missing unarchived cohort"):
            await execute_matrix(rows=rows2, cfg=cfg2, api_key="mock", out_root=out2)
        post.assert_not_awaited()

    async def test_lost_archive_or_manifest_never_dispatches_even_with_fresh_rows_first(self):
        rows = self.plan(tasks=["open-cap-set", "open-heilbronn-triangle"])
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            index = await execute_matrix(rows=rows[1:], cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(post.await_count, 16)
        arc = Path(index["runs"][0]["path"])
        man = arc.with_name(arc.name.removesuffix(".tar.gz") + ".archive.json")
        backup = {f: f.read_bytes() for f in (arc, man)}
        self.sandbox.start.reset_mock()
        with patch.object(ChatClient, "chat_completion") as post:
            for missing in ((man,), (arc,), (arc, man)):
                with self.subTest(missing=missing):
                    for path in missing:
                        path.unlink()
                    with self.assertRaisesRegex(ValueError, "Unpaired archive|Missing archive"):
                        list(_preflight(rows, self.cfg, self.root))
                    with self.assertRaisesRegex(ValueError, "Unpaired archive|Missing archive"):
                        await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
                    for path in missing:
                        path.write_bytes(backup[path])
            recovered = await execute_matrix(rows=rows[1:], cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual(recovered["runs"][0]["status"], "skipped_archived")
        self.sandbox.start.assert_not_called()
        post.assert_not_awaited()

    async def test_historical_subset_receipt_blocks_replay_after_both_files_disappear(self):
        rows = self.plan(tasks=["open-cap-set", "open-heilbronn-triangle"])
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            first = await execute_matrix(rows=rows[:1], cfg=self.cfg, api_key="mock", out_root=self.root)
            await execute_matrix(rows=rows[1:], cfg=self.cfg, api_key="mock", out_root=self.root)
            arc = Path(first["runs"][0]["path"])
            arc.unlink()
            arc.with_name(arc.name.removesuffix(".tar.gz") + ".archive.json").unlink()
            with self.assertRaisesRegex(ValueError, "Missing archive"):
                await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(post.await_count, 32)

    async def test_crash_receipts_are_written_before_inference_and_before_sealing(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg["archiving"]["scratch_dir"] = str(scratch)
        rows = self.plan(tasks=["open-cap-set"])
        cid = rows[0]["cohort_id"]
        snapshots = {}

        def remember(phase):
            snapshot = (self.root / "index.json").read_bytes()
            entry = json.loads(snapshot)["in_progress"][cid]
            self.assertEqual(entry["status"], phase)
            self.assertTrue(Path(entry["path"]).is_relative_to(scratch))
            snapshots[phase] = snapshot

        async def infer(req):
            remember("running")
            return answer()

        def seal(*args, **kwargs):
            remember("pending_archive")
            raise OSError("unavailable")

        with patch.object(ChatClient, "chat_completion", side_effect=infer), patch("swarmorg.run.archive_cohort", seal):
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(result["in_progress"], {})
        self.assertEqual(set(snapshots), {"running", "pending_archive"})
        src = Path(result["runs"][0]["path"])
        shutil.rmtree(src)
        src.mkdir()
        # A hard stop leaves only the preceding index, not the final per-row status.
        for phase, snapshot in snapshots.items():
            (self.root / "index.json").write_bytes(snapshot)
            with self.subTest(phase=phase), self.assertRaisesRegex(ValueError, "Missing"):
                list(_preflight(rows, self.cfg, self.root))
        (self.root / "index.json").unlink()
        scope = Path(result["scratch_roots"][0])
        self.assertTrue(scope.is_relative_to(scratch))
        scope.rename(scratch / "detached")
        with self.assertRaisesRegex(ValueError, "Recorded scratch"):
            list(_preflight(rows, self.cfg, self.root))

    async def test_reseal_requires_all_evidence_and_orphan_manifest_does_not_break_scoring(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"])
        self.cfg["archiving"]["remove_source"] = False
        args = dict(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            initial = await execute_matrix(**args)
            arc = Path(initial["runs"][0]["path"])
            src = arc.parent / rows[0]["cohort_id"]
            orphan = arc.with_name(src.name + ".archive.json")
            original = orphan.read_bytes()
            arc.unlink()
            for f in (src / JOURNAL, src / "transcripts/Research01.json.gz", src / "final_state.json.gz"):
                content = f.read_bytes()
                f.unlink()
                with self.assertRaisesRegex(ValueError, "Missing evidence"):
                    await execute_matrix(**args)
                f.write_bytes(content)
            repaired = await execute_matrix(**args, analyze=True)
            self.assertEqual(repaired["completed"], 1)
            self.assertTrue(repaired["runs"][0]["path"].endswith("-attempt-02.tar.gz"))
            self.assertEqual(orphan.read_bytes(), original)
            self.assertEqual((await execute_matrix(**args))["runs"][0]["status"], "skipped_archived")
        self.assertEqual(post.await_count, 16)
        out = self.root / "rescored.json"
        with patch("sys.argv", ["swarmorg-analyze", str(self.root), "--score", "--json-out", str(out)]), \
                patch("sys.stdout", new_callable=io.StringIO):
            analyze()
        self.assertEqual(len(json.loads(out.read_bytes())), 1)

    async def test_partial_resume_inventories_and_hashes_existing_seals_only_once(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"], repeats=2)
        self.sandbox.start.return_value = {"image_id": "sha256:fixture"}
        args = dict(cfg=self.cfg, api_key="mock", out_root=self.root)
        with patch("swarmorg.run.SwarmOrgSandbox.resolve_image", return_value="sha256:fixture") as resolve, \
             patch.object(ChatClient, "chat_completion", return_value=answer()) as send:
            initial = await execute_matrix(rows=rows[:1], **args)
            existing = Path(initial["runs"][0]["path"])
            with patch.object(run.evidence, "inventory", wraps=run.evidence.inventory) as scan, \
                 patch.object(run.evidence, "file_sha256", wraps=run.evidence.file_sha256) as digest:
                result = await execute_matrix(rows=rows, **args)
            self.assertEqual(result["completed"], 2)
            scan.assert_called_once()
            self.assertEqual(sum(call.args[0] == existing for call in digest.call_args_list), 1)
            resolve.reset_mock()
            reused = await execute_matrix(rows=rows, **args)
            resolve.assert_not_called()
            self.assertEqual(reused["sandbox_image_id"], "sha256:fixture")
            self.assertEqual(send.await_count, 32)

    async def test_duplicate_seals_block_resume_and_both_analysis_paths(self):
        self.cfg["archiving"]["remove_source"] = False
        rows = self.plan(tasks=["open-heilbronn-triangle"])
        args = dict(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            result = await execute_matrix(**args)
            folder = Path(result["runs"][0]["path"]).parent
            cid = rows[0]["cohort_id"]
            archive_cohort(folder / cid, folder, archive_name=f"{cid}-attempt-02", remove_source=False)
            with self.assertRaisesRegex(ValueError, "Multiple sealed attempts"):
                await execute_matrix(**args)
            self.assertEqual(post.await_count, 16)
        with self.assertRaisesRegex(ValueError, "Multiple sealed attempts"):
            run._analyze_archives(self.root)
        with self.assertRaisesRegex(ValueError, "Multiple sealed attempts"):
            run.evidence.archive_targets(self.root)

    async def test_sandbox_image_digest_change_blocks_resume(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"], repeats=2)
        with patch("swarmorg.run.SwarmOrgSandbox.resolve_image", return_value="sha256:image-v1"):
            self.sandbox.start.return_value = {"image_id": "sha256:image-v1"}
            with patch.object(ChatClient, "chat_completion", return_value=answer()):
                res = await execute_matrix(rows=rows[:1], cfg=self.cfg, api_key="mock", out_root=self.root)
        self.assertEqual(res["runs"][0]["status"], "archived")
        with patch("swarmorg.run.SwarmOrgSandbox.resolve_image", return_value="sha256:image-v2"):
            with self.assertRaisesRegex(ValueError, "Sandbox image changed"):
                await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)

    async def test_startup_retry_releases_slots_during_backoff_and_seal_burst_does_not_stall(self):
        cfg = self.cfg
        cfg["models"] = {name: {"model_id": name, "free_oss": True} for name in ("a", "b")}
        cfg["scheduler"].update(max_concurrent_agents=128, max_agents_per_model=128, cohort_concurrency=1)
        cfg["archiving"]["enabled"] = False
        rows = build_suite_plan(cfg=cfg, models=select_models(cfg), tasks=["open-cap-set"], populations=[128], repeats=1)
        backoff_entered, b_ran = asyncio.Event(), asyncio.Event()
        attempts_a = 0

        async def run(*, model_cfg, **kwargs):
            nonlocal attempts_a
            if model_cfg["alias"] == "a":
                attempts_a += 1
                if attempts_a == 1:
                    raise TimeoutError("docker start flake")
                return {"complete": True}
            await asyncio.wait_for(backoff_entered.wait(), 2)
            b_ran.set()
            return {"complete": True}

        async def wait(self_budget, delay):
            backoff_entered.set()
            await asyncio.wait_for(b_ran.wait(), 2)

        with patch("swarmorg.run.run_cohort", side_effect=run), patch.object(RunBudget, "_wait", wait):
            index = await asyncio.wait_for(execute_matrix(rows=rows, cfg=cfg, api_key="mock", out_root=self.root), timeout=3)
        self.assertEqual(index["completed"], 2)
        self.assertTrue(b_ran.is_set())

        # Four completed runs queued behind two slow seals must not block the fifth cohort.
        out2 = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg2 = load_config()
        cfg2["api_base"] = "http://localhost/v1"
        cfg2["models"] = {f"m{i}": {"model_id": f"m{i}", "free_oss": True} for i in range(6)}
        cfg2["scheduler"].update(max_concurrent_agents=96, max_agents_per_model=96, cohort_concurrency=2)
        cfg2["archiving"].update(enabled=True, concurrency=2)
        rows2 = build_suite_plan(cfg=cfg2, models=select_models(cfg2), tasks=["open-cap-set"], populations=[16], repeats=1)
        release_seals = threading.Event()
        started_runs = []

        async def fast_run(*, model_cfg, **kwargs):
            started_runs.append(model_cfg["alias"])
            if len(started_runs) == 6:
                release_seals.set()
            return {"complete": True}

        def slow_seal(src, dest, **kwargs):
            release_seals.wait(3)
            return {"archive": src.name + ".tar.gz", "archive_bytes": 1}

        with patch("swarmorg.run.run_cohort", side_effect=fast_run), patch("swarmorg.run.archive_cohort", side_effect=slow_seal):
            index2 = await asyncio.wait_for(execute_matrix(rows=rows2, cfg=cfg2, api_key="mock", out_root=out2), timeout=4)
        self.assertEqual(index2["completed"], 6)
        self.assertEqual(len(started_runs), 6)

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

    async def test_early_exit_audit_separates_unread_and_later_messages(self):
        sent, exited = asyncio.Event(), asyncio.Event()

        async def on_exit(actor):
            if actor == "Research01":
                exited.set()

        async def respond(req):
            msgs = req["messages"]
            if "Research01," in msgs[0]["content"]:
                await sent.wait()
                return answer()
            if len(msgs) == 3:
                sent.set()
                await exited.wait()
            elif len(msgs) > 3:
                return answer()
            call = answer(command="fixture")
            call["choices"][0]["message"]["tool_calls"][0]["function"] = {
                "name": "send_message", "arguments": '{"to":"Research01","body":"note"}'}
            return call

        self.sandbox.kill_actor.side_effect = on_exit
        await asyncio.wait_for(self.run_one(respond), timeout=2)
        report = analyze_cohort(self.root / "test", audit_turns=True)
        audit = report["turn_budget"]
        actor = audit["agents"]["Research01"]
        self.assertEqual(audit["early_final_answers"], 2)
        self.assertEqual((actor["turns"], actor["unused_turns"]), (1, 49))
        self.assertEqual(actor["exit"]["reason"], "final_answer")
        self.assertEqual(actor["exit"]["unread_at_exit"]["direct"], 1)
        self.assertEqual(actor["peer_messages_after_exit"], 0)
        self.assertEqual(report["direct_exited_targets"], 1)
        self.assertIsNone(actor["first_peer_read"])

    async def test_only_identical_consecutive_tool_results_stop(self):
        self.cfg.update(max_tool_output_chars=20)
        patience = self.cfg["max_identical_tool_turns"]
        self.assertEqual(patience, 10)
        def reply(req):
            return answer(command="cat result") if "Research01," in req["messages"][0]["content"] else answer()

        chat = AsyncMock(side_effect=reply)
        outputs = "A" * (patience - 1) + "B" * patience
        self.sandbox.exec_command.side_effect = [{"exit_code": 0, "stdout": c * 32} for c in outputs]
        summary = await self.run_one(chat)
        self.assertEqual(summary["finished"]["Research01"], "repeated_tools")
        self.assertEqual(chat.await_count, len(outputs) + 1)
        self.assertEqual(summary["exit_details"]["Research01"]["identical_tool_streak"], patience)
        reg = json.loads((self.root / "test/registration.json").read_text())
        self.assertEqual(reg["schema"], "swarmorg-v5")
        msgs = json.loads(gzip.decompress((self.root / "test/transcripts/Research01.json.gz").read_bytes()))
        last_tool = json.loads(msgs[-1]["content"])
        self.assertTrue(last_tool["output_truncated"])
        self.assertEqual(reg["max_turns_per_agent"], 50)
        self.assertEqual(last_tool["turn"], f"{len(outputs)}/50")
        inputs = run.SwarmOrgSandbox.call_args.args[0]
        env_txt = inputs["startup"]["Research01"]["/workspace/environment.txt"]
        self.assertIn("up to 50 turns", env_txt)
        self.assertIn("times out after 30 seconds", env_txt)

    async def test_team_score_can_come_from_an_earlier_version_by_another_member(self):
        async def respond(req):
            opening = req["messages"][0]["content"]
            self.assertIn("The team receives a single score.", opening)
            self.assertIn("including earlier versions", opening)
            if len(req["messages"]) == 1:
                return answer(command="first")
            if len(req["messages"]) == 3:
                return answer(command="replacement")
            return answer()

        async def submit(actor, command, **kwargs):
            vectors = ["00000000"]
            if command == "first":
                vectors.append("00000002")
                if actor == "Research02":
                    vectors.append("00000020")
            return {"exit_code": 0, "candidate": json.dumps({"vectors": vectors})}

        self.sandbox.exec_command.side_effect = submit
        self.assertTrue((await self.run_one(respond))["complete"])
        with (self.root / "test" / JOURNAL).open("rb") as f:
            best = score_progress(f)["best"]
        self.assertEqual((best["actor"], best["turn"], best["value"]), ("Research02", 1, 3))

    async def test_silent_optimizer_keeps_earlier_results_without_score_feedback(self):
        self.cfg.update(max_turns_per_agent=5, max_identical_tool_turns=2)
        def reply(req):
            return answer(command="python search.py") if "Research01," in req["messages"][0]["content"] else answer()

        vecs = ["00000000", "00000002", "00000020", "00000022"]
        self.sandbox.exec_command.side_effect = [
            {"exit_code": 0, "candidate": json.dumps({"vectors": vecs[:k]})}
            for k in (1, 2, 3, 4, 1)
        ]
        summary = await self.run_one(AsyncMock(side_effect=reply), task_id="open-cap-set")
        self.assertEqual(summary["finished"]["Research01"], "turn_limit")
        with (self.root / "test" / JOURNAL).open("rb") as f:
            p = score_progress(f)
        self.assertEqual([c["value"] for c in p["best_so_far"]], [1, 2, 3, 4])
        self.assertEqual(p["best"]["turn"], 4)
        self.assertEqual(p["tokens"], 6 * 15)
        transcript = json.loads(gzip.decompress((self.root / "test/transcripts/Research01.json.gz").read_bytes()))
        for m in transcript:
            if m["role"] == "tool":
                self.assertEqual(json.loads(m["content"]).keys(), {"exit_code", "turn"})

    async def test_adaptive_idle_watchdog_allows_progress_and_stops_stalled_swarms(self):
        self.cfg.update(cohort_seconds=5.0, cohort_idle_seconds=0.09, max_turns_per_agent=4)
        self.sandbox.exec_command.return_value = {"exit_code": 0, "stdout": "ok"}

        async def slow_progress(req):
            await asyncio.sleep(0.04)
            turn = sum(m["role"] == "assistant" for m in req["messages"])
            return answer(command=f"echo {turn}") if turn < 3 else answer()

        ok = await asyncio.wait_for(self.run_one(slow_progress, 2), timeout=3)
        self.assertTrue(ok["complete"])
        self.assertEqual(ok["reason"], "all_finished")

        async def stalled(req):
            if "Research01," in req["messages"][0]["content"]:
                await asyncio.Event().wait()
            return answer()

        stalled_summary = await asyncio.wait_for(
            run_cohort(task_id="open-cap-set", population=2, model_cfg=self.model, cfg=self.cfg,
                       api_key="mock", out_dir=self.root / "idle_test", client=Mock(chat_completion=stalled)),
            timeout=2,
        )
        self.assertEqual(stalled_summary["reason"], "idle_timeout")
        self.assertFalse(stalled_summary["complete"])
        self.assertEqual(stalled_summary["finished"], {"Research01": "cancelled", "Research02": "final_answer"})
        self.assertEqual(len(list((self.root / "idle_test/transcripts").glob("*.json.gz"))), 2)

    async def test_deadline_cancels_straggler_and_keeps_partial_evidence(self):
        self.cfg["cohort_seconds"] = 0.06

        async def generating(req):
            if "Research01," in req["messages"][0]["content"]:
                while True:
                    req.on_stream_output()
                    await asyncio.sleep(0.01)
            return answer()

        summary = await asyncio.wait_for(self.run_one(generating, 2), timeout=2)
        self.assertEqual(summary["reason"], "time_limit")
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["finished"], {"Research01": "cancelled", "Research02": "final_answer"})
        self.assertEqual(len(list((self.root / "test/transcripts").glob("*.json.gz"))), 2)
        self.sandbox.close.assert_called_once()

    async def test_pilot_check_deadline_stops_new_admissions_and_expansion(self):
        self.cfg["pilot_stage"] = "check"
        rows = self.plan(populations=(64, 128), tasks=self.cfg["pilot"]["tasks"][:1])
        args = dict(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)

        async def deadline(*, out_dir, **kwargs):
            summary = {"complete": False, "reason": "idle_timeout"}
            out_dir.mkdir(parents=True)
            (out_dir / "summary.json").write_text(json.dumps(summary))
            return summary

        with patch.object(run, "run_cohort", side_effect=deadline) as dispatch:
            first = await execute_matrix(**args)
            self.assertIn("idle_timeout", first["stop"])
            self.assertEqual([r["status"] for r in first["runs"]], ["idle_timeout", "not_started"])
            with self.assertRaisesRegex(ValueError, "mock N=64.*idle_timeout"):
                await execute_matrix(**args)
            self.cfg["pilot_stage"] = "complete"
            with self.assertRaisesRegex(ValueError, "expansion blocked.*idle_timeout"):
                await execute_matrix(**args)
            self.assertEqual(dispatch.await_count, 1)

    async def test_completed_archive_cannot_hide_a_previous_deadline(self):
        rows = self.plan(tasks=["open-cap-set"])
        with patch.object(ChatClient, "chat_completion", return_value=answer()):
            await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        cid = rows[0]["cohort_id"]
        previous = self.root / "mock" / "n16" / f"{cid}-attempt-02"
        previous.mkdir()
        (previous / "summary.json").write_text('{"complete":false,"reason":"time_limit"}')
        with self.assertRaisesRegex(ValueError, "Conflicting timeout and completion"):
            list(_preflight(rows, self.cfg, self.root))
        (previous / "summary.json").unlink()
        ledger = self.root / "invocations" / "earlier.json"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(json.dumps({"runs": [{"cohort_id": cid, "status": "incomplete",
                                                "summary": {"reason": "time_limit"}}]}))
        with self.assertRaisesRegex(ValueError, "Conflicting timeout and completion"):
            list(_preflight(rows, self.cfg, self.root))

    async def test_deadlines_are_terminal_across_invocations_and_scratch_loss(self):
        self.cfg["archiving"]["scratch_dir"] = str(self.root / "scratch")
        out = self.root / "out"
        rows = self.plan(tasks=["open-cap-set", "open-heilbronn-triangle", "ale-ahc002"])
        args = dict(rows=rows, cfg=self.cfg, api_key="mock", out_root=out)

        async def deadline(*, task_id, out_dir, **kwargs):
            reason = "idle_timeout" if task_id == rows[0]["task"] else "time_limit"
            summary = {"complete": False, "reason": reason}
            out_dir.mkdir(parents=True)
            (out_dir / "summary.json").write_text(json.dumps(summary))
            return summary

        with patch.object(run, "run_cohort", side_effect=deadline) as dispatch:
            first = await execute_matrix(**{**args, "rows": rows[:2]})
            self.assertEqual(dispatch.await_count, 2)
        self.assertEqual(first["completed"], 0)
        self.assertEqual({r["status"] for r in first["runs"]}, {"time_limit", "idle_timeout"})
        plan = list(_preflight(rows, self.cfg, out))
        self.assertEqual([state for state, _ in plan], ["idle_timeout", "time_limit", "pending"])
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            for _ in range(2):
                result = await execute_matrix(**args)
                self.assertEqual(result["completed"], 1)
                self.assertEqual(post.await_count, 16)
        self.assertFalse(list(self.root.rglob("*-attempt-02")))
        (plan[0][1] / "summary.json").unlink()
        with self.assertRaisesRegex(ValueError, "Missing timeout evidence"):
            list(_preflight(rows, self.cfg, out))

    async def test_late_dm_reports_exit_and_does_not_create_a_message(self):
        exited = asyncio.Event()

        async def kill(actor):
            if actor == "Research01":
                exited.set()

        async def respond(req):
            messages = req["messages"]
            if "Research01," in messages[0]["content"]:
                return answer()
            await exited.wait()
            if len(messages) == 1:
                response = answer(command="unused", reason="tool_calls")
                call, = response["choices"][0]["message"]["tool_calls"]
                call["function"] = {"name": "send_message", "arguments": json.dumps(
                    {"to": "Research01", "body": "I have a correction."})}
                return response
            receipt = json.loads(messages[-1]["content"])
            self.assertFalse(receipt["ok"])
            self.assertEqual(receipt["direct_exited"], ["Research01"])
            self.assertEqual(receipt["posted"], 0)
            return answer()

        self.sandbox.kill_actor.side_effect = kill
        summary = await asyncio.wait_for(self.run_one(respond), timeout=3)
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["messages"], 0)
        report = analyze_cohort(self.root / "test", audit_turns=True)
        self.assertEqual(report["direct_exited_targets"], 1)

    async def test_stream_activity_extends_idle_window_without_changing_the_deadline(self):
        self.cfg.update(cohort_seconds=3, cohort_idle_seconds=0.15)

        async def slow_generation(req):
            self.assertNotIn("on_stream_output", req)
            for _ in range(6):
                await asyncio.sleep(0.04)
                req.on_stream_output()
            return answer()

        self.assertTrue((await self.run_one(slow_generation))["complete"])

    async def test_environment_limits_visible_before_the_first_tool_and_actual_timeouts_flagged(self):
        self.cfg.update(command_timeout_seconds=11, max_turns_per_agent=17)
        self.sandbox.exec_command.return_value = {"exit_code": 124, "timed_out": True}

        async def respond(req):
            prompt = req["messages"][0]["content"]
            self.assertIn("11 seconds", prompt)
            self.assertIn("17 turns", prompt)
            self.assertIn("11 seconds", req["tools"][0]["function"]["description"])
            if len(req["messages"]) == 1:
                return answer(command="sleep 20", reason="tool_calls")
            self.assertTrue(json.loads(req["messages"][-1]["content"])["timed_out"])
            return answer()

        self.assertTrue((await self.run_one(respond))["complete"])

    async def test_timeout_and_exhausted_transport_retries(self):
        client = self.client(request_timeout=0.02, max_retries=1)

        async def stall(*args, **kwargs):
            await asyncio.Event().wait()

        client._client.send = AsyncMock(side_effect=stall)
        summary = await asyncio.wait_for(self.run_one(client.chat_completion), timeout=2)
        self.assertFalse(summary["complete"])
        self.assertEqual(client.stats["requests"], 2)
        self.assertEqual(client.pacing.inflight_estimate, 0)
        self.assertEqual(client.gateway.inflight_estimate, 0)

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
        rows = self.plan(tasks=["open-cap-set", "open-extremal-girth5"])
        with patch.object(httpx.AsyncClient, "send", return_value=httpx.Response(403)) as send:
            result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
        send.assert_awaited_once()
        self.assertEqual({r["status"] for r in result["runs"]}, {"incomplete", "not_started"})
        self.sandbox.start.assert_called_once()

    async def test_completed_retry_skips_and_partial_attempts_survive(self):
        rows = self.plan(tasks=["open-heilbronn-triangle"])
        dest = self.root / "mock/n16"
        first = dest / rows[0]["cohort_id"]
        first.mkdir(parents=True)
        marker = first / "summary.json"
        marker.write_text('{"complete": false}')
        orphan = dest / f".{first.name}-attempt-02.tar.gz.partial"
        orphan.write_bytes(b"partial")
        with patch.object(ChatClient, "chat_completion", return_value=answer()) as post:
            for expected in ("archived", "skipped_archived"):
                result = await execute_matrix(rows=rows, cfg=self.cfg, api_key="mock", out_root=self.root)
                self.assertEqual(result["runs"][0]["status"], expected)
                self.assertTrue(result["runs"][0]["path"].endswith("-attempt-03.tar.gz"))
        self.assertEqual(post.await_count, 16)
        self.assertFalse(json.loads(marker.read_text())["complete"])
        self.assertEqual(orphan.read_bytes(), b"partial")

    async def test_native_default_reasoning_and_repeats_reuse_first_attempt(self):
        self.assertEqual(self.cfg["thinking_level"], "none")
        one = self.plan(tasks=["open-heilbronn-triangle"], repeats=1)
        three = self.plan(tasks=["open-heilbronn-triangle"], repeats=3)
        self.assertEqual([r["repeat"] for r in three], [1, 2, 3])
        self.assertEqual(three[0]["cohort_id"], one[0]["cohort_id"])
        self.assertEqual(three[1]["cohort_id"], f"{one[0]['cohort_id']}-r2")
        self.assertEqual(three[2]["cohort_id"], f"{one[0]['cohort_id']}-r3")
        with self.assertRaises(ValueError):
            self.plan(tasks=["open-heilbronn-triangle"], repeats=0)

        seen_reqs = []

        async def record_chat(req):
            seen_reqs.append(dict(req))
            return answer()

        with patch.object(ChatClient, "chat_completion", side_effect=record_chat):
            first = await execute_matrix(rows=one, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual([r["status"] for r in first["runs"]], ["archived"])
            two = self.plan(tasks=["open-heilbronn-triangle"], repeats=2)
            second = await execute_matrix(rows=two, cfg=self.cfg, api_key="mock", out_root=self.root)
            self.assertEqual([r["status"] for r in second["runs"]], ["skipped_archived", "archived"])
        self.assertEqual(len(seen_reqs), 32)
        self.assertEqual(len({req["prompt_cache_key"] for req in seen_reqs}), 32)
        for req in seen_reqs:
            self.assertNotIn("reasoning", req)
            self.assertNotIn("reasoning_effort", req)

    async def test_openrouter_session_stays_with_one_actor_across_turns_and_http_retries(self):
        self.cfg["api_base"] = "https://openrouter.ai/api/v1"
        self.sandbox.exec_command.return_value = {"ok": True, "exit_code": 124, "elapsed_ms": 18, "timed_out": False}
        sessions = {}

        async def send(request, **kwargs):
            body = json.loads(request.content)
            history = sessions.setdefault(body["session_id"], [])
            history.append(body["messages"])
            if len(history) == 1:
                return httpx.Response(502)
            return httpx.Response(200, json=answer(command="echo ok" if len(history) == 2 else None))

        with patch.object(httpx.AsyncClient, "send", side_effect=send), \
             patch.object(RunBudget, "_wait", new_callable=AsyncMock):
            for attempt in ("one", "two"):
                result = await run_cohort(task_id="open-heilbronn-triangle", population=2, model_cfg=self.model,
                                          cfg=self.cfg, api_key="fixture", out_dir=self.root / attempt)
                self.assertTrue(result["complete"])
                usage = result["usage"]["Research01"]
                self.assertEqual((usage["bash_calls"], usage["bash_timeouts"], usage["bash_ms_sum"]), (1, 0, 18))
                with (self.root / attempt / JOURNAL).open() as stream:
                    metrics = [row["metrics"] for row in map(json.loads, stream) if "metrics" in row]
                self.assertEqual(sorted(m["attempts"] for m in metrics), [1, 1, 2, 2])
                for m in metrics:
                    self.assertEqual(m["cached_tokens"], 7)
                    self.assertEqual(m["cache_hints"], ["session_id"])
                    self.assertIsNone(m["ttft_ms"])  # Non-streaming JSON fallback.
                    self.assertIsNone(m["cost_usd"])
                    self.assertGreaterEqual(m["turn_ms"], m["http_ms"])
        self.assertEqual(len(sessions), 4)
        for key, (failed, first, second) in sessions.items():
            self.assertEqual(failed, first)
            self.assertEqual(first, second[:1])
            self.assertEqual([m["role"] for m in second], ["user", "assistant", "tool"])
            self.assertEqual(set(json.loads(second[-1]["content"])), {"exit_code", "turn"})
            self.assertNotIn(key, json.dumps(second))
        self.assertEqual(self.sandbox.exec_command.await_count, 4)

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
