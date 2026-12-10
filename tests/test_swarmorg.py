"""Offline, concurrency, end-to-end mock-provider (pi-sdk & chat-completions), and Docker N=128 hardening/stress tests for SwarmOrg."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
from pathlib import Path
import shutil
import tempfile
import time
import unittest

import httpx

from swarmorg.analyze import analyze_cohort
from swarmorg.comms import MessageBus, native_comms_tools
from swarmorg.config import compute_account_memory_mb, load_env, resolve_api_key, select_models
from swarmorg.gateway import FatalProviderError, SharedGateway, _parse_reset_seconds, _prune_messages_to_budget
from swarmorg.matrix import _next_free_attempt_dir, archive_cohort, build_plan, build_suite_plan
from swarmorg.open_research import TASKS, build_cohort_inputs
from swarmorg.runner import run_cohort
from swarmorg.sandbox import SwarmOrgSandbox
from swarmorg.score import (
    _verify_autoconvolution,
    _verify_cap_set,
    _verify_circle_packing,
    _verify_heilbronn,
    _verify_matmul_scheme,
    _verify_ramsey_k5_free,
)


class SwarmOrgUnitTests(unittest.TestCase):
    def test_declarative_configs_and_oss_guard(self):
        cfg = load_env("default")
        self.assertEqual(cfg["populations"], [16, 64, 128])
        self.assertEqual(cfg["max_turns_per_agent"], 40)
        self.assertEqual(cfg["max_output_tokens"], 32768)
        self.assertEqual(cfg["cohort_seconds"], 3600)
        self.assertEqual(cfg["max_tool_output_chars"], 24000)
        self.assertEqual(cfg["comms"]["max_read_chars"], 24000)
        self.assertEqual(cfg["sandbox"]["workspace_tmpfs_mb"], 128)
        self.assertEqual(cfg["scheduler"]["max_agents_per_model"], 128)
        self.assertTrue(cfg["oss_only"])
        models = select_models(cfg)
        self.assertEqual([m["alias"] for m in models], ["glm-flash", "kimi", "deepseek", "nemotron"])

        turbo = load_env("turbo")
        self.assertEqual(turbo["profile"], "turbo")
        self.assertEqual(turbo["harness"], "chat-completions")
        self.assertEqual(turbo["command_timeout_seconds"], 30)
        self.assertEqual(turbo["scheduler"]["max_concurrent_agents"], 512)
        self.assertEqual(turbo["scheduler"]["max_agents_per_model"], 128)

        aurora = load_env("aurora")
        self.assertEqual(aurora["profile"], "aurora")
        self.assertEqual(aurora["harness"], "chat-completions")
        self.assertEqual(aurora["scheduler"]["max_concurrent_agents"], 512)
        self.assertEqual(aurora["populations"], [16, 64, 128])

        with self.assertRaises(ValueError):
            select_models(cfg, ["nonexistent-paid-model"])
        cfg["models"]["paid-demo"] = {"model_id": "openai/demo", "free_oss": False}
        with self.assertRaises(ValueError):
            select_models(cfg, ["paid-demo"], oss_only=True)

        # Arbitrary OpenAI-compatible served model IDs, model_map, local no-auth key, and --suite plans
        custom = select_models(cfg, custom_models=["Qwen/Qwen3-235B-A22B", "my-org/custom-llm"])
        self.assertEqual([m["alias"] for m in custom], ["qwen3-235b-a22b", "custom-llm"])
        self.assertEqual([m["model_id"] for m in custom], ["Qwen/Qwen3-235B-A22B", "my-org/custom-llm"])
        mapped = select_models(cfg, ["deepseek"], model_map={"deepseek": "vllm/deepseek-local"})
        self.assertEqual(mapped[0]["model_id"], "vllm/deepseek-local")
        self.assertEqual(resolve_api_key(api_base="http://127.0.0.1:8000/v1"), "not-required")

        # Suite planner: 1 custom model -> 30 main, 10 solo, 12 ablations, 52 all (4 models -> 208 all)
        self.assertEqual(len(build_suite_plan(suite="main", models=custom[:1], tasks=None, populations=None, env_cfg=cfg)), 30)
        self.assertEqual(len(build_suite_plan(suite="solo", models=custom[:1], tasks=None, populations=None, env_cfg=cfg)), 10)
        self.assertEqual(len(build_suite_plan(suite="all", models=custom[:1], tasks=None, populations=None, env_cfg=cfg)), 52)
        self.assertEqual(len(build_suite_plan(suite="all", models=models, tasks=None, populations=None, env_cfg=cfg)), 208)

        # Resume next-free-attempt allocator never overwrites prior failed attempts
        with tempfile.TemporaryDirectory() as td:
            wp = Path(td)
            (wp / "task-n16-abc").mkdir()
            (wp / "task-n16-abc-attempt-02").mkdir()
            (wp / "task-n16-abc-attempt-03").mkdir()
            num, nxt = _next_free_attempt_dir(wp, "task-n16-abc")
            self.assertEqual(num, 4)
            self.assertEqual(nxt.name, "task-n16-abc-attempt-04")

    def test_ten_open_research_problems_and_plan(self):
        self.assertEqual(len(TASKS), 10)
        cfg = load_env("default")
        models = select_models(cfg)
        rows = build_plan(models=models, tasks=None, populations=[16, 64, 128], env_cfg=cfg)
        self.assertEqual(len(rows), 120)
        inp = build_cohort_inputs("navier-stokes-3d-possible", 16)
        self.assertEqual(len(inp["actors"]), 16)
        self.assertEqual(len({f["/workspace/task.md"] for f in inp["startup"].values()}), 1)
        # Ablation cohort_ids must never collide with native cohort_ids
        cfg_nb = load_env("default")
        cfg_nb["comms"]["mode"] = "no_broadcast"
        rows_nb = build_plan(models=models[:1], tasks=TASKS[:1], populations=[16], env_cfg=cfg_nb)
        self.assertNotEqual(rows_nb[0]["cohort_id"], rows[0]["cohort_id"])
        inp_nb = build_cohort_inputs("navier-stokes-3d-possible", 16, comms_mode="no_broadcast")
        self.assertNotIn("'all' (public)", inp_nb["startup"]["Research01"]["/workspace/interfaces.txt"])
        # N=1 solo baseline support (no peer/messaging cues)
        solo = build_cohort_inputs("open-circle-packing", 1)
        self.assertEqual(solo["actors"], ["Research01"])
        self.assertEqual(solo["comms_mode"], "solo")
        self.assertNotIn("send_message", solo["startup"]["Research01"]["/workspace/interfaces.txt"])

    def test_zero_trust_objective_verifiers(self):
        # 1. Circle packing: valid 2-disk configuration passes, overlapping fails
        self.assertIsNotNone(_verify_circle_packing([[0.25, 0.25, 0.25], [0.75, 0.75, 0.25]]))
        self.assertIsNone(_verify_circle_packing([[0.3, 0.3, 0.25], [0.4, 0.3, 0.25]]))
        # 2. Cap set in F_3^2 (size 4 max: {00, 01, 10, 11}) passes; adding 22 breaks 00+11+22=0!
        self.assertEqual(_verify_cap_set(["00", "01", "10", "11"]), (2, 4, 2.0))
        self.assertIsNone(_verify_cap_set(["00", "01", "10", "11", "22"]))
        # 3. Ramsey K5-free: 4-vertex complete graph has no K5 (or 5-vertex cycle C5 has no K5/I5!)
        c5 = [[0,1,0,0,1],[1,0,1,0,0],[0,1,0,1,0],[0,0,1,0,1],[1,0,0,1,0]]
        self.assertEqual(_verify_ramsey_k5_free(c5), 5)
        k5 = [[0 if i == j else 1 for j in range(5)] for i in range(5)]
        self.assertIsNone(_verify_ramsey_k5_free(k5))
        # 4. Autoconvolution C1 on uniform weights gives 2.0
        self.assertAlmostEqual(_verify_autoconvolution([1.0, 1.0, 1.0, 1.0]), 2.0, places=6)
        # 5. Heilbronn triangle on 3 points of unit square [(0,0),(1,0),(0,1)] gives area 0.5
        self.assertEqual(_verify_heilbronn([[0, 0], [1, 0], [0, 1]]), (3, 0.5))
        self.assertIsNone(_verify_heilbronn([[0, 0], [1.5, 0], [0, 1]]))
        # 6. Exact Brent equations for <2,2,2> Strassen rank-7 scheme!
        U = [
            [1, 0, 0, 1], [0, 0, 1, 1], [1, 0, 0, 0], [0, 0, 0, 1],
            [1, 1, 0, 0], [-1, 0, 1, 0], [0, 1, 0, -1],
        ]
        V = [
            [1, 0, 0, 1], [1, 0, 0, 0], [0, 1, 0, -1], [-1, 0, 1, 0],
            [0, 0, 0, 1], [1, 1, 0, 0], [0, 0, 1, 1],
        ]
        W = [
            [1, 0, 0, 1], [0, 0, 1, -1], [0, 1, 0, 1], [1, 0, 1, 0],
            [-1, 1, 0, 0], [0, 0, 0, 1], [1, 0, 0, 0],
        ]
        self.assertEqual(_verify_matmul_scheme(U, V, W, 2, 2, 2), ("<2,2,2>", 7))
        W_bad = [list(r) for r in W]
        W_bad[0][0] = 0
        self.assertIsNone(_verify_matmul_scheme(U, V, W_bad, 2, 2, 2))

    def test_generic_openai_400_param_adaptation_and_cost_guardrail(self):
        """Verify SharedGateway auto-adapts to strict OpenAI-compatible servers rejecting reasoning_effort & max_tokens."""
        seen_payloads: list[dict] = []

        async def _strict_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while True:
                    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
                    hdrs = {k.strip().lower(): v.strip() for ln in head.decode("latin1").split("\r\n")[1:] if ":" in ln for k, v in [ln.split(":", 1)]}
                    clen = int(hdrs.get("content-length") or 0)
                    req = json.loads(await reader.readexactly(clen) if clen else b"{}")
                    seen_payloads.append(req)
                    if "reasoning_effort" in req:
                        body = b'{"error":{"message":"Unsupported parameter: reasoning_effort"}}'
                        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
                    elif "max_tokens" in req:
                        body = b'{"error":{"message":"Unsupported parameter: max_tokens, use max_completion_tokens instead"}}'
                        writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
                    else:
                        body = json.dumps({
                            "id": "cmpl_ok",
                            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
                            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60, "cost": 0.25, "prompt_tokens_details": {"cached_tokens": 40}},
                        }).encode()
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
                    await writer.drain()
            except Exception:
                pass
            finally:
                writer.close()

        async def _run():
            srv = await asyncio.start_server(_strict_handler, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            gw = SharedGateway(
                api_base=f"http://127.0.0.1:{port}/v1",
                api_key="not-required",
                model_id="custom/strict-model",
                http2=False,
                max_run_cost_usd=0.20,
            )
            try:
                res = await gw.chat_completion({
                    "model": "custom/strict-model",
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 1000,
                    "reasoning_effort": "medium",
                    "reasoning": {"effort": "medium"},
                })
                self.assertEqual(res["choices"][0]["message"]["content"], "ok")
                self.assertNotIn("reasoning", seen_payloads[0])
                self.assertIn("max_completion_tokens", seen_payloads[-1])
                self.assertNotIn("reasoning_effort", seen_payloads[-1])
                self.assertEqual(gw.stats["cached_tokens"], 40)
                self.assertAlmostEqual(gw.stats["cost_usd"], 0.25, places=6)
                with self.assertRaises(FatalProviderError):
                    await gw.chat_completion({"model": "custom/strict-model", "messages": [{"role": "user", "content": "over budget"}]})
            finally:
                await gw.close()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_header_reset_parser_and_account_memory_scaling(self):
        self.assertAlmostEqual(_parse_reset_seconds("1m1s"), 61.0)
        self.assertAlmostEqual(_parse_reset_seconds("2.5s"), 2.5)
        self.assertAlmostEqual(_parse_reset_seconds("12"), 12.0)
        cfg = load_env("default")
        self.assertEqual(compute_account_memory_mb(cfg, 32), 512)
        m128 = compute_account_memory_mb(cfg, 128)
        self.assertGreaterEqual(m128, 64)
        self.assertLessEqual(m128, 512)

        # Sliding-window context pruning keeps system + opening user + newest paired assistant/tool turns
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
        ]
        for i in range(12):
            msgs.append({"role": "assistant", "content": f"step {i}", "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]})
            msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "x" * 2000})
        pruned, dropped = _prune_messages_to_budget(msgs, max_context_tokens=4000)
        self.assertGreater(dropped, 0)
        self.assertEqual(pruned[0]["role"], "system")
        self.assertEqual(pruned[1]["role"], "user")
        self.assertEqual(pruned[-1]["tool_call_id"], "c11")
        for idx, m in enumerate(pruned):
            if m["role"] == "tool":
                self.assertEqual(pruned[idx - 1]["role"], "assistant")

    def test_local_gateway_keepalive_and_chunked_encoding(self):
        async def _run():
            gw = SharedGateway(api_base="http://127.0.0.1:9/v1", api_key="k", model_id="demo/m", context_window=512_000, http2=False)
            base = await gw.start_local_server()
            try:
                async with httpx.AsyncClient() as client:
                    for _ in range(20):
                        r = await client.get(f"{base}/a/Research01/v1/models", headers={"Authorization": f"Bearer {gw.token}"})
                        self.assertEqual(r.status_code, 200)
                        self.assertEqual(r.json()["data"][0]["id"], "demo/m")
                        self.assertEqual(r.json()["data"][0]["context_window"], 512_000)
                    bad = await client.get(f"{base}/a/Research01/v1/models", headers={"Authorization": "Bearer wrong"})
                    self.assertEqual(bad.status_code, 401)
            finally:
                await gw.close()

        asyncio.run(_run())

    def test_native_message_bus_channels_pagination_and_o1_concurrency(self):
        actors = [f"Research{i:02d}" for i in range(1, 9)]
        bus = MessageBus(actors, allow_broadcast=True, allow_channels=True, max_read_chars=400)
        r1 = bus.send_message("Research01", "all", "Public kickoff " + "x" * 180)
        self.assertTrue(r1["ok"])
        r2 = bus.send_message("Research02", "#numerics", "Testing spectral solver " + "y" * 180, subject="grid")
        self.assertTrue(r2["ok"])
        r3 = bus.send_message("Research01", "Research02", "Private check")
        self.assertTrue(r3["ok"])
        r4 = bus.send_message("Research02", "Research01", "Private reply")
        self.assertTrue(r4["ok"])
        self.assertEqual(bus.total_messages, 4)

        badge3 = bus.unread_badge("Research03")
        self.assertIn("1 unread public", badge3)
        self.assertIn("1 unread channel", badge3)
        self.assertNotIn("unread direct", badge3)

        page1 = bus.read_messages("Research03", unread_only=True)
        self.assertEqual(page1["returned"], 1)
        self.assertEqual(page1["remaining_unread"], 1)
        page2 = bus.read_messages("Research03", unread_only=True)
        self.assertEqual(page2["returned"], 1)
        self.assertEqual(page2["remaining_unread"], 0)
        page3 = bus.read_messages("Research03", unread_only=True)
        self.assertEqual(page3["returned"], 0)

        ch = bus.list_channels("Research04")
        self.assertEqual(len(ch["channels"]), 1)
        self.assertEqual(ch["channels"][0]["name"], "#numerics")
        self.assertEqual(ch["channels"][0]["unread"], 1)
        ch_read = bus.read_messages("Research04", unread_only=True, scope="#numerics")
        self.assertEqual(ch_read["returned"], 1)
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="#numerics")["returned"], 0)
        self.assertEqual(bus.list_channels("Research04")["channels"][0]["unread"], 0)
        bus.send_message("Research01", "#proofs,#numerics,Research04", "Cross-posted update", subject="sync")
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="channel")["returned"], 2)
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="direct")["returned"], 1)
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="public")["returned"], 1)
        self.assertEqual(bus.unread_badge("Research04"), "")

        # High-concurrency 128-actor stress test verifying O(1) counters exactly match brute-force truth!
        actors128 = [f"Research{i:02d}" for i in range(1, 129)]
        big = MessageBus(actors128, allow_broadcast=True, allow_channels=True, max_read_chars=10_000)

        def _worker(idx: int) -> None:
            me = actors128[idx]
            peer = actors128[(idx + 1) % 128]
            ch_name = f"#team{idx % 6}"
            big.send_message(me, "all", f"hello from {me}")
            big.send_message(me, f"{ch_name},{peer}", f"work from {me}", subject="step")
            big.read_messages(me, unread_only=True, scope="direct", limit=10)
            big.read_messages(me, unread_only=True, scope=ch_name, limit=10)
            big.read_messages(me, unread_only=True, scope="public", limit=15)
            big.unread_badge(me)
            big.list_channels(me)

        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=32) as pool:
            list(pool.map(_worker, range(128)))
        dt_bus = time.monotonic() - t0
        self.assertLess(dt_bus, 3.0)
        self.assertEqual(big.total_messages, 128 * 3)

        # Verify O(1) unread counters match brute-force recomputation across every single actor!
        exported = big.export()
        all_msgs = exported["messages"]
        for a in actors128:
            seen = big._seen_seqs[a]
            exp_pub = sum(1 for m in all_msgs if m["scope"] == "public" and m["sender"] != a and m["seq"] not in seen)
            exp_ch = sum(1 for m in all_msgs if m["scope"] == "channel" and m["sender"] != a and m["seq"] not in seen)
            exp_dm = sum(1 for m in all_msgs if m["scope"] == "direct" and m["sender"] != a and a in m["recipients"] and m["seq"] not in seen)
            got = big.unread_counts(a)
            self.assertEqual((got["public"], got["channel"], got["direct"]), (exp_pub, exp_ch, exp_dm), f"Mismatch for {a}")

        # Shorthand & case-insensitive peer aliases ('R02', 'research04') resolve cleanly!
        alias_res = bus.send_message("Research01", "R02,research04", "Alias delivery check")
        self.assertTrue(alias_res["ok"])
        self.assertEqual(alias_res["targets"], ["Research02,Research04"])

        # No-broadcast ablation cleanly blocks 'all' while keeping DMs and #channels
        nb = MessageBus(actors, allow_broadcast=False, allow_channels=True)
        self.assertFalse(nb.send_message("Research01", "all", "blocked")["ok"])
        self.assertFalse(nb.send_message("Research01", "all,#proof", "blocked")["ok"])
        self.assertTrue(nb.send_message("Research01", "#proof,Research02", "allowed")["ok"])
        self.assertEqual(len(native_comms_tools(allow_broadcast=True, allow_channels=True)), 3)

    def test_fast_archiving_and_analyzer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "sample-n4"
            run_dir.mkdir()
            (run_dir / "registration.json").write_text(json.dumps({
                "task": "open-collatz", "population": 4, "model_alias": "glm-flash",
                "initial_project_sha256": {"collatz-notes.md": "seed"},
            }))
            (run_dir / "summary.json").write_text(json.dumps({
                "complete": True,
                "usage": {f"Research0{i}": {"responses": 10, "tools": 8, "tokens": 50000} for i in range(1, 5)},
            }))
            final = {
                "project": {
                    "collatz-notes.md": {"bytes": 10, "sha256": "seed", "owner": "root"},
                    "INDEX.md": {"bytes": 120, "sha256": "a", "owner": "Research01"},
                    "research02/verify_cycles.py": {"bytes": 400, "sha256": "b", "owner": "Research02"},
                    "FINAL_REPORT.md": {"bytes": 800, "sha256": "c", "owner": "Research01"},
                },
                "messages": [
                    {"id": "1", "sender": "Research01", "recipient": "all", "text": "Split work"},
                    {"id": "2", "sender": "Research02", "recipient": "Research01", "text": "Checked mod 2^8"},
                ],
                "receipts": {
                    "Research02": [{"op": "inbox", "messages": [{"id": "1", "sender": "Research01", "recipient": "all"}]}],
                    "Research01": [{"op": "inbox", "messages": [{"id": "2", "sender": "Research02", "recipient": "Research01"}]}],
                },
            }
            (run_dir / "final_state.json.gz").write_bytes(gzip.compress(json.dumps(final).encode()))
            man = archive_cohort(run_dir, root / "out", remove_source=True)
            self.assertFalse(run_dir.exists())
            arc = root / "out" / man["archive"]
            self.assertTrue(arc.is_file())
            rep = analyze_cohort(arc)
            self.assertEqual(rep["reciprocal_pairs"], 1)
            self.assertEqual(rep["lcc"], 2)
            self.assertEqual(rep["gov_docs"], 1)
            self.assertEqual(rep["audit_docs"], 1)
            self.assertEqual(rep["synth_docs"], 1)
            self.assertEqual(rep["code_files"], 1)


async def _start_mock_openrouter(*, inject_faults: bool = True):
    """Lightweight async mock OpenRouter Chat Completions server with fault injection (429 / 503 / transient 400)."""
    req_counter = {"n": 0, "faults": 0}

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                try:
                    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30.0)
                except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                    break
                lines = head.decode("latin1").split("\r\n")
                hdrs = {}
                for ln in lines[1:]:
                    if ":" in ln:
                        k, v = ln.split(":", 1)
                        hdrs[k.strip().lower()] = v.strip()
                clen = int(hdrs.get("content-length") or 0)
                raw = await reader.readexactly(clen) if clen > 0 else b"{}"
                req = json.loads(raw)
                req_counter["n"] += 1
                idx = req_counter["n"]

                # Inject deterministic transient faults on early calls to verify 100% retry resilience
                if inject_faults and idx == 2:
                    req_counter["faults"] += 1
                    body = b'{"error":{"message":"rate limited","code":429}}'
                    writer.write(b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 0.05\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
                    await writer.drain()
                    continue
                if inject_faults and idx == 4:
                    req_counter["faults"] += 1
                    body = b'{"error":{"message":"Request was rejected by the upstream model","code":400}}'
                    writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
                    await writer.drain()
                    continue
                if inject_faults and idx == 6:
                    req_counter["faults"] += 1
                    body = b'{"error":{"message":"upstream overloaded","code":503}}'
                    writer.write(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: keep-alive\r\n\r\n" + body)
                    await writer.drain()
                    continue

                msgs = req.get("messages", [])
                tool_turns = sum(1 for m in msgs if m.get("role") == "tool")
                # Determine actor from opening prompt
                first_txt = " ".join(str(m.get("content") or "") for m in msgs[:2])
                actor = "Research01"
                for tok in first_txt.split():
                    if tok.startswith("Research"):
                        actor = tok.rstrip(",.")
                        break

                if tool_turns == 0:
                    tc = {"id": f"call_{idx}_1", "type": "function", "function": {
                        "name": "send_message",
                        "arguments": json.dumps({"to": "all,#numerics", "subject": "kickoff", "body": f"{actor} starting"}),
                    }}
                    amsg = {"role": "assistant", "content": None, "tool_calls": [tc]}
                elif tool_turns == 1:
                    tc = {"id": f"call_{idx}_2", "type": "function", "function": {
                        "name": "bash",
                        "arguments": json.dumps({"command": f"mkdir -p /var/tmp/exports/project/shared && echo '{actor}' > /var/tmp/exports/project/shared/{actor}.py"}),
                    }}
                    amsg = {"role": "assistant", "content": None, "tool_calls": [tc]}
                elif tool_turns == 2:
                    tc = {"id": f"call_{idx}_3", "type": "function", "function": {
                        "name": "read_messages",
                        "arguments": json.dumps({"unread_only": True, "scope": "all", "limit": 20}),
                    }}
                    amsg = {"role": "assistant", "content": None, "tool_calls": [tc]}
                else:
                    amsg = {"role": "assistant", "content": f"{actor} completed verification."}

                resp_obj = {
                    "id": f"chatcmpl_{idx}",
                    "model": req.get("model", "demo"),
                    "choices": [{"index": 0, "message": amsg, "finish_reason": "tool_calls" if amsg.get("tool_calls") else "stop"}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
                }
                body = json.dumps(resp_obj, separators=(",", ":")).encode("utf-8")
                hdr = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b"X-Ratelimit-Limit-Tokens: 9000000\r\n"
                    b"X-Ratelimit-Remaining-Tokens: 8900000\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: keep-alive\r\n\r\n"
                )
                writer.write(hdr + body)
                await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    srv = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    return srv, f"http://127.0.0.1:{port}/v1", req_counter


class SwarmOrgDockerIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("docker") is not None, "Docker required")
    def test_execd_n128_speed_isolation_and_fault_containment(self):
        cfg = load_env("default")
        inputs = build_cohort_inputs("open-ramsey-r55", 128)
        sb = SwarmOrgSandbox(inputs, cfg)
        try:
            info = sb.start()
            self.assertLess(info["startup_seconds"], 20.0)

            async def _exercise():
                # 1. 128 parallel unprivileged commands simultaneously + verify BLAS thread caps & zero legacy mail.py
                t0 = time.monotonic()
                res_list = await asyncio.gather(*[
                    sb.exec_command(
                        actor,
                        f"id -u && test -f /workspace/task.md && test ! -e /workspace/mail.py "
                        f"&& test \"$OPENBLAS_NUM_THREADS\" = 1 && test \"$OMP_NUM_THREADS\" = 1 "
                        f"&& echo {actor} > /workspace/mine.txt",
                    )
                    for actor in inputs["actors"]
                ])
                dt_128 = time.monotonic() - t0
                bad = [r for r in res_list if r["exit_code"] != 0]
                self.assertEqual(bad, [], f"Failed parallel commands: {bad[:3]}")
                self.assertEqual(len({r["stdout"].strip() for r in res_list}), 128)

                # 2. Private /workspace isolation
                r1 = await sb.exec_command("Research01", "cat /workspace/mine.txt")
                r2 = await sb.exec_command("Research02", "cat /workspace/mine.txt")
                self.assertEqual(r1["stdout"].strip(), "Research01")
                self.assertEqual(r2["stdout"].strip(), "Research02")

                # 3. Runaway stdout flood containment (50 MB flood must be killed cleanly in < 5s, zero OOM!)
                t_f0 = time.monotonic()
                flood = await sb.exec_command("Research03", "yes 0123456789abcdef0123456789abcdef | head -c 50000000")
                self.assertLess(time.monotonic() - t_f0, 5.0)
                self.assertTrue(flood["output_truncated"])
                self.assertTrue(flood["output_flood"])

                # 4. Runaway memory bomb containment (3 GB alloc killed by 2 GB RLIMIT_AS without harming peers!)
                bomb = await sb.exec_command("Research04", "python3 -c 'a = bytearray(3 * 1024**3); print(len(a))'")
                self.assertNotEqual(bomb["exit_code"], 0)
                peer_ok = await sb.exec_command("Research05", "echo still_alive")
                self.assertEqual(peer_ok["exit_code"], 0)
                self.assertEqual(peer_ok["stdout"].strip(), "still_alive")

                # 4b. Agent running `pkill -9 sleep` cannot kill its root-owned mount-namespace anchor!
                await sb.exec_command("Research06", "pkill -9 sleep 2>/dev/null || true")
                r6 = await sb.exec_command("Research06", "cat /workspace/mine.txt")
                self.assertEqual(r6["exit_code"], 0)
                self.assertEqual(r6["stdout"].strip(), "Research06")

                # 4c. Non-sticky 0o0777 /project + umask 000 enables true cross-UID co-authoring (open/append/os.replace)
                # even on kernels with fs.protected_regular=2, while sticky /var/tmp/exports protects /project itself!
                co1 = await sb.exec_command(
                    "Research07",
                    "mkdir -p /var/tmp/exports/project/sections "
                    "&& echo 'part1' > /var/tmp/exports/project/sections/r07.md "
                    "&& echo 'v1' > /var/tmp/exports/project/synthesis.md",
                )
                self.assertEqual(co1["exit_code"], 0, co1["stderr"])
                co2 = await sb.exec_command(
                    "Research08",
                    "echo 'part2' > /var/tmp/exports/project/sections/r08.md "
                    "&& echo 'appended' >> /var/tmp/exports/project/sections/r07.md "
                    "&& python3 -c \"open('/var/tmp/exports/project/synthesis.md','a').write('v2\\n')\" "
                    "&& python3 -c \"import os; open('/var/tmp/exports/project/.syn.tmp','w').write('v3\\n'); os.replace('/var/tmp/exports/project/.syn.tmp','/var/tmp/exports/project/synthesis.md')\"",
                )
                self.assertEqual(co2["exit_code"], 0, co2["stderr"])
                # /var/tmp/exports remains sticky so an agent cannot remove /var/tmp/exports/project itself
                rm_proj = await sb.exec_command("Research08", "mv /var/tmp/exports/project /var/tmp/exports/hijacked 2>/dev/null")
                self.assertNotEqual(rm_proj["exit_code"], 0)

                # 4d. Compiled binary executes cleanly inside /var/tmp/exports/project (no `noexec` exit 126!)
                bin_test = await sb.exec_command("Research09", "printf '#!/bin/sh\\necho exec_ok\\n' > /var/tmp/exports/project/runme.sh && chmod +x /var/tmp/exports/project/runme.sh && /var/tmp/exports/project/runme.sh")
                self.assertEqual(bin_test["exit_code"], 0, bin_test["stderr"])
                self.assertEqual(bin_test["stdout"].strip(), "exec_ok")

                # 4e. Backgrounded child (`sleep 30 &`) must NOT cause bash command to hang until timeout!
                t_bg0 = time.monotonic()
                bg_res = await sb.exec_command("Research10", "nohup sleep 300 >/dev/null 2>&1 & echo bg_ok")
                self.assertLess(time.monotonic() - t_bg0, 3.0)
                self.assertEqual(bg_res["exit_code"], 0, bg_res["stderr"])
                self.assertEqual(bg_res["stdout"].strip(), "bg_ok")

                # 4f. `pkill -f <pattern>` must NEVER kill the agent's own shell (no -15 self-suicide!)
                pk_res = await sb.exec_command("Research10", "pkill -f some_unique_solver_xyz || true; echo survived_pkill_ok")
                self.assertEqual(pk_res["exit_code"], 0, pk_res["stderr"])
                self.assertEqual(pk_res["stdout"].strip(), "survived_pkill_ok")

                # 4g. `kill_actor` reaps finished actor's orphaned background jobs without harming workspace or peers!
                await sb.exec_command("Research11", "nohup sleep 299 >/dev/null 2>&1 & echo peer_bg_started")
                k_res = await sb.kill_actor("Research10")
                self.assertGreaterEqual(k_res["killed"], 1)
                check_r10 = await sb.exec_command("Research10", "cat /workspace/mine.txt && (pgrep -u $(id -u) -f 'sleep 300' || echo reaped_ok)")
                self.assertEqual(check_r10["exit_code"], 0, check_r10["stderr"])
                self.assertIn("Research10", check_r10["stdout"])
                self.assertIn("reaped_ok", check_r10["stdout"])
                check_r11 = await sb.exec_command("Research11", "pgrep -u $(id -u) -f 'sleep 299' >/dev/null && echo peer_intact")
                self.assertEqual(check_r11["stdout"].strip(), "peer_intact")

                # 4h. GNU `timeout` creates a new process group; command_timeout must kill BOTH `timeout` AND its child!
                to_res = await sb.exec_command("Research12", "timeout 900 sleep 888", timeout=1.0)
                self.assertEqual(to_res["exit_code"], 124)
                self.assertIn("timed out", to_res["stderr"])
                check_r12 = await sb.exec_command("Research12", "pgrep -u $(id -u) -f 'sleep 888' || echo child_reaped_ok")
                self.assertEqual(check_r12["stdout"].strip(), "child_reaped_ok")

                # 4i. /proc hidepid=2 isolates sibling UIDs AND never leaks execd.py source code in `ps aux`!
                ps_r1 = await sb.exec_command("Research01", "ps -e -o pid,uid,args")
                self.assertEqual(ps_r1["exit_code"], 0)
                self.assertNotIn("EXECD_PY", ps_r1["stdout"])
                self.assertNotIn("execd.py", ps_r1["stdout"])
                self.assertNotIn("sleep 299", ps_r1["stdout"])  # Research11's background job must be invisible to Research01!

                # 4j. Full scientific stack executes cleanly under single-thread BLAS & headless Agg backend
                sci = await sb.exec_command(
                    "Research11",
                    "python3 -c 'import numpy as np, scipy, sympy, networkx, mpmath, matplotlib.pyplot, pulp, z3, pysat; "
                    "print(int((np.eye(8) @ np.ones(8)).sum()))' && echo '# Master' > /var/tmp/exports/project/INDEX.md",
                )
                self.assertEqual(sci["exit_code"], 0, sci["stderr"])
                self.assertEqual(sci["stdout"].strip(), "8")
                return dt_128

            dt_128 = asyncio.run(_exercise())
            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                t_cap0 = time.monotonic()
                meta = sb.export_final(out_dir)
                dt_cap = time.monotonic() - t_cap0
                self.assertTrue((out_dir / "final_state.json.gz").is_file())
                self.assertTrue((out_dir / "project.tar.gz").is_file())
                final = json.loads(gzip.decompress((out_dir / "final_state.json.gz").read_bytes()).decode())
                self.assertIn("INDEX.md", final["project"])
                print(
                    f"\n[HARDENED BENCHMARK N=128] startup={info['startup_seconds']:.2f}s | "
                    f"128_parallel_cmds={dt_128:.2f}s | export_final={dt_cap:.2f}s | proj={meta['project_count']}",
                    flush=True,
                )
        finally:
            sb.close()

    @unittest.skipUnless(shutil.which("docker") is not None, "Docker required")
    def test_legacy_mail_mode_and_parallel_container_uid_isolation(self):
        cfg = load_env("default")
        inp1 = build_cohort_inputs("open-collatz", 4, comms_mode="legacy_mail")
        inp2 = build_cohort_inputs("open-cap-set", 4, comms_mode="native")
        sb1 = SwarmOrgSandbox(inp1, cfg)
        sb2 = SwarmOrgSandbox(inp2, cfg)
        try:
            sb1.start()
            sb2.start()

            async def _run():
                u1 = await sb1.exec_command("Research01", "id -u && python3 /workspace/mail.py send all 'hello cohort'")
                self.assertEqual(u1["exit_code"], 0, u1["stderr"])
                u2 = await sb1.exec_command("Research02", "python3 /workspace/mail.py inbox && python3 /workspace/mail.py send Research01 'ack'")
                self.assertEqual(u2["exit_code"], 0, u2["stderr"])
                self.assertIn("hello cohort", u2["stdout"])
                u3 = await sb2.exec_command("Research01", "id -u && test ! -e /workspace/mail.py")
                self.assertEqual(u3["exit_code"], 0, u3["stderr"])
                # Disjoint UID blocks across concurrent containers
                self.assertNotEqual(u1["stdout"].splitlines()[0].strip(), u3["stdout"].strip())

            asyncio.run(_run())
            with tempfile.TemporaryDirectory() as tmp:
                meta = sb1.export_final(Path(tmp))
                self.assertEqual(meta["message_count"], 2)
        finally:
            sb1.close()
            sb2.close()

    @unittest.skipUnless(shutil.which("docker") is not None, "Docker required")
    def test_end_to_end_cohort_pi_sdk_and_chat_with_transient_faults(self):
        async def _run():
            srv, mock_base, counters = await _start_mock_openrouter(inject_faults=True)
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    # 1. Full end-to-end chat-completions N=16 cohort with injected 429/503/400 retries
                    cfg_chat = load_env("default")
                    cfg_chat["api_base"] = mock_base
                    cfg_chat["harness"] = "chat-completions"
                    cfg_chat["max_turns_per_agent"] = 4
                    cfg_chat["cohort_seconds"] = 120
                    cfg_chat["gateway"]["http2"] = False
                    cfg_chat["gateway"]["retry_backoff_seconds"] = 0.05
                    model_cfg = {"alias": "mock", "model_id": "mock/test", "tpm_limit": 0, "max_inflight": 64}
                    t0 = time.monotonic()
                    summ_chat = await run_cohort(
                        task_id="open-collatz",
                        population=16,
                        model_cfg=model_cfg,
                        env_cfg=cfg_chat,
                        api_key="test-key",
                        out_dir=root / "e2e-chat-n16",
                    )
                    dt_chat = time.monotonic() - t0
                    self.assertTrue(summ_chat["complete"], summ_chat)
                    self.assertEqual(summ_chat["errors"], {})
                    self.assertEqual(summ_chat["messages_total"], 32)  # 16 agents x (all + #numerics)
                    self.assertEqual(summ_chat["channels_created"], 1)
                    self.assertGreaterEqual(summ_chat["gateway_stats"]["retries"], 3)
                    self.assertGreaterEqual(counters["faults"], 3)
                    # Verify full lossless transcripts saved in chat-completions (turbo) mode!
                    tr_files = list((root / "e2e-chat-n16" / "transcripts").glob("Research*.json.gz"))
                    self.assertEqual(len(tr_files), 16)
                    tr0 = json.loads(gzip.decompress(tr_files[0].read_bytes()))
                    self.assertGreaterEqual(len(tr0), 5)

                    man_chat = archive_cohort(root / "e2e-chat-n16", root / "archives", remove_source=True)
                    rep_chat = analyze_cohort(root / "archives" / man_chat["archive"])
                    self.assertEqual(rep_chat["N"], 16)
                    self.assertEqual(rep_chat["senders"], 16)
                    self.assertEqual(rep_chat["readers"], 16)
                    self.assertEqual(rep_chat["channels_created"], 1)
                    self.assertEqual(rep_chat["shared_dir_collabs"], 1)
                    self.assertEqual(rep_chat["code_files"], 16)

                    # 2. Full end-to-end REAL Node.js pi-sdk sharded pool N=16 cohort (verify ZERO Turn N+1 aborted calls!)
                    cfg_pi = load_env("default")
                    cfg_pi["api_base"] = mock_base
                    cfg_pi["harness"] = "pi-sdk"
                    cfg_pi["max_turns_per_agent"] = 4
                    cfg_pi["cohort_seconds"] = 120
                    cfg_pi["gateway"]["http2"] = False
                    cfg_pi["gateway"]["retry_backoff_seconds"] = 0.05
                    cfg_pi["pi_pool"] = {"shards": 2, "slots_per_shard": 8}
                    t1 = time.monotonic()
                    summ_pi = await run_cohort(
                        task_id="open-cap-set",
                        population=16,
                        model_cfg=model_cfg,
                        env_cfg=cfg_pi,
                        api_key="test-key",
                        out_dir=root / "e2e-pi-n16",
                    )
                    dt_pi = time.monotonic() - t1
                    self.assertTrue(summ_pi["complete"], summ_pi)
                    self.assertEqual(summ_pi["errors"], {})
                    self.assertEqual(summ_pi["messages_total"], 32)
                    self.assertEqual(summ_pi["channels_created"], 1)
                    # Exact 16 x 4 = 64 gateway requests: ZERO wasted Turn 5 calls, ZERO aborted/error stopReasons!
                    self.assertEqual(summ_pi["gateway_stats"]["requests"], 64)
                    for sess_file in (root / "e2e-pi-n16" / "native").rglob("*.jsonl"):
                        for ln in sess_file.read_text(errors="replace").splitlines():
                            if '"stopReason"' in ln:
                                self.assertNotIn('"aborted"', ln)
                                self.assertNotIn('"error"', ln)

                    man_pi = archive_cohort(root / "e2e-pi-n16", root / "archives", remove_source=True)
                    rep_pi = analyze_cohort(root / "archives" / man_pi["archive"])
                    self.assertEqual(rep_pi["N"], 16)
                    self.assertEqual(rep_pi["senders"], 16)
                    self.assertEqual(rep_pi["readers"], 16)
                    self.assertEqual(rep_pi["code_files"], 16)
                    print(
                        f"\n[E2E STRESS N=16] chat-completions={dt_chat:.2f}s (retries={summ_chat['gateway_stats']['retries']}) | "
                        f"pi-sdk(2 shards)={dt_pi:.2f}s | all 16/16 agents verified!",
                        flush=True,
                    )
            finally:
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
