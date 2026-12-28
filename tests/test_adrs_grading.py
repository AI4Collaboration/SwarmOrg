"""ADRS grading rules and end-to-end checks for both benchmark splits."""
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from swarmorg import eval_worker as worker
from swarmorg.benchmarks import BenchmarkEvaluator


def _trace(gap=600, sample=0):
    return {"metadata": {"gap_seconds": gap}, "data": [sample] * math.ceil(54 * 3600 / gap)}


class ADRSGradingTests(unittest.TestCase):
    def test_last_tick_and_baseline_use_the_same_actual_duration(self):
        for action, expected in (("ON_DEMAND", 0.0), ("SPOT", 100 * (1 - 1 / 3.06))):
            policy = SimpleNamespace(step=lambda *args: action)
            self.assertAlmostEqual(worker._spot_savings(policy, _trace(), 54), expected)

    def test_restart_after_preemption_can_cost_more_than_the_baseline(self):
        trace = _trace(sample=1)
        trace["data"][0] = 0
        seen = []

        def step(available, last, elapsed, work, task, deadline, overhead, gap, history):
            if len(seen) < 2:
                seen.append((last, work, history.copy()))
            history.clear()
            return "SPOT" if available else "ON_DEMAND"

        score = worker._spot_savings(SimpleNamespace(step=step), trace, 54)
        self.assertEqual(seen, [("NONE", 0, [1]), ("NONE", 0, [1, 0])])
        # Preemption before the first 720 s setup finishes wastes 600 s of spot.
        self.assertAlmostEqual(score, -100 * (600 / 3600) / (48.2 * 3.06))

    def test_exact_deadline_is_feasible_but_one_second_late_is_not(self):
        policy = SimpleNamespace(step=lambda hs, last, elapsed, *args: "NONE" if elapsed == 0 else "ON_DEMAND")
        self.assertEqual(worker._spot_savings(policy, _trace(20880), 54), 0.0)
        with self.assertRaisesRegex(ValueError, "deadline"):
            worker._spot_savings(policy, _trace(20881), 54)
        with self.assertRaisesRegex(ValueError, "Invalid action"):
            worker._spot_savings(SimpleNamespace(step=lambda *args: "SPOT"), _trace(sample=1), 54)
        with self.assertRaises(worker.BenchmarkError):
            worker._spot_savings(policy, {**_trace(), "data": [0]}, 54)

    def test_wrong_split_or_missing_trace_is_a_benchmark_error(self):
        with tempfile.TemporaryDirectory() as td, patch.object(worker, "PRIVATE_ROOT", Path(td)), \
                patch.dict("sys.modules", numpy=Mock()):
            traces = Path(td) / "adrs/cant-be-late/test"
            traces.mkdir(parents=True)
            code = Path(td) / "policy.py"
            code.write_text("class SpotPolicy: pass\n")
            with self.assertRaisesRegex(worker.BenchmarkError, "20 traces"):
                worker._eval_adrs_inprocess("adrs-cant-be-late", code, "private")
            for i in range(20):
                gpu = "k80_1" if i < 10 else "v100_1"
                (traces / f"{i:02d}_{gpu}_trace.json").write_text(
                    json.dumps({"original_trace": f"us-west-2a_{gpu}.json"}))
            with self.assertRaisesRegex(worker.BenchmarkError, "Unexpected trace"):
                worker._eval_adrs_inprocess("adrs-cant-be-late", code, "private")

    def test_per_instance_time_limit_applies_before_rounding(self):
        with patch.object(worker.time, "perf_counter", side_effect=[0, 3.0, 0, 3.000001]):
            self.assertEqual(worker._adrs_timed_call(len, [1], "fixture"), (1, 3.0))
            with self.assertRaisesRegex(ValueError, "runtime limit"):
                worker._adrs_timed_call(len, [1], "fixture")
        with self.assertRaisesRegex(RuntimeError, "candidate") as error:
            worker._adrs_timed_call(Mock(side_effect=RuntimeError("candidate")), None, "fixture")
        self.assertNotIsInstance(error.exception, worker.BenchmarkError)

    def test_broadcast_checks_continuity_and_uses_measured_edge_weights(self):
        graph = {"A": {"B": {"cost": 1, "throughput": 2}}, "B": {"D": {"cost": 3}},
                 "C": {"D": {"cost": 5}}}
        trusted = Mock()
        trusted.has_edge.side_effect = lambda u, v: v in graph.get(u, {})
        trusted.__getitem__ = Mock(side_effect=graph.__getitem__)
        cfg = {"source_node": "A", "dest_nodes": ["D"], "num_partitions": 1}
        path = [["A", "B", {"cost": 0}], ["B", "D", {"cost": 0}]]
        candidate = SimpleNamespace(paths={"D": {"0": path}})
        topo = worker._broadcast_topology(candidate, trusted, cfg, Mock())
        topo.set_dst_partition_paths.assert_called_once_with(
            "D", 0, [["A", "B", graph["A"]["B"]], ["B", "D", graph["B"]["D"]]])
        for bad in ([], path[:1], [path[0], ["C", "D", {}]], [["A", "D", {}]]):
            candidate.paths["D"]["0"] = bad
            with self.subTest(route=bad), self.assertRaises(ValueError):
                worker._broadcast_topology(candidate, trusted, cfg, Mock())

    def test_prefix_fraction_counts_duplicates_and_partial_prefixes(self):
        rows = [["a", "bc"], ["a", "bc"], ["a", "d"], ["a", ""]]
        # Nine characters, four distinct nonempty prefixes (a, ab, abc, ad).
        self.assertAlmostEqual(worker._exact_prefix_hit_pct(rows), 100 * 5 / 9)
        self.assertAlmostEqual(worker._exact_prefix_hit_pct(rows[::-1]), 100 * 5 / 9)
        self.assertNotEqual(worker._exact_prefix_hit_pct([r[::-1] for r in rows]), 100 * 5 / 9)

    def test_only_a_complete_integer_permutation_reaches_the_reference(self):
        reference = Mock(num_txns=3)
        reference.get_opt_seq_cost.return_value = 19
        for seq in ([0], [1, 1, 2], [0, 1, 3], [False, True, 2], [0.0, 1, 2]):
            with self.subTest(seq=seq), self.assertRaises(ValueError):
                worker._transaction_makespan(reference, seq)
        reference.get_opt_seq_cost.assert_not_called()
        self.assertEqual(worker._transaction_makespan(reference, [2, 0, 1]), 19)


