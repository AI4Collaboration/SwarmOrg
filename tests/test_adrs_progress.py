"""Replay three deterministic submissions per ADRS task against both real splits."""
from io import BytesIO
from pathlib import Path
from statistics import mean
import tempfile
from textwrap import indent
import time
import unittest

from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.progress import ProgressLog, at_tokens, score_progress
from tests._docker import docker_test


def _broadcast(routes):
    return """import networkx as nx
from broadcast import BroadCastTopology
def search_algorithm(src, dsts, G, num_partitions):
""" + indent(routes, "    ") + """
    topo = BroadCastTopology(src, dsts, num_partitions)
    for dst in dsts:
        path = paths[dst]
        edges = [[u, v, G[u][v]] for u, v in zip(path, path[1:])]
        for p in range(num_partitions):
            topo.set_dst_partition_paths(dst, p, edges)
    return topo
"""


SUBMISSIONS = {
    # Reserve enough time to fall back to on-demand, including a restart.
    "adrs-cant-be-late": [f"""class SpotPolicy:
    def step(self, spot, last, elapsed, work, task, deadline, overhead, gap, history):
        if work >= {fraction} * task or deadline - elapsed <= task - work + overhead + gap:
            return "ON_DEMAND"
        return "SPOT" if spot else "NONE"
""" for fraction in (0, 0.5, 1)],
    "adrs-cloudcast": [
        _broadcast("paths = {v: [src, v] for v in dsts}"),
        _broadcast("""paths = {src: [src]}
for v in dsts:
    parent = min(paths, key=lambda u: G[u][v]["cost"])
    paths[v] = paths[parent] + [v]"""),
        _broadcast("""links = nx.DiGraph()
for u in [src, *dsts]:
    for v in dsts:
        if G.has_edge(u, v):
            links.add_edge(u, v, cost=G[u][v]["cost"])
tree = nx.minimum_spanning_arborescence(links, attr="cost")
paths = nx.single_source_shortest_path(tree, src)"""),
    ],
    "adrs-llm-sql": [
        "def reorder_dataframe(df): return df\n",
        """def reorder_dataframe(df):
    first = sorted(df, key=lambda c: df[c].nunique())[:4]
    return df[first + [c for c in df if c not in first]]
""",
        "def reorder_dataframe(df): return df[sorted(df, key=lambda c: df[c].nunique())]\n",
    ],
    "adrs-txn-scheduling": [f"""def schedule_transactions(w):
    ids = list(range(w.num_txns))
    rotations = (ids[i:] + ids[:i] for i in range({limit}))
    return min(rotations, key=w.get_opt_seq_cost)
""" for limit in ("1", "min(10, w.num_txns)", "w.num_txns")],
}


def replay(task, evaluator):
    """Use synthetic token counts only to identify the three checkpoints."""
    stream = BytesIO()
    log = ProgressLog(stream, task, time.monotonic())
    for turn, code in enumerate(SUBMISSIONS[task], 1):
        log.response("A", turn, 100)
        log.observe("A", turn, {"candidate": code})
    stream.seek(0)
    return score_progress(stream, evaluator=evaluator)


@docker_test
class ADRSProgressDockerIntegrationTests(unittest.TestCase):
    def test_three_records_and_their_held_out_checkpoints(self):
        private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
        with tempfile.TemporaryDirectory() as td, BenchmarkEvaluator(
                private, cache_path=Path(td) / "fresh.json") as evaluator:
            for task in SUBMISSIONS:
                with self.subTest(task=task):
                    progress = replay(task, evaluator)
                    records = progress["best_so_far"]
                    self.assertEqual([r["turn"] for r in records], [1, 2, 3], progress["candidates"])
                    self.assertEqual(progress["incremental"]["outcome"]["changes"]["better"], 2)
                    self.assertEqual(at_tokens(progress, 99)["status"], "no_result")
                    for row in records:
                        self.assertTrue(row["held_out_valid"], row)
                        checkpoint = at_tokens(progress, 100 * row["turn"])
                        self.assertEqual(checkpoint["status"], "scored")
                        self.assertEqual(checkpoint["best"], row)
                        self.assertEqual(checkpoint["incremental"]["selection_improvements"], row["turn"] - 1)
                        if row["turn"] > 1:
                            cases = row["increment"]["cases"]
                            self.assertEqual(sum(cases.values()), len(row["held_out_details"]["case_values"]))
                            self.assertGreater(cases["better"], 0)
                    # This ordering is a property of these examples on the pinned
                    # splits. In general, a dev record may regress on private data.
                    for key, details in (("dev_score", "dev_details"), ("value", "held_out_details")):
                        scores = [r[key] for r in records]
                        self.assertTrue(scores[0] < scores[1] < scores[2], (key, scores))
                        for row in records:
                            data = row[details]
                            self.assertAlmostEqual(mean(data["case_values"]), data.get("prefix_hit_pct", row[key]))
                        if task == "adrs-llm-sql":
                            # Prefix gains alone exceed the maximum 3.75-point
                            # variation of the runtime bonus over 0–3 seconds.
                            reuse = [r[details]["prefix_hit_pct"] for r in records]
                            self.assertGreater(0.95 * min(b - a for a, b in zip(reuse, reuse[1:])), 3.75)
