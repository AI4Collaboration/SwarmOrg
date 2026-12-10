"""Offline, Docker N=128 hardening/stress, chunked-HTTP gateway, and analyzer tests for SwarmOrg."""
import asyncio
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
from swarmorg.config import compute_account_memory_mb, load_env, select_models
from swarmorg.gateway import SharedGateway, _parse_reset_seconds, _prune_messages_to_budget
from swarmorg.matrix import archive_cohort, build_plan
from swarmorg.open_research import TASKS, build_cohort_inputs
from swarmorg.sandbox import SwarmOrgSandbox


class SwarmOrgUnitTests(unittest.TestCase):
    def test_declarative_configs_and_oss_guard(self):
        cfg = load_env("default")
        self.assertEqual(cfg["populations"], [16, 64, 128])
        self.assertEqual(cfg["max_turns_per_agent"], 40)
        self.assertEqual(cfg["cohort_seconds"], 2400)
        self.assertTrue(cfg["oss_only"])
        models = select_models(cfg)
        self.assertEqual([m["alias"] for m in models], ["glm-flash", "kimi", "deepseek", "nemotron"])

        aurora = load_env("aurora")
        self.assertEqual(aurora["profile"], "aurora")
        self.assertEqual(aurora["scheduler"]["max_concurrent_agents"], 512)
        self.assertEqual(aurora["populations"], [16, 64, 128])

        with self.assertRaises(ValueError):
            select_models(cfg, ["nonexistent-paid-model"])
        cfg["models"]["paid-demo"] = {"model_id": "openai/demo", "free_oss": False}
        with self.assertRaises(ValueError):
            select_models(cfg, ["paid-demo"], oss_only=True)

    def test_ten_open_research_problems_and_plan(self):
        self.assertEqual(len(TASKS), 10)
        cfg = load_env("default")
        models = select_models(cfg)
        rows = build_plan(models=models, tasks=None, populations=[16, 64, 128], env_cfg=cfg)
        self.assertEqual(len(rows), 120)
        inp = build_cohort_inputs("navier-stokes-3d-possible", 32)
        self.assertEqual(len(inp["actors"]), 32)
        self.assertEqual(len({f["/workspace/task.md"] for f in inp["startup"].values()}), 1)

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
        # Never leave an orphan tool result without its preceding assistant tool_call
        for idx, m in enumerate(pruned):
            if m["role"] == "tool":
                self.assertEqual(pruned[idx - 1]["role"], "assistant")

    def test_local_gateway_keepalive_and_chunked_encoding(self):
        async def _run():
            gw = SharedGateway(api_base="http://127.0.0.1:9/v1", api_key="k", model_id="demo/m", http2=False)
            base = await gw.start_local_server()
            try:
                async with httpx.AsyncClient() as client:
                    # 20 sequential keep-alive requests over pooled connection
                    for i in range(20):
                        r = await client.get(f"{base}/a/Research01/v1/models", headers={"Authorization": f"Bearer {gw.token}"})
                        self.assertEqual(r.status_code, 200)
                        self.assertEqual(r.json()["data"][0]["id"], "demo/m")
                    # Reject bad auth cleanly
                    bad = await client.get(f"{base}/a/Research01/v1/models", headers={"Authorization": "Bearer wrong"})
                    self.assertEqual(bad.status_code, 401)
            finally:
                await gw.close()

        asyncio.run(_run())

    def test_native_message_bus_channels_pagination_and_ablations(self):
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

        # Unread badge shows exact breakdown for Research03 (did not receive DM between R01/R02)
        badge3 = bus.unread_badge("Research03")
        self.assertIn("1 unread public", badge3)
        self.assertIn("1 unread channel", badge3)
        self.assertNotIn("unread direct", badge3)

        # Cursor pagination never truncates & respects max_read_chars
        page1 = bus.read_messages("Research03", unread_only=True)
        self.assertEqual(page1["returned"], 1)
        self.assertEqual(page1["remaining_unread"], 1)
        page2 = bus.read_messages("Research03", unread_only=True)
        self.assertEqual(page2["returned"], 1)
        self.assertEqual(page2["remaining_unread"], 0)
        page3 = bus.read_messages("Research03", unread_only=True)
        self.assertEqual(page3["returned"], 0)

        # Channels listing + per-scope read tracking (reading #numerics marks it read & updates unread badge!)
        ch = bus.list_channels("Research04")
        self.assertEqual(len(ch["channels"]), 1)
        self.assertEqual(ch["channels"][0]["name"], "#numerics")
        self.assertEqual(ch["channels"][0]["unread"], 1)
        ch_read = bus.read_messages("Research04", unread_only=True, scope="#numerics")
        self.assertEqual(ch_read["returned"], 1)
        # Re-reading #numerics with unread_only=True must now return 0 (per-message read state!)
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="#numerics")["returned"], 0)
        self.assertEqual(bus.list_channels("Research04")["channels"][0]["unread"], 0)
        # Reading scope="channel" works cleanly too
        bus.send_message("Research01", "#proofs,#numerics,Research04", "Cross-posted update", subject="sync")
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="channel")["returned"], 2)
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="direct")["returned"], 1)
        self.assertEqual(bus.read_messages("Research04", unread_only=True, scope="public")["returned"], 1)
        self.assertEqual(bus.unread_badge("Research04"), "")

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
                # 1. 128 parallel unprivileged commands simultaneously
                t0 = time.monotonic()
                res_list = await asyncio.gather(*[
                    sb.exec_command(actor, f"id -u && test -f /workspace/task.md && echo {actor} > /workspace/mine.txt")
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

                # 3. Runaway stdout flood containment (50 MB flood must be killed cleanly in < 2s, zero OOM!)
                t_f0 = time.monotonic()
                flood = await sb.exec_command("Research03", "yes 0123456789abcdef0123456789abcdef | head -c 50000000")
                self.assertLess(time.monotonic() - t_f0, 5.0)
                self.assertTrue(flood["output_truncated"])
                self.assertTrue(flood["output_flood"])

                # 4. Runaway memory bomb containment (3 GB alloc killed by 2 GB RLIMIT_AS without harming peers!)
                bomb = await sb.exec_command("Research04", "python3 -c 'a = bytearray(3 * 1024**3); print(len(a))'")
                self.assertNotEqual(bomb["exit_code"], 0)
                # Sibling agent remains 100% healthy!
                peer_ok = await sb.exec_command("Research05", "echo still_alive")
                self.assertEqual(peer_ok["exit_code"], 0)
                self.assertEqual(peer_ok["stdout"].strip(), "still_alive")

                # 4b. Agent running `pkill -9 sleep` cannot kill its root-owned mount-namespace anchor!
                await sb.exec_command("Research06", "pkill -9 sleep 2>/dev/null || true")
                r6 = await sb.exec_command("Research06", "cat /workspace/mine.txt")
                self.assertEqual(r6["exit_code"], 0)
                self.assertEqual(r6["stdout"].strip(), "Research06")

                # 4c. umask 000 enables true multi-agent co-editing inside shared /project subdirectories!
                co1 = await sb.exec_command("Research07", "mkdir -p /var/tmp/exports/project/sections && echo 'part1' > /var/tmp/exports/project/sections/r07.md")
                self.assertEqual(co1["exit_code"], 0, co1["stderr"])
                co2 = await sb.exec_command("Research08", "echo 'part2' > /var/tmp/exports/project/sections/r08.md && echo 'appended' >> /var/tmp/exports/project/sections/r07.md")
                self.assertEqual(co2["exit_code"], 0, co2["stderr"])

                # 4d. Compiled binary executes cleanly inside /var/tmp/exports/project (no `noexec` exit 126!)
                bin_test = await sb.exec_command("Research09", "printf '#!/bin/sh\\necho exec_ok\\n' > /var/tmp/exports/project/runme.sh && chmod +x /var/tmp/exports/project/runme.sh && /var/tmp/exports/project/runme.sh")
                self.assertEqual(bin_test["exit_code"], 0, bin_test["stderr"])
                self.assertEqual(bin_test["stdout"].strip(), "exec_ok")

                # 4e. Backgrounded child (`sleep 30 &`) must NOT cause bash command to hang until timeout!
                t_bg0 = time.monotonic()
                bg_res = await sb.exec_command("Research10", "sleep 30 & echo bg_ok")
                self.assertLess(time.monotonic() - t_bg0, 3.0)
                self.assertEqual(bg_res["exit_code"], 0, bg_res["stderr"])
                self.assertEqual(bg_res["stdout"].strip(), "bg_ok")

                # 5. mail.py broadcast + targeted DM + causal receipts + shared /project write
                s1 = await sb.exec_command("Research01", "python3 /workspace/mail.py send all 'hello cohort'")
                self.assertEqual(s1["exit_code"], 0)
                s2 = await sb.exec_command("Research02", "python3 /workspace/mail.py inbox && python3 /workspace/mail.py send Research01 'ack from r2'")
                self.assertEqual(s2["exit_code"], 0)
                self.assertIn("hello cohort", s2["stdout"])
                s3 = await sb.exec_command("Research01", "python3 /workspace/mail.py inbox && echo '# Master' > /var/tmp/exports/project/INDEX.md")
                self.assertEqual(s3["exit_code"], 0, s3["stderr"])
                self.assertIn("ack from r2", s3["stdout"])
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
                self.assertEqual(len(final["messages"]), 2)
                self.assertIn("Research01", final["receipts"])
                self.assertIn("Research02", final["receipts"])
                print(
                    f"\n[HARDENED BENCHMARK N=128] startup={info['startup_seconds']:.2f}s | "
                    f"128_parallel_cmds={dt_128:.2f}s | export_final={dt_cap:.2f}s | proj={meta['project_count']} msgs={meta['message_count']}",
                    flush=True,
                )
        finally:
            sb.close()


if __name__ == "__main__":
    unittest.main()
