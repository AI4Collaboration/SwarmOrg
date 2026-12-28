"""CloudCast split invariants and graded progress beyond a strong single-tree solution."""
import csv
import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.cloud_cases import extra_configs, extra_names
from swarmorg.eval_worker import BenchmarkError, _adrs_cases, _cloud_graph
from swarmorg.progress import ProgressLog, score_progress


# The original calibration program minimizes directed Steiner costs under
# five bandwidth penalties, then puts every partition on its best tree.
_TREE = """PENALTIES=(0, 0.0001, 0.001, 0.01, 0.03)
import numpy as np
from broadcast import BroadCastTopology

def steiner(src,dsts,G,penalty=0):
    # Dreyfus-Wagner directed subset recurrence. Positive edge costs.
    nodes=sorted(G)
    n=len(nodes)
    index={x:i for i,x in enumerate(nodes)}
    inf=1e10
    dist=np.full((n,n),inf)
    hops=np.tile(np.arange(n),(n,1))
    np.fill_diagonal(dist,0.0)
    for u,v,d in G.edges(data=True):
        dist[index[u],index[v]]=d['cost']+penalty/d['throughput']
    for k in range(n):
        via=dist[:,k,None]+dist[k,:]
        better=via<dist-1e-12
        hops=np.where(better,hops[:,k,None],hops)
        dist=np.minimum(dist,via)
    masks=1<<len(dsts)
    cost=np.full((masks,n),inf)
    split=np.zeros((masks,n),dtype=int)
    root=np.zeros_like(split)
    for m in range(1,masks):
        sub=(m-1)&m
        if not sub:
            dest=index[dsts[m.bit_length()-1]]
            root[m]=dest
            cost[m]=dist[:,dest]
            continue
        while sub>m//2:
            offer=cost[sub]+cost[m^sub]
            split[m]=np.where(offer<cost[m],sub,split[m])
            cost[m]=np.minimum(cost[m],offer)
            sub=(sub-1)&m
        offers=dist+cost[m]
        root[m]=np.argmin(offers,axis=1)
        cost[m]=offers.min(axis=1)
    paths={}
    def trace(u,m,route):
        v=root[m,u]
        while u!=v:
            w=hops[u,v]
            route=route+[[nodes[u],nodes[w],G[nodes[u]][nodes[w]]]]
            u=w
        sub=int(split[m,v])
        if sub:
            trace(v,sub,route)
            trace(v,m^sub,route)
        else:paths[nodes[v]]=route
    trace(index[src],masks-1,[])
    return paths,float(cost[-1,index[src]])

"""

STRONG = _TREE + """def search_algorithm(src,dsts,G,num_partitions):
    topo=BroadCastTopology(src,dsts,num_partitions)
    # Rank alternative trees with the documented BCSimulator cost on unit volume.
    def cost(paths):
        edges={(u,v) for path in paths.values() for u,v,d in path}
        def out(u):return {'aws':5,'gcp':7,'azure':16}[u.split(':')[0]]
        degree={u:sum(a==u for a,b in edges) for u,v in edges}
        t=max(8/min(G[u][v]['throughput'],out(u)/degree[u]) for u,v in edges)
        return sum(G[u][v]['cost'] for u,v in edges)+(.54/3600)*t*(len(edges)+1)
    paths=min((steiner(src,dsts,G,p)[0] for p in PENALTIES),key=cost)
    for d in dsts:
        for p in range(num_partitions):
            topo.set_dst_partition_paths(d,p,paths[d])
    return topo
"""


