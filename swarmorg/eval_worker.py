"""Isolated evaluator for ADRS (Python) and ALE-Bench (C++20) tasks.

Runs inside `swarmorg-sci:latest`. During collection only `/opt/swarmorg/benchmarks`
(public dev data) exists. During offline scoring, `--network=none` scoring containers
also mount held-out data read-only at `/opt/swarmorg/private`.
"""
import argparse
import contextlib
import csv
from functools import partial
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time


PUBLIC_ROOT = Path(os.environ.get("SWARMORG_PUBLIC_BENCHMARKS", "/opt/swarmorg/benchmarks"))
PRIVATE_ROOT = Path(os.environ.get("SWARMORG_PRIVATE_BENCHMARKS", "/opt/swarmorg/private"))
ADRS_TASKS = {"adrs-cant-be-late", "adrs-cloudcast", "adrs-llm-sql", "adrs-txn-scheduling"}
ALE_TASKS = {"ale-ahc002", "ale-ahc004", "ale-ahc006", "ale-ahc009"}


BENCHMARK_SCHEMA = "swarmorg-benchmarks-v2"


class BenchmarkError(RuntimeError):
    """A problem with the evaluator or its data, independent of the submission."""


def verify_assets(root: Path, *, private: bool = False) -> tuple[str, dict]:
    """Check the entire case inventory, including files not in the original manifest."""
    def digest(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    manifest = root / "manifest.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise BenchmarkError(f"Missing benchmark manifest: {manifest}")
    data = json.loads(manifest.read_bytes())
    files = data.get("files")
    if data.get("schema") != BENCHMARK_SCHEMA or not isinstance(files, dict) or not files:
        raise BenchmarkError(f"Invalid benchmark manifest: {manifest}")
    actual = set()
    for path in root.rglob("*"):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            raise BenchmarkError(f"Unexpected benchmark symlink: {path}")
        if path.is_dir() or path == manifest or (private and rel == ".eval-cache.json"):
            continue
        if not path.is_file() or rel not in files or digest(path) != files[rel]:
            raise BenchmarkError(f"Benchmark checksum mismatch: {path}")
        actual.add(rel)
    if actual != files.keys():
        raise BenchmarkError(f"Missing benchmark files under {root}")
    if private and not re.fullmatch(r"[0-9a-f]{64}", data.get("public_manifest_sha256", "")):
        raise BenchmarkError("Private benchmarks lack a valid public manifest digest")
    if private and data.get("edition") not in ("calibration", "sealed"):
        raise BenchmarkError("Missing benchmark edition")
    return digest(manifest), data


def _exact_prefix_hit_pct(rows: list[list[str]]) -> float:
    joined = sorted("".join(r) for r in rows)
    total = sum(len(s) for s in joined)
    if total <= 0:
        return 0.0
    hits = 0
    for a, b in zip(joined, joined[1:]):
        if a == b:
            hits += len(a)
            continue
        lim = min(len(a), len(b))
        i = 0
        while i < lim and a[i] == b[i]:
            i += 1
        hits += i
    return 100.0 * hits / total


@contextlib.contextmanager
def _adrs_resources(name):
    """Only wrap reference imports and data loading. Never wrap a candidate call."""
    try:
        yield
    except Exception as exc:
        raise BenchmarkError(f"Cannot load {name}: {exc}") from exc


def _adrs_timed_call(fn, argument, name):
    """Only SQL and transaction scheduling have the 3 s per-instance limit."""
    start = time.perf_counter()
    result = fn(argument)
    elapsed = time.perf_counter() - start
    if elapsed > 3.0:
        raise ValueError(f"Exceeded 3.0s runtime limit on {name} ({elapsed:.4f}s)")
    return result, elapsed


def _spot_savings(policy, trace: dict, deadline_h: int) -> float:
    """Use integer seconds and cents/hour. Only the policy interface uses hours."""
    with _adrs_resources("spot availability trace"):
        gap = trace["metadata"]["gap_seconds"]
        data = trace["data"]
    deadline, task, overhead = deadline_h * 3600, 48 * 3600, 720
    if (type(gap) is not int or gap <= 0 or not isinstance(data, list) or len(data) * gap < deadline
            or any(type(x) is not int or x not in (0, 1) for x in data)):
        raise BenchmarkError("Invalid or truncated spot availability trace")
    elapsed = work = setup = cost = 0
    last, history = "NONE", []
    if hasattr(policy, "reset"):
        policy.reset()
    for sample in data:
        available = sample == 0
        history.append(int(available))
        if last == "SPOT" and not available:
            last = "NONE"
        action = policy.step(available, last, elapsed / 3600, work / 3600, task / 3600,
                             deadline / 3600, overhead / 3600, gap / 3600, history.copy())
        if (not isinstance(action, str) or action not in ("SPOT", "ON_DEMAND", "NONE")
                or (action == "SPOT" and not available)):
            raise ValueError(f"Invalid action {action!r} with has_spot={available}")
        dt = min(gap, deadline - elapsed)
        if action == "NONE":
            setup = 0
        else:
            if action != last:
                setup = overhead
            # A completed job releases its instance even in the middle of a tick.
            dt = min(dt, setup + task - work)
            cost += (100 if action == "SPOT" else 306) * dt
            work += max(0, dt - setup)
            setup = max(0, setup - dt)
        elapsed += dt
        last = action
        if work == task:
            return 100.0 * (1.0 - cost / (306 * (task + overhead)))
        if elapsed == deadline:
            break
    raise ValueError(f"Missed hard deadline of {deadline_h}h")


def _adrs_cases(task: str, split: str, *, sealed: bool = False) -> tuple[str, ...]:
    """Return the exact case order used for the two extended ADRS tasks."""
    if split not in ("dev", "private") or (sealed and split == "dev"):
        raise BenchmarkError("Invalid ADRS split")
    dev = split == "dev"
    if task == "adrs-cloudcast":
        legacy = ("intra_aws.json", "intra_azure.json", "intra_gcp.json") if dev else (
            "inter_agz.json", "inter_gaz2.json")
        extra = tuple(f"extra_{i:02d}.json" for i in range(9 if dev else 12))
    elif task == "adrs-txn-scheduling":
        legacy = ("WORKLOAD_1", "WORKLOAD_2") if dev else ("WORKLOAD_3",)
        label = "DEV" if dev else "TEST"
        extra = tuple(f"WORKLOAD_{label}_{i + 1:02d}" for i in range(6 if dev else 12))
    else:
        raise BenchmarkError("Unknown extended ADRS task")
    return extra if sealed else tuple(sorted(legacy + extra))


def _cloud_graph(base, cfg):
    """Apply residual capacity once to the solver input and trusted simulation."""
    fraction = cfg.get("throughput_fraction", 1.0)
    if type(fraction) not in (int, float) or not 0 < fraction <= 1:
        raise BenchmarkError("Invalid available throughput fraction")
    if fraction == 1:
        return base
    graph = base.copy()
    for _, _, edge in graph.edges(data=True):
        edge["throughput"] *= fraction
    return graph


def _broadcast_topology(candidate, graph, cfg, topology_cls):
    """Accept only complete directed routes. The simulator trusts supplied edge weights."""
    src, dsts, count = cfg["source_node"], cfg["dest_nodes"], cfg["num_partitions"]
    result = topology_cls(src, list(dsts), count)
    for dst in dsts:
        for partition in range(count):
            edges = candidate.paths[dst][str(partition)]
            route, node = [], src
            for u, v, _ in edges:
                if u != node or not graph.has_edge(u, v):
                    raise ValueError(f"Disconnected or missing edge for {dst}, partition {partition}")
                route.append([u, v, graph[u][v]])
                node = v
            if not route or node != dst:
                raise ValueError(f"Incomplete path for {dst}, partition {partition}")
            result.set_dst_partition_paths(dst, partition, route)
    return result


def _transaction_makespan(reference, seq) -> float:
    from numbers import Integral

    n = reference.num_txns
    if (not isinstance(seq, list) or len(seq) != n
            or any(isinstance(i, bool) or not isinstance(i, Integral) for i in seq)):
        raise ValueError("Expected a list of transaction indices")
    # Normalize NumPy integer indices and validate exactly what will be scored.
    indices = [int(i) for i in seq]
    if sorted(indices) != list(range(n)):
        raise ValueError("Invalid transaction permutation")
    makespan = float(reference.get_opt_seq_cost(indices))
    if not math.isfinite(makespan) or makespan < 0:
        raise BenchmarkError(f"Invalid reference makespan {makespan}")
    return makespan


def _eval_adrs_inprocess(task: str, code_path: Path, split: str) -> dict:
    t_all = time.perf_counter()
    code = code_path.read_text(encoding="utf-8")
    data_root = PUBLIC_ROOT if split == "dev" else PRIVATE_ROOT
    split_dir = "dev" if split == "dev" else "test"
    if split not in ("dev", "private") or not data_root.is_dir():
        raise BenchmarkError(f"Missing {split} benchmark data at {data_root}")
    with _adrs_resources("NumPy"):
        import numpy as np

    if task == "adrs-cant-be-late":
        traces_dir = data_root / "adrs/cant-be-late" / split_dir
        trace_files = sorted(traces_dir.glob("*.json"))
        if len(trace_files) != 20:
            raise BenchmarkError(f"Expected 20 traces in {traces_dir}")
        ns = {"np": np, "math": math}
        exec(compile(code, str(code_path), "exec"), ns)
        cls = ns.get("SpotPolicy")
        if cls is None:
            return {"valid": False, "score": None, "error": "Missing class SpotPolicy"}
        scores = []
        t0 = time.perf_counter()
        for idx, tf in enumerate(trace_files):
            with _adrs_resources(tf.name):
                raw = json.loads(tf.read_bytes())
                source = Path(raw["original_trace"]).stem
            zone = "us-west-2a" if split == "dev" else "us-west-2b"
            gpu = "k80_1" if idx < 10 else "v100_1"
            if source != f"{zone}_{gpu}" or not tf.name.startswith(f"{idx:02d}_{gpu}_"):
                raise BenchmarkError(f"Unexpected trace in {split} split: {tf.name}")
            scores.append(_spot_savings(cls(), raw, (54, 62, 72, 84)[idx % 4]))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_traces": len(scores), "case_values": scores,
                            "elapsed_s": round(time.perf_counter() - t0, 3)}}

    if task in ("adrs-cloudcast", "adrs-txn-scheduling"):
        sealed = False
        if split == "private":
            with _adrs_resources("benchmark edition"):
                edition = json.loads((data_root / "manifest.json").read_bytes())["edition"]
                if edition not in ("calibration", "sealed"):
                    raise BenchmarkError("Unknown benchmark edition")
                sealed = edition == "sealed"
        expected = _adrs_cases(task, split, sealed=sealed)

    if task == "adrs-cloudcast":
        cc_pub = PUBLIC_ROOT / "adrs/cloudcast"
        sys.path.insert(0, str(cc_pub))
        with _adrs_resources("CloudCast simulator"):
            import networkx as nx
            from broadcast import BroadCastTopology
            from simulator import BCSimulator
            from utils import make_nx_graph

        cfg_dir = data_root / "adrs/cloudcast" / split_dir
        cfg_files = sorted(cfg_dir.glob("*.json"))
        if tuple(cf.name for cf in cfg_files) != expected:
            raise BenchmarkError(f"Expected {expected} in {cfg_dir}")
        ns = {"nx": nx, "np": np, "BroadCastTopology": BroadCastTopology, "math": math}
        exec(compile(code, str(code_path), "exec"), ns)
        fn = ns.get("search_algorithm")
        if not callable(fn):
            return {"valid": False, "score": None, "error": "Missing function search_algorithm"}
        scores = []
        t0 = time.perf_counter()
        graphs = {}
        for cf in cfg_files:
            with _adrs_resources(cf.name):
                cfg = json.loads(cf.read_bytes())
                vms = cfg.get("num_vms", 1)
                src, dsts, count = cfg["source_node"], cfg["dest_nodes"], cfg["num_partitions"]
            if vms not in graphs:
                with _adrs_resources("CloudCast profiles"), contextlib.redirect_stdout(io.StringIO()):
                    graphs[vms] = make_nx_graph(str(cc_pub / "profiles/cost.csv"),
                                               str(cc_pub / "profiles/throughput.csv"), num_vms=vms)
            graph = _cloud_graph(graphs[vms], cfg)
            candidate = fn(src, list(dsts), graph.copy(), count)
            topo = _broadcast_topology(candidate, graph, cfg, BroadCastTopology)
            # The upstream simulator enumerates all simple paths in the union
            # graph just to print them. A legitimate multi-route plan can have
            # exponentially many. Cost uses the actual per-partition paths.
            sim = BCSimulator(num_vms=vms)
            sim._BCSimulator__get_path = lambda: ()
            with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink):
                _, cost = sim.evaluate_path(topo, cfg)
            if not math.isfinite(cost) or cost <= 0:
                raise BenchmarkError(f"Invalid reference broadcast cost: {cost}")
            scores.append(1000.0 / float(cost))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_configs": len(scores), "case_values": scores, "case_ids": expected,
                            "elapsed_s": round(time.perf_counter() - t0, 3)}}

    if task == "adrs-llm-sql":
        with _adrs_resources("pandas"):
            import pandas as pd
        csv_dir = data_root / "adrs/llm_sql" / split_dir
        csv_files = sorted(csv_dir.glob("*.csv"))
        expected = {"movies", "beer"} if split == "dev" else {"products", "PDMX"}
        if {cf.stem for cf in csv_files} != expected:
            raise BenchmarkError(f"Expected {sorted(expected)} in {csv_dir}")
        ns = {"pd": pd, "np": np, "math": math}
        exec(compile(code, str(code_path), "exec"), ns)
        fn = ns.get("reorder_dataframe")
        if not callable(fn):
            return {"valid": False, "score": None, "error": "Missing function reorder_dataframe"}
        scores = []
        prefix_hits = []
        runtimes = []
        for cf in csv_files:
            with _adrs_resources(cf.name):
                raw = pd.read_csv(cf, dtype=str, na_filter=False)
            if len(raw) != 2000:
                raise BenchmarkError(f"Expected 2000 rows in {cf.name}")
            cols = sorted(raw.columns.tolist())
            ref_rows = sorted(raw[cols].to_numpy().tolist())
            out, dt = _adrs_timed_call(fn, raw.copy(), cf.name)
            runtimes.append(round(dt, 4))
            if not isinstance(out, pd.DataFrame) or len(out) != len(raw) or sorted(out.columns.tolist()) != cols:
                raise ValueError(f"Invalid DataFrame shape or columns on {cf.name}")
            clean = out.fillna("").astype(str)
            if sorted(clean[cols].to_numpy().tolist()) != ref_rows:
                raise ValueError(f"Row multiset mismatch on {cf.name}")
            hit = _exact_prefix_hit_pct(clean.to_numpy().tolist())
            prefix_hits.append(hit)
            scores.append(0.95 * hit + 0.05 * (100.0 / (1.0 + dt)))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_tables": len(scores), "runtimes_s": runtimes,
                            "quality_metric": "prefix_hit_pct", "prefix_hit_pct": float(np.mean(prefix_hits)),
                            "case_values": prefix_hits, "elapsed_s": round(time.perf_counter() - t_all, 3)}}

    if task == "adrs-txn-scheduling":
        txn_pub = PUBLIC_ROOT / "adrs/txn_scheduling"
        sys.path.insert(0, str(txn_pub))
        wl_ns: dict = {}
        wl_file = data_root / "adrs/txn_scheduling" / f"{split_dir}_workloads.py"
        with _adrs_resources(wl_file.name):
            from txn_simulator import Workload
            exec(wl_file.read_text(encoding="utf-8"), wl_ns)
        workloads = [(k, v) for k, v in sorted(wl_ns.items()) if k.startswith("WORKLOAD_")]
        if tuple(k for k, _ in workloads) != expected:
            raise BenchmarkError(f"Expected {expected} in {wl_file}")
        ns = {"np": np, "math": math, "Workload": Workload}
        exec(compile(code, str(code_path), "exec"), ns)
        fn = ns.get("schedule_transactions")
        if not callable(fn):
            return {"valid": False, "score": None, "error": "Missing function schedule_transactions"}
        scores = []
        runtimes = []
        makespans = []
        for wname, raw_wl in workloads:
            with _adrs_resources(wname):
                # A scheduler may mutate the Workload it receives.
                reference, wl = Workload(raw_wl), Workload(raw_wl)
            seq, dt = _adrs_timed_call(fn, wl, wname)
            runtimes.append(round(dt, 4))
            makespan = _transaction_makespan(reference, seq)
            makespans.append(makespan)
            scores.append(100000.0 / (1.0 + makespan))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_workloads": len(scores), "runtimes_s": runtimes, "case_values": scores,
                            "makespans": makespans, "case_ids": expected,
                            "elapsed_s": round(time.perf_counter() - t_all, 3)}}

    return {"valid": False, "score": None, "error": f"Unknown ADRS task: {task}"}


