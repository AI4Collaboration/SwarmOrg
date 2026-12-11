"""Sub-second SwarmOrg archive analyzer and exact mathematical verifiers (`python3.12 -m swarmorg.analyze`)."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import gzip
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
    return 0.0 if n < 3 or not degs else sum(max(degs) - d for d in degs) / ((n - 1) * (n - 2))


def _flt(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) else float(Fraction(str(v).strip()))


def verify_circle_packing(disks: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    pts = []
    for d in disks:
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
        hs = [max(0.0, _flt(x)) for x in weights]
    except Exception:
        return None
    if not all(math.isfinite(x) for x in hs) or (s := sum(hs)) <= 0:
        return None
    m, norm = len(hs), [x / s for x in hs]
    conv = [0.0] * (2 * m - 1)
    for i, hi in enumerate(norm):
        if hi:
            for j, hj in enumerate(norm):
                conv[i + j] += hi * hj
    c1 = 2.0 * m * max(conv)
    return c1 if 1.25 <= c1 <= 3.0 else None


def verify_cap_set(pts: list[Any]) -> tuple[int, int, float] | None:
    if not isinstance(pts, list) or not (4 <= len(pts) <= 50000):
        return None
    vecs, dim = [], None
    for p in pts:
        try:
            v = tuple(int(c) for c in p) if isinstance(p, str) else tuple(int(x) for x in p)
        except Exception:
            return None
        if not all(x in (0, 1, 2) for x in v):
            return None
        dim = dim or len(v)
        if not (2 <= dim <= 16) or len(v) != dim:
            return None
        vecs.append(v)
    uniq = set(vecs)
    if len(uniq) != len(vecs) or dim is None:
        return None
    ul = list(uniq)
    for i, xi in enumerate(ul):
        for xj in ul[i + 1:]:
            z = tuple((-(xi[k] + xj[k])) % 3 for k in range(dim))
            if z in uniq and z != xi and z != xj:
                return None
    return dim, len(ul), len(ul) ** (1.0 / dim)


def verify_ramsey_k5_free(mat: list[Any]) -> int | None:
    if not isinstance(mat, list) or not (5 <= len(mat) <= 50):
        return None
    n = len(mat)
    red, blue, full = [0] * n, [0] * n, (1 << n) - 1
    for i, row in enumerate(mat):
        vals = [int(c) for c in row.replace(" ", "")] if isinstance(row, str) else ([int(x) for x in row] if isinstance(row, list) else [])
        if len(vals) != n or not all(v in (0, 1) for v in vals):
            return None
        for j, v in enumerate(vals):
            if i != j:
                (red if v == 1 else blue)[i] |= 1 << j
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


def score_project_tar(task_id: str, data: bytes) -> dict[str, Any]:
    scores: dict[str, Any] = {}
    if not data:
        return scores
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as ptf:
            jsons = [m for m in ptf.getmembers() if m.isfile() and m.name.endswith(".json") and 10 < m.size <= 2_000_000]
            if task_id == "open-circle-packing":
                bcp, bhb = {}, {}
                for m in jsons:
                    try: obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception: continue
                    cands = []
                    if isinstance(obj, dict):
                        cands += [obj[k] for k in ("circles", "disks", "centers_radii", "packing", "best_circles") if isinstance(obj.get(k), list) and len(obj[k]) in (26, 32)]
                        if all(isinstance(obj.get(k), list) for k in ("x", "y", "r")) and len(obj["x"]) in (26, 32):
                            cands.append(list(zip(obj["x"], obj["y"], obj["r"])))
                        if isinstance(obj.get("centers"), list) and isinstance(obj.get("radii"), list) and len(obj["radii"]) in (26, 32):
                            cands.append([(c[0], c[1], r) for c, r in zip(obj["centers"], obj["radii"]) if isinstance(c, (list, tuple)) and len(c) >= 2])
                        if isinstance(obj.get("points"), list) and (hr := verify_heilbronn(obj["points"])):
                            if hr[0] not in bhb or hr[1] > bhb[hr[0]][0]: bhb[hr[0]] = (hr[1], m.name)
                    elif isinstance(obj, list) and len(obj) in (26, 32):
                        cands.append(obj)
                    for c in cands:
                        if (res := verify_circle_packing(c)) and (res[0] not in bcp or res[1] > bcp[res[0]][0]):
                            bcp[res[0]] = (res[1], m.name)
                for n in (26, 32):
                    if n in bcp:
                        scores[f"verified_n{n}_sum_r"], scores[f"verified_n{n}_file"] = round(bcp[n][0], 10), bcp[n][1]
                if bhb:
                    scores["verified_heilbronn"] = {str(k): {"min_area": round(v[0], 8), "file": v[1]} for k, v in sorted(bhb.items())}
            elif task_id == "open-erdos-autocorrelation":
                best = None
                for m in jsons:
                    try: obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception: continue
                    for w in ([obj[k] for k in ("h", "weights", "step_weights", "a", "f") if isinstance(obj.get(k), list)] if isinstance(obj, dict) else ([obj] if isinstance(obj, list) else [])):
                        if (c1 := verify_autoconvolution(w)) is not None and (best is None or c1 < best[0]):
                            best = (c1, len(w), m.name)
                if best:
                    scores.update({"verified_c1_upper": round(best[0], 8), "verified_c1_bins": best[1], "verified_c1_file": best[2]})
            elif task_id == "open-cap-set":
                best = None
                for m in jsons:
                    try: obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception: continue
                    for pts in ([obj[k] for k in ("points", "cap_set", "vectors", "elements", "set") if isinstance(obj.get(k), list)] if isinstance(obj, dict) else ([obj] if isinstance(obj, list) else [])):
                        if (r := verify_cap_set(pts)) and (best is None or (r[2], r[0], r[1]) > best[:3]):
                            best = (r[2], r[0], r[1], m.name)
                if best:
                    scores.update({"verified_cap_density": round(best[0], 6), "verified_cap_dim": best[1], "verified_cap_size": best[2], "verified_cap_file": best[3]})
            elif task_id == "open-ramsey-r55":
                best = None
                for m in jsons:
                    try: obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception: continue
                    cands = [obj[k] for k in ("adj", "adjacency", "matrix", "coloring", "graph") if isinstance(obj.get(k), list)] if isinstance(obj, dict) else ([obj] if isinstance(obj, list) else [])
                    if isinstance(obj, dict) and isinstance(obj.get("S"), list) and isinstance(obj.get("n"), int) and 5 <= obj["n"] <= 50:
                        nn, ss = obj["n"], {int(x) % obj["n"] for x in obj["S"] if isinstance(x, int)}
                        cands.append([[1 if ((j - i) % nn in ss or (i - j) % nn in ss) and i != j else 0 for j in range(nn)] for i in range(nn)])
                    for mat in cands:
                        if (vn := verify_ramsey_k5_free(mat)) and (best is None or vn > best[0]): best = (vn, m.name)
                for m in ptf.getmembers():
                    if m.isfile() and m.name.endswith(".txt") and 25 <= m.size <= 20000:
                        try:
                            vn = verify_ramsey_k5_free([ln.strip() for ln in ptf.extractfile(m).read().decode("utf-8", "replace").splitlines() if ln.strip()])
                            if vn and (best is None or vn > best[0]): best = (vn, m.name)
                        except Exception: pass
                if best:
                    scores.update({"verified_k5_free_N": best[0], "verified_k5_free_file": best[1]})
            elif task_id == "open-matmul-tensor-rank":
                br = {}
                for m in jsons:
                    try: obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception: continue
                    if not (isinstance(obj, dict) and {"U", "V", "W"} <= set(obj)): continue
                    dims = tuple(int(x) for x in obj["format"]) if isinstance(obj.get("format"), list) and len(obj["format"]) == 3 else (tuple(int(obj[k]) for k in ("n", "m", "p")) if all(isinstance(obj.get(k), int) for k in ("n", "m", "p")) else None)
                    if dims is None and isinstance(obj["U"], list) and obj["U"] and isinstance(obj["U"][0], list):
                        u0 = obj["U"][0]
                        cols = len(u0) * len(u0[0]) if (u0 and isinstance(u0[0], list)) else len(u0)
                        sq = int(round(math.sqrt(cols)))
                        if sq * sq == cols and 2 <= sq <= 5: dims = (sq, sq, sq)
                    if dims and (res := verify_matmul_scheme(obj["U"], obj["V"], obj["W"], *dims)) and (res[0] not in br or res[1] < br[res[0]][0]):
                        br[res[0]] = (res[1], m.name)
                if br:
                    scores["verified_matmul_ranks"] = {k: {"rank": v[0], "file": v[1]} for k, v in sorted(br.items())}
    except Exception:
        pass
    return scores


def analyze_cohort(path: Path, *, include_scores: bool = False) -> dict[str, Any]:
    reg = summ = final = comms = proj_bytes = None
    if path.is_dir():
        reg, summ = json.loads((path / "registration.json").read_text()), json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()))
        if (path / "comms.json.gz").is_file(): comms = json.loads(gzip.decompress((path / "comms.json.gz").read_bytes()))
        if include_scores and (path / "project.tar.gz").is_file(): proj_bytes = (path / "project.tar.gz").read_bytes()
    else:
        with tarfile.open(path, "r|gz") as tf:
            for m in tf:
                n = m.name.lstrip("./")
                if n == "registration.json": reg = json.loads(tf.extractfile(m).read())
                elif n == "summary.json": summ = json.loads(tf.extractfile(m).read())
                elif n == "final_state.json.gz": final = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif n == "comms.json.gz": comms = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif include_scores and n == "project.tar.gz": proj_bytes = tf.extractfile(m).read()
    assert reg and summ and final is not None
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
            comp, st = set(), [a]
            while st:
                c = st.pop()
                if c not in comp: comp.add(c); st.extend(adj[c] - comp)
            vis |= comp; best = max(best, len(comp))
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
    tresp = max(1, sum(v.get("responses", 0) for v in uvals))
    sc = score_project_tar(reg["task"], proj_bytes) if (include_scores and proj_bytes) else {}
    return {
        "model": reg["model_alias"], "task": reg["task"], "N": N, "complete": bool(summ.get("complete")),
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
    ap = argparse.ArgumentParser(description="Analyze SwarmOrg cohort archives with optional exact verification.")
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
