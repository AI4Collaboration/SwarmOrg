"""Offline turn comparison: python3.12 -m swarmorg.paired ROOT [--at-tokens N] [--json-out FILE].

ROOT contains plan.json and one t<turns> directory per arm. Prefer each arm's
scored.json if provided, then analysis.json. Replay uncached archives
without a benchmark evaluator. Positive gain favors the longer arm.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import tarfile

from swarmorg.ablation import pair_id
from swarmorg.analyze import analyze_cohort
from swarmorg.evidence import DEADLINES, report_path, verified_archive_digest, write_json
from swarmorg.identity import check_model_report, response_ids
from swarmorg.increments import signed_gain
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import PROTOCOL, at_tokens
from swarmorg.run import _cohort_id
from swarmorg.scoring import unique_fields


def _read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)


def _attempt(name):
    return re.sub(r"-attempt-\d+$", "", name)


def _arm(folder, arm, plan):
    matrix = plan["matrix_sha256"][arm]
    expected = {p["cohort_ids"][arm]: p for p in plan["pairs"]}
    if not matrix or len(expected) != len(plan["pairs"]):
        raise ValueError(f"Invalid matrix or duplicate cohort in t{arm}")
    for cid, cell in expected.items():
        model = plan["models"][cell["model"]]
        if (cid != _cohort_id(matrix, model["model_id"], cell["task"], cell["N"], cell["repeat"])
                or model["expected_response_ids"] != list(response_ids(model["catalog_id"]))):
            raise ValueError(f"Inconsistent registered model or cohort in t{arm}: {cid}")
    states, rows = {}, {}
    for path in [*sorted((folder / "invocations").glob("*.json")), folder / "index.json"]:
        if not path.is_file():
            continue
        ledger = _read(path)
        if ledger.get("matrix_sha256") != matrix:
            raise ValueError(f"Unexpected matrix in {path}")
        for entry in [*ledger.get("runs", []), *ledger.get("in_progress", {}).values()]:
            cid = entry["cohort_id"]
            if states.get(cid) not in DEADLINES:
                status = (entry.get("summary") or {}).get("reason") or entry["status"]
                states[cid] = {"archived": "missing_archive", "skipped_archived": "missing_archive",
                               "complete": "pending_archive"}.get(status, status)
    for path in folder.glob("*/n*/*/registration.json"):
        states.setdefault(_attempt(path.parent.name), "partial")
    for path in folder.glob("*/n*/*/summary.json"):
        cid = _attempt(path.parent.name)
        summary = _read(path)
        if summary.get("reason") in DEADLINES:
            states[cid] = summary["reason"]
        elif states.get(cid) in (None, "partial"):
            states[cid] = "pending_archive" if summary.get("complete") else "incomplete"

    def add(row):
        cid = _cohort_id(matrix, row["model_id"], row["task"], row["N"], row["repeat"])
        pair = expected.get(cid)
        if (not pair or row.get("matrix_sha256") != matrix or row.get("protocol") != PROTOCOL
                or any(row.get(k) != pair[k] for k in ("model", "task", "N", "repeat"))
                or row.get("turn_budget", {}).get("max_turns_per_agent") != int(arm)):
            raise ValueError(f"Unplanned cohort, matrix or budget in t{arm}: {cid}")
        if cid in rows:
            raise ValueError(f"Duplicate analysis for {cid}")
        deployment = plan["models"][pair["model"]]
        if any(row[k] != deployment[k] for k in ("catalog_id", "model_id")):
            raise ValueError(f"Model differs from registered deployment for {cid}")
        if row.get("complete") is not True:
            if states.get(cid) not in DEADLINES:
                states[cid] = row.get("reason") or "incomplete"
            return cid
        if states.get(cid) in DEADLINES:
            raise ValueError(f"Conflicting completion and timeout for {cid}")
        if row.get("model_identity") != "matched" or not row.get("sandbox_image_id"):
            raise ValueError(f"Unverified model or sandbox image for {cid}")
        check_model_report({**row, "responses": row["usage"]["responses"]})
        rows[cid] = row
        states[cid] = "complete"
        return cid

    analysis = folder / "scored.json"
    if not analysis.exists():
        analysis = folder / "analysis.json"
    if analysis.is_file():
        for row in _read(analysis):
            add(row)
    sealed = set()
    for path in folder.glob("*/n*/*.tar.gz"):
        cid = _attempt(path.name.removesuffix(".tar.gz"))
        pair = expected.get(cid)
        if not pair or path.parent.name != f"n{pair['N']}" or path.parent.parent.name != pair["model"]:
            raise ValueError(f"Unplanned archive: {path}")
        if not path.with_name(path.name.removesuffix(".tar.gz") + ".archive.json").is_file():
            states.setdefault(cid, "unsealed")
            continue
        if cid in sealed:
            raise ValueError(f"Duplicate archive for {cid}")
        sealed.add(cid)
        model = {"alias": pair["model"], **plan["models"][pair["model"]]}
        if cid in rows:
            if rows[cid].get("archive_sha256") != verified_archive_digest(
                    path, require_complete=True, expected_model=model):
                raise ValueError(f"Stale analysis for {cid}")
        elif add(analyze_cohort(path, include_scores=True, audit_turns=True)) != cid:
            raise ValueError(f"Archive name and registration disagree: {path}")
    # A surviving aggregate report cannot replace a missing archive.
    for cid in rows.keys() - sealed:
        states[cid] = "missing_archive"
        del rows[cid]
    return states, rows


def _scores(progress, direction, budget=None):
    scores, numbers, statuses = {}, [], {}
    incremental = {}
    for arm, p in progress.items():
        checkpoint = at_tokens(p, budget) if budget is not None else p
        incremental[arm] = checkpoint.get("incremental")
        best = checkpoint.get("best")
        value = best.get("value") if best else None
        status = checkpoint.get("status", "scored" if best else "no_result")
        if budget is None and p.get("counts", {}).get("pending_eval"):
            status = "pending_eval"
        if status == "scored" and (value is None or best.get("held_out_valid") is False):
            status = "invalid_score"
        statuses[arm] = status
        scores[arm] = value if status == "scored" else None
        if status == "scored":
            numbers.append(best.get("exact", value))
    result = {"scores": scores, "statuses": statuses, "incremental": incremental,
              "gain": None, "gain_exact": None, "gain_sign": None}
    if len(numbers) == 2:
        result.update(signed_gain(*numbers, direction))
        raw = [(summary or {}).get("quality") for summary in incremental.values()]
        if all(raw) and raw[0]["metric"] == raw[1]["metric"]:
            result["quality"] = {"metric": raw[0]["metric"],
                                 **signed_gain(raw[0]["last"], raw[1]["last"], direction)}
    return result


def compare(root: Path, *, token_budget: int | None = None) -> dict:
    """Match by the registered cell. Never substitute zero for absent outcomes."""
    plan = _read(root / "plan.json")
    arms = plan["arms"]
    if (not plan.get("models") or not plan.get("pairs") or len(arms) != 2
            or any(type(a) is not int for a in arms) or not 0 < arms[0] < arms[1]
            or len({plan["matrix_sha256"][str(a)] for a in arms}) != 2
            or (token_budget is not None and token_budget <= 0)
            or any(p["pair_id"] != pair_id(p["cohort_ids"]) for p in plan["pairs"])
            or len({p["pair_id"] for p in plan["pairs"]}) != len(plan["pairs"])):
        raise ValueError("Expected two increasing turn limits, unique pair IDs and a positive checkpoint")
    data = {str(a): _arm(root / f"t{a}", str(a), plan) for a in arms}
    if len({r["sandbox_image_id"] for _, rows in data.values() for r in rows.values()}) > 1:
        raise ValueError("Mismatched sandbox images")
    results = []
    for pair in plan["pairs"]:
        observed, complete = {}, {}
        result = {**pair, "observed": observed, "status": "unmatched"}
        results.append(result)
        for arm, (states, rows) in data.items():
            cid = pair["cohort_ids"][arm]
            observed[arm] = {"status": states.get(cid, "missing")}
            if cid in rows:
                r = complete[arm] = rows[cid]
                b, u = r["turn_budget"], r["usage"]
                observed[arm].update(
                    tokens=u["tokens"] if u.get("missing_usage_responses") == 0 else None,
                    responses=u["responses"], elapsed_seconds=r.get("elapsed_seconds"),
                    completion_tokens=u.get("completion_tokens") if u.get("completion_reports") == u["responses"] else None,
                    cost_usd=r.get("performance", {}).get("cost_usd"),
                    stopped_by_cap=b.get("stopped_by_cap"), median_turns=b.get("median_turns"),
                    turns_above_baseline=sum(max(0, v["turns"] - arms[0]) for v in b["agents"].values()),
                    stop_counts=r["stop_counts"],
                    communication=b.get("communication"),
                )
        if len(complete) != 2:
            continue
        left, right = complete.values()
        if (any(left[k] != right[k] for k in ("catalog_id", "model_id"))
                or any(left["turn_budget"].get(k) != right["turn_budget"].get(k)
                       for k in ("cohort_seconds", "cohort_idle_seconds", "max_identical_tool_turns"))):
            raise ValueError(f"Mismatched model or limits for {pair['pair_id']}")
        result["status"] = "matched"
        if not all(r.get("progress") for r in complete.values()):
            result["status"] = "unscored"
            continue
        progress = {a: r["progress"] for a, r in complete.items()}
        spec = OBJECTIVES[pair["task"]]
        expected = {"task": pair["task"], **spec.metadata()}
        manifests, images = set(), set()
        for a, prog in progress.items():
            if (any(prog.get(k) != v for k, v in expected.items())
                    or any(prog[k] != observed[a][k] for k in ("tokens", "responses"))):
                raise ValueError(f"Inconsistent scoring evidence for {pair['pair_id']}")
            if spec.verification == "docker_eval" and prog.get("best"):
                manifests.add(prog.get("benchmark_manifest_sha256"))
                images.add(prog.get("benchmark_image_id"))
            observed[a]["best_candidate_turn"] = (prog.get("best") or {}).get("turn")
        references = [prog.get("baseline") for prog in progress.values()]
        if references[0] != references[1]:
            raise ValueError(f"Mismatched baseline references for {pair['pair_id']}")
        result["baseline"] = references[0]
        if manifests:
            if len(manifests) != 1 or not re.fullmatch(r"[0-9a-f]{64}", next(iter(manifests)) or ""):
                raise ValueError(f"Missing or mismatched benchmark manifest for {pair['pair_id']}")
            if len(images) != 1 or not all(images):
                raise ValueError(f"Missing or mismatched benchmark image for {pair['pair_id']}")
            result["benchmark_manifest_sha256"] = manifests.pop()
            result["benchmark_image_id"] = images.pop()
        result.update(metric=spec.metric, direction=spec.direction, final=_scores(progress, spec.direction))
        totals = [v["tokens"] for v in observed.values()]
        budget = token_budget or (min(totals) if None not in totals else None)
        result["at_tokens"] = ({"tokens": budget, **_scores(progress, spec.direction, budget)}
                               if budget else {"status": "unknown_usage", "gain": None})
    return {"arms": arms, "counts": dict(Counter(p["status"] for p in results)), "pairs": results}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--at-tokens", type=int, help="Reported token checkpoint (default: smaller total per pair)")
    ap.add_argument("--json-out", type=Path, help="Write JSON atomically instead of printing to stdout")
    args = ap.parse_args()
    try:
        root = args.root.expanduser().resolve()
        result = compare(root, token_budget=args.at_tokens)
        if args.json_out:
            path = report_path(args.json_out)
            if path == root / "plan.json" or any(path.is_relative_to(root / f"t{a}") for a in result["arms"]):
                raise ValueError("Choose an output outside the plan and arm evidence")
            write_json(path, result)
        else:
            print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, EOFError, tarfile.TarError) as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    main()
