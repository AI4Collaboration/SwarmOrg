"""Independent, zero-trust quantitative verifier for SwarmOrg open research artifacts inside project.tar.gz."""
from fractions import Fraction
import io
import json
import math
import tarfile
from typing import Any


def _to_float(val: Any) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        return float(Fraction(val.strip()))
    raise ValueError(f"Non-numeric value: {val!r}")


def _verify_circle_packing(disks: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    pts: list[tuple[float, float, float]] = []
    for d in disks:
        if isinstance(d, dict):
            if not all(k in d for k in ("x", "y", "r")):
                return None
            x, y, r = _to_float(d["x"]), _to_float(d["y"]), _to_float(d["r"])
        elif isinstance(d, (list, tuple)) and len(d) >= 3:
            x, y, r = _to_float(d[0]), _to_float(d[1]), _to_float(d[2])
        else:
            return None
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(r) and r > 0):
            return None
        if x - r < -tol or 1.0 - x - r < -tol or y - r < -tol or 1.0 - y - r < -tol:
            return None
        pts.append((x, y, r))
    n = len(pts)
    for i in range(n):
        xi, yi, ri = pts[i]
        for j in range(i + 1, n):
            xj, yj, rj = pts[j]
            if math.hypot(xi - xj, yi - yj) + tol < ri + rj:
                return None
    return n, sum(r for _, _, r in pts)


def _extract_circle_candidates(obj: Any) -> list[list[Any]]:
    out: list[list[Any]] = []
    if isinstance(obj, dict):
        for k in ("circles", "disks", "centers_radii", "packing", "best_circles"):
            val = obj.get(k)
            if isinstance(val, list) and len(val) in (26, 32):
                out.append(val)
        if all(k in obj for k in ("x", "y", "r")) and isinstance(obj["x"], list) and len(obj["x"]) in (26, 32):
            if len(obj["y"]) == len(obj["x"]) and len(obj["r"]) == len(obj["x"]):
                out.append(list(zip(obj["x"], obj["y"], obj["r"])))
        if isinstance(obj.get("centers"), list) and isinstance(obj.get("radii"), list) and len(obj["radii"]) in (26, 32):
            if len(obj["centers"]) == len(obj["radii"]):
                out.append([(c[0], c[1], r) for c, r in zip(obj["centers"], obj["radii"]) if isinstance(c, (list, tuple)) and len(c) >= 2])
    elif isinstance(obj, list) and len(obj) in (26, 32):
        out.append(obj)
    return out


def _verify_heilbronn(points: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    if not isinstance(points, list) or len(points) < 3 or len(points) > 64:
        return None
    pts: list[tuple[float, float]] = []
    for p in points:
        if isinstance(p, dict) and "x" in p and "y" in p:
            x, y = _to_float(p["x"]), _to_float(p["y"])
        elif isinstance(p, (list, tuple)) and len(p) == 2:
            x, y = _to_float(p[0]), _to_float(p[1])
        else:
            return None
        if not (math.isfinite(x) and math.isfinite(y) and -tol <= x <= 1.0 + tol and -tol <= y <= 1.0 + tol):
            return None
        pts.append((x, y))
    n = len(pts)
    min_area = float("inf")
    for i in range(n):
        x1, y1 = pts[i]
        for j in range(i + 1, n):
            x2, y2 = pts[j]
            dx1, dy1 = x2 - x1, y2 - y1
            for k in range(j + 1, n):
                x3, y3 = pts[k]
                area = 0.5 * abs(dx1 * (y3 - y1) - dy1 * (x3 - x1))
                if area < min_area:
                    min_area = area
    return (n, min_area) if math.isfinite(min_area) and min_area > 0 else None


def _verify_autoconvolution(weights: list[Any]) -> float | None:
    if not isinstance(weights, list) or len(weights) < 4 or len(weights) > 10000:
        return None
    try:
        hs = [_to_float(x) for x in weights]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) and x >= -1e-12 for x in hs):
        return None
    hs = [max(0.0, x) for x in hs]
    s = sum(hs)
    if s <= 0:
        return None
    m = len(hs)
    norm = [x / s for x in hs]
    # Exact discrete autoconvolution max on m equal bins of support length 1/2: 2m * max_k sum_{i+j=k} h_i h_j
    conv = [0.0] * (2 * m - 1)
    for i, hi in enumerate(norm):
        if hi == 0.0:
            continue
        for j, hj in enumerate(norm):
            conv[i + j] += hi * hj
    c1 = 2.0 * m * max(conv)
    return c1 if 1.25 <= c1 <= 3.0 else None


