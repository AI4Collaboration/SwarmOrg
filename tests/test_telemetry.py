"""Accounting and latency checks use synthetic usage, not assumed prices or hit rates."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from swarmorg.client import ChatClient, RunBudget
from swarmorg.telemetry import aggregate_usage, performance, response_metrics, usage_counts


class TelemetryTests(unittest.IsolatedAsyncioTestCase):
    def test_equivalent_usage_dialects_include_cached_tokens_exactly_once(self):
        for usage in (
            {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110,
             "prompt_tokens_details": {"cached_tokens": 80, "cache_write_tokens": 5},
             "prompt_cache_hit_tokens": 80, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 5},
            {"input_tokens": 100, "output_tokens": 10,
             "input_tokens_details": {"cached_tokens": 80, "cache_write_tokens": 5}},
            {"input_tokens": 15, "output_tokens": 10, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 5},
        ):
            with self.subTest(usage=usage):
                totals = usage_counts(usage)
                self.assertEqual((totals["prompt_tokens"], totals["completion_tokens"], totals["tokens"]), (100, 10, 110))
                self.assertEqual((totals["cached_tokens"], totals["cache_write_tokens"]), (80, 5))
                self.assertEqual((totals["cache_read_reports"], totals["cache_write_reports"]), (1, 1))
                budget = RunBudget(max_tokens=110)
                budget.record(usage, totals)
                self.assertEqual(budget.tokens, 110)
                self.assertTrue(budget.stopped)
        deepseek = usage_counts({"prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 20, "completion_tokens": 10})
        self.assertEqual((deepseek["tokens"], deepseek["cached_tokens"], deepseek["cache_write_reports"]), (110, 80, 0))
        self.assertEqual(usage_counts({"input_tokens": 15, "cache_read_input_tokens": 80, "output_tokens": 10})["tokens"], 0)

    def test_absent_and_invalid_counters_are_not_misses_or_free_inference(self):
        zero = usage_counts({"prompt_tokens": 25, "prompt_tokens_details": {"cached_tokens": 0},
                             "prompt_cache_hit_tokens": 20, "cost": 0})
        self.assertEqual(response_metrics(zero, None)["cached_tokens"], 0)
        self.assertEqual(performance({**zero, "responses": 1})["cost_usd"], 0)
        partial = performance({**zero, "requests": 2, "cancelled_requests": 1, "usage_records": 1})
        self.assertIsNone(partial["cost_usd"])
        self.assertEqual(partial["cost_coverage"], 0.5)
        for bad in (None, -1, True, "NaN", 1.5, 26):
            sample = usage_counts({"prompt_tokens": 25, "prompt_tokens_details": {"cached_tokens": bad}})
            self.assertIsNone(response_metrics(sample, None)["cached_tokens"])
            combined = aggregate_usage([{**zero, "responses": 1}, {**sample, "responses": 1}])
            perf = performance(combined)
            self.assertIsNone(perf["cost_usd"])
            self.assertIsNone(perf["cache_read_fraction"])
            self.assertEqual(perf["cache_read_coverage"], 0.5)
            self.assertEqual(perf["cache_hit_fraction"], 0.0)
        minimal = performance({"responses": 10, "cached_tokens": 0, "cost_usd": 0.0})
        for k in ("cache_read_fraction", "cache_read_coverage", "cache_hit_fraction", "mean_ttft_ms", "cost_usd"):
            self.assertIsNone(minimal[k])

    def test_cache_fraction_is_token_weighted_not_a_mean_of_hit_rates(self):
        usage = aggregate_usage([
            {"responses": 1, **usage_counts({"prompt_tokens": 900, "completion_tokens": 9, "cost": 0.1,
                                            "prompt_tokens_details": {"cached_tokens": 800}})},
            {"responses": 1, **usage_counts({"prompt_tokens": 100, "completion_tokens": 1, "cost": 0.2,
                                            "prompt_tokens_details": {"cached_tokens": 0}})},
        ])
        perf = performance(usage, 2.0)
        self.assertEqual(perf["cache_read_fraction"], 0.8)
        self.assertEqual(perf["cache_hit_fraction"], 0.5)
        self.assertEqual(perf["cache_read_coverage"], 1.0)
        self.assertAlmostEqual(perf["cost_usd"], 0.3)
        self.assertEqual((perf["responses_per_second"], perf["output_tokens_per_second"]), (1, 5))

    async def test_stream_timing_skips_empty_deltas_and_merges_usage_snapshots(self):
        client = ChatClient(api_base="https://api.invalid/v1", api_key="fixture", model_id="fixture")
        self.addAsyncCleanup(client.close)
        chunks = [
            {"choices": [{"delta": {"role": "assistant", "content": ""}}],
             "usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 80}}},
            {"choices": [{"delta": {"tool_calls": [{"id": "id1", "index": 0, "function": {"name": "bash"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "{}"}}]},
                          "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 100,
                                      "prompt_tokens_details": {"cached_tokens": None, "cache_write_tokens": 5},
                                      "completion_tokens": 10, "cost": 0.012}},
        ]
        sse = ": ping\n\n" + "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        client._client.send = AsyncMock(return_value=httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=sse))
        with patch("swarmorg.client.perf_counter", side_effect=[10, 11, 11.25, 12, 12.5]):
            result = await client.chat_completion({"stream": True, "session_id": "not-in-metrics"})
        self.assertEqual(result["_timing"], {"http_ms": 1500, "turn_ms": 2500, "ttft_ms": 250,
                                             "admission_ms": 1000, "last_output_ms": 1000,
                                             "attempts": 1, "cache_hints": ["session_id"]})
        self.assertNotIn("_timing", result["choices"][0]["message"])
        self.assertEqual((client.stats["tokens"], client.stats["cached_tokens"], client.stats["cache_write_tokens"]),
                         (110, 80, 5))
        self.assertEqual(performance(client.stats)["cache_read_fraction"], 0.8)
        self.assertEqual(performance(client.stats)["mean_ttft_ms"], 250)
