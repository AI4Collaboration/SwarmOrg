"""Public scenario registry. The entry point only runs in a disposable dev container."""
import contextlib
import hashlib
import json
import math
from pathlib import Path
import runpy
import sys

ROOT = Path("/opt/swarmorg/benchmarks")


def spot_grid(root, worker, code):
    """Each public window supports all four registered deadlines, including at +8 hours."""
    import numpy as np

    paths = sorted((root / "adrs/cant-be-late/dev").glob("*.json"))
    if len(paths) != 20:
        raise ValueError("Incomplete public trace set")
    traces = [json.loads(p.read_bytes()) for p in paths]
    deadlines = (54, 62, 72, 84)
    for trace in traces:
        gap = trace["metadata"]["gap_seconds"]
        if type(gap) is not int or gap <= 0 or 28800 % gap or len(trace["data"]) * gap < 92 * 3600:
            raise ValueError("Unsupported public window")
    for label, hours in (("original", 0), ("cross", 0), ("shift", 8)):
        ns = {"np": np, "math": math}
        exec(compile(code, "solution.py", "exec"), ns)
        for i, trace in enumerate(traces):
            start = hours * 3600 // trace["metadata"]["gap_seconds"]
            window = dict(trace, data=trace["data"][start:])
            for deadline in ([deadlines[i % 4]] if label == "original" else deadlines):
                try:
                    quality = worker["_spot_savings"](ns["SpotPolicy"](), window, deadline)
                except ValueError as exc:
                    if not str(exc).startswith("Missed hard deadline of "):
                        raise
                    quality = None
                yield label, f"{i}/{hours}/{deadline}", quality


# An adapter returns (suite, public case ID, quality or None for infeasible).
# "original" must reproduce the archived public quality in this metric.
REGISTRY = {"adrs-cant-be-late": (spot_grid, {"original": 20, "cross": 80, "shift": 80})}


def main():
    req = json.load(sys.stdin)
    worker = runpy.run_path(str(ROOT / "eval_worker.py"))
    digest, meta = worker["verify_assets"](ROOT)
    if (digest != req["public"] or meta["files"]["eval_worker.py"] != req["worker"]
            or hashlib.sha256(req["code"].encode()).hexdigest() != req["digest"]):
        raise ValueError("Mismatched public diagnostic inputs")
    adapter, _ = REGISTRY[req["task"]]
    with contextlib.redirect_stdout(sys.stderr):
        rows = list(adapter(ROOT, worker, req["code"]))
    print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    main()