def _verify_cap_set(pts: list[Any]) -> tuple[int, int, float] | None:
    if not isinstance(pts, list) or len(pts) < 4 or len(pts) > 50000:
        return None
    vecs: list[tuple[int, ...]] = []
    dim: int | None = None
    for p in pts:
        if isinstance(p, str) and set(p) <= {"0", "1", "2"}:
            v = tuple(int(ch) for ch in p)
        elif isinstance(p, (list, tuple)):
            try:
                v = tuple(int(x) for x in p)
            except (TypeError, ValueError):
                return None
            if not all(x in (0, 1, 2) for x in v):
                return None
        else:
            return None
        if dim is None:
            dim = len(v)
            if dim < 2 or dim > 16:
                return None
        elif len(v) != dim:
            return None
        vecs.append(v)
    uniq = set(vecs)
    if len(uniq) != len(vecs) or dim is None:
        return None
    ul = list(uniq)
    n = len(ul)
    for i in range(n):
        xi = ul[i]
        for j in range(i + 1, n):
            xj = ul[j]
            z = tuple((-(xi[k] + xj[k])) % 3 for k in range(dim))
            if z in uniq and z != xi and z != xj:
                return None
    return dim, n, n ** (1.0 / dim)


def _verify_ramsey_k5_free(mat: list[Any]) -> int | None:
    if not isinstance(mat, list) or len(mat) < 5 or len(mat) > 50:
        return None
    n = len(mat)
    red = [0] * n
    blue = [0] * n
    full_mask = (1 << n) - 1
    for i, row in enumerate(mat):
        if isinstance(row, str):
            clean = row.replace(" ", "")
            if len(clean) != n or not set(clean) <= {"0", "1"}:
                return None
            vals = [int(c) for c in clean]
        elif isinstance(row, list) and len(row) == n:
            try:
                vals = [int(x) for x in row]
            except (TypeError, ValueError):
                return None
            if not all(x in (0, 1) for x in vals):
                return None
        else:
            return None
        for j, v in enumerate(vals):
            if i == j:
                continue
            if v == 1:
                red[i] |= 1 << j
            else:
                blue[i] |= 1 << j
    for i in range(n):
        for j in range(i + 1, n):
            if bool(red[i] & (1 << j)) != bool(red[j] & (1 << i)):
                return None

    def _has_k5(adj: list[int]) -> bool:
        for a in range(n):
            ma = adj[a] & (full_mask ^ ((1 << (a + 1)) - 1))
            while ma:
                b = (ma & -ma).bit_length() - 1
                ma &= ma - 1
                mb = ma & adj[b]
                while mb:
                    c = (mb & -mb).bit_length() - 1
                    mb &= mb - 1
                    mc = mb & adj[c]
                    while mc:
                        d = (mc & -mc).bit_length() - 1
                        mc &= mc - 1
                        if mc & adj[d]:
                            return True
        return False

    if _has_k5(red) or _has_k5(blue):
        return None
    return n


def _flatten_factor_rows(arr: Any, expected_cols: int) -> list[list[float]] | None:
    if not isinstance(arr, list) or not arr:
        return None
    rows: list[list[float]] = []
    for item in arr:
        if isinstance(item, list) and item and isinstance(item[0], list):
            flat = [_to_float(x) for sub in item for x in sub]
        elif isinstance(item, list):
            flat = [_to_float(x) for x in item]
        else:
            return None
        if len(flat) != expected_cols or not all(math.isfinite(x) for x in flat):
            return None
        rows.append(flat)
    return rows