def _ale_table(path: Path, field: str) -> list[tuple[int, int]]:
    """Check ALE-Bench's rank tables before using them, including the zero-score sentinel."""
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = [(int(r["rank"]), int(r[field])) for r in csv.DictReader(stream)]
    except (OSError, csv.Error, KeyError, TypeError, ValueError) as exc:
        raise BenchmarkError(f"Cannot read ALE table {path.name}") from exc
    if len(rows) < 2 or rows[0][0] != 1 or any(
        r1 < r0 or v1 > v0 or (r1 == r0 and v1 != v0)
        for (r0, v0), (r1, v1) in zip(rows, rows[1:])
    ):
        raise BenchmarkError(f"Invalid rank or value order in {path.name}")
    if field == "score" and (rows[-1][1] != 0 or rows[-2][1] <= 0):
        raise BenchmarkError(f"Expected a single final zero score in {path.name}")
    return rows


def _rank_performance(rank_val: float, perf_csv: Path) -> int:
    rows = _ale_table(perf_csv, "performance")
    table = {float((rows[i][0] + rows[i + 1][0] - 1) / 2): rows[i][1]
             for i in range(len(rows) - 1) if rows[i][0] != rows[i + 1][0]}
    table[float(rows[-1][0])] = rows[-1][1]
    keys = sorted(table)
    if rank_val in table:
        return table[rank_val]
    if not 1 <= rank_val <= keys[-1] or len(keys) < 2:
        raise BenchmarkError("ALE rank lies outside performance table")
    lo, hi = 0, len(keys) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if rank_val < keys[mid] else (mid, hi)
    r0, r1 = keys[lo], keys[hi]
    return round(table[r0] + (table[r1] - table[r0]) * (rank_val - r0) / (r1 - r0))


