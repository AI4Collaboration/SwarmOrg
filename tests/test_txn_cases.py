"""Transaction workload coverage and progress past a frozen strong baseline."""
import hashlib
from io import BytesIO
from itertools import combinations
import json
from math import comb
from pathlib import Path
import tempfile
import time
import unittest

from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.eval_worker import _adrs_cases
from swarmorg.progress import ProgressLog, score_progress
from swarmorg.txn_cases import extra_workloads, workload_names
from tests._docker import docker_test


def scheduler(steps: int) -> str:
    """Keep the previous 48-replica search byte-for-byte at 960 iterations."""
    return f"STEPS={steps}\n" + """def schedule_transactions(w):
    import numpy as np
    from collections import defaultdict
    rnd = np.random.default_rng(0)
    n = w.num_txns
    lengths = np.array([t[0][-1] for t in w.txns])
    conflict = np.full((n,n), -100000, dtype=int)
    uses = defaultdict(list)
    for i, txn in enumerate(w.txns):
        for op,key,pos,_ in txn:
            uses[key].append((i,pos,op))
    for actors in uses.values():
        for i,p,a in actors:
            for j,q,b in actors:
                if i != j and (a=='w' or b=='w'):
                    conflict[i,j]=max(conflict[i,j], p-q+1)
    # Longest-path recursion under a given permutation; independent replicas.
    def evaluate(seqs):
        starts=np.zeros_like(seqs)
        makes=np.zeros(len(seqs),dtype=int)
        rows=np.arange(len(seqs))
        for ids in seqs.T:
            t=starts[rows,ids]
            makes=np.maximum(makes,t+lengths[ids])
            np.maximum(starts,t[:,None]+conflict[ids],out=starts)
        return makes
    pop = np.array([np.roll(np.arange(n), i) for i in range(min(n, 48))])
    vals = evaluate(pop)
    best = pop[np.argmin(vals)].copy()
    lower = max(lengths)
    score = vals.min()
    rows = np.arange(len(vals))
    for it in range(STEPS):
        if score == lower: break
        trial=pop.copy()
        a,b=rnd.integers(0,n,size=(2,len(pop)))
        trial[rows,a],trial[rows,b]=pop[rows,b],pop[rows,a]
        new=evaluate(trial)
        take=new<=vals
        vals[take]=new[take]
        pop[take]=trial[take]
        if vals.min()<score:
            score=vals.min()
            best=pop[np.argmin(vals)].copy()
        if it%20==19:
            worst=np.argsort(vals)[-len(vals)//4:]
            vals[worst]=score
            pop[worst]=best
    return best.tolist()
"""


class TransactionCaseTests(unittest.TestCase):
    def test_reproducible_batches_independent_by_split_and_seed(self):
        with self.assertRaises(ValueError):
            extra_workloads("other", 0)
        seen = set()
        for split, expected in (("dev", 6), ("test", 12)):
            for seed in (0, 1):
                batches = extra_workloads(split, seed)
                self.assertEqual(batches, extra_workloads(split, seed))
                self.assertEqual(tuple(batches), workload_names(split))
                self.assertEqual(len(batches), expected)
                # Treat permutations of the same transaction set as duplicates.
                for raw in batches.values():
                    signature = tuple(sorted(json.loads(raw).values()))
                    self.assertNotIn(signature, seen)
                    seen.add(signature)

    def test_different_batch_sizes_durations_and_contention(self):
        for split, seed in (("dev", 0), ("test", 1)):
            densities, sizes = [], set()
            for raw in extra_workloads(split, seed).values():
                rows = json.loads(raw)
                sizes.add(len(rows))
                uses, durations = [], set()
                for i in range(len(rows)):
                    ops = rows[f"txn{i}"].split(" ")
                    durations.add(len(ops))
                    access = {}
                    for op in ops:
                        if op != "*":
                            self.assertRegex(op, r"^[rw]-[1-9][0-9]*$")
                            self.assertNotIn(op[2:], access)
                            access[op[2:]] = op[0]
                    self.assertTrue(access)
                    uses.append(access)
                self.assertGreater(len(durations), 1)
                conflicts = sum(any(a[k] == "w" or b[k] == "w" for k in a.keys() & b.keys())
                                for a, b in combinations(uses, 2))
                densities.append(conflicts / comb(len(rows), 2))
            self.assertEqual(len(sizes), 6)
            self.assertLess(min(densities), 0.65)
            self.assertGreater(max(densities), 0.90)

    def test_sealed_inventory_excludes_the_original_workload(self):
        self.assertEqual(_adrs_cases("adrs-txn-scheduling", "private", sealed=True),
                         workload_names("test"))

    def test_baseline_is_unchanged(self):
        self.assertEqual(hashlib.sha256(scheduler(960).encode()).hexdigest(),
                         "848b80644deb910098ef540e0ed8b2ad00d83bfb5345b2dc09594224aa4f423b")


@docker_test
class TransactionProgressDockerIntegrationTests(unittest.TestCase):
    def test_extra_search_improves_multiple_new_batches_after_the_strong_baseline(self):
        stream = BytesIO()
        log = ProgressLog(stream, "adrs-txn-scheduling", time.monotonic())
        for turn, steps in enumerate((960, 1920), 1):
            log.response("A", turn, 100)
            log.observe("A", turn, {"candidate": scheduler(steps)})
        stream.seek(0)
        private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
        with tempfile.TemporaryDirectory() as td, BenchmarkEvaluator(
                private, cache_path=Path(td) / "fresh.json") as evaluator:
            progress = score_progress(stream, evaluator=evaluator)
        self.assertEqual(len(progress["best_so_far"]), 2, progress["candidates"])
        before, after = progress["best_so_far"]
        tail = progress["incremental"]["after_baseline"]
        self.assertEqual(tail["first"]["tokens"], 100)
        self.assertEqual(tail["candidate_sha256"], progress["baseline"]["candidate_sha256"])
        self.assertGreater(tail["net"]["outcome_pct"], 1.0)
        self.assertTrue(before["held_out_valid"] and after["held_out_valid"], (before, after))
        self.assertGreater(after["increment"]["outcome"]["gain"], 0)
        # A plateau on an original workload must not mask improvements elsewhere.
        for key, split, originals in (("dev_details", "dev", 2), ("held_out_details", "test", 1)):
            names = workload_names(split)
            for row in (before[key], after[key]):
                self.assertEqual(tuple(row["case_ids"][originals:]), names)
                self.assertEqual(row["case_values"], [100000 / (1 + m) for m in row["makespans"]])
            first = before[key]["makespans"][originals:]
            last = after[key]["makespans"][originals:]
            self.assertEqual(len(first), len(names))
            gains = [a - b for a, b in zip(first, last, strict=True)]
            self.assertGreaterEqual(sum(gain > 0 for gain in gains), len(names) // 2)
