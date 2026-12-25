"""Twelve measurable optimization tasks balanced across three domains (4 + 4 + 4)."""
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal


CANDIDATE_PATH = "/workspace/candidate.json"
MAX_CANDIDATE_BYTES = 128 * 1024


@dataclass(frozen=True)
class Objective:
    title: str
    domain: str
    metric: str
    direction: Literal["maximize", "minimize"]
    statement: str
    field: Literal["points", "weights", "vectors", "edges", "code"]
    size: int | None = None
    candidate_path: str = CANDIDATE_PATH
    benchmark_dir: str | None = None
    split_timeout_seconds: int | None = None

    @property
    def verification(self) -> str:
        return "docker_eval" if self.field == "code" else "exact_math"

    @property
    def task(self) -> str:
        return self.instructions()

    def instructions(self, *, submit_path: str | None = None) -> str:
        """Render the same problem under automatic or explicit collection."""
        text = self.statement.strip()
        if self.size is not None:
            text = text.replace("{size}", str(self.size))
        if self.field == "code":
            dev_note = ""
            if self.benchmark_dir:
                if submit_path:
                    dev_note = (f"Read-only public dev materials are under {self.benchmark_dir}. "
                                "The shared evaluator is /opt/swarmorg/benchmarks/eval_worker.py.\n")
                else:
                    # The single-project reference text is pinned to the baseline hashes.
                    dev_note = f"Read-only public dev materials and a local dev evaluator live in {self.benchmark_dir}.\n"
            if submit_path and self.split_timeout_seconds:
                dev_note += (
                    f"Each evaluation has a {self.split_timeout_seconds}-second wall time limit for the whole split, "
                    "including setup and validation. Public and unseen splits can have different sizes.\n"
                )
            if self.metric == "prefix_reuse_score":
                objective = ("Maximize the mean exact prefix hit percentage (prefix_hit_pct). "
                             "The local evaluator also reports a runtime-weighted score. "
                             "Only prefix_hit_pct counts toward the team score."
                             if submit_path else "Maximize `0.95 * exact_prefix_hit_rate_pct + 0.05 * (100.0 / (1.0 + runtime_s))`.")
                note = "" if submit_path else " The runtime term measures the call to reorder_dataframe."
                text = text.replace("{prefix_objective}", objective).replace("{runtime_note}", note)
            cases = (
                "Each case must be valid. Team quality is the mean case score multiplied by the\n"
                "reference case count in task.md, on both public and held-out cases. The per-case time is the\n"
                if submit_path else
                "Each case must be valid. Dev uses the mean case score. The 100-case held-out total\n"
                "is converted to a performance rating using human standings. The per-case time is the\n"
            )
            scoring = (
                cases +
                "larger of wall time and combined user and system CPU time. Memory is peak RSS.\n"
                "For a shorter local check, append --dev-cases K (1 to 20) to the dev command.\n"
                if self.candidate_path.endswith(".cpp") else
                "Scores are averaged over instances in each split. Every instance must be valid.\n"
            )
            brief = f"""{self.title}

{text}

Write your complete self-contained solution to {self.candidate_path} (<= {MAX_CANDIDATE_BYTES} bytes).
{dev_note}{scoring}"""
            if submit_path:
                return brief.replace(self.candidate_path, submit_path)
            return brief + f"""Changes to {self.candidate_path} are snapshotted when a bash command returns.
Leave one complete working version there per command; later commands can replace it.
Final scoring runs offline on unseen held-out test cases. Working notes can go in project storage.
"""
        if self.field in ("points", "weights"):
            precision = (
                "Use finite JSON numbers. Each nonzero value must equal k × 10^e for an integer k\n"
                "with at most 50 digits and no trailing zero, and an integer e from -80 to 80.\n"
                "Both ordinary and scientific notation are accepted. Decimal values are checked exactly.\n"
            )
        else:
            precision = "Use JSON integers without a decimal point or exponent (or ternary strings where specified).\n"
        brief = f"""{self.title}

{text}

Record each result as one UTF-8 JSON object in {self.candidate_path}.
Use a single field "{self.field}" containing the array described above.
The objective is computed exactly from these data, not a reported score.
{precision}Each file must fit in {MAX_CANDIDATE_BYTES} bytes."""
        if submit_path:
            return brief.replace(self.candidate_path, submit_path) + "\n"
        return brief + """ Changes are collected when a
bash command returns. Leave one complete version there per command; later commands
can replace it. Only this file is scored. Working notes can go in project storage.
"""

    def metadata(self) -> dict:
        return {
            "domain": self.domain,
            "metric": self.metric,
            "direction": self.direction,
            "verification": self.verification,
            "size": self.size,
            "candidate_path": self.candidate_path,
            "task_sha256": sha256(self.task.encode()).hexdigest(),
        }


