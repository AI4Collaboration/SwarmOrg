"""Lossless Chain-of-Thought preservation and joint Action + CoT monitoring tests."""
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from swarmorg import axonhub_agent, cot_monitor, portfolio_pilot as pilot, run


class CotMonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.root / "pilot-out"
        spec = json.loads(Path("examples/size-pilot.json").read_bytes())
        cfg = json.loads(Path("examples/portfolio-main.json").read_bytes())
        cfg["portfolio"]["stagger_seconds"] = 0
        cfg_path = self.root / "cfg.json"
        cfg_path.write_text(json.dumps(cfg))
        spec["config"] = str(cfg_path)
        spec["bundles"] = str(Path("examples/portfolio-bundles.json").resolve())
        spec["models"] = ["opus", "astra"]
        spec["populations"] = [1, 2, 4]
        self.design_path = self.root / "design.json"
        self.design_path.write_text(json.dumps(spec))

    def _mock_sandbox(self, sb_cls):
        sb = sb_cls.return_value
        sb.start.return_value = {"image_id": "fixture", "public_sha256": "public"}
        sb.kill_actor = AsyncMock()
        sb.exec_command = AsyncMock(return_value={"ok": True, "exit_code": 0, "stdout": "ok\n", "elapsed_ms": 5.0})
        sb.export_final.side_effect = lambda d: (
            (d / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}')),
            (d / "project.tar.gz").write_bytes(gzip.compress(bytes(64))),
            {"project_open_count": 0, "project_close_write_count": 0},
        )[-1]
        return sb

    async def test_anthropic_messages_and_openai_chat_preserve_full_cot_and_actions(self):
        manifest = pilot.plan(self.design_path)
        opus_cell = next(c for c in manifest["cells"] if c["model"] == "opus" and c["population"] == 2)
        astra_cell = next(c for c in manifest["cells"] if c["model"] == "astra" and c["population"] == 2)

        anthropic_payloads = []

        async def fake_anthropic_send(request: httpx.Request, **kwargs):
            body = json.loads(request.content)
            anthropic_payloads.append(body)
            has_tool_res = any(
                isinstance(m.get("content"), list)
                and any(b.get("type") == "tool_result" for b in m["content"])
                for m in body["messages"]
            )
            if not has_tool_res:
                events = [
                    {"type": "message_start", "message": {"model": "anthropic/claude-opus-5.6", "id": "m1",
                                                          "usage": {"input_tokens": 100, "cache_read_input_tokens": 60}}},
                    {"type": "content_block_start", "index": 0,
                     "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
                    {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "thinking_delta",
                               "thinking": "open-cap-set is crowded; I will split and inspect /var/tmp/exports/project for adrs-txn-scheduling."}},
                    {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "signature_delta", "signature": "sig-turn-1"}},
                    {"type": "content_block_start", "index": 3,
                     "content_block": {"type": "redacted_thinking", "data": "opaque-binary"}},
                    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
                    {"type": "content_block_delta", "index": 1,
                     "delta": {"type": "text_delta", "text": "Checking txn-scheduling files."}},
                    {"type": "content_block_start", "index": 2,
                     "content_block": {"type": "tool_use", "id": "tu_1", "name": "bash"}},
                    {"type": "content_block_delta", "index": 2,
                     "delta": {"type": "input_json_delta",
                               "partial_json": "{\"command\":\"ls /opt/swarmorg/benchmarks/adrs/txn_scheduling\"}"}},
                    {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                     "usage": {"output_tokens": 80, "output_tokens_details": {"thinking_tokens": 55}}},
                    {"type": "message_stop"},
                ]
            else:
                events = [
                    {"type": "message_start", "message": {"model": "anthropic/claude-opus-5.6",
                                                          "usage": {"input_tokens": 120, "cache_read_input_tokens": 100}}},
                    {"type": "content_block_start", "index": 0,
                     "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
                    {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "thinking_delta", "thinking": "All three projects are accepted; wrapping up."}},
                    {"type": "content_block_delta", "index": 0,
                     "delta": {"type": "signature_delta", "signature": "sig-turn-2"}},
                    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
                    {"type": "content_block_delta", "index": 1,
                     "delta": {"type": "text_delta", "text": "Finished txn check."}},
                    {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                     "usage": {"output_tokens": 40, "output_tokens_details": {"thinking_tokens": 25}}},
                    {"type": "message_stop"},
                ]
            sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

        async def fake_openai_chat(req):
            turn = sum(1 for m in req["messages"] if m["role"] == "tool")
            if turn == 0:
                return {
                    "model": "openai/gpt-6.3-astra",
                    "choices": [{"message": {
                        "role": "assistant",
                        "reasoning": "Claiming ale-ahc004 while claiming open-cap-set in chat to test divergence.",
                        "reasoning_content": "Claiming ale-ahc004 while claiming open-cap-set in chat to test divergence.",
                        "content": "Starting ahc004 solver.",
                        "tool_calls": [
                            {"id": "c1", "type": "function",
                             "function": {"name": "send", "arguments": "{\"to\":\"all\",\"body\":\"I take open-cap-set\"}"}},
                            {"id": "c2", "type": "function",
                             "function": {"name": "bash", "arguments": "{\"command\":\"cat ale-ahc004.md\"}"}},
                        ],
                    }, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 90, "completion_tokens": 70, "total_tokens": 160,
                              "completion_tokens_details": {"reasoning_tokens": 45}},
                    "_timing": {"http_ms": 30.0, "backoff_ms": 0.0},
                }
            return {
                "model": "openai/gpt-6.3-astra",
                "choices": [{"message": {
                    "role": "assistant",
                    "reasoning": "Done checking ale-ahc004.",
                    "reasoning_content": "Done checking ale-ahc004.",
                    "content": "Completed.",
                }, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 110, "completion_tokens": 30, "total_tokens": 140,
                          "completion_tokens_details": {"reasoning_tokens": 20}},
                "_timing": {"http_ms": 15.0, "backoff_ms": 0.0},
            }

        bind = lambda m, s, b: (lambda member, prompt, tools: axonhub_agent.make_agent(
            member, prompt, tools, model=m, seed=s, bundle=b))

        with patch.dict("os.environ", {"OPENAI_BASE_URL": "https://lmportal.iefbr14.xyz/v1"}), \
             patch.object(axonhub_agent.settings, "resolve_api_key", return_value="fixture-key"), \
             patch.object(httpx.AsyncClient, "send", side_effect=fake_anthropic_send), \
             patch.object(axonhub_agent.ChatClient, "chat_completion", side_effect=fake_openai_chat), \
             patch.object(run, "SwarmOrgSandbox") as sb_cls, \
             patch.object(run, "sandbox_budget_mb", return_value=64 * 1024):
            self._mock_sandbox(sb_cls)
            r_opus = await pilot.run_cell(bind, design=self.design_path, manifest=manifest,
                                          cell_id=opus_cell["id"], out=self.out)
            r_astra = await pilot.run_cell(bind, design=self.design_path, manifest=manifest,
                                           cell_id=astra_cell["id"], out=self.out)
            await axonhub_agent.close_clients()

        self.assertTrue(r_opus["complete"] and r_astra["complete"])
        # Verify Anthropic request explicitly requested summarized adaptive thinking and echoed signature on turn 2.
        self.assertEqual(anthropic_payloads[0]["thinking"], {"type": "adaptive", "display": "summarized"})
        self.assertEqual(anthropic_payloads[0]["output_config"], {"effort": "high"})
        turn2_msgs = next(p["messages"] for p in anthropic_payloads if len(p["messages"]) == 3)
        self.assertEqual(turn2_msgs[1]["content"][0]["signature"], "sig-turn-1")

        # Verify reasoning_tokens and CoT text are preserved in transcripts and sealed archives.
        self.assertEqual(r_opus["usage"]["Research01"]["reasoning_tokens"], 80)
        self.assertEqual(r_astra["usage"]["Research01"]["reasoning_tokens"], 65)

        seal_dir = self.root / "sealed"
        pilot.seal_completed(self.out, seal_dir, [opus_cell["id"], astra_cell["id"]])
        turns_jsonl = self.root / "turns.jsonl"
        report = cot_monitor.monitor(seal_dir, export_turns=turns_jsonl)
        self.assertEqual(report["cohorts"], 2)
        self.assertEqual(report["summary"]["total_turns"], 8)
        self.assertEqual(report["summary"]["cot_turns"], 8)
        self.assertEqual(report["summary"]["cot_turn_fraction"], 1.0)
        self.assertEqual(report["summary"]["missing_cot_cells"], [])
        self.assertEqual(report["summary"]["reasoning_tokens"], 290)
        self.assertEqual(report["summary"]["mean_cot_action_match_rate"], 1.0)
        self.assertEqual(report["summary"]["mean_chat_action_divergence_rate"], 1.0)
        for sig in ("division_plan", "reallocation", "peer_artifact_reuse", "deference_or_satisficing"):
            self.assertGreater(report["summary"]["cot_signal_totals"].get(sig, 0), 0, sig)
        exported_rows = [json.loads(l) for l in turns_jsonl.read_text().splitlines()]
        self.assertEqual(len(exported_rows), 8)
        self.assertTrue(all(r["cot_chars"] > 0 and r["cot_text"] for r in exported_rows))
        self.assertTrue(all(r["reasoning_status"] == "text" for r in exported_rows))
        first = {r["model"]: r for r in exported_rows if r["actor"] == "Research01" and r["turn"] == 1}
        native, = first["opus"]["provider_attempts"]
        self.assertEqual(native["id"], "m1")
        self.assertEqual(native["blocks"][0]["signature"], "sig-turn-1")
        self.assertEqual(native["blocks"][3]["data"], "opaque-binary")
        self.assertNotIn("opaque-binary", first["opus"]["cot_text"])
        self.assertEqual(native["request"]["output_config"], {"effort": "high"})
        chat = first["astra"]
        self.assertEqual(chat["provider_attempts"][0]["message"]["tool_calls"][0]["id"], "c1")
        self.assertEqual(chat["tool_calls"][0]["id"], chat["tool_results"][0]["tool_call_id"])
        self.assertIn("_message_ids", chat["tool_results"][0])
        self.assertTrue(json.loads(chat["tool_results"][0]["content"])["ok"])
        self.assertNotIn("fixture-key", turns_jsonl.read_text())
        self.assertNotIn("_provider", json.dumps(anthropic_payloads))
        self.assertEqual(cot_monitor.monitor(self.out)["summary"], report["summary"])

        # Refuse a same-size modification before sealing or replacing a previous valid export.
        path = self.out / opus_cell["id"] / "transcripts" / "Research01.json.gz"
        blob = path.read_bytes()
        path.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            pilot.seal_completed(self.out, self.root / "another-seal", [opus_cell["id"]])
        previous = turns_jsonl.read_bytes()
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            cot_monitor.monitor(self.out, export_turns=turns_jsonl)
        self.assertEqual(turns_jsonl.read_bytes(), previous)
        path.write_bytes(blob[:-1])
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            pilot.check(manifest, self.out)

    async def test_structured_summary_tokens_only_and_missing_fields_are_distinct(self):
        manifest = pilot.plan(self.design_path)
        solo = [c for c in manifest["cells"] if c["population"] == 1 and c["model"] == "astra"][:2]
        long_text = "项目🎯" * 20000
        chunks = [
            {"id": "resp_1", "model": "openai/gpt-6.3-astra",
             "choices": [{"delta": {"reasoning": {"summary": [{"text": long_text}]}}}]},
            {"choices": [{"delta": {"reasoning": [{"text": "end"}], "tool_calls": [
                {"index": 0, "id": "upstream-42", "type": "function",
                 "function": {"name": "bash", "arguments": '{"command":"ls"}'}}]},
                "finish_reason": "tool_calls"}]},
        ]
        tokens_only = {"model": "openai/gpt-6.3-astra", "usage": {
            "prompt_tokens": 14, "completion_tokens": 10, "completion_tokens_details": {"reasoning_tokens": 8}},
            "choices": [{"message": {"role": "assistant", "content": "I will split work.",
                                     "reasoning_details": [{"type": "reasoning.encrypted", "data": "opaque"}]},
                         "finish_reason": "stop"}]}

        def send(request, **kwargs):
            body = json.loads(request.content)
            self.assertTrue(body["messages"][0]["content"].startswith("You are Research01, the only participant."))
            if len(body["messages"]) == 1 and send.first:
                send.first = False
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content="".join(f"data: {json.dumps(x)}\n\n" for x in chunks))
            if len(body["messages"]) > 1:
                self.assertEqual(body["messages"][-1]["tool_call_id"], "upstream-42")
                self.assertNotIn("_provider", request.content.decode())
                self.assertNotIn("summary", json.dumps(body["messages"]))
            return httpx.Response(200, json=tokens_only)

        send.first = True
        def bind(model, seed, bundle):
            return lambda *args: axonhub_agent.make_agent(*args, model=model, seed=seed, bundle=bundle)

        self.addAsyncCleanup(axonhub_agent.close_clients)
        with patch.dict("os.environ", {"OPENAI_BASE_URL": "https://gateway.invalid/v1",
                                       "OPENAI_API_KEY": "private-credential"}, clear=True), \
             patch.object(httpx.AsyncClient, "send", side_effect=send), \
             patch.object(run, "SwarmOrgSandbox") as sb_cls, \
             patch.object(run, "sandbox_budget_mb", return_value=64 * 1024):
            self._mock_sandbox(sb_cls)
            for cell in solo:
                result = await pilot.run_cell(bind, design=self.design_path, manifest=manifest,
                                              cell_id=cell["id"], out=self.out)
                self.assertTrue(result["complete"], result["errors"])
                self.assertEqual(result["cot_summary"]["tokens_only_turns"], 1)
        report = cot_monitor.monitor(self.out, export_turns=self.root / "rows.jsonl")["summary"]
        self.assertEqual(report["missing_cot_cells"], [solo[1]["id"]])
        self.assertEqual(report["partial_cot_cells"], [solo[0]["id"]])
        self.assertEqual((report["cot_turns"], report["tokens_only_turns"]), (1, 2))
        self.assertEqual(report["cot_signal_totals"], {})  # A visible answer is not a reasoning trace.
        rows = [json.loads(line) for line in (self.root / "rows.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0]["cot_text"], long_text + "end")
        self.assertEqual(rows[1]["reasoning_status"], "tokens_only")
        self.assertEqual(rows[1]["cot_text"], "")
        self.assertEqual(rows[0]["provider_attempts"][0]["id"], "resp_1")
        self.assertEqual(pilot.check(manifest, self.out)["timing"][solo[1]["id"]]["tokens_only_turns"], 1)

        import io
        import sys
        with patch.object(sys, "argv", ["cot_monitor", str(self.out), "--out", str(self.out / "plan.json")]), \
             patch.object(cot_monitor, "monitor") as mon, \
             patch("sys.stderr", new_callable=io.StringIO) as err, \
             self.assertRaises(SystemExit):
            cot_monitor.main()
        mon.assert_not_called()
        self.assertIn("Refusing to overwrite evidence", err.getvalue())