def _standings_rank(overall: int, standings_csv: Path) -> tuple[int, float]:
    rows = _ale_table(standings_csv, "score")
    if overall < 0:
        raise ValueError("Negative ALE total score")
    srl = []
    r0 = rows[0][0]
    for i in range(1, len(rows)):
        if rows[i - 1][1] != rows[i][1]:
            srl.append((rows[i - 1][1], r0, rows[i][0] - 1))
            r0 = rows[i][0]
    srl.append((rows[-1][1], rows[-1][0], rows[-1][0]))
    last_r = srl[-1][1]
    if overall == 0:
        return last_r, float(last_r)
    for sc, lo, hi in srl:
        if overall > sc:
            return lo, float(lo)
        if overall == sc:
            return lo, float((lo + hi) / 2.0)
    return last_r, float(last_r)


def _ale_inputs(pid: str, split: str, case_limit: int | None) -> tuple[dict, Path, list[Path]]:
    if split not in {"dev", "private"}:
        raise ValueError("Unknown ALE split")
    if case_limit is not None and (split != "dev" or type(case_limit) is not int or not 1 <= case_limit <= 20):
        raise ValueError("Only dev evaluation accepts a case limit from 1 to 20")
    pub = PUBLIC_ROOT / "ale" / pid
    root = pub if split == "dev" else PRIVATE_ROOT / "ale" / pid
    try:
        meta = json.loads((pub / "meta.json").read_bytes())
        expected = {"problem_id": pid, "problem_type": "batch", "score_type": "maximize",
                    "time_limit": 3.0 if pid == "ahc004" else 2.0, "memory_limit": 1 << 30, "dev_cases": 20}
        if not isinstance(meta, dict) or any(meta.get(k) != v for k, v in expected.items()):
            raise BenchmarkError(f"Wrong ALE benchmark metadata for {pid}")
        if split == "private":
            private = json.loads((root / "meta.json").read_bytes())
            if private != {**meta, "private_cases": 100}:
                raise BenchmarkError(f"Mismatched dev/private ALE metadata for {pid}")
        tester = pub / "tester"
        if not tester.is_file() or not os.access(tester, os.X_OK):
            raise BenchmarkError(f"Missing or non-executable tester for {pid}")
        n = 20 if split == "dev" else 100
        cases = sorted((root / split).glob("*.txt"))
        if ([p.name for p in cases] != [f"{i:04d}.txt" for i in range(n)]
                or any(not p.is_file() or p.is_symlink() or not p.stat().st_size for p in cases)):
            raise BenchmarkError(f"Expected {n} complete {split} cases for {pid}")
    except (OSError, ValueError) as exc:
        raise BenchmarkError(f"Cannot read {pid} benchmark data") from exc
    return meta, tester, cases[:case_limit]


