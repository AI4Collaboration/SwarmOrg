"""Isolated evaluator for ADRS (Python) and ALE-Bench (C++20) tasks.

Runs inside `swarmorg-sci:latest`. During collection only `/opt/swarmorg/benchmarks`
(public dev data) exists. During offline scoring, `--network=none` scoring containers
also mount held-out data read-only at `/opt/swarmorg/private`.
"""
import argparse
import contextlib
import csv
import io
import json
import math
import os
from pathlib import Path
import re
import resource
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


def _eval_adrs_inprocess(task: str, code_path: Path, split: str) -> dict:
    t_all = time.perf_counter()
    code = code_path.read_text(encoding="utf-8")
    data_root = PUBLIC_ROOT if split == "dev" else PRIVATE_ROOT
    split_dir = "dev" if split == "dev" else "test"
    if not data_root.is_dir():
        return {"valid": False, "score": None, "error": f"Missing {split} benchmark data at {data_root}"}

    if task == "adrs-cant-be-late":
        import numpy as np
        traces_dir = data_root / "adrs/cant-be-late" / split_dir
        trace_files = sorted(traces_dir.glob("*.json"))
        if not trace_files:
            return {"valid": False, "score": None, "error": f"No traces in {traces_dir}"}
        ns = {"np": np, "math": math}
        exec(compile(code, str(code_path), "exec"), ns)
        cls = ns.get("SpotPolicy")
        if cls is None:
            return {"valid": False, "score": None, "error": "Missing class SpotPolicy"}
        scores = []
        t0 = time.perf_counter()
        for idx, tf in enumerate(trace_files):
            raw = json.loads(tf.read_text(encoding="utf-8"))
            arr = raw["data"]
            gap = float(raw["metadata"].get("gap_seconds", 600)) / 3600.0
            th, dh, oh = 48.0, [54.0, 62.0, 72.0, 84.0][idx % 4], 0.20
            pol = cls()
            if hasattr(pol, "reset"):
                pol.reset()
            wd = el = cost = poh = 0.0
            lc, hist = "NONE", []
            for tk in range(min(int(math.ceil(dh / gap)) + 2, len(arr))):
                if wd >= th - 1e-9 or el >= dh - 1e-9:
                    break
                hs = arr[tk] == 0
                hist.append(int(hs))
                if lc == "SPOT" and not hs:
                    lc = "NONE"
                act = str(pol.step(hs, lc, el, wd, th, dh, oh, gap, hist)).upper()
                if act not in ("SPOT", "ON_DEMAND", "NONE"):
                    raise ValueError(f"Invalid action: {act}")
                if act == "SPOT" and not hs:
                    act = "NONE"
                dt = min(gap, dh - el)
                if act != "NONE" and act != lc:
                    poh = oh
                if act in ("SPOT", "ON_DEMAND"):
                    cost += (1.0 if act == "SPOT" else 3.06) * dt
                    wd += max(0.0, dt - poh)
                    poh = max(0.0, poh - dt)
                else:
                    poh = 0.0
                lc = act
                el += dt
            od = 3.06 * (th + oh)
            scores.append(max(0.0, 20.0 * (wd / th) - 20.0) if wd < th - 1e-4 else max(0.0, 100.0 * (1.0 - cost / od)))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_traces": len(scores), "elapsed_s": round(time.perf_counter() - t0, 3)}}

    if task == "adrs-cloudcast":
        import networkx as nx
        import numpy as np
        cc_pub = PUBLIC_ROOT / "adrs/cloudcast"
        sys.path.insert(0, str(cc_pub))
        from broadcast import BroadCastTopology
        from simulator import BCSimulator
        from utils import make_nx_graph

        cfg_dir = data_root / "adrs/cloudcast" / split_dir
        cfg_files = sorted(cfg_dir.glob("*.json"))
        if not cfg_files:
            return {"valid": False, "score": None, "error": f"No configs in {cfg_dir}"}
        ns = {"nx": nx, "np": np, "BroadCastTopology": BroadCastTopology, "math": math}
        exec(compile(code, str(code_path), "exec"), ns)
        fn = ns.get("search_algorithm")
        if not callable(fn):
            return {"valid": False, "score": None, "error": "Missing function search_algorithm"}
        scores = []
        t0 = time.perf_counter()
        for cf in cfg_files:
            cfg = json.loads(cf.read_text(encoding="utf-8"))
            with contextlib.redirect_stdout(io.StringIO()):
                graph = make_nx_graph(
                    str(cc_pub / "profiles/cost.csv"),
                    str(cc_pub / "profiles/throughput.csv"),
                    num_vms=cfg.get("num_vms", 1),
                )
            topo = fn(cfg["source_node"], list(cfg["dest_nodes"]), graph.copy(), int(cfg["num_partitions"]))
            for dst in cfg["dest_nodes"]:
                for p in range(int(cfg["num_partitions"])):
                    edges = topo.paths[dst][str(p)]
                    if (not edges or edges[0][0] != cfg["source_node"] or edges[-1][1] != dst
                            or any(not graph.has_edge(a, b) for a, b, _ in edges)):
                        raise ValueError(f"Invalid path in {cf.name}")
            with tempfile.TemporaryDirectory(prefix="cc_sim_") as tmp_dir:
                with contextlib.redirect_stdout(io.StringIO()):
                    _, cost = BCSimulator(num_vms=cfg.get("num_vms", 1), output_dir=tmp_dir).evaluate_path(topo, cfg)
            if not math.isfinite(cost) or cost <= 0:
                raise ValueError(f"Invalid broadcast cost: {cost}")
            scores.append(1000.0 / float(cost))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_configs": len(scores), "elapsed_s": round(time.perf_counter() - t0, 3)}}

    if task == "adrs-llm-sql":
        import numpy as np
        import pandas as pd
        csv_dir = data_root / "adrs/llm_sql" / split_dir
        csv_files = sorted(csv_dir.glob("*.csv"))
        if not csv_files:
            return {"valid": False, "score": None, "error": f"No tables in {csv_dir}"}
        ns = {"pd": pd, "np": np, "math": math}
        exec(compile(code, str(code_path), "exec"), ns)
        fn = ns.get("reorder_dataframe")
        if not callable(fn):
            return {"valid": False, "score": None, "error": "Missing function reorder_dataframe"}
        scores = []
        runtimes = []
        for cf in csv_files:
            raw = pd.read_csv(cf).fillna("").astype(str)
            cols = sorted(raw.columns.tolist())
            ref_rows = sorted(raw[cols].to_numpy().tolist())
            t1 = time.perf_counter()
            out = fn(raw.copy())
            dt = time.perf_counter() - t1
            runtimes.append(round(dt, 4))
            if dt > 3.0:
                raise ValueError(f"Exceeded 3.0s runtime limit on {cf.name} ({dt:.2f}s)")
            if not isinstance(out, pd.DataFrame) or len(out) != len(raw) or sorted(out.columns.tolist()) != cols:
                raise ValueError(f"Invalid DataFrame shape or columns on {cf.name}")
            clean = out.fillna("").astype(str)
            if sorted(clean[cols].to_numpy().tolist()) != ref_rows:
                raise ValueError(f"Row multiset mismatch on {cf.name}")
            hit = _exact_prefix_hit_pct(clean.to_numpy().tolist())
            scores.append(0.95 * hit + 0.05 * (100.0 / (1.0 + dt)))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_tables": len(scores), "runtimes_s": runtimes, "elapsed_s": round(time.perf_counter() - t_all, 3)}}

    if task == "adrs-txn-scheduling":
        import numpy as np
        txn_pub = PUBLIC_ROOT / "adrs/txn_scheduling"
        sys.path.insert(0, str(txn_pub))
        from txn_simulator import Workload

        wl_ns: dict = {}
        wl_file = (txn_pub / "dev_workloads.py") if split == "dev" else (PRIVATE_ROOT / "adrs/txn_scheduling/test_workloads.py")
        exec(wl_file.read_text(encoding="utf-8"), wl_ns)
        workloads = [(k, v) for k, v in sorted(wl_ns.items()) if k.startswith("WORKLOAD_")]
        if not workloads:
            return {"valid": False, "score": None, "error": f"No workloads in {wl_file}"}
        ns = {"np": np, "math": math, "Workload": Workload}
        exec(compile(code, str(code_path), "exec"), ns)
        fn = ns.get("schedule_transactions")
        if not callable(fn):
            return {"valid": False, "score": None, "error": "Missing function schedule_transactions"}
        scores = []
        runtimes = []
        for wname, raw_wl in workloads:
            wl = Workload(raw_wl)
            t1 = time.perf_counter()
            seq = fn(wl)
            dt = time.perf_counter() - t1
            runtimes.append(round(dt, 4))
            if dt > 3.0:
                raise ValueError(f"Exceeded 3.0s runtime limit on {wname} ({dt:.2f}s)")
            if not isinstance(seq, list) or len(seq) != wl.num_txns or set(seq) != set(range(wl.num_txns)):
                raise ValueError(f"Invalid permutation on {wname}")
            # Reconstruct a clean Workload to verify exact makespan.
            makespan = float(Workload(raw_wl).get_opt_seq_cost(seq))
            if not math.isfinite(makespan) or makespan < 0:
                raise ValueError(f"Invalid makespan {makespan} on {wname}")
            scores.append(100000.0 / (1.0 + makespan))
        return {"valid": True, "score": float(np.mean(scores)),
                "details": {"n_workloads": len(scores), "runtimes_s": runtimes, "elapsed_s": round(time.perf_counter() - t_all, 3)}}

    return {"valid": False, "score": None, "error": f"Unknown ADRS task: {task}"}