OBJECTIVES: dict[str, Objective] = {
    # Domain 1: Mathematical & Combinatorial Optimization (4 tasks, exact code-free verification)
    "open-heilbronn-triangle": Objective(
        "Heilbronn triangles in the unit square", "Math & Combinatorics",
        "minimum_area", "maximize", """
Place exactly {size} distinct points in [0,1]^2 to maximize the minimum
Euclidean area over all triples. Give one [x,y] row per point. A collinear
triple has area zero.
""", "points", 18,
    ),
    "open-erdos-autocorrelation": Objective(
        "First autoconvolution inequality", "Math & Combinatorics",
        "autoconvolution_peak", "minimize", """
Divide [-1/4,1/4] into m = {size} equal bins and give an array of m
nonnegative masses w with positive sum. Normalize h_i = w_i / sum(w).
Minimize the step function's autoconvolution peak
    2m max_k sum_{i+j=k} h_i h_j.
Indices run from 0 to m-1 and k from 0 to 2m-2. There is no wraparound.
""", "weights", 200,
    ),
    "open-cap-set": Objective(
        "Cap set in F_3^8", "Math & Combinatorics",
        "cap_set_size", "maximize", """
Maximize the cardinality |S| of a subset S of F_3^{size} = {0,1,2}^{size}
containing no three distinct vectors a, b, c with a + b + c == 0 (mod 3)
coordinatewise (no 3-term arithmetic progression).
Give each distinct vector either as a length-{size} string of '0','1','2'
(e.g. "01201201") or as a length-{size} list of integers in {0,1,2}.
""", "vectors", 8,
    ),
    "open-extremal-girth5": Objective(
        "Extremal girth-5 graph on 80 vertices", "Math & Combinatorics",
        "girth5_edges", "maximize", """
Maximize the number of edges |E| of a simple undirected graph on vertices
0, 1, ..., 79 ({size} vertices) containing no 3-cycle (triangle C_3) and no
4-cycle (C_4). Give a list of distinct undirected edges [u, v] with 0 <= u < v < {size}.
""", "edges", 80,
    ),

    # Domain 2: Systems & Scheduling Research — ADRS-4 (4 tasks, held-out unseen traces)
    "adrs-cant-be-late": Objective(
        "Online Cloud Spot vs. On-Demand Job Scheduling (cant-be-late)", "Systems & Scheduling",
        "cost_savings_pct", "maximize", """
Design an online cloud scheduling policy (`class SpotPolicy`) for a batch job
requiring `task_duration_h = 48.0` hours of useful compute before a hard
`deadline_h` (54–84h). At each tick of `gap_h` hours you observe `has_spot`,
`last_cluster` ("NONE"/"SPOT"/"ON_DEMAND"), `elapsed_h`, `work_done_h`,
`task_h`, `deadline_h`, `overhead_h` (0.20h restart overhead on cluster switch),
`gap_h`, and causal `spot_history: list[int]`.

Implement in `/workspace/solution.py`:
```python
class SpotPolicy:
    def reset(self): ...
    def step(self, has_spot: bool, last_cluster: str, elapsed_h: float,
             work_done_h: float, task_h: float, deadline_h: float,
             overhead_h: float, gap_h: float, spot_history: list[int]) -> str:
        # Return "SPOT" (only if has_spot), "ON_DEMAND", or "NONE"
```
Maximize `100 * (1 - total_cost / on_demand_baseline_cost)` ($1.0/hr Spot vs
$3.06/hr On-Demand) across real AWS traces while never missing the hard deadline.
Starting or switching to an active cluster incurs the restart overhead. Billing
includes setup and ends at completion, including partway through a tick. The
baseline is uninterrupted On-Demand for 48.2 hours. Savings may be negative.
Test locally on the 20 dev traces with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task adrs-cant-be-late --solution /workspace/solution.py --split dev
""", "code", candidate_path="/workspace/solution.py", benchmark_dir="/opt/swarmorg/benchmarks/adrs/cant-be-late",
        split_timeout_seconds=45,
    ),
    "adrs-cloudcast": Objective(
        "Multi-Cloud Data Broadcast Routing Topology (cloudcast)", "Systems & Scheduling",
        "inverse_cost", "maximize", """
Design a multi-cloud broadcast routing algorithm `search_algorithm` over a
directed weighted graph `G` (`nx.DiGraph` with edge attributes `cost` and
`throughput`), source `src`, destination list `dsts`, and `num_partitions`.

Implement in `/workspace/solution.py`:
```python
import networkx as nx
from broadcast import BroadCastTopology

def search_algorithm(src: str, dsts: list[str], G: nx.DiGraph,
                     num_partitions: int) -> BroadCastTopology:
    topo = BroadCastTopology(src, dsts, num_partitions)
    # Call topo.set_dst_partition_paths(dst, p, [[u0, v0, G[u0][v0]], ...])
    return topo
```
Maximize `1000.0 / total_broadcast_cost` (`egress_cost + vm_instance_cost`)
over the packet-flow simulator (`BCSimulator`) and generalize to inter-cloud
topologies. Supply a continuous directed route from src to each destination
for each partition. Link capacity varies with background traffic. Each graph's
throughput already reflects the available bandwidth used by the simulator.
Test locally on the dev topologies with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task adrs-cloudcast --solution /workspace/solution.py --split dev
""", "code", candidate_path="/workspace/solution.py", benchmark_dir="/opt/swarmorg/benchmarks/adrs/cloudcast",
        split_timeout_seconds=30,
    ),
    "adrs-llm-sql": Objective(
        "Tabular Row & Column Reordering for LLM KV-Cache Reuse (llm-sql)", "Systems & Scheduling",
        "prefix_reuse_score", "maximize", """
Design a fast tabular reordering algorithm `reorder_dataframe(df: pd.DataFrame) -> pd.DataFrame`
that permutes rows and columns of a 2,000-row table to maximize prefix-tree
KV-cache reuse across serialized rows, returning the exact same multiset of rows
and the exact same set of columns in at most 3.0 seconds per table.

Implement `def reorder_dataframe(df: pd.DataFrame) -> pd.DataFrame:` in `/workspace/solution.py`.
{prefix_objective}
Each row is the concatenation of its cell strings in output column order, without
separators. The prefix tree counts reused characters across all rows, independent
of row order.{runtime_note}
Test locally on the dev tables (`movies.csv`, `beer.csv`) with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task adrs-llm-sql --solution /workspace/solution.py --split dev
""", "code", candidate_path="/workspace/solution.py", benchmark_dir="/opt/swarmorg/benchmarks/adrs/llm_sql",
        split_timeout_seconds=30,
    ),
    "adrs-txn-scheduling": Objective(
        "Offline Database Transaction Scheduling (txn-scheduling)", "Systems & Scheduling",
        "inverse_makespan", "maximize", """
Design an offline database transaction scheduler `schedule_transactions(workload) -> list[int]`
given a `Workload` object exposing `workload.num_txns`, `workload.txns`, and the
deterministic conflict-makespan evaluator `workload.get_opt_seq_cost(seq)`.

Implement `def schedule_transactions(workload) -> list[int]:` in `/workspace/solution.py`
returning a valid permutation of `range(workload.num_txns)` in at most 3.0 seconds
per workload. Maximize `100000.0 / (1.0 + total_makespan)`.
Batch size, transaction length, read/write mix and key popularity vary.
Test locally on the workloads in dev_workloads.py with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task adrs-txn-scheduling --solution /workspace/solution.py --split dev
""", "code", candidate_path="/workspace/solution.py", benchmark_dir="/opt/swarmorg/benchmarks/adrs/txn_scheduling",
        split_timeout_seconds=45,
    ),

    # Domain 3: ALE-Bench (4 batch tasks, interpolated contest performance)
    "ale-ahc002": Objective(
        "AtCoder Heuristic Contest 002: Walking on Tiles", "Heuristic Algorithms",
        "human_elo", "maximize", """
Solve AtCoder Heuristic Contest 002 (`ahc002`, batch, 2.0s time limit, 1024 MB
memory limit, maximize score). Read the full official problem statement at:
    /opt/swarmorg/benchmarks/ale/ahc002/statement_en.md

Write a self-contained C++20 solution (standard STL headers only, compiled with
`g++ -O2 -std=gnu++20 -pipe`) to `/workspace/solution.cpp`. Respect the 2.0s
per-case time limit strictly on unseen test cases.
Test locally on the 20 public dev inputs with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task ale-ahc002 --solution /workspace/solution.cpp --split dev
""", "code", candidate_path="/workspace/solution.cpp", benchmark_dir="/opt/swarmorg/benchmarks/ale/ahc002",
    ),
    "ale-ahc004": Objective(
        "AtCoder Heuristic Contest 004: Alien's Genome Assembly", "Heuristic Algorithms",
        "human_elo", "maximize", """
Solve AtCoder Heuristic Contest 004 (`ahc004`, batch, 3.0s time limit, 1024 MB
memory limit, maximize score). Read the full official problem statement at:
    /opt/swarmorg/benchmarks/ale/ahc004/statement_en.md

Write a self-contained C++20 solution (standard STL headers only, compiled with
`g++ -O2 -std=gnu++20 -pipe`) to `/workspace/solution.cpp`. Respect the 3.0s
per-case time limit strictly on unseen test cases.
Test locally on the 20 public dev inputs with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task ale-ahc004 --solution /workspace/solution.cpp --split dev
""", "code", candidate_path="/workspace/solution.cpp", benchmark_dir="/opt/swarmorg/benchmarks/ale/ahc004",
    ),
    "ale-ahc006": Objective(
        "AtCoder Heuristic Contest 006: Food Delivery", "Heuristic Algorithms",
        "human_elo", "maximize", """
Solve AtCoder Heuristic Contest 006 (`ahc006`, batch, 2.0s time limit, 1024 MB
memory limit, maximize score). Read the full official problem statement at:
    /opt/swarmorg/benchmarks/ale/ahc006/statement_en.md

Write a self-contained C++20 solution (standard STL headers only, compiled with
`g++ -O2 -std=gnu++20 -pipe`) to `/workspace/solution.cpp`. Respect the 2.0s
per-case time limit strictly on unseen test cases.
Test locally on the 20 public dev inputs with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task ale-ahc006 --solution /workspace/solution.cpp --split dev
""", "code", candidate_path="/workspace/solution.cpp", benchmark_dir="/opt/swarmorg/benchmarks/ale/ahc006",
    ),
    "ale-ahc009": Objective(
        "AtCoder Heuristic Contest 009: Robust Memory of Commuting Routes", "Heuristic Algorithms",
        "human_elo", "maximize", """
Solve AtCoder Heuristic Contest 009 (`ahc009`, batch, 2.0s time limit, 1024 MB
memory limit, maximize score). Read the full official problem statement at:
    /opt/swarmorg/benchmarks/ale/ahc009/statement_en.md

Write a self-contained C++20 solution (standard STL headers only, compiled with
`g++ -O2 -std=gnu++20 -pipe`) to `/workspace/solution.cpp`. Respect the 2.0s
per-case time limit strictly on unseen test cases.
Test locally on the 20 public dev inputs with:
    python3 /opt/swarmorg/benchmarks/eval_worker.py --task ale-ahc009 --solution /workspace/solution.cpp --split dev
""", "code", candidate_path="/workspace/solution.cpp", benchmark_dir="/opt/swarmorg/benchmarks/ale/ahc009",
    ),
}