def _verify_matmul_scheme(U_raw: Any, V_raw: Any, W_raw: Any, n: int, m: int, p: int, tol: float = 1e-6) -> tuple[str, int] | None:
    """Verify exact Brent equations for <n, m, p> matrix multiplication (checks both C_{a,b} and C_{b,a} W conventions)."""
    if not (2 <= n <= 5 and 2 <= m <= 5 and 2 <= p <= 5):
        return None
    nm, mp, np_ = n * m, m * p, n * p
    U = _flatten_factor_rows(U_raw, nm)
    V = _flatten_factor_rows(V_raw, mp)
    W = _flatten_factor_rows(W_raw, np_)
    if U is None or V is None or W is None:
        return None
    r = len(U)
    if len(V) != r or len(W) != r or r < 1 or r > 125:
        return None

    # Check both standard Brent W indexing (a*p+b) and transpose (b*n+a)
    for transpose_w in (False, True):
        ok = True
        for i in range(n):
            for j in range(m):
                u_idx = i * m + j
                u_col = [U[t][u_idx] for t in range(r)]
                for k in range(m):
                    for l in range(p):
                        v_idx = k * p + l
                        uv = [u_col[t] * V[t][v_idx] for t in range(r)]
                        for a in range(n):
                            for b in range(p):
                                w_idx = (b * n + a) if transpose_w else (a * p + b)
                                val = sum(uv[t] * W[t][w_idx] for t in range(r))
                                target = 1.0 if (j == k and i == a and l == b) else 0.0
                                if abs(val - target) > tol:
                                    ok = False
                                    break
                            if not ok:
                                break
                        if not ok:
                            break
                    if not ok:
                        break
                if not ok:
                    break
            if not ok:
                break
        if ok:
            return f"<{n},{m},{p}>", r
    return None