def _rank_performance(rank_val: float, perf_csv: Path) -> int:
    rows = [(int(r["rank"]), int(r["performance"])) for r in csv.DictReader(perf_csv.open(encoding="utf-8"))]
    table = {float((rows[i][0] + rows[i + 1][0] - 1) / 2): rows[i][1]
             for i in range(len(rows) - 1) if rows[i][0] != rows[i + 1][0]}
    table[float(rows[-1][0])] = rows[-1][1]
    keys = sorted(table)
    if rank_val in table:
        return table[rank_val]
    if rank_val <= keys[0]:
        return table[keys[0]]
    if rank_val >= keys[-1]:
        return table[keys[-1]]
    lo, hi = 0, len(keys) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if rank_val < keys[mid] else (mid, hi)
    r0, r1 = keys[lo], keys[hi]
    return round(table[r0] + (table[r1] - table[r0]) * (rank_val - r0) / (r1 - r0))


def _standings_rank(overall: int, standings_csv: Path) -> tuple[int, float]:
    rows = [(int(r["rank"]), int(r["score"])) for r in csv.DictReader(standings_csv.open(encoding="utf-8"))]
    srl = []
    r0 = rows[0][0]
    for i in range(1, len(rows)):
        if rows[i - 1][1] != rows[i][1]:
            srl.append((rows[i - 1][1], r0, rows[i][0] - 1))
            r0 = rows[i][0]
    srl.append((rows[-1][1], rows[-1][0], rows[-1][0]))
    last_r = srl[-1][1]
    if overall <= 0:
        return last_r, float(last_r)
    for sc, lo, hi in srl:
        if overall > sc:
            return lo, float(lo)
        if overall == sc:
            return lo, float((lo + hi) / 2.0)
    return last_r, float(last_r)


