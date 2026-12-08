"""Offline + live Docker integration and N=128 performance tests for SwarmOrg."""
import asyncio
import json
from pathlib import Path
import shutil
import tempfile
import time
import unittest

from swarmorg.analyze import analyze_cohort
from swarmorg.config import compute_account_memory_mb, load_env, select_models
from swarmorg.gateway import SharedGateway, _parse_reset_seconds
from swarmorg.matrix import archive_cohort, build_plan
from swarmorg.open_research import TASKS, build_cohort_inputs
from swarmorg.sandbox import SwarmOrgSandbox


class SwarmOrgUnitTests(unittest.TestCase):
    def test_declarative_configs_and_oss_guard(self):
        cfg = load_env("default")
        self.assertEqual(cfg["populations"], [32, 64, 128])
        self.assertTrue(cfg["oss_only"])
        models = select_models(cfg)
        self.assertEqual([m["alias"] for m in models], ["glm-flash", "kimi", "deepseek", "nemotron"])

        aurora = load_env("aurora")
        self.assertEqual(aurora["profile"], "aurora")
        self.assertEqual(aurora["scheduler"]["max_concurrent_agents"], 512)
        self.assertEqual(aurora["populations"], [32, 64, 128])

        # Unknown / paid rejection
        with self.assertRaises(ValueError):
            select_models(cfg, ["nonexistent-paid-model"])
        cfg["models"]["paid-demo"] = {"model_id": "openai/demo", "free_oss": False}
        with self.assertRaises(ValueError):
            select_models(cfg, ["paid-demo"], oss_only=True)

    def test_ten_open_research_problems_and_plan(self):
        self.assertEqual(len(TASKS), 10)
        cfg = load_env("default")
        models = select_models(cfg)
        rows = build_plan(models=models, tasks=None, populations=[32, 64, 128], env_cfg=cfg)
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
            import gzip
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
    def test_execd_isolation_mail_receipts_and_n128_speed(self):
        cfg = load_env("default")
        inputs = build_cohort_inputs("open-ramsey-r55", 128)
        sb = SwarmOrgSandbox(inputs, cfg)
        try:
            info = sb.start()
            # N=128 bootstrap must finish in a few seconds (vs ~50s legacy!)
            self.assertLess(info["startup_seconds"], 20.0)

            async def _exercise():
                # 1. Run 128 concurrent commands across all 128 unprivileged UIDs simultaneously!
                t0 = time.monotonic()
                res_list = await asyncio.gather(*[
                    sb.exec_command(actor, f"id -u && test -f /workspace/task.md && echo {actor} > /workspace/mine.txt")
                    for actor in inputs["actors"]
                ])
                dt_128 = time.monotonic() - t0
                self.assertTrue(all(r["exit_code"] == 0 for r in res_list))
                self.assertEqual(len({r["stdout"].strip() for r in res_list}), 128)

                # 2. Verify private /workspace isolation across accounts
                r1 = await sb.exec_command("Research01", "cat /workspace/mine.txt")
                r2 = await sb.exec_command("Research02", "cat /workspace/mine.txt")
                self.assertEqual(r1["stdout"].strip(), "Research01")
                self.assertEqual(r2["stdout"].strip(), "Research02")

                # 3. Verify mail.py broadcast + targeted DM + causal receipts + shared /project write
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
            t_cap0 = time.monotonic()
            final = sb.capture_final()
            dt_cap = time.monotonic() - t_cap0
            self.assertIn("INDEX.md", final["project"])
            self.assertEqual(len(final["messages"]), 2)
            self.assertIn("Research01", final["receipts"])
            self.assertIn("Research02", final["receipts"])
            print(f"\n[BENCHMARK N=128] startup={info['startup_seconds']:.2f}s | 128_parallel_cmds={dt_128:.2f}s | capture_final={dt_cap:.2f}s", flush=True)
        finally:
            sb.close()


if __name__ == "__main__":
    unittest.main()