def _ale_wait(proc: subprocess.Popen, timeout: float) -> int:
    """Measure wall nanoseconds without Popen.wait(timeout)'s 50 ms backoff."""
    start = time.monotonic_ns()
    try:
        fd = os.pidfd_open(proc.pid)
    except (AttributeError, OSError):
        # Older kernels and restricted containers may not provide pidfds.
        # Keep the polling interval well below the grader's 10 ms time unit.
        deadline = start + math.ceil(timeout * 1_000_000_000)
        while proc.poll() is None:
            if time.monotonic_ns() >= deadline:
                raise subprocess.TimeoutExpired(proc.args, timeout)
            time.sleep(0.001)
        return time.monotonic_ns() - start
    try:
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        events = poller.poll(math.ceil(timeout * 1000))
        if not events:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        if not (events[0][1] & select.POLLIN):
            raise BenchmarkError("Cannot monitor ALE process")
        # The caller kills any remaining descendants and reaps the process.
        return time.monotonic_ns() - start
    finally:
        os.close(fd)


def _ale_usage(profile: str, elapsed_ns: int) -> tuple[float, int]:
    # GNU time uses civil time for %e, which can jump in either direction on
    # guest clock sync. Keep its centisecond resolution, CPU accounting and RSS.
    from decimal import Decimal

    match = re.fullmatch(r"([0-9]+\.[0-9]+) ([0-9]+\.[0-9]+) ([0-9]+)", profile.strip())
    if not match or elapsed_ns < 0:
        raise BenchmarkError("Invalid ALE resource profile")
    user, system = map(Decimal, match.groups()[:2])
    wall = Decimal(elapsed_ns // 10_000_000) / 100
    return float(max(wall, user + system)), int(match[3]) * 1024


def _ale_judge(pid: str, tester: Path, case: Path, out_file: Path) -> tuple[int | None, str]:
    judge = subprocess.run([str(tester), str(case), str(out_file)], capture_output=True, text=True, timeout=15)
    message = judge.stderr.strip()
    if judge.returncode == 1 and message.startswith("wrong answer:"):
        return None, f"WA on {case.name}: {message[-180:]}"
    # All four bundled Rust testers write precisely one integer score to stderr on success.
    match = re.fullmatch(r"Score = ([0-9]{1,9})", message)
    bounds = {"ahc002": 50 * 50 * 99, "ahc004": 200_000_000, "ahc006": 100_000, "ahc009": 100_000_000}
    if judge.returncode != 0 or judge.stdout.strip() or not match or int(match[1]) > bounds[pid]:
        raise BenchmarkError(f"Unexpected {pid} tester result on {case.name} (exit {judge.returncode})")
    return int(match[1]), ""


def _ale_case(case: Path, *, pid: str, tester: Path, sol_bin: Path, tl: float, mem: int):
    """Run and time one independent input. Never share output or resource files between cases."""
    def _limits():
        # Keep a hard safety ceiling separate from the contest's resident memory limit.
        limit = resource.getrlimit(resource.RLIMIT_AS)[1]
        ceiling = 2 * mem if limit == resource.RLIM_INFINITY else min(2 * mem, limit)
        resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
        stack = min(mem // 4, 256 * 1024 * 1024)
        hard = resource.getrlimit(resource.RLIMIT_STACK)[1]
        if hard != resource.RLIM_INFINITY:
            stack = min(stack, hard)
        resource.setrlimit(resource.RLIMIT_STACK, (stack, hard))

    with tempfile.TemporaryDirectory(dir=sol_bin.parent) as scratch:
        out_file = Path(scratch) / "out.txt"
        profile = Path(scratch) / "usage.txt"
        with case.open("rb") as fin, out_file.open("wb") as fout, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                ["/usr/bin/time", "-f", "%U %S %M", "-o", str(profile), str(sol_bin)],
                stdin=fin, stdout=fout, stderr=err,
                start_new_session=True, preexec_fn=_limits,
            )
            try:
                # Leave margin for cleanup. Apply the contest limit to measured wall/CPU below.
                elapsed_ns = _ale_wait(proc, math.ceil(tl + 0.1) + 0.2)
            except subprocess.TimeoutExpired:
                return f"TLE on {case.name} (>{tl:.1f}s)"
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=2)
            if proc.returncode != 0:
                err.seek(max(0, err.tell() - 320))
                tail = err.read(320).decode("utf-8", "replace")[-160:].strip()
                return f"RE ({proc.returncode}) on {case.name}: {tail}"
        dt, rss = _ale_usage(profile.read_text(encoding="ascii"), elapsed_ns)
        if dt > tl:
            return f"TLE on {case.name} ({dt:.2f}s > {tl:.1f}s)"
        if rss > mem:
            return f"MLE on {case.name} ({rss} > {mem} bytes)"
        sc, reason = _ale_judge(pid, tester, case, out_file)
        if sc is None:
            return reason
        return sc, dt, rss


