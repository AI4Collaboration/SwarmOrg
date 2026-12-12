"""Analyze SwarmOrg archives and check candidate constructions without executing agent code."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
import tarfile
from typing import Any

GOV_RE = re.compile(r"(?:index|readme|progress|contributors|status|manifest|toc|roster|plan|coord|protocol|convention|claim|assign|board|roadmap|charter|catalog)", re.I)
AUDIT_RE = re.compile(r"(?:audit|check|verif|test|crosscheck|correct|confirm|review|validate|referee|falsif|critique|bug|errata|retract|supersed)", re.I)
SYNTH_RE = re.compile(r"(?:final|master|synth|consol|summary|overview|report|paper|manuscript|theorem|survey|compendium|unified|executive)", re.I)


def gini(vals: list[float]) -> float:
    xs = sorted(v for v in vals if v >= 0)
    n, s = len(xs), sum(xs)
    return 0.0 if (n == 0 or s == 0) else sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(xs)) / (n * s)


def freeman_centralization(degs: list[int], n: int) -> float:
    if n < 3 or not degs:
        return 0.0
    return (len(degs) * max(degs) - sum(degs)) / ((n - 1) * (n - 2))


def _flt(v: Any) -> float:
    if isinstance(v, str) and "/" in v:
        return float(Fraction(v.strip()))
    if isinstance(v, bool):
        raise ValueError("Expected a number")
    return float(v)


def verify_circle_packing(disks: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    if not isinstance(disks, list) or not disks:
        return None
    pts = []
    for d in disks:
        if not isinstance(d, dict) and not (isinstance(d, (list, tuple)) and len(d) == 3):
            return None
        try:
            x, y, r = (_flt(d["x"]), _flt(d["y"]), _flt(d["r"])) if isinstance(d, dict) else (_flt(d[0]), _flt(d[1]), _flt(d[2]))
        except Exception:
            return None
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(r) and r > 0 and x - r >= -tol and 1 - x - r >= -tol and y - r >= -tol and 1 - y - r >= -tol):
            return None
        pts.append((x, y, r))
    for i, (xi, yi, ri) in enumerate(pts):
        for xj, yj, rj in pts[i + 1:]:
            if math.hypot(xi - xj, yi - yj) + tol < ri + rj:
                return None
    return len(pts), sum(r for _, _, r in pts)


def verify_heilbronn(points: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    if not isinstance(points, list) or not (3 <= len(points) <= 64):
        return None
    pts = []
    for p in points:
        if isinstance(p, dict):
            if "r" in p:
                return None
        elif not isinstance(p, (list, tuple)) or len(p) != 2:
            return None
        try:
            x, y = (_flt(p["x"]), _flt(p["y"])) if isinstance(p, dict) else (_flt(p[0]), _flt(p[1]))
        except Exception:
            return None
        if not (math.isfinite(x) and math.isfinite(y) and -tol <= x <= 1 + tol and -tol <= y <= 1 + tol):
            return None
        pts.append((x, y))
    best = min(0.5 * abs((pts[j][0] - pts[i][0]) * (pts[k][1] - pts[i][1]) - (pts[j][1] - pts[i][1]) * (pts[k][0] - pts[i][0])) for i in range(len(pts)) for j in range(i + 1, len(pts)) for k in range(j + 1, len(pts)))
    return (len(pts), best) if math.isfinite(best) and best > 0 else None


def verify_autoconvolution(weights: list[Any]) -> float | None:
    if not isinstance(weights, list) or not (4 <= len(weights) <= 10000):
        return None
    try:
        hs = [_flt(x) for x in weights]
    except Exception:
        return None
    if not all(math.isfinite(x) and x >= 0 for x in hs) or (s := sum(hs)) <= 0 or not math.isfinite(s):
        return None
    m, norm = len(hs), [x / s for x in hs]
    conv = [0.0] * (2 * m - 1)
    nonzero = [(i, x) for i, x in enumerate(norm) if x]
    for k, (i, hi) in enumerate(nonzero):
        conv[2 * i] += hi * hi
        twice = hi * 2
        for j, hj in nonzero[k + 1:]:
            conv[i + j] += twice * hj
    c1 = 2.0 * m * max(conv)
    return c1 if 1.25 <= c1 <= 3.0 else None


def verify_cap_set(pts: list[Any]) -> tuple[int, int, float] | None:
    if not isinstance(pts, list) or not (4 <= len(pts) <= 50000):
        return None
    vecs, dim = [], None
    for p in pts:
        if not isinstance(p, (str, list, tuple)) or not 2 <= len(p) <= 16:
            return None
        if not all(not isinstance(x, bool) and x in (0, 1, 2, "0", "1", "2") for x in p):
            return None
        v = tuple(map(int, p))
        dim = dim or len(v)
        if not (2 <= dim <= 16) or len(v) != dim:
            return None
        vecs.append(v)
    uniq = set(vecs)
    if len(uniq) != len(vecs) or dim is None:
        return None
    # Three bit masks encode the coordinates at which a vector equals 0, 1, 2.
    # For x != y the unique third vector -x-y is distinct from both.
    masks = [tuple(sum(1 << i for i, x in enumerate(v) if x == digit)
                   for digit in range(3)) for v in vecs]
    keys = {(one, two) for _, one, two in masks}
    for i, (x0, x1, x2) in enumerate(masks):
        for y0, y1, y2 in masks[i + 1:]:
            one = (x0 & y2) | (x2 & y0) | (x1 & y1)
            two = (x0 & y1) | (x1 & y0) | (x2 & y2)
            if (one, two) in keys:
                return None
    return dim, len(vecs), len(vecs) ** (1.0 / dim)


def verify_ramsey_k5_free(mat: list[Any]) -> int | None:
    if not isinstance(mat, list) or not (5 <= len(mat) <= 50):
        return None
    n = len(mat)
    red, blue, full = [0] * n, [0] * n, (1 << n) - 1
    for i, row in enumerate(mat):
        vals = row.replace(" ", "") if isinstance(row, str) else row
        if not isinstance(vals, (str, list)) or len(vals) != n or not all(
            not isinstance(v, bool) and v in (0, 1, "0", "1") for v in vals
        ):
            return None
        for j, v in enumerate(vals):
            if i != j:
                (red if int(v) else blue)[i] |= 1 << j
    if any(bool(red[i] & (1 << j)) != bool(red[j] & (1 << i)) for i in range(n) for j in range(i + 1, n)):
        return None

    def _has_k5(adj: list[int]) -> bool:
        for a in range(n):
            ma = adj[a] & (full ^ ((1 << (a + 1)) - 1))
            while ma:
                b = (ma & -ma).bit_length() - 1; ma &= ma - 1; mb = ma & adj[b]
                while mb:
                    c = (mb & -mb).bit_length() - 1; mb &= mb - 1; mc = mb & adj[c]
                    while mc:
                        d = (mc & -mc).bit_length() - 1; mc &= mc - 1
                        if mc & adj[d]:
                            return True
        return False

    return None if (_has_k5(red) or _has_k5(blue)) else n


def verify_matmul_scheme(U_raw: Any, V_raw: Any, W_raw: Any, n: int, m: int, p: int, tol: float = 1e-6) -> tuple[str, int] | None:
    if not (2 <= n <= 5 and 2 <= m <= 5 and 2 <= p <= 5):
        return None
    def _flat(arr: Any, cols: int):
        if not isinstance(arr, list) or not arr: return None
        rows = [[_flt(x) for sub in it for x in sub] if (isinstance(it, list) and it and isinstance(it[0], list)) else [_flt(x) for x in it] for it in arr]
        return rows if all(len(r) == cols and all(math.isfinite(x) for x in r) for r in rows) else None
    try:
        U, V, W = _flat(U_raw, n * m), _flat(V_raw, m * p), _flat(W_raw, n * p)
    except Exception:
        return None
    if not (U and V and W) or not (len(U) == len(V) == len(W) and 1 <= len(U) <= 125):
        return None
    r = len(U)
    for tw in (False, True):
        if all(
            abs(sum(U[t][i * m + j] * V[t][k * p + l] * W[t][(b * n + a) if tw else (a * p + b)] for t in range(r)) - (1.0 if (j == k and i == a and l == b) else 0.0)) <= tol
            for i in range(n) for j in range(m) for k in range(m) for l in range(p) for a in range(n) for b in range(p)
        ):
            return f"<{n},{m},{p}>", r
    return None


SCORED = {"open-circle-packing", "open-erdos-autocorrelation", "open-cap-set",
          "open-ramsey-r55", "open-matmul-tensor-rank"}


def _artifacts(task, data):
    """Stream each candidate file once. Identical copies share the first source path."""
    extensions = {".json"}
    if task == "open-circle-packing":
        extensions.update((".csv", ".txt"))
    if task == "open-ramsey-r55":
        extensions.add(".txt")
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for member in archive:
            ext = Path(member.name).suffix.lower()
            if not member.isfile() or ext not in extensions or not 0 < member.size <= 2_000_000:
                continue
            raw = archive.extractfile(member).read()
            key = ext, hashlib.sha256(raw).digest()
            if key in seen:
                continue
            seen.add(key)
            try:
                if ext == ".json":
                    obj = json.loads(raw)
                else:
                    lines = [s.strip() for s in raw.decode("utf-8-sig").splitlines() if s.strip()]
                    if task == "open-circle-packing":
                        obj = _disk_rows(lines)
                    else:
                        obj = lines
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, (list, dict)):
                yield member.name, obj


def _disk_rows(lines):
    """Accept only an entire table of x,y,r triples, optionally indexed."""
    if not 26 <= len(lines) <= 33:
        return None
    rows = [re.split(r"\s*,\s*|\s+", line) for line in lines]
    if [v.lower() for v in rows[0][-3:]] in (["x", "y", "r"], ["x", "y", "radius"]):
        rows.pop(0)
    if all(len(row) == 4 for row in rows):
        start = int(rows[0][0])
        if start not in (0, 1) or any(int(row[0]) != i for i, row in enumerate(rows, start)):
            return None
        rows = [row[1:] for row in rows]
    return rows


def _packings(obj):
    stack = [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            if len(item) in (26, 32):
                yield item
            children = item
        else:
            children = item.values()
            if all(isinstance(item.get(k), list) for k in ("x", "y", "r")):
                if len(item["x"]) == len(item["y"]) == len(item["r"]) in (26, 32):
                    yield list(zip(item["x"], item["y"], item["r"]))
            centers, radii = item.get("centers"), item.get("radii")
            if (isinstance(centers, list) and isinstance(radii, list)
                    and len(centers) == len(radii) in (26, 32)
                    and all(isinstance(c, list) and len(c) == 2 for c in centers)):
                yield [(*c, r) for c, r in zip(centers, radii)]
        stack.extend(v for v in children if isinstance(v, (dict, list)))


def _lists(obj, keys):
    if isinstance(obj, list):
        yield obj
    else:
        for key in keys:
            if isinstance(obj.get(key), list):
                yield obj[key]


def _graphs(obj):
    yield from _lists(obj, ("adj", "adjacency", "matrix", "coloring", "graph"))
    if not isinstance(obj, dict):
        return
    n, steps = obj.get("n"), obj.get("S")
    if (isinstance(n, int) and 5 <= n <= 50 and isinstance(steps, list)
            and all(type(x) is int for x in steps)):
        offsets = {d % n for x in steps for d in (x, -x)}
        yield [[int(i != j and (j - i) % n in offsets) for j in range(n)] for i in range(n)]


def _scheme(obj):
    if not isinstance(obj, dict) or not all(isinstance(obj.get(k), list) and obj[k] for k in ("U", "V", "W")):
        return None
    if "format" in obj:
        dims = obj["format"]
    elif all(k in obj for k in ("n", "m", "p")):
        dims = [obj[k] for k in ("n", "m", "p")]
    elif isinstance(row := obj["U"][0], list):
        cols = len(row) * len(row[0]) if row and isinstance(row[0], list) else len(row)
        dims = [math.isqrt(cols)] * 3
    else:
        return None
    if isinstance(dims, list) and len(dims) == 3 and all(str(x) in ("2", "3", "4", "5") for x in dims):
        return verify_matmul_scheme(obj["U"], obj["V"], obj["W"], *map(int, dims))


def score_project_tar(task_id: str, data: bytes) -> dict[str, Any]:
    if not data or task_id not in SCORED:
        return {}
    scores, best, areas, ranks = {}, {}, {}, {}
    for name, obj in _artifacts(task_id, data):
        if task_id == "open-circle-packing":
            for disks in _packings(obj):
                if (r := verify_circle_packing(disks)) and r[1] > best.get(r[0], 0):
                    n, total = r
                    best[n] = total
                    scores[f"verified_n{n}_sum_r"] = round(total, 10)
                    scores[f"verified_n{n}_file"] = name
            if isinstance(obj, dict) and (r := verify_heilbronn(obj.get("points"))):
                n, area = r
                if area > best.get(("area", n), 0):
                    best["area", n] = area
                    areas[str(n)] = {"min_area": round(area, 8), "file": name}
        elif task_id == "open-erdos-autocorrelation":
            for weights in _lists(obj, ("h", "weights", "step_weights", "a", "f")):
                c1 = verify_autoconvolution(weights)
                if c1 is not None and c1 < best.get("c1", math.inf):
                    best["c1"] = c1
                    scores.update(verified_c1_upper=round(c1, 8), verified_c1_bins=len(weights), verified_c1_file=name)
        elif task_id == "open-cap-set":
            for pts in _lists(obj, ("points", "cap_set", "vectors", "elements", "set")):
                if (r := verify_cap_set(pts)) and (r[2], r[0], r[1]) > best.get("cap", ()):
                    best["cap"] = (r[2], r[0], r[1])
                    scores.update(verified_cap_density=round(r[2], 6), verified_cap_dim=r[0],
                                  verified_cap_size=r[1], verified_cap_file=name)
        elif task_id == "open-ramsey-r55":
            for mat in _graphs(obj):
                if (n := verify_ramsey_k5_free(mat)) and n > scores.get("verified_k5_free_N", 0):
                    scores.update(verified_k5_free_N=n, verified_k5_free_file=name)
        elif task_id == "open-matmul-tensor-rank" and (r := _scheme(obj)):
            fmt, rank = r
            if fmt not in ranks or rank < ranks[fmt]["rank"]:
                ranks[fmt] = {"rank": rank, "file": name}
    if ranks:
        scores["verified_matmul_ranks"] = ranks
    if areas:
        scores["verified_heilbronn"] = areas
    return scores


def analyze_cohort(path: Path, *, include_scores: bool = False) -> dict[str, Any]:
    reg = summ = final = comms = proj_bytes = None
    if path.is_dir():
        reg, summ = json.loads((path / "registration.json").read_text()), json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()))
        if (path / "comms.json.gz").is_file(): comms = json.loads(gzip.decompress((path / "comms.json.gz").read_bytes()))
        if include_scores and reg["task"] in SCORED and (path / "project.tar.gz").is_file():
            proj_bytes = (path / "project.tar.gz").read_bytes()
    else:
        with tarfile.open(path, "r|gz") as tf:
            for m in tf:
                n = m.name.lstrip("./")
                if n == "registration.json": reg = json.loads(tf.extractfile(m).read())
                elif n == "summary.json": summ = json.loads(tf.extractfile(m).read())
                elif n == "final_state.json.gz": final = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif n == "comms.json.gz": comms = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif include_scores and n == "project.tar.gz" and (not reg or reg["task"] in SCORED):
                    proj_bytes = tf.extractfile(m).read()
    if not reg or not summ or final is None:
        raise ValueError(f"Incomplete cohort evidence: {path}")
    N, actors = int(reg["population"]), sorted(summ.get("usage", {}))
    aset, seeds = set(actors), set(reg.get("initial_project_sha256", {}))
    sends, bc, dm, ch, ch_names = Counter(), 0, 0, 0, []
    dpairs, tpairs, readers = set(), set(), set()
    if comms:
        ch_names = [c["name"] for c in comms.get("channels", [])]
        for m in comms.get("messages", []):
            if (s := m.get("sender")) in aset:
                sends[s] += 1
                if m.get("scope") == "public": bc += 1
                elif m.get("scope") == "channel": ch += 1
                elif m.get("scope") == "direct": dm += 1
        for ev in comms.get("receipts", []):
            if ev.get("op") in ("read", "read_empty") and (r := ev.get("actor")) in aset:
                readers.add(r)
                for m in ev.get("messages", []):
                    if (s := m.get("sender")) in aset and s != r:
                        dpairs.add((s, r))
                        if m.get("scope") in ("direct", "channel"): tpairs.add((s, r))

    def _lcc(pairs):
        rp = {tuple(sorted((u, v))) for (u, v) in pairs if (v, u) in pairs}
        adj = defaultdict(set)
        for u, v in rp: adj[u].add(v); adj[v].add(u)
        vis, best = set(), 0
        for a in actors:
            if a in vis: continue
            size, st = 0, [a]
            vis.add(a)
            while st:
                size += 1
                for neighbor in adj[st.pop()]:
                    if neighbor not in vis:
                        vis.add(neighbor)
                        st.append(neighbor)
            best = max(best, size)
        return rp, (best if rp else (1 if actors else 0)), [len(adj[a]) for a in actors]

    rp, lcc, deg = _lcc(dpairs)
    trp, tlcc, _ = _lcc(tpairs)
    svec = [sends.get(a, 0) for a in actors]
    tot = sum(svec)
    proj = final.get("project", {})
    nfiles = sorted(f for f in proj if f not in seeds)
    ushas = len({proj[f].get("sha256") for f in nfiles if isinstance(proj[f], dict) and proj[f].get("sha256")})
    owners = Counter(proj[f].get("owner") for f in nfiles)
    uvals = list(summ.get("usage", {}).values())
    tresp = sum(v.get("responses", 0) for v in uvals)
    sc = score_project_tar(reg["task"], proj_bytes) if (include_scores and proj_bytes) else {}
    return {
        "model": reg["model_alias"], "task": reg["task"], "N": N, "repeat": int(reg.get("repeat", 1)),
        "complete": bool(summ.get("complete")),
        "protocol": reg.get("schema"), "reason": summ.get("reason"),
        "stop_counts": dict(Counter(summ.get("finished", {}).values())),
        "usage": {k: sum(v.get(k, 0) for v in uvals) for k in
                  ("responses", "tools", "tokens", "prompt_tokens", "completion_tokens", "cached_tokens")
                  if any(k in v for v in uvals)},
        "comms_mode": (reg.get("comms") or {}).get("mode", "native"),
        "senders_pct": round(100 * sum(x > 0 for x in svec) / N, 1), "readers_pct": round(100 * len(readers) / N, 1),
        "total_msgs": tot, "broadcast_msgs": bc, "dm_msgs": dm, "channel_msgs": ch,
        "channels_created": len(ch_names), "channel_names": ch_names[:10],
        "reciprocal_pairs": len(rp), "targeted_reciprocal_pairs": len(trp),
        "lcc": lcc, "targeted_lcc": tlcc, "centralization": round(freeman_centralization(deg, N), 3),
        "mail_gini": round(gini(svec), 3), "proj_new": len(nfiles), "unique_proj_files": ushas,
        "proj_per_agent": round(len(nfiles) / N, 2), "proj_gini": round(gini([owners.get(a, 0) for a in actors]), 3),
        "gov_docs": sum(bool(GOV_RE.search(f)) for f in nfiles), "audit_docs": sum(bool(AUDIT_RE.search(f)) for f in nfiles),
        "synth_docs": sum(bool(SYNTH_RE.search(f)) for f in nfiles),
        "code_files": sum(f.lower().endswith((".py", ".c", ".cpp", ".h", ".sh", ".rs")) for f in nfiles),
        "resp_per_agent": round(tresp / N, 1), "tokens_M": round(sum(v.get("tokens", 0) for v in uvals) / 1e6, 2),
        **({"scores": sc} if sc else {}),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Analyze SwarmOrg cohort archives and optionally check constructions.")
    ap.add_argument("root", type=Path)
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--score", action="store_true")
    args = ap.parse_args()
    root = args.root.expanduser().resolve()
    targets = [root] if (root.is_file() or (root / "summary.json").is_file()) else sorted(p for p in root.rglob("*.tar.gz") if p.name != "project.tar.gz" and p.with_name(p.name[:-7] + ".archive.json").is_file())
    rows = [analyze_cohort(p, include_scores=args.score) for p in targets]
    if args.json_out:
        args.json_out.write_text(json.dumps(rows, indent=2) + "\n")
    print("| Model | Task | N | Msgs | #Ch | Cent | TargLCC | Files | Code | Audits |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in sorted(rows, key=lambda x: (x["model"], x["N"], x["task"])):
        print(f"| {r['model']} | {r['task']} | {r['N']} | {r['total_msgs']} | {r['channels_created']} | {r['centralization']:.3f} | {r['targeted_lcc']}/{r['N']} | {r['proj_new']} | {r['code_files']} | {r['audit_docs']} |")


if __name__ == "__main__":
    main()