def _eval_ale(task: str, code_path: Path, split: str) -> dict:
    pid = task.removeprefix("ale-")
    pub_dir = PUBLIC_ROOT / "ale" / pid
    meta = json.loads((pub_dir / "meta.json").read_text(encoding="utf-8"))
    tester = pub_dir / "tester"
    if not tester.is_file():
        return {"valid": False, "score": None, "error": f"Missing tester binary at {tester}"}
    if split == "dev":
        cases = sorted((pub_dir / "dev").glob("*.txt"))
    else:
        priv_dir = PRIVATE_ROOT / "ale" / pid
        cases = sorted((priv_dir / "private").glob("*.txt"))
    if not cases:
        return {"valid": False, "score": None, "error": f"No {split} cases for {pid}"}

    tl = float(meta["time_limit"])
    mem = max(int(meta["memory_limit"]), 1024 * 1024 * 1024)
    with tempfile.TemporaryDirectory(prefix=f"ale_{pid}_") as td:
        tmp = Path(td)
        sol_bin = tmp / "sol"
        comp = subprocess.run(
            ["g++", "-O2", "-std=gnu++20", "-pipe", "-o", str(sol_bin), str(code_path)],
            capture_output=True, text=True, timeout=30,
        )
        if comp.returncode != 0:
            return {"valid": False, "score": None, "error": f"CompileError: {comp.stderr[-300:].strip()}"}

        scores = []
        max_dt = 0.0
        for case in cases:
            out_file = tmp / "out.txt"
            t0 = time.perf_counter()

            def _limits():
                resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
                stack = min(mem // 4, 256 * 1024 * 1024)
                hard = resource.getrlimit(resource.RLIMIT_STACK)[1]
                if hard != resource.RLIM_INFINITY:
                    stack = min(stack, hard)
                resource.setrlimit(resource.RLIMIT_STACK, (stack, hard))

            with case.open("rb") as fin, out_file.open("wb") as fout:
                proc = subprocess.Popen(
                    [str(sol_bin)], stdin=fin, stdout=fout, stderr=subprocess.PIPE,
                    start_new_session=True, preexec_fn=_limits,
                )
                try:
                    _, err_b = proc.communicate(timeout=tl + 0.25)
                    dt = time.perf_counter() - t0
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    proc.communicate()
                    return {"valid": False, "score": None, "error": f"TLE on {case.name} (>{tl:.1f}s)"}
            max_dt = max(max_dt, dt)
            if dt > tl + 0.15:
                return {"valid": False, "score": None, "error": f"TLE on {case.name} ({dt:.2f}s > {tl:.1f}s)"}
            if proc.returncode != 0:
                return {"valid": False, "score": None,
                        "error": f"RE ({proc.returncode}) on {case.name}: {err_b.decode('utf-8', 'replace')[-160:].strip()}"}
            judge = subprocess.run([str(tester), str(case), str(out_file)], capture_output=True, text=True, timeout=15)
            comb = (judge.stderr or "") + "\n" + (judge.stdout or "")
            matches = re.findall(r"Score\s*=\s*(-?\d+)", comb)
            sc = int(matches[-1]) if matches else None
            if judge.returncode != 0 or sc is None or sc < 0:
                return {"valid": False, "score": None, "error": f"WA on {case.name}: {comb.strip()[-180:]}"}
            scores.append(sc)

        total_score = sum(scores)
        mean_score = total_score / len(scores)
        details = {"ac_count": len(scores), "n_cases": len(cases),
                   "total_score": total_score, "mean_score": mean_score, "max_elapsed_s": round(max_dt, 3)}
        if split == "private":
            priv_dir = PRIVATE_ROOT / "ale" / pid
            rank, rank_mid = _standings_rank(total_score, priv_dir / "standings_scores_lite.csv")
            elo = _rank_performance(rank_mid, priv_dir / "performance.csv")
            details.update(rank=rank, elo=elo)
            return {"valid": True, "score": float(elo), "details": details}
        return {"valid": True, "score": float(mean_score), "details": details}


def evaluate_isolated(task: str, code_path: Path, split: str) -> dict:
    if task in ALE_TASKS:
        try:
            return _eval_ale(task, code_path, split)
        except Exception as exc:
            return {"valid": False, "score": None, "error": f"{type(exc).__name__}: {exc}"[:300]}
    if task in ADRS_TASKS:
        timeout = 45 if task == "adrs-cant-be-late" else 30
        try:
            proc = subprocess.run(
                [sys.executable, "-I", __file__, "--task", task, "--solution", str(code_path),
                 "--split", split, "--inprocess"],
                capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"valid": False, "score": None, "error": f"Evaluation timed out after {timeout}s"}
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        if proc.returncode == 0 and lines:
            try:
                return json.loads(lines[-1])
            except json.JSONDecodeError:
                pass
        detail = (proc.stderr or proc.stdout).strip()[-240:]
        return {"valid": False, "score": None, "error": detail or f"Exit {proc.returncode}"}
    return {"valid": False, "score": None, "error": f"Unsupported task: {task}"}


def main() -> int:
    ap = argparse.ArgumentParser(description="Evaluate an ADRS or ALE-Bench candidate inside swarmorg-sci.")
    ap.add_argument("--task", choices=sorted(ADRS_TASKS | ALE_TASKS))
    ap.add_argument("--solution", type=Path)
    ap.add_argument("--split", choices=("dev", "private"), default="dev")
    ap.add_argument("--inprocess", action="store_true")
    ap.add_argument("--batch", action="store_true", help="Read JSONL evaluation requests on stdin")
    args = ap.parse_args()

    if args.batch:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            req = json.loads(line)
            task = req["task"]
            split = req.get("split", "dev")
            suffix = ".cpp" if task in ALE_TASKS else ".py"
            with tempfile.TemporaryDirectory(prefix="eval_cand_") as td:
                code_path = Path(td) / f"solution{suffix}"
                code_path.write_text(req["code"], encoding="utf-8")
                res = evaluate_isolated(task, code_path, split)
            sys.stdout.write(json.dumps(res, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        return 0

    if not args.task or not args.solution:
        ap.error("Provide --task and --solution (or --batch)")
    if args.inprocess:
        try:
            res = _eval_adrs_inprocess(args.task, args.solution, args.split)
        except Exception as exc:
            res = {"valid": False, "score": None, "error": f"{type(exc).__name__}: {exc}"[:300]}
        print(json.dumps(res, separators=(",", ":")))
        return 0
    res = evaluate_isolated(args.task, args.solution, args.split)
    print(json.dumps(res, indent=2))
    return 0 if res.get("valid") else 1


if __name__ == "__main__":
    raise SystemExit(main())