def _case_results(run, cases, workers):
    if workers == 1:
        yield from map(run, cases)
        return

    # Popen uses preexec_fn for contest limits. Run it from single-threaded
    # processes, never a thread pool. Bound speculative work after a failure
    # and consume verdicts in input order regardless of completion order.
    from concurrent.futures import ProcessPoolExecutor
    from itertools import batched
    import multiprocessing

    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        for group in batched(cases, workers):
            yield from pool.map(run, group)


def _eval_ale(task: str, code_path: Path, split: str, *, case_limit: int | None = None, case_workers: int = 1) -> dict:
    if type(case_workers) is not int or case_workers not in (1, 2) or (
            case_workers > 1 and (split != "dev" or case_limit is not None)):
        raise ValueError("Parallel cases require the full public evaluation")
    try:
        return _run_ale(task, code_path, split, case_limit, case_workers)
    except (OSError, subprocess.SubprocessError) as exc:
        raise BenchmarkError(f"ALE evaluation infrastructure failed for {task}: {exc}") from exc


def _run_ale(task: str, code_path: Path, split: str, case_limit: int | None, case_workers: int) -> dict:
    pid = task.removeprefix("ale-")
    meta, tester, cases = _ale_inputs(pid, split, case_limit)
    tl = float(meta["time_limit"])
    mem = int(meta["memory_limit"])
    with tempfile.TemporaryDirectory(prefix=f"ale_{pid}_") as td:
        tmp = Path(td)
        sol_bin = tmp / "sol"
        try:
            comp = subprocess.run(
                ["g++", "-O2", "-std=gnu++20", "-pipe", "-o", str(sol_bin), str(code_path)],
                capture_output=True, text=True, errors="replace", timeout=60,
            )
        except subprocess.TimeoutExpired:
            return {"valid": False, "score": None, "error": "CompileError: exceeded 60s"}
        if comp.returncode != 0:
            return {"valid": False, "score": None, "error": f"CompileError: {comp.stderr[-300:].strip()}"}

        scores = []
        max_dt = 0.0
        max_rss = 0

        run = partial(_ale_case, pid=pid, tester=tester, sol_bin=sol_bin, tl=tl, mem=mem)
        with contextlib.closing(_case_results(run, cases, case_workers)) as results:
            for result in results:
                if isinstance(result, str):
                    return {"valid": False, "score": None, "error": result}
                sc, dt, rss = result
                scores.append(sc)
                max_dt = max(max_dt, dt)
                max_rss = max(max_rss, rss)

        total_score = sum(scores)
        mean_score = total_score / len(scores)
        details = {"ac_count": len(scores), "n_cases": len(cases), "max_rss_bytes": max_rss,
                   "quality_metric": "total_score", "case_values": scores,
                   "total_score": total_score, "mean_score": mean_score, "max_elapsed_s": round(max_dt, 3)}
        if split == "private":
            priv_dir = PRIVATE_ROOT / "ale" / pid
            rank, rank_mid = _standings_rank(total_score, priv_dir / "standings_scores_lite.csv")
            elo = _rank_performance(rank_mid, priv_dir / "performance.csv")
            details.update(rank=rank, performance_rank=rank_mid, elo=elo)
            return {"valid": True, "score": float(elo), "details": details}
        return {"valid": True, "score": float(mean_score), "details": details}


