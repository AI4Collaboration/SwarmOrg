"""Unit tests for reference API pricing, rollout cost/CoT summaries, and offline eval persistence."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from swarmorg import analyze, cot_monitor, environment, pilot_timing, pricing, run, settings
from swarmorg.benchmarks import BenchmarkEvaluator


CAP = "open-cap-set"
ALE = "ale-ahc004"
CAP_JSON = '{"vectors":["00000000","00000001"]}'
ALE_CODE = "int main() { return 0; }\n"


class PricingMathTests(unittest.TestCase):
    def test_missing_metering_is_not_a_zero_price_and_reported_cost_is_preserved(self):
        usage = dict(responses=2, prompt_tokens=50, completion_tokens=30, cost_usd=0.13,
                     prompt_reports=2, completion_reports=2, cost_reports=2)
        def estimate(**overrides):
            return pricing.estimate_cohort_cost({"model": "terra"}, {"usage": {"A": dict(usage, **overrides)}})
        self.assertEqual(estimate()["provider_reported_usd"], 0.13)
        self.assertIsNone(estimate(cost_reports=1)["provider_reported_usd"])
        self.assertIsNone(estimate(missing_usage_responses=1)["total_usd"])
        self.assertIsNone(estimate(completion_reports=1)["total_usd"])
        self.assertGreater(estimate()["total_usd"], 0)

    def test_non_overlapping_tokens_and_thinking_subset_on_opus_and_sonnet(self):
        key, rate, basis = pricing.lookup_rate("anthropic/claude-opus-5.6")
        self.assertEqual(key, "claude-opus-5.6")
        self.assertEqual(basis, pricing.PRICING_EDITION)
        assert rate is not None

        # prompt_tokens=100,000 total: 70,000 cached read + 20,000 cache write + 10,000 uncached
        # completion_tokens=5,000 total (of which 3,500 are thinking/reasoning tokens)
        part = pricing.step_cost_breakdown(
            {
                "prompt_tokens": 100_000,
                "cached_tokens": 70_000,
                "cache_write_tokens": 20_000,
                "completion_tokens": 5_000,
                "reasoning_tokens": 3_500,
            },
            rate,
        )
        self.assertEqual(part["uncached_input_tokens"], 10_000)
        # 10k * $4/1M = $0.04; 70k * $0.20/1M = $0.014; 20k * $5/1M = $0.10; 5k * $20/1M = $0.10
        self.assertAlmostEqual(part["uncached_input_usd"], 0.04)
        self.assertAlmostEqual(part["cache_read_usd"], 0.014)
        self.assertAlmostEqual(part["cache_write_usd"], 0.10)
        self.assertAlmostEqual(part["output_usd"], 0.10)
        self.assertAlmostEqual(part["reasoning_subset_usd"], 0.07)
        self.assertAlmostEqual(part["visible_output_usd"], 0.03)
        # Thinking is NOT double-counted on top of output_usd:
        self.assertAlmostEqual(part["total_usd"], 0.254)
        self.assertFalse(part["long_context"])
        # Without caching, 100k input at $4/1M = $0.40 vs ($0.04 + $0.014 + $0.10 = $0.154) -> $0.246 saved
        self.assertAlmostEqual(part["cache_net_savings_usd"], 0.246)

    def test_openai_short_vs_long_context_threshold_on_astra(self):
        key, rate, _ = pricing.lookup_rate("astra")
        self.assertEqual(key, "gpt-6.3-astra")
        assert rate is not None

        short_step = pricing.step_cost_breakdown(
            {"prompt_tokens": 200_000, "cached_tokens": 100_000, "completion_tokens": 10_000, "reasoning_tokens": 8_000},
            rate,
        )
        self.assertFalse(short_step["long_context"])
        # <=272K: 100k * $8/1M ($0.80) + 100k * $0.40/1M ($0.04) + 10k * $40/1M ($0.40) = $1.24
        self.assertAlmostEqual(short_step["total_usd"], 1.24)

        long_step = pricing.step_cost_breakdown(
            {"prompt_tokens": 300_000, "cached_tokens": 100_000, "completion_tokens": 10_000, "reasoning_tokens": 8_000},
            rate,
        )
        self.assertTrue(long_step["long_context"])
        # >272K: 200k * $16/1M ($3.20) + 100k * $0.80/1M ($0.08) + 10k * $60/1M ($0.60) = $3.88
        self.assertAlmostEqual(long_step["total_usd"], 3.88)

    def test_custom_price_table_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            override_path = Path(tmp) / "rates.json"
            override_path.write_text(json.dumps({
                "claude-sonnet-5.6": {"input": 1.5, "cached_input": 0.15, "cache_write": 1.5, "output": 7.5}
            }))
            key, rate, basis = pricing.lookup_rate("sonnet", price_table=override_path)
            self.assertEqual(key, "claude-sonnet-5.6")
            self.assertEqual(basis, "override")
            assert rate is not None
            self.assertEqual(rate.output, 7.5)

        # Inline JSON strings exceeding 255 bytes must not hit Linux ENAMETOOLONG on Path.is_file().
        long_inline = json.dumps({
            f"custom-model-{i:02d}": {"input": 1.0, "cached_input": 0.1, "cache_write": 1.0, "output": 4.0}
            for i in range(10)
        })
        self.assertGreater(len(long_inline), 300)
        with patch.dict("os.environ", {"SWARMORG_PRICE_TABLE": long_inline}):
            key, rate, basis = pricing.lookup_rate("custom-model-07")
            self.assertEqual((key, basis), ("custom-model-07", "override"))
            assert rate is not None
            self.assertEqual(rate.output, 4.0)
        for bad_table in (
            '{"opus":{"input":-1,"output":5}}',
            '{"opus":{"input":1,"output":"NaN"}}',
            '{"opus":{"input":1,"output":2},"opus":{"input":3,"output":4}}',
        ):
            with self.assertRaises(ValueError):
                pricing.lookup_rate("opus", price_table=bad_table)
        for bedrock_id, expected in (
            ("global.anthropic.claude-opus-5-6", "claude-opus-5.6"),
            ("us.anthropic.claude-sonnet-5-6-v1:0", "claude-sonnet-5.6"),
        ):
            canon, rate, basis = pricing.lookup_rate(bedrock_id)
            self.assertEqual((canon, basis), (expected, pricing.PRICING_EDITION))
            self.assertIsNotNone(rate)

    def test_catalog_uses_supported_providers_and_pricing(self):
        from swarmorg import axonhub_agent

        closed_providers = {"anthropic", "openai", "google"}
        allowed_oss_providers = {"deepseek", "nvidia"}

        for cfg_rel in ("config.json", "swarmorg/config.json"):
            cfg = json.loads((Path(__file__).resolve().parents[1] / cfg_rel).read_text())
            all_entries = cfg["models"]
            self.assertEqual({a: m["model_id"] for a, m in all_entries.items()}, axonhub_agent.DEFAULT_MODELS)
            for alias, entry in all_entries.items():
                mid = entry["model_id"]
                self.assertNotIn(alias, {"ds-v4-flash", "hydrogen", "haiku", "luna", "glm-flash", "qwen"})
                self.assertNotIn(
                    mid,
                    {
                        "deepseek/deepseek-v4-flash",
                        "google/gemini-4-hydrogen",
                        "anthropic/claude-haiku-5.5",
                        "openai/gpt-6-luna",
                    },
                )
                provider = mid.split("/", 1)[0]
                self.assertIn(provider, closed_providers | allowed_oss_providers, f"Unexpected provider for {alias}: {mid}")
                canon, rate, basis = pricing.lookup_rate(alias)
                self.assertIsNotNone(rate, f"Missing pricing rate for {alias} ({mid})")
                self.assertEqual(basis, pricing.PRICING_EDITION)

        oss_providers_present = {
            entry["model_id"].split("/", 1)[0]
            for entry in json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text())["models"].values()
        } - closed_providers
        self.assertEqual(oss_providers_present, allowed_oss_providers)

        for alias, mid in axonhub_agent.DEFAULT_MODELS.items():
            self.assertNotIn(alias, {"ds-v4-flash", "hydrogen", "haiku", "luna", "glm-flash", "qwen"})
            _, rate, _ = pricing.lookup_rate(alias)
            self.assertIsNotNone(rate, f"Missing rate for adapter model {alias}")


class RolloutAndEvalPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    async def test_rollout_saves_estimated_cost_cot_adapter_models_and_full_eval_artifacts(self):
        cfg = environment._config([CAP, ALE], Path("examples/portfolio-main.json"), 2)
        cfg["portfolio"]["release_seconds"] = {}
        cfg["portfolio"]["freeze_on_acceptance"] = False
        cfg["portfolio"]["stagger_seconds"] = 0
        cfg["portfolio"]["delivery_delay_seconds"] = 0
        cfg.update(
            max_turns_per_agent=4,
            cohort_seconds=30,
            cohort_idle_seconds=10,
            command_timeout_seconds=5,
            response_bash_seconds=10,
            size_cell={
                "id": "opus-s11-b1-n2",
                "phase": "pilot",
                "model": "opus",
                "seed": 11,
                "bundle": 1,
                "population": 2,
                "arm": "interactive",
                "tasks": [CAP, ALE],
                "graders": 2,
            },
        )

        sb = Mock()
        sb.image_id = "sha256:testimage"
        sb.public_sha256 = "pubsha"
        sb.start = Mock(return_value={"image_id": "sha256:testimage", "public_sha256": "pubsha"})
        sb.start_releases = Mock()
        sb.kill_actor = AsyncMock()
        def _export_final(out_dir):
            import gzip as _gz
            import tarfile as _tf
            state = {"project": {"sol.cpp": {"owner": "Research01", "sha256": "abc"}}, "project_open_count": 0}
            (out_dir / "final_state.json.gz").write_bytes(_gz.compress(json.dumps(state).encode()))
            with _tf.open(out_dir / "project.tar.gz", "w:gz"):
                pass
            return state

        sb.export_final = Mock(side_effect=_export_final)
        sb.exec_command = AsyncMock(return_value={"ok": True, "exit_code": 0, "stdout": "ok\n", "stderr": "", "elapsed_ms": 5})

        def _snap(actor, path):
            if path == CAP:
                return {"ok": True, "candidate": CAP_JSON}
            return {"ok": True, "candidate": ALE_CODE}

        sb.close = Mock()
        sb.setup = AsyncMock()
        sb.snapshot = AsyncMock(side_effect=_snap)
        sb.evaluate_candidate = AsyncMock(
            return_value={
                "ok": True,
                "verdict": {
                    "valid": True,
                    "score": 2500000.0,
                    "details": {"quality_metric": "total_score", "total_score": 2500000.0, "n_cases": 5},
                },
            }
        )

        turn_counter = {"Research01": 0, "Research02": 0}

        def make_agent(member, prompt, tools):
            async def step(results):
                turn_counter[member] += 1
                t = turn_counter[member]
                pilot_timing.record_api(
                    40.0,
                    status=200,
                    prompt_tokens=10_000,
                    cached_tokens=5_000,
                    cache_write_tokens=1_000,
                    completion_tokens=1_000,
                    reasoning_tokens=600,
                    total_tokens=11_000,
                )
                if member == "Research01" and t == 1:
                    return {
                        "actions": [("submit_evaluation", {"task": CAP})],
                        "reasoning_content": "I will claim open-cap-set and submit an initial cap set.",
                        "adapter_model": "claude-opus-5-6",
                    }
                if member == "Research02" and t == 1:
                    return {
                        "actions": [("submit_evaluation", {"task": ALE})],
                        "reasoning_content": "I will handle ale-ahc004 while Research01 works on open-cap-set.",
                        "adapter_model": "claude-opus-5-6",
                    }
                if t == 2:
                    return {
                        "actions": [("project_status", {})],
                        "reasoning_content": "Check delivered evaluation results before finishing.",
                        "adapter_model": "claude-opus-5-6",
                    }
                return {
                    "final": "Done.",
                    "reasoning_content": "All projects evaluated cleanly.",
                    "adapter_model": "claude-opus-5-6",
                }

            return step

        cohort_dir = self.root / "cell_out"
        pub_verdict = {
            "valid": True,
            "score": 2500000.0,
            "details": {"quality_metric": "total_score", "total_score": 2500000.0, "n_cases": 5},
        }
        with (
            patch.object(run, "SwarmOrgSandbox", return_value=sb),
            patch("swarmorg.evaluation_queue._run_public_worker", AsyncMock(return_value=pub_verdict)),
        ):
            model_cfg, = settings.select_models(cfg)
            summary = await run.run_cohort(
                task_id="portfolio",
                population=2,
                cfg=cfg,
                model_cfg=model_cfg,
                client=environment._Adapter(make_agent),
                api_key="",
                out_dir=cohort_dir,
                sandbox_budget=512,
            )

        self.assertTrue(summary["complete"], summary["errors"])
        # 1. Verify summary.json captures adapter_models, cot_summary, and estimated_cost
        self.assertEqual(summary["served_models"], {"external-agent": 6})
        self.assertEqual(summary["adapter_models"], {"claude-opus-5-6": 6})
        self.assertEqual(summary["cot_summary"]["total_turns"], 6)
        self.assertEqual(summary["cot_summary"]["cot_turns"], 6)
        self.assertEqual(summary["cot_summary"]["cot_turn_fraction"], 1.0)
        self.assertEqual(summary["cot_summary"]["actors_with_cot"], 2)

        # Per step on Opus 5.6:
        # uncached = 4,000 * $4/1M = $0.016
        # cache_read = 5,000 * $0.20/1M = $0.001
        # cache_write = 1,000 * $5/1M = $0.005
        # output = 1,000 * $20/1M = $0.020
        # per step = $0.042; 6 steps total = $0.252
        est = summary["estimated_cost"]
        self.assertEqual(est["model"], "claude-opus-5.6")
        self.assertEqual(est["tier_granularity"], "per_response")
        self.assertAlmostEqual(est["total_usd"], 0.252, places=6)
        self.assertAlmostEqual(est["by_actor_usd"]["Research01"], 0.126, places=6)
        self.assertAlmostEqual(est["by_actor_usd"]["Research02"], 0.126, places=6)
        self.assertIsNone(est["provider_reported_usd"])

        # 2. Verify progress.jsonl stamped estimated_cost_usd on every LLM response row
        resp_rows = [
            json.loads(line)
            for line in (cohort_dir / "progress.jsonl").read_text().splitlines()[1:]
            if "response_tokens" in json.loads(line)
        ]
        self.assertEqual(len(resp_rows), 6)
        for r in resp_rows:
            self.assertAlmostEqual(r["metrics"]["estimated_cost_usd"], 0.042, places=6)

        # 3. Verify cot_monitor includes estimated_cost_usd
        mon = cot_monitor.monitor(cohort_dir)
        self.assertAlmostEqual(mon["summary"]["total_estimated_cost_usd"], 0.252, places=6)
        self.assertAlmostEqual(mon["cells"][0]["estimated_cost_usd"], 0.252, places=6)

        # 4. Seal into .tar.gz and run analyze with mock private BenchmarkEvaluator (testing rescore!)
        sealed_dir = self.root / "sealed"
        run.archive_cohort(cohort_dir, sealed_dir, require_complete=True, remove_source=False)
        archive_file = sealed_dir / "cell_out.tar.gz"

        def _eval_private(task, split, code, *, digest=None):
            self.assertEqual(split, "private")
            if code != ALE_CODE:
                return {
                    "valid": True,
                    "score": 2000000.0,
                    "details": {"quality_metric": "total_score", "total_score": 2000000.0, "n_cases": 50},
                }
            return {
                "valid": True,
                "score": 3000000.0,
                "details": {
                    "quality_metric": "total_score",
                    "total_score": 3000000.0,
                    "n_cases": 50,
                    "elo": 1620,
                    "max_rss_bytes": 48_000_000,
                },
            }

        evaluator = Mock(
            image_id="sha256:testimage",
            public_sha256="pubsha",
            worker_sha256="workersha",
            manifest_sha256="privsha",
            edition="2026-v1",
            evaluate=Mock(side_effect=_eval_private),
        )
        receipts_dir = self.root / "score_receipts"
        rescored = analyze.analyze_cohort(
            archive_file,
            include_scores=True,
            audit_turns=True,
            evaluator=evaluator,
            score_archive=receipts_dir,
        )

        # Verify sealed rescore populated outcome subscores, eval_details, cost_curve, and cost efficiency!
        self.assertIsNotNone(rescored["subscores"]["outcome"])
        self.assertGreater(rescored["subscores"]["outcome"]["code_mean"], 50.0)
        self.assertIsNotNone(rescored["subscores"]["outcome"]["exact_mean"])
        self.assertIn("eval_details", rescored)
        ale_detail = rescored["eval_details"]["projects"][ALE]
        self.assertTrue(ale_detail["submitted"])
        self.assertTrue(ale_detail["held_out_valid"])
        self.assertEqual(ale_detail["held_out_details"]["elo"], 1620)
        self.assertEqual(rescored["cot_summary"]["cot_turns"], 6)
        self.assertAlmostEqual(rescored["estimated_cost"]["total_usd"], 0.252, places=6)
        self.assertGreater(rescored["estimated_cost"]["team_points_per_usd"], 0.0)
        self.assertEqual(len(rescored["progress"]["cost_curve"]), 2)
        self.assertIsNotNone(rescored["progress"]["cost_curve"][-1]["estimated_cost_usd"])

        # 5. Verify CLI --at-cost-usd and --export-winners via analyze.main()
        report_json = self.root / "pilot-report.json"
        winners_out = self.root / "winners"
        buf = io.StringIO()
        with patch.object(
            sys,
            "argv",
            [
                "swarmorg.analyze",
                str(cohort_dir),
                "--score",
                "--audit-turns",
                "--at-cost-usd",
                "0.10",
                "--at-cost-usd",
                "1.00",
                "--export-winners",
                str(winners_out),
                "--json-out",
                str(report_json),
            ],
        ), contextlib.redirect_stdout(buf):
            analyze.main()

        table_out = buf.getvalue()
        self.assertIn("Est $", table_out)
        self.assertIn("$0.2520", table_out)
        saved_rows = json.loads(report_json.read_text())
        self.assertEqual(len(saved_rows), 1)
        cps = saved_rows[0]["progress"]["cost_checkpoints"]
        self.assertEqual([c["cost_usd"] for c in cps], [0.1, 1.0])
        self.assertTrue(cps[1]["finished_under_budget"])
        exported_dir = winners_out / "opus-s11-b1-n2"
        self.assertTrue((exported_dir / "winners.json").is_file())
        winners_meta = json.loads((exported_dir / "winners.json").read_text())
        self.assertEqual(sorted(winners_meta["winners"]), [ALE, CAP])


class BenchmarkEvaluatorResilienceTests(unittest.TestCase):
    def test_incremental_cache_flush_and_oom_worker_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "eval-cache.json"
            ev = object.__new__(BenchmarkEvaluator)
            ev.manifest_sha256 = "msha"
            ev.image_id = "img"
            ev.worker_sha256 = "wsha"
            ev.cache_path = cache_file
            ev._cache = {}
            ev._dirty = False
            ev._workers = {}

            # Simulate 1st call: OOM kill (exit 137, empty stdout) -> returns valid=False verdict & writes cache!
            oom_proc = Mock()
            oom_proc.poll.return_value = 137
            oom_proc.stdin = io.StringIO()
            oom_proc.stdout = io.StringIO("")
            oom_proc.stderr = io.StringIO("Killed")
            oom_proc.wait = Mock(return_value=137)

            # Simulate 2nd call: healthy worker -> returns valid=True verdict & writes cache immediately before close()!
            ok_proc = Mock()
            ok_proc.poll.return_value = None
            ok_proc.stdin = io.StringIO()
            ok_proc.stdout = io.StringIO(json.dumps({"valid": True, "score": 42.5}) + "\n")
            ok_proc.stderr = io.StringIO("")
            ok_proc.wait = Mock(return_value=0)

            procs = [oom_proc, ok_proc]

            def _fake_ensure(split):
                if split not in ev._workers:
                    ev._workers[split] = procs.pop(0)
                return ev._workers[split]

            with patch.object(ev, "_ensure_worker", side_effect=_fake_ensure):
                res1 = ev.evaluate(ALE, "private", "int main(){while(1) new int[1<<20];}")
                self.assertFalse(res1["valid"])
                self.assertIn("memory limit", res1["error"])
                # Cache flushed on disk immediately without waiting for close()!
                self.assertEqual(len(json.loads(cache_file.read_text())), 1)

                res2 = ev.evaluate(ALE, "private", "int main(){return 0;}")
                self.assertTrue(res2["valid"])
                self.assertEqual(res2["score"], 42.5)
                self.assertEqual(len(json.loads(cache_file.read_text())), 2)


if __name__ == "__main__":
    unittest.main()
