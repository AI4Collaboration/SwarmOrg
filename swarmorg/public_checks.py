"""Offline public robustness audit. Never submits results or mutates an incumbent."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import hashlib
from itertools import groupby
import json
import math
from pathlib import Path
import secrets
import subprocess
import tarfile
import time

from swarmorg import evidence, portfolio, public_scenarios
from swarmorg.analyze import analyze_cohort
from swarmorg.progress import JOURNAL
from swarmorg.sandbox import resolve_docker_image

SCHEMA = "swarmorg-public-checks-v1"


def summarize(task, rows, public_quality):
    _, spec = public_scenarios.REGISTRY[task]
    suites = {name: {} for name in spec}
    for name, case, value in rows:
        if (name not in spec or not isinstance(case, str) or not case or case in suites[name]
                or value is not None and (type(value) not in (int, float) or not math.isfinite(value))):
            raise ValueError("Invalid public scenario result")
        suites[name][case] = value
    result = {}
    for name, cases in suites.items():
        if len(cases) != spec[name]:
            raise ValueError("Incomplete public scenario results")
        missed = [i for i, x in cases.items() if x is None]
        result[name] = dict(cases=cases, infeasible=missed, feasible=not missed,
                            quality=None if missed else math.fsum(cases.values()) / len(cases))
    base = result["original"]["quality"]
    if base is None or not math.isclose(base, float(Fraction(public_quality)), rel_tol=1e-12, abs_tol=1e-9):
        return {"status": "not_reproduced"}
    return {"status": "checked", "suites": result}


def check_program(image, public, task, code, digest, public_quality):
    """One sandbox per program, without private assets or workspace mounts."""
    if hashlib.sha256(code.encode()).hexdigest() != digest:
        raise ValueError("Wrong public candidate digest")
    name = "swarmorg-check-" + secrets.token_hex(12)
    payload = dict(code=code, task=task, digest=digest, public=public,
                   worker=evidence.file_sha256(Path(__file__).with_name("eval_worker.py")))
    cmd = ["docker", "run", "--name", name, "--rm", "--init", "-i", "--network=none", "--read-only",
           "--user", "65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
           f"--memory={portfolio.WORKER_MB}m", f"--memory-swap={portfolio.WORKER_MB}m",
           "--pids-limit=128", "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m",
           image, "python3", "-I", "-B", "-c", Path(public_scenarios.__file__).read_text()]
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, input=json.dumps(payload), text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=60)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
        result = dict(status="timeout")
    else:
        if proc.returncode:
            result = dict(status="check_error")
        else:
            result = summarize(task, json.loads(proc.stdout), public_quality)
    return dict(result, duration_s=time.monotonic() - start)


def shadow_choice(jobs, suites, direction):
    """Fixed delivery order, original public quality and eligibility, diagnostic use only."""
    sign = 1 if direction == "maximize" else -1
    best = None
    for j in jobs:
        if not j["eligible"]:
            continue
        if j["status"] != "checked":
            return {"status": "unknown"}
        if any(not j["suites"][s]["feasible"] for s in suites):
            continue
        q = Fraction(j["quality"])
        if (best is None or sign * q > sign * Fraction(best["quality"])
                or (q == Fraction(best["quality"]) and j["replace_if_tied_with"] == best["job_id"])):
            best = j
    return dict(status="checked", job_id=best and best["job_id"])


def selection_checks(candidates, check, direction):
    """Stop only after a whole tie group contains a feasible option in every suite."""
    eligible = (j for j in candidates if j.get("score_eligible", not j.get("after_final_delivery", False)))

    def rank(j):
        return Fraction(j["public_quality"])

    results = {}
    for _, group in groupby(sorted(eligible, key=rank, reverse=direction == "maximize"), key=rank):
        rows = [check(j) for j in group]
        results.update((r["job_id"], r) for r in rows)
        if any(r["status"] == "checked" and all(s["feasible"] for s in r["suites"].values()) for r in rows):
            break
    return [results[j["job_id"]] for j in candidates if j["job_id"] in results]


def audit(path, image, parallel=1, *, selection_only=False):
    cohort = analyze_cohort(path, include_scores=True)
    p = cohort["progress"]
    if p["task"] != portfolio.KEY:
        raise ValueError("Expected a portfolio archive")
    with tarfile.open(path) as arc:
        sandbox = json.load(arc.extractfile("registration.json"))["sandbox"]
        sources = {x["job_id"]: x["text"] for x in map(json.loads, arc.extractfile(JOURNAL))
                   if x.get("phase") == "queued"}
    public = sandbox["public_sha256"]
    tasks = {}
    for task, project in p["objective"]["projects"].items():
        if task not in public_scenarios.REGISTRY:
            tasks[task] = {"status": "not_configured"}
            continue
        code, ref = portfolio.reference_program(task, project)
        reference = check_program(image, public, task, code, ref["candidate_sha256"], ref["target"])
        if reference["status"] != "checked" or not all(s["feasible"] for s in reference["suites"].values()):
            raise ValueError("Reference failed public scenarios")
        candidates = [j for j in p["candidates"] if j["project"] == task and "public_quality" in j]

        def check(j):
            jid = j["job_id"]
            result = check_program(image, public, task, sources[jid], j["candidate_sha256"], j["public_quality"])
            return dict(result, job_id=jid, digest=j["candidate_sha256"], quality=j["public_quality"],
                        eligible=j.get("score_eligible", not j.get("after_final_delivery", False)),
                        replace_if_tied_with=j.get("replace_if_tied_with"))

        direction = project["objective"]["direction"]
        if selection_only:
            jobs = selection_checks(candidates, check, direction)
        else:
            with ThreadPoolExecutor(parallel) as pool:
                jobs = list(pool.map(check, candidates))
        suites = list(reference["suites"])
        choices = {s: shadow_choice(jobs, suites[:i + 1], direction) for i, s in enumerate(suites)}
        archived = p["portfolio"]["projects"][task]["job_id"]
        if choices["original"]["status"] == "checked" and choices["original"]["job_id"] != archived:
            raise ValueError("Public selection mismatch")
        tasks[task] = dict(status="checked" if all(j["status"] == "checked" for j in jobs) else "incomplete",
                           public_valid=len(candidates), checked_versions=len(jobs),
                           reference=reference, reference_sha256=ref["candidate_sha256"], jobs=jobs,
                           original_job=archived, cumulative_checks=choices)
    return dict(schema=SCHEMA, archive_sha256=cohort["archive_sha256"], complete=cohort["complete"],
                selection_only=selection_only, image=image, original_image=sandbox["image_id"], public_sha256=public, projects=tasks,
                worker_sha256=evidence.file_sha256(Path(__file__).with_name("eval_worker.py")),
                scenarios_sha256=evidence.file_sha256(Path(public_scenarios.__file__)))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--image", default="swarmorg-sci:latest")
    ap.add_argument("--selection-only", action="store_true",
                    help="Check only the public quality groups needed to identify the final choices")
    ap.add_argument("--parallel", type=int, default=1)
    args = ap.parse_args()
    if args.parallel < 1 or not args.archive.is_file():
        ap.error("Supply a sealed portfolio archive and positive parallelism")
    out = evidence.report_path(args.out)
    if out.exists():
        ap.error("Choose a new diagnostics output path")
    evidence.write_json(out, audit(args.archive, resolve_docker_image(args.image), args.parallel,
                                   selection_only=args.selection_only))


if __name__ == "__main__":
    main()
