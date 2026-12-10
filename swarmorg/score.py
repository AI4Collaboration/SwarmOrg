"""Independent, zero-trust quantitative verifier for SwarmOrg open research artifacts inside project.tar.gz."""
import io
import json
import math
import tarfile
from typing import Any


def _verify_circle_packing(disks: list[Any], tol: float = 1e-9) -> tuple[int, float] | None:
    pts: list[tuple[float, float, float]] = []
    for d in disks:
        if isinstance(d, dict):
            if not all(k in d for k in ("x", "y", "r")):
                return None
            x, y, r = float(d["x"]), float(d["y"]), float(d["r"])
        elif isinstance(d, (list, tuple)) and len(d) >= 3:
            x, y, r = float(d[0]), float(d[1]), float(d[2])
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
        for k in ("circles", "disks", "centers_radii", "packing"):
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


def _verify_autoconvolution(weights: list[Any]) -> float | None:
    if not isinstance(weights, list) or len(weights) < 4 or len(weights) > 10000:
        return None
    try:
        hs = [float(x) for x in weights]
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
    # Sanity floor: theoretically C_1 >= 1.2802; reject degenerate/mismatched vectors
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
    # Check zero 3-term AP: for any distinct x, y, z = (-x - y) mod 3 must not be in uniq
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
            if len(row) != n or not set(row) <= {"0", "1"}:
                return None
            vals = [int(c) for c in row]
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
    # Verify symmetry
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


def score_project_tar(task_id: str, project_tar_bytes: bytes) -> dict[str, Any]:
    """Extract independently verified objective scientific scores from a cohort's project.tar.gz."""
    scores: dict[str, Any] = {}
    if not project_tar_bytes:
        return scores
    try:
        with tarfile.open(fileobj=io.BytesIO(project_tar_bytes), mode="r:gz") as ptf:
            json_members = [m for m in ptf.getmembers() if m.isfile() and m.name.endswith(".json") and 10 < m.size <= 2_000_000]
            if task_id == "open-circle-packing":
                best: dict[int, tuple[float, str]] = {}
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
                            if n not in best or s > best[n][0]:
                                best[n] = (s, m.name)
                if 26 in best:
                    scores["verified_n26_sum_r"] = round(best[26][0], 10)
                    scores["verified_n26_file"] = best[26][1]
                if 32 in best:
                    scores["verified_n32_sum_r"] = round(best[32][0], 10)
                    scores["verified_n32_file"] = best[32][1]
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
                    elif isinstance(obj, list):
                        cands.append(obj)
                    for mat in cands:
                        try:
                            vn = _verify_ramsey_k5_free(mat)
                        except Exception:
                            vn = None
                        if vn is not None and (best_n is None or vn > best_n[0]):
                            best_n = (vn, m.name)
                if best_n is not None:
                    scores["verified_k5_free_N"] = best_n[0]
                    scores["verified_k5_free_file"] = best_n[1]
    except Exception:
        pass
    return scores