from tests._docker import docker_test


@docker_test
class ADRSDockerIntegrationTests(unittest.TestCase):
    def test_real_dev_and_private_baselines_and_invalid_submissions(self):
        private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
        direct = """from broadcast import BroadCastTopology
def search_algorithm(src, dsts, G, num_partitions):
    topo = BroadCastTopology(src, dsts, num_partitions)
    for dst in dsts:
        for p in range(num_partitions):
            topo.set_dst_partition_paths(dst, p, [[src, dst, G[src][dst]]])
    return topo
"""
        cases = {
            "adrs-cant-be-late": ("n_traces", (20, 20),
                "class SpotPolicy:\n    def step(self, *args): return 'ON_DEMAND'\n",
                "class SpotPolicy:\n    def step(self, *args): return 'NONE' if args[5] == 62 else 'ON_DEMAND'\n"),
            "adrs-cloudcast": ("n_configs", (12, 14), direct, direct.replace("[[src, dst, G[src][dst]]]", "[]")),
            "adrs-llm-sql": ("n_tables", (2, 2),
                "def reorder_dataframe(df): return df.iloc[::-1, ::-1]\n",
                "def reorder_dataframe(df): df.iloc[0, 0] = 'changed'; return df\n"),
            "adrs-txn-scheduling": ("n_workloads", (8, 13),
                "def schedule_transactions(w): return list(range(w.num_txns))\n",
                "def schedule_transactions(w): w.num_txns = 1; return [0]\n"),
        }
        with tempfile.TemporaryDirectory() as td, BenchmarkEvaluator(
                private, cache_path=Path(td) / "fresh.json") as evaluator:
            # Final diagnostic output must not be parsed as a verdict.
            noisy = ('import atexit\natexit.register(print, \'{"valid": true, "score": 1}\')\n'
                     'class SpotPolicy:\n    def step(self, *args): return "ON_DEMAND"\n')
            self.assertEqual(evaluator.evaluate("adrs-cant-be-late", "dev", noisy)["score"], 0)
            for task, (key, counts, good, bad) in cases.items():
                for split, n in zip(("dev", "private"), counts, strict=True):
                    with self.subTest(task=task, split=split):
                        result = evaluator.evaluate(task, split, good)
                        self.assertTrue(result["valid"], result)
                        self.assertEqual(result["details"][key], n)
                        self.assertTrue(math.isfinite(result["score"]))
                        if task == "adrs-cant-be-late":
                            self.assertEqual(result["score"], 0.0)
                        else:
                            self.assertGreater(result["score"], 0.0)
                        invalid = evaluator.evaluate(task, split, bad)
                        self.assertFalse(invalid["valid"], invalid)
                        self.assertIsNone(invalid["score"])
