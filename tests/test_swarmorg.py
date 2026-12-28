"""Unit and Docker N=128 integration tests for SwarmOrg."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import itertools
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from swarmorg.analyze import analyze_cohort
from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.client import ChatClient, FatalProviderError
from swarmorg.comms import MessageBus
from swarmorg.run import _analyze_archives, archive_cohort, build_suite_plan, load_config, run_cohort, select_models
from swarmorg.sandbox import SwarmOrgSandbox, compute_container_memory_mb
from swarmorg.tasks import PROJECT, TASKS, build_cohort_inputs
from tests._docker import docker_test
from tests.test_objectives import constructions


class SwarmOrgUnitTests(unittest.TestCase):
    def test_team_objective_is_shared_across_tasks_and_turn_limits(self):
        openings = set()
        for task in TASKS:
            for limit in (50, 60):
                with self.subTest(task=task, limit=limit):
                    inputs = build_cohort_inputs(task, 4, max_turns=limit, command_timeout=30)
                    for actor, (prompt,) in inputs["prompts"].items():
                        common, identity = prompt.rsplit("You are ", 1)
                        self.assertEqual(identity, f"{actor}, one of 4 participants.")
                        self.assertEqual(common.split("\n\n", 1)[0], (
                            "Work together to solve the problem in /workspace/task.md. "
                            "Your team receives a single score."
                        ))
                        self.assertNotRegex(common.lower(), (
                            r"how you collaborate|work autonomously|speciali[sz]|\broles?\b|\bleaders?\b"
                        ))
                        self.assertIn(inputs["candidate_path"], common)
                        self.assertIn(f"up to {limit} turns", common)
                        self.assertIn(PROJECT, common)
                        openings.add(common.replace(inputs["candidate_path"], "<file>")
                                     .replace(f"{limit} turns", "<limit> turns"))
        self.assertEqual(len(openings), 1)

    def test_config_tasks_and_suite_plan(self):
        cfg = load_config()
        self.assertEqual(len(TASKS), 12)
        self.assertIs(cfg["oss_only"], True)
        models = select_models(cfg)
        self.assertEqual({m["model_id"] for m in models}, {
            "anthropic/claude-haiku-5.5", "anthropic/claude-opus-5.5",
            "google/gemini-4-hydrogen", "google/gemini-4-neon",
            "deepseek/deepseek-v4.1-flash-1017", "deepseek/deepseek-v4-flash",
            "z-ai/glm-5.3-flash", "z-ai/glm-5.3",
            "moonshotai/kimi-k3.1-pro",
            "nvidia/nemotron-3-ultra-550b-a55b", "nvidia/nemotron-3.5-lightning",
        })
        self.assertEqual([m["model_id"] for m in select_models(cfg, ["ultra", "lightning"])],
                         ["nvidia/nemotron-3-ultra-550b-a55b", "nvidia/nemotron-3.5-lightning"])
        self.assertFalse(any(m.get("free_oss") for m in models))
        rows = build_suite_plan(models=models, cfg=cfg)
        actual = {(r["model_cfg"]["model_id"], r["task"], r["population"], r["repeat"]) for r in rows}
        expected = set(itertools.product(
            [m["model_id"] for m in models], TASKS, (16, 64), (1, 2, 3)
        )) | set(itertools.product(
            [m["model_id"] for m in models],
            ("open-heilbronn-triangle", "open-cap-set",
             "adrs-cant-be-late", "adrs-txn-scheduling",
             "ale-ahc002", "ale-ahc004"),
            (128,), (1, 2, 3)
        ))
        self.assertEqual(actual, expected)
        self.assertEqual(len(rows), len(expected))
        self.assertGreaterEqual(compute_container_memory_mb(cfg, 16), cfg["sandbox"]["command_memory_limit_mb"])

    def test_deepseek_flash_generations_are_distinct_and_not_interchangeable(self):
        cfg = load_config()
        expected = {"ds-v4.1-flash": "deepseek/deepseek-v4.1-flash-1017",
                    "ds-v4-flash": "deepseek/deepseek-v4-flash"}
        selected = select_models(cfg, list(expected))
        self.assertEqual({m["alias"]: m["catalog_id"] for m in selected}, expected)
        self.assertEqual(select_models(cfg, list(expected.values())), selected)
        for version in ("deepseek/deepseek-v4-flash", "deepseek/deepseek-v4.1-flash-1214"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                select_models({**cfg, "model_map": {"ds-v4.1-flash": version}})

    def test_message_bus_channels_aliases_and_pagination(self):
        actors = [f"Research{i:02d}" for i in range(1, 17)]
        bus = MessageBus(actors, max_read_chars=400)
        self.assertTrue(bus.send_message("Research01", "all", "hello all")["ok"])
        self.assertTrue(bus.send_message("Research01", "R02,#numerics", "check lp", subject="tip")["ok"])
        self.assertIn("1 unread direct", bus.unread_badge("Research02"))
        self.assertIn("1 unread channel", bus.unread_badge("Research02"))
        r1 = bus.read_messages("Research02", scope="direct")
        self.assertEqual(r1["returned"], 1)
        self.assertEqual(bus.read_messages("Research02", scope="direct")["returned"], 0)
        chs = bus.list_channels("Research03")["channels"]
        self.assertEqual(chs[0]["name"], "#numerics")
        self.assertEqual(chs[0]["unread"], 1)

    def test_client_400_adaptation_and_cost_guardrail(self):
        seen_keys: list[set[str]] = []

        class StrictHandler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen_keys.append(set(body))
                if "reasoning_effort" in body:
                    self.send_response(400); self.end_headers()
                    self.wfile.write(b'{"error":"Unsupported parameter: reasoning_effort"}'); return
                if "max_tokens" in body:
                    self.send_response(400); self.end_headers()
                    self.wfile.write(b'{"error":"Use max_completion_tokens instead of max_tokens"}'); return
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(json.dumps({"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": {"total_tokens": 20, "cost": 0.5}}).encode())

        srv = ThreadingHTTPServer(("127.0.0.1", 0), StrictHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            async def _go():
                cli = ChatClient(api_base=f"http://127.0.0.1:{srv.server_port}/v1", api_key="k", model_id="m", max_retries=5, max_run_cost_usd=0.25)
                try:
                    res = await cli.chat_completion({"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 64, "reasoning_effort": "medium"})
                    self.assertEqual(res["choices"][0]["message"]["content"], "ok")
                    with self.assertRaises(FatalProviderError):
                        await cli.chat_completion({"model": "m", "messages": [{"role": "user", "content": "hi"}]})
                finally:
                    await cli.close()
            asyncio.run(_go())
            self.assertEqual(len(seen_keys), 3)
            self.assertIn("max_completion_tokens", seen_keys[-1])
        finally:
            srv.shutdown(); srv.server_close()


@docker_test
class SwarmOrgDockerIntegrationTests(unittest.TestCase):
    def test_n128_isolation_coauthoring_and_fault_containment(self):
        cfg = load_config()
        inputs = build_cohort_inputs("open-cap-set", 128)
        sb = SwarmOrgSandbox(inputs, cfg)
        try:
            opens = []
            sb.on_project_open = opens.append
            info = sb.start()
            self.assertLess(info["startup_seconds"], 10.0)

            async def _checks():
                t0 = time.monotonic()
                outs = await asyncio.gather(*(sb.exec_command(a, f"echo {a} > /workspace/me.txt && cat /workspace/me.txt") for a in inputs["actors"]))
                dt = time.monotonic() - t0
                self.assertTrue(all(r["exit_code"] == 0 and r["stdout"].strip() == a for r, a in zip(outs, inputs["actors"])))
                self.assertEqual(opens, [])  # private workspaces are not observed
                # Cross-UID co-authoring in /var/tmp/exports/project (protected_regular=2 check!)
                r1 = await sb.exec_command("Research01", "echo line1 > /var/tmp/exports/project/shared.md", turn=8)
                r2 = await sb.exec_command("Research02", "echo line2 >> /var/tmp/exports/project/shared.md && cat /var/tmp/exports/project/shared.md", turn=2)
                self.assertEqual(r1["exit_code"], 0)
                self.assertEqual(r2["exit_code"], 0)
                self.assertIn("line1", r2["stdout"])
                self.assertIn("line2", r2["stdout"])
                self.assertEqual([(x["actor"], x["turn"], x["path"]) for x in opens], [
                    ("Research01", 8, "shared.md"), ("Research02", 2, "shared.md")])
                await asyncio.gather(*(sb.exec_command(a, "cat /var/tmp/exports/project/shared.md", turn=9)
                                       for a in inputs["actors"]))
                self.assertCountEqual([x["actor"] for x in opens if x["turn"] == 9], inputs["actors"])
                self.assertEqual(len({x["inode"] for x in opens}), 1)
                # Output-flood, timeout & full-/tmp containment
                rf = await sb.exec_command("Research03", "yes AAAAA", timeout=10.0)
                self.assertTrue(rf["output_flood"] and rf["exit_code"] == 137)
                rt = await sb.exec_command("Research04", "sleep 30", timeout=1.0)
                self.assertTrue(rt["timed_out"] and rt["exit_code"] == 124)
                await sb.exec_command("Research05", "dd if=/dev/zero of=/tmp/fill bs=1M 2>/dev/null || true", timeout=10.0)
                rrec = await sb.exec_command("Research05", "rm -f /tmp/fill && echo recovered", timeout=10.0)
                self.assertTrue(rrec.get("ok") and rrec["exit_code"] == 0 and rrec["stdout"].strip() == "recovered")
                # 128 concurrent actors detaching background jobs must leave zero stragglers,
                # and kill_actor must stay responsive while all 128 actors execute.
                bg_outs = await asyncio.gather(*(
                    sb.exec_command(a, "nohup sh -c 'sleep 30' >/dev/null 2>&1 </dev/null & echo $! > /workspace/bg.pid")
                    for a in inputs["actors"]
                ))
                self.assertTrue(all(r["exit_code"] == 0 for r in bg_outs))
                busy = [asyncio.create_task(sb.exec_command(a, "sleep 0.3", timeout=5.0)) for a in inputs["actors"]]
                kills = await asyncio.gather(*(sb.kill_actor(a) for a in inputs["actors"][:8]))
                await asyncio.gather(*busy)
                self.assertTrue(all(k.get("ok") for k in kills))
                stragglers = await sb.exec_command("Research01", "ps -eo args= | grep -c '[s]leep 30' || true")
                self.assertEqual(stragglers["stdout"].strip(), "0")
                print(f"\n[N=128 SANDBOX] startup={info['startup_seconds']:.2f}s | 128_cmds={dt:.2f}s | cross-UID & containment OK")

            asyncio.run(_checks())
            with tempfile.TemporaryDirectory() as td:
                exp = sb.export_final(Path(td))
                self.assertGreaterEqual(exp["project_count"], 3)
                self.assertEqual(exp["project_open_count"], 130)
                self.assertTrue((Path(td) / "project.tar.gz").is_file())
        finally:
            sb.close()

    def test_e2e_n16_cohort_with_retries_archiving_and_analysis(self):
        calls = {"n": 0}
        sent_clocks = []
        lock = threading.Lock()
        packed = json.dumps(constructions()["open-cap-set"])
        command = f"echo hi > /var/tmp/exports/project/note_$(id -u).md; echo '{packed}' > candidate.json"

        class MockAPI(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                with lock:
                    calls["n"] += 1
                    idx = calls["n"]
                if idx in (2, 5):
                    self.send_response(429); self.send_header("Retry-After", "0.05"); self.end_headers(); return
                msgs = body["messages"]
                sent_clocks.extend(m["_clock"] for m in msgs if "_clock" in m)
                turn = sum(1 for m in msgs if m.get("role") == "assistant")
                if turn == 0:
                    amsg = {"role": "assistant", "content": None, "tool_calls": [
                        {"id": f"c_{idx}_1", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": command})}},
                        {"id": f"c_{idx}_2", "type": "function", "function": {"name": "send_message", "arguments": json.dumps({"to": "#verify", "body": "posted note"})}},
                    ]}
                else:
                    amsg = {"role": "assistant", "content": "Done."}
                self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(json.dumps({"model": "test-model", "choices": [{"message": amsg}],
                                            "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50,
                                                      "prompt_tokens_details": {"cached_tokens": 30 if turn else 0,
                                                                                "cache_write_tokens": 0 if turn else 30},
                                                      "cost": 0.0001}}).encode())

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockAPI)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cfg = load_config()
            cfg.update({"api_base": f"http://127.0.0.1:{srv.server_port}/v1", "max_turns_per_agent": 2, "thinking_level": "none", "cohort_seconds": 120})
            cfg["models"] = {"fixture": {"model_id": "test-model", "max_inflight": 16}}
            cfg["model_map"] = {"fixture": "test-deployment"}
            with tempfile.TemporaryDirectory() as td:
                run_dir, arc_dir = Path(td) / "run", Path(td) / "arc"
                summ = asyncio.run(run_cohort(task_id="open-cap-set", population=16, model_cfg=select_models(cfg)[0],
                                              cfg=cfg, api_key="k", out_dir=run_dir))
                self.assertTrue(summ["complete"])
                self.assertEqual(summ["messages"], 16)
                self.assertFalse(sent_clocks)
                man = archive_cohort(run_dir, arc_dir)
                rep = analyze_cohort(arc_dir / man["archive"], include_scores=True, audit_turns=True)
                self.assertIn("timeline.jsonl", man["files"])
                self.assertEqual(rep["timeline"]["project_opens"], 16)
                first = rep["timeline"]["first_project_open"]
                self.assertEqual({v["actor"] for v in first.values()}, set(summ["finished"]))
                for entry in first.values():
                    exit_info = rep["turn_budget"]["agents"][entry["actor"]]["exit"]
                    self.assertEqual(entry["turn"], 1)
                    self.assertLess(entry["seq"], exit_info["seq"])
                    self.assertLessEqual(entry["elapsed_ns"], exit_info["elapsed_ns"])
                self.assertEqual(rep["matrix_sha256"], man["matrix_sha256"])
                self.assertEqual((rep["model"], rep["catalog_id"], rep["model_id"]),
                                 ("fixture", "test-model", "test-deployment"))
                self.assertEqual(rep["served_models"], {"test-model": 32})
                self.assertEqual(rep["model_identity"], "matched")
                self.assertEqual(rep["N"], 16)
                self.assertEqual(rep["channels_created"], 1)
                self.assertEqual(rep["proj_new"], 16)
                self.assertTrue((arc_dir / man["archive"]).is_file())
                self.assertEqual(rep["usage"]["responses"], 32)
                self.assertEqual(rep["usage"]["hinted_responses"], 32)
                self.assertEqual(rep["usage"]["bash_timed_calls"], 16)
                self.assertEqual(rep["usage"]["cache_write_tokens"], 480)
                self.assertEqual(rep["performance"]["cache_read_fraction"], 0.375)
                self.assertEqual(rep["performance"]["cache_hit_fraction"], 0.5)
                self.assertAlmostEqual(rep["performance"]["cost_usd"], 0.0032)
                self.assertGreater(rep["performance"]["output_tokens_per_second"], 0)
                self.assertEqual(rep["stop_counts"], {"final_answer": 16})
                self.assertEqual(rep["progress"]["tokens"], 1600)
                self.assertEqual(rep["progress"]["counts"], {"computed": 1, "duplicate": 15})
                self.assertEqual(rep["progress"]["best"]["value"], 4)
                self.assertIn("progress.jsonl", man["files"])
                with patch("swarmorg.run.analyze_cohort", wraps=analyze_cohort) as score:
                    _analyze_archives(arc_dir)
                    _analyze_archives(arc_dir)
                    score.assert_called_once()
                    with (arc_dir / man["archive"]).open("ab") as fh:
                        fh.write(b"unexpected bytes")
                    with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                        _analyze_archives(arc_dir)
        finally:
            srv.shutdown(); srv.server_close()

    def test_e2e_adrs_and_ale_capture_and_isolated_docker_scoring(self):
        private_root = (Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private")
        self.assertTrue((private_root / "manifest.json").is_file(),
                        "Run `python3.12 scripts/prepare-benchmarks` before Docker CI")
        adrs_cmd = (
            "test ! -e /opt/swarmorg/private && "
            "cat <<'EOF' > /workspace/solution.py\n"
            "class SpotPolicy:\n"
            "    def reset(self): pass\n"
            "    def step(self, hs, lc, el, wd, th, dh, oh, gap, hist):\n"
            "        if dh - el <= (th - wd) + oh + 2 * gap: return 'ON_DEMAND'\n"
            "        return 'SPOT' if hs else 'NONE'\n"
            "EOF\n"
            "python3 /opt/swarmorg/benchmarks/eval_worker.py --task adrs-cant-be-late --solution /workspace/solution.py --split dev"
        )
        ale_cmd = (
            "test ! -e /opt/swarmorg/private && "
            "cat <<'EOF' > /workspace/solution.cpp\n"
            "#include <iostream>\n"
            "int main() { std::cout << \"\\n\"; return 0; }\n"
            "EOF\n"
            "python3 /opt/swarmorg/benchmarks/eval_worker.py --task ale-ahc002 --solution /workspace/solution.cpp --split dev"
        )
        cfg = load_config()
        cfg.update(api_base="https://gateway.invalid/v1", max_turns_per_agent=2, cohort_seconds=120)
        cfg["models"] = {"fixture": {"model_id": "fixture"}}
        model = select_models(cfg)[0]
        with tempfile.TemporaryDirectory() as td, BenchmarkEvaluator(
            private_root, cache_path=Path(td) / "eval-cache.json"
        ) as evaluator:
            for task_id, cmd in (("adrs-cant-be-late", adrs_cmd), ("ale-ahc002", ale_cmd)):
                with self.subTest(task=task_id):
                    async def respond(req, command=cmd):
                        turn = sum(m["role"] == "assistant" for m in req["messages"])
                        if turn == 0:
                            msg = {"role": "assistant", "tool_calls": [{"id": "c1", "function": {
                                "name": "bash", "arguments": json.dumps({"command": command})}}]}
                            fr = "tool_calls"
                        else:
                            msg, fr = {"role": "assistant", "content": "done"}, "stop"
                        return {"model": "fixture", "usage": {"total_tokens": 10},
                                "choices": [{"message": msg, "finish_reason": fr}]}

                    run_dir = Path(td) / task_id
                    arc_dir = Path(td) / f"{task_id}-arc"
                    summ = asyncio.run(run_cohort(task_id=task_id, population=2, model_cfg=model, cfg=cfg,
                                                  api_key="k", out_dir=run_dir,
                                                  client=Mock(chat_completion=respond)))
                    self.assertTrue(summ["complete"], summ.get("errors"))
                    man = archive_cohort(run_dir, arc_dir)
                    rep = analyze_cohort(arc_dir / man["archive"], include_scores=True, audit_turns=True,
                                         evaluator=evaluator)
                    self.assertEqual(rep["progress"]["counts"], {"evaluated": 1, "duplicate": 1})
                    best = rep["progress"]["best"]
                    self.assertTrue(best["held_out_valid"])
                    self.assertIsNotNone(best["dev_score"])
                    self.assertIsNotNone(best["value"])


if __name__ == "__main__":
    unittest.main()