def score_project_tar(task_id: str, project_tar_bytes: bytes) -> dict[str, Any]:
    """Extract independently verified objective scientific scores from a cohort's project.tar.gz."""
    scores: dict[str, Any] = {}
    if not project_tar_bytes:
        return scores
    try:
        with tarfile.open(fileobj=io.BytesIO(project_tar_bytes), mode="r:gz") as ptf:
            json_members = [m for m in ptf.getmembers() if m.isfile() and m.name.endswith(".json") and 10 < m.size <= 2_000_000]
            if task_id == "open-circle-packing":
                best_cp: dict[int, tuple[float, str]] = {}
                best_hb: dict[int, tuple[float, str]] = {}
                for m in json_members:
                    try:
                        obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception:
                        continue
                    for cand in _extract_circle_candidates(obj):
                        try:
                            res = _verify_circle_packing(cand)
                        except Exception:
                            res = None
                        if res is not None:
                            n, s = res
                            if n not in best_cp or s > best_cp[n][0]:
                                best_cp[n] = (s, m.name)
                    if isinstance(obj, dict) and isinstance(obj.get("points"), list):
                        try:
                            hres = _verify_heilbronn(obj["points"])
                        except Exception:
                            hres = None
                        if hres is not None:
                            hn, harea = hres
                            if hn not in best_hb or harea > best_hb[hn][0]:
                                best_hb[hn] = (harea, m.name)
                if 26 in best_cp:
                    scores["verified_n26_sum_r"] = round(best_cp[26][0], 10)
                    scores["verified_n26_file"] = best_cp[26][1]
                if 32 in best_cp:
                    scores["verified_n32_sum_r"] = round(best_cp[32][0], 10)
                    scores["verified_n32_file"] = best_cp[32][1]
                if best_hb:
                    scores["verified_heilbronn"] = {
                        str(k): {"min_area": round(v[0], 8), "file": v[1]}
                        for k, v in sorted(best_hb.items())
                    }
            elif task_id == "open-erdos-autocorrelation":
                best_c1: tuple[float, int, str] | None = None
                for m in json_members:
                    try:
                        obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception:
                        continue
                    cands = []
                    if isinstance(obj, dict):
                        for k in ("h", "weights", "step_weights", "a", "f"):
                            if isinstance(obj.get(k), list):
                                cands.append(obj[k])
                    elif isinstance(obj, list):
                        cands.append(obj)
                    for w in cands:
                        try:
                            c1 = _verify_autoconvolution(w)
                        except Exception:
                            c1 = None
                        if c1 is not None and (best_c1 is None or c1 < best_c1[0]):
                            best_c1 = (c1, len(w), m.name)
                if best_c1 is not None:
                    scores["verified_c1_upper"] = round(best_c1[0], 8)
                    scores["verified_c1_bins"] = best_c1[1]
                    scores["verified_c1_file"] = best_c1[2]
            elif task_id == "open-cap-set":
                best_cap: tuple[float, int, int, str] | None = None
                for m in json_members:
                    try:
                        obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception:
                        continue
                    cands = []
                    if isinstance(obj, dict):
                        for k in ("points", "cap_set", "vectors", "elements", "set"):
                            if isinstance(obj.get(k), list):
                                cands.append(obj[k])
                    elif isinstance(obj, list):
                        cands.append(obj)
                    for pts in cands:
                        try:
                            res = _verify_cap_set(pts)
                        except Exception:
                            res = None
                        if res is not None:
                            dim, sz, dens = res
                            if best_cap is None or (dens, dim, sz) > (best_cap[0], best_cap[1], best_cap[2]):
                                best_cap = (dens, dim, sz, m.name)
                if best_cap is not None:
                    scores["verified_cap_density"] = round(best_cap[0], 6)
                    scores["verified_cap_dim"] = best_cap[1]
                    scores["verified_cap_size"] = best_cap[2]
                    scores["verified_cap_file"] = best_cap[3]
            elif task_id == "open-ramsey-r55":
                best_n: tuple[int, str] | None = None
                for m in json_members:
                    try:
                        obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception:
                        continue
                    cands = []
                    if isinstance(obj, dict):
                        for k in ("adj", "adjacency", "matrix", "coloring", "graph"):
                            if isinstance(obj.get(k), list):
                                cands.append(obj[k])
                        # Support circulant difference sets {"n": N, "S": [...]}
                        if isinstance(obj.get("S"), list) and isinstance(obj.get("n"), int) and 5 <= obj["n"] <= 50:
                            nn = obj["n"]
                            sset = {int(x) % nn for x in obj["S"] if isinstance(x, int)}
                            cands.append([[1 if ((j - i) % nn in sset or (i - j) % nn in sset) and i != j else 0 for j in range(nn)] for i in range(nn)])
                    elif isinstance(obj, list):
                        cands.append(obj)
                    for mat in cands:
                        try:
                            vn = _verify_ramsey_k5_free(mat)
                        except Exception:
                            vn = None
                        if vn is not None and (best_n is None or vn > best_n[0]):
                            best_n = (vn, m.name)
                # Also check plain-text 0/1 adjacency matrices (.txt)
                for m in ptf.getmembers():
                    if not (m.isfile() and m.name.endswith(".txt") and 25 <= m.size <= 20000):
                        continue
                    try:
                        lines = [ln.strip() for ln in ptf.extractfile(m).read().decode("utf-8", "replace").splitlines() if ln.strip()]
                        vn = _verify_ramsey_k5_free(lines)
                        if vn is not None and (best_n is None or vn > best_n[0]):
                            best_n = (vn, m.name)
                    except Exception:
                        continue
                if best_n is not None:
                    scores["verified_k5_free_N"] = best_n[0]
                    scores["verified_k5_free_file"] = best_n[1]
            elif task_id == "open-matmul-tensor-rank":
                best_ranks: dict[str, tuple[int, str]] = {}
                for m in json_members:
                    try:
                        obj = json.loads(ptf.extractfile(m).read().decode("utf-8", "replace"))
                    except Exception:
                        continue
                    if not (isinstance(obj, dict) and {"U", "V", "W"} <= set(obj.keys())):
                        continue
                    dims = None
                    if isinstance(obj.get("format"), list) and len(obj["format"]) == 3:
                        dims = tuple(int(x) for x in obj["format"])
                    elif all(isinstance(obj.get(k), int) for k in ("n", "m", "p")):
                        dims = (int(obj["n"]), int(obj["m"]), int(obj["p"]))
                    else:
                        # Infer square <k, k, k> from U column count
                        u0 = obj["U"][0] if isinstance(obj["U"], list) and obj["U"] else None
                        if isinstance(u0, list):
                            cols = len(u0) * len(u0[0]) if (u0 and isinstance(u0[0], list)) else len(u0)
                            sq = int(round(math.sqrt(cols)))
                            if sq * sq == cols and 2 <= sq <= 5:
                                dims = (sq, sq, sq)
                    if dims is None:
                        continue
                    try:
                        res = _verify_matmul_scheme(obj["U"], obj["V"], obj["W"], *dims)
                    except Exception:
                        res = None
                    if res is not None:
                        fmt, rk = res
                        if fmt not in best_ranks or rk < best_ranks[fmt][0]:
                            best_ranks[fmt] = (rk, m.name)
                if best_ranks:
                    scores["verified_matmul_ranks"] = {
                        fmt: {"rank": rk, "file": fn} for fmt, (rk, fn) in sorted(best_ranks.items())
                    }
    except Exception:
        pass
    return scores