# Reuse the same solver, penalize shared links to find alternative trees, and
# divide partitions across a pair. Rank proposals by estimated cost per GB.
_SPLIT = """
from collections import Counter
from itertools import combinations

def search_algorithm(src, dsts, G, num_partitions):
    def cost(a, b=None, k=0):
        use = Counter()
        for tree, count in ((a, num_partitions - k), (b, k)):
            if count:
                edges = {(u, v) for path in tree.values() for u, v, _ in path}
                use.update({edge: count for edge in edges})
        out = Counter(u for u, v in use)
        inc = Counter(v for u, v in use)
        def rate(u, v):
            up = {"aws": 5, "gcp": 7, "azure": 16}[u.split(":")[0]]
            down = {"aws": 10, "gcp": 16, "azure": 16}[v.split(":")[0]]
            return min(G[u][v]["throughput"], up / out[u], down / inc[v])
        seconds = max(8 * n / rate(*e) for e, n in use.items()) / num_partitions
        transfer = sum(G[u][v]["cost"] * n for (u, v), n in use.items()) / num_partitions
        return transfer + (0.54 / 3600) * seconds * len(out.keys() | inc.keys())

    trees = [steiner(src, dsts, G, penalty)[0] for penalty in PENALTIES]
    main = min(trees, key=cost)
    alt = G.copy()
    for u, v in {(u, v) for path in main.values() for u, v, _ in path}:
        alt[u][v]["cost"] += 0.015
    trees.extend(steiner(src, dsts, alt, penalty)[0] for penalty in (0.0001, 0.001, 0.01))
    splits = range(1, num_partitions) if ALL_SPLITS else [num_partitions // 2]
    choices = [(p, None, 0) for p in trees]
    choices.extend((a, b, k) for a, b in combinations(trees, 2) for k in splits)
    a, b, k = min(choices, key=lambda x: cost(*x))
    topo = BroadCastTopology(src, dsts, num_partitions)
    for dst in dsts:
        for i in range(num_partitions):
            edges = [[u, v, G[u][v]] for u, v, _ in (b if i < k else a)[dst]]
            topo.set_dst_partition_paths(dst, i, edges)
    return topo
"""

HALF = _TREE + "ALL_SPLITS = False\n" + _SPLIT
IMPROVED = _TREE + "ALL_SPLITS = True\n" + _SPLIT


class CloudCaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        nodes = [f"{p}:region-{i}" for p in ("aws", "azure", "gcp") for i in range(16)]
        for path, names in [("cost.csv", ("src", "dest", "cost")),
                            ("throughput.csv", ("src_region", "dst_region", "throughput_sent"))]:
            with (self.directory / path).open("w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(names)
                writer.writerows((u, v, 1) for u in nodes for v in nodes if u != v)

    def test_distinct_senders_and_reproducible_fanouts(self):
        dev = extra_configs(self.directory, "dev", 0)
        test = extra_configs(self.directory, "test", 1)
        self.assertEqual(dev, extra_configs(self.directory, "dev", 0))
        self.assertEqual(test, extra_configs(self.directory, "test", 1))
        self.assertNotEqual(test, extra_configs(self.directory, "test", 2))
        for split, cases, count in (("dev", dev, 9), ("test", test, 12)):
            self.assertEqual(tuple(cases), extra_names(split))
            self.assertEqual(len(cases), count)
            self.assertEqual({len(c["dest_nodes"]) for c in cases.values()}, {4, 5, 6})
            self.assertEqual({c["num_partitions"] for c in cases.values()}, {4, 8, 12})
            self.assertEqual(len({c["throughput_fraction"] for c in cases.values()}), count // 3)
            for c in cases.values():
                dsts = c["dest_nodes"]
                self.assertEqual(len(set(dsts)), len(dsts))
                self.assertNotIn(c["source_node"], dsts)
                self.assertEqual({d.split(":")[0] for d in dsts}, {"aws", "gcp", "azure"})
        calibration = {c["source_node"] for c in (*dev.values(), *test.values())}
        self.assertEqual(len(calibration), 21)
        for seed in (0, 2, 987654321, (1 << 127) + 7):
            targets = extra_configs(self.directory, "test", seed)
            sealed = {c["source_node"] for c in targets.values()}
            self.assertEqual(len(sealed), 12)
            self.assertTrue(calibration.isdisjoint(sealed))

    def test_grader_enumerates_each_generated_case_in_order(self):
        self.assertEqual(_adrs_cases("adrs-cloudcast", "dev"),
                         extra_names("dev") + ("intra_aws.json", "intra_azure.json", "intra_gcp.json"))
        self.assertEqual(_adrs_cases("adrs-cloudcast", "private"),
                         extra_names("test") + ("inter_agz.json", "inter_gaz2.json"))
        self.assertEqual(_adrs_cases("adrs-cloudcast", "private", sealed=True), extra_names("test"))

    def test_residual_capacity_never_compounds_or_changes_cost(self):
        base = Mock()
        edge = {"cost": 0.03, "throughput": 10}
        base.edges.return_value = [("a", "b", edge)]
        self.assertIs(_cloud_graph(base, {}), base)
        for fraction in (0.1, 0.02):
            graph = base.copy.return_value
            graph.edges.return_value = [("a", "b", edge.copy())]
            adjusted = _cloud_graph(base, {"throughput_fraction": fraction})
            self.assertEqual(adjusted.edges(data=True)[0][-1], {"cost": 0.03, "throughput": 10 * fraction})
            self.assertEqual(edge, {"cost": 0.03, "throughput": 10})
        for invalid in (0, -1, 1.1, True, "0.3", None, float("inf"), float("nan")):
            with self.subTest(invalid=invalid), self.assertRaises(BenchmarkError):
                _cloud_graph(base, {"throughput_fraction": invalid})

    def test_incomplete_profiles_and_unknown_splits_fail(self):
        with self.assertRaises(ValueError):
            extra_configs(self.directory, "private", 1)
        path = self.directory / "throughput.csv"
        path.write_text("src_region,dst_region,throughput_sent\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "complete directed"):
            extra_configs(self.directory, "dev", 0)


from tests._docker import docker_test


@docker_test
class CloudProgressDockerIntegrationTests(unittest.TestCase):
    def test_progress_beyond_steiner_portfolio_on_calibration_splits(self):
        self.assertEqual(hashlib.sha256(STRONG.encode()).hexdigest(),
                         "bc0b540a797bbe58ea34743050273823744b39f35c1c0f1134ad7c4e72087e2b")
        private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
        stream = BytesIO()
        progress = ProgressLog(stream, "adrs-cloudcast", time.monotonic())
        for turn, program in enumerate((STRONG, HALF, IMPROVED), 1):
            progress.response("A", turn, 100)
            progress.observe("A", turn, {"candidate": program})
        stream.seek(0)
        with tempfile.TemporaryDirectory() as td, BenchmarkEvaluator(
                private, cache_path=Path(td) / "fresh.json") as evaluator:
            result = score_progress(stream, evaluator=evaluator)
        rows = result["best_so_far"]
        tail = result["incremental"]["after_baseline"]
        self.assertEqual(tail["first"]["tokens"], 100)
        self.assertEqual(tail["candidate_sha256"], result["baseline"]["candidate_sha256"])
        self.assertGreater(tail["net"]["outcome_pct"], 1.0)
        self.assertEqual([r["turn"] for r in rows], [1, 2, 3], result["candidates"])
        self.assertEqual(result["incremental"]["outcome"]["changes"]["better"], 2)
        for score, details, count, added in (("dev_score", "dev_details", 12, 9),
                                             ("value", "held_out_details", 14, 12)):
            for r in rows:
                self.assertEqual(r[details]["n_configs"], count)
            self.assertGreater(rows[-1][score] / rows[0][score], 1.01)
            # Require gains on the new scenarios themselves, even if the
            # original examples also benefit from partitioning.
            for before, after in zip(rows, rows[1:]):
                a = before[details]["case_values"][:added]
                b = after[details]["case_values"][:added]
                self.assertGreater(sum(b), sum(a))