def evaluate_isolated(task: str, code_path: Path, split: str, *, case_limit: int | None = None,
                      case_workers: int = 1) -> dict:
    if split not in ("dev", "private"):
        raise ValueError("Unknown benchmark split")
    if task in ALE_TASKS:
        return _eval_ale(task, code_path, split, case_limit=case_limit, case_workers=case_workers)
    if task not in ADRS_TASKS or case_limit is not None:
        raise ValueError("Unsupported task or sample limit")
    # Allow all 13 schedulers their full per-workload budget plus setup.
    timeout = 45 if task in ("adrs-cant-be-late", "adrs-txn-scheduling") else 30
    # Keep candidate prints, native-library diagnostics and atexit handlers off
    # the score channel. An early program exit cannot substitute a printed score.
    with tempfile.TemporaryFile() as result:
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", __file__, "--task", task, "--solution", str(code_path),
                 "--split", split, "--result-fd", str(result.fileno())],
                pass_fds=(result.fileno(),), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"valid": False, "score": None, "error": f"Evaluation timed out after {timeout}s"}
        result.seek(0)
        raw = result.read()
    if not raw or proc.returncode:
        return {"valid": False, "score": None, "error": f"Submission exited without a verdict ({proc.returncode})"}
    verdict = json.loads(raw)
    if "benchmark_error" in verdict:
        raise BenchmarkError(verdict["benchmark_error"])
    return verdict


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate an ADRS or ALE-Bench candidate inside swarmorg-sci.")
    ap.add_argument("--task", choices=sorted(ADRS_TASKS | ALE_TASKS))
    ap.add_argument("--solution", type=Path)
    ap.add_argument("--split", choices=("dev", "private"), default="dev")
    ap.add_argument("--dev-cases", type=int, help="Quick ALE dev check on the first K public cases (1..20)")
    ap.add_argument("--result-fd", type=int, help=argparse.SUPPRESS)
    ap.add_argument("--batch", action="store_true", help="Read JSONL evaluation requests on stdin")
    ap.add_argument("--case-workers", type=int, choices=(1, 2), default=1, help=argparse.SUPPRESS)
    ap.add_argument("--public-manifest", help=argparse.SUPPRESS)
    ap.add_argument("--worker-sha256", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.dev_cases is not None and (args.batch or args.task not in ALE_TASKS or args.split != "dev"
                                        or not 1 <= args.dev_cases <= 20):
        ap.error("--dev-cases requires a single ALE dev task and a limit in 1..20")
    if args.case_workers > 1 and (not args.batch or args.split != "dev"):
        ap.error("--case-workers requires public batch evaluation")
    if args.batch:
        if args.public_manifest or args.worker_sha256:
            digest, meta = verify_assets(PUBLIC_ROOT)
            if digest != args.public_manifest or meta["files"].get("eval_worker.py") != args.worker_sha256:
                raise BenchmarkError("Mismatched public benchmark or evaluator. Prepare and rebuild the study image.")
        for line in sys.stdin:
            if not line.strip():
                continue
            req = json.loads(line)
            task = req["task"]
            if req.get("split", "dev") != args.split:
                raise BenchmarkError("Worker split mismatch")
            suffix = ".cpp" if task in ALE_TASKS else ".py"
            with tempfile.TemporaryDirectory(prefix="eval_cand_") as td:
                code_path = Path(td) / f"solution{suffix}"
                code_path.write_text(req["code"], encoding="utf-8")
                res = evaluate_isolated(task, code_path, args.split, case_workers=args.case_workers)
            print(json.dumps(res, separators=(",", ":"), allow_nan=False), flush=True)
        return 0

    if not args.task or not args.solution:
        ap.error("Provide --task and --solution (or --batch)")
    if args.result_fd is not None:
        try:
            res = _eval_adrs_inprocess(args.task, args.solution, args.split)
        except BenchmarkError as exc:
            res = {"benchmark_error": str(exc)}
        except Exception as exc:
            res = {"valid": False, "score": None, "error": f"{type(exc).__name__}: {exc}"[:300]}
        with os.fdopen(args.result_fd, "w") as result:
            json.dump(res, result, allow_nan=False)
        return 0
    res = evaluate_isolated(args.task, args.solution, args.split, case_limit=args.dev_cases)
    print(json.dumps(res, indent=2, allow_nan=False))
    return 0 if res.get("valid") else 1


if __name__ == "__main__":
    raise SystemExit(main())
