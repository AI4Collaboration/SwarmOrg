"""Analyze communications and replay candidate evidence without executing participant code."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import gzip
import json
from pathlib import Path
import re
import tarfile
import tempfile
from typing import Any

from swarmorg.evidence import (
    archive_targets as _archive_targets, report_path, validate_report, verified_archive_digest, write_json,
)
from swarmorg.identity import ModelIdentityError, check_model_report, model_report
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import JOURNAL, PROTOCOL, ReviewPackets, at_tokens, checked_outcome, score_progress
from swarmorg.telemetry import aggregate_usage, performance
from swarmorg.timeline import TIMELINE, audit_timeline
from swarmorg.turns import TurnAudit, turn_budget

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


def __getattr__(name):
    """Keep historical imports working without loading project heuristics for v5."""
    if name in ("score_project_tar", "verify_circle_packing", "verify_heilbronn", "verify_autoconvolution",
                "verify_cap_set", "verify_ramsey_k5_free", "verify_matmul_scheme", "LEGACY_PROJECT_TASKS"):
        from swarmorg import legacy
        return getattr(legacy, name)
    raise AttributeError(name)


def analyze_cohort(path: Path, *, include_scores: bool = False, audit_turns: bool = False,
                   reviews: ReviewPackets | None = None) -> dict[str, Any]:
    reg = summ = final = comms = progress = digest = None
    timeline = None
    audit = TurnAudit() if audit_turns else None
    if reviews is not None and (path.is_dir() or not include_scores):
        raise ValueError("Proof reviews require --score and sealed archives")
    if path.is_dir():
        reg, summ = json.loads((path / "registration.json").read_text()), json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()))
        if (path / "comms.json.gz").is_file(): comms = json.loads(gzip.decompress((path / "comms.json.gz").read_bytes()))
        if include_scores and (path / JOURNAL).is_file():
            with (path / JOURNAL).open("rb") as log:
                progress = score_progress(log)
        if audit and summ.get("complete"):
            if (path / TIMELINE).is_file():
                with (path / TIMELINE).open("rb") as stream:
                    timeline = audit_timeline(stream)
            for transcript in (path / "transcripts").glob("*.json.gz"):
                audit.add(transcript.name.removesuffix(".json.gz"), transcript.read_bytes())
    else:
        digest = verified_archive_digest(path, require_complete=reviews is not None)
        with tarfile.open(path, "r|gz") as tf:
            for m in tf:
                n = m.name.lstrip("./")
                if n == "registration.json": reg = json.loads(tf.extractfile(m).read())
                elif n == "summary.json": summ = json.loads(tf.extractfile(m).read())
                elif n == "final_state.json.gz": final = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif n == "comms.json.gz": comms = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif include_scores and n == JOURNAL:
                    progress = score_progress(tf.extractfile(m), reviews=reviews, archive=digest)
                elif audit and n == TIMELINE and (not summ or summ.get("complete")):
                    timeline = audit_timeline(tf.extractfile(m))
                elif audit and m.isfile() and n.startswith("transcripts/") and n.endswith(".json.gz"):
                    audit.add(n.removeprefix("transcripts/").removesuffix(".json.gz"), tf.extractfile(m).read())
                if not audit and reg is not None and summ is not None and final is not None and comms is not None and (
                    not include_scores or progress is not None
                ):
                    break
    if not reg or not summ or final is None:
        raise ValueError(f"Incomplete cohort evidence: {path}")
    identity = {}
    if reg.get("schema") == PROTOCOL:
        summ = checked_outcome(summ)
        if summ.get("complete"):
            try:
                check_model_report(model_report(reg, summ))
                identity["model_identity"] = "matched"
            except ModelIdentityError as exc:
                # Preserve older evidence for inspection without counting an
                # unverified route as a successful result for the named model.
                identity = {"model_identity": "unverified", "model_identity_error": str(exc)}
                summ = {**summ, "complete": False, "reason": "model_identity_error"}
    budget = None
    if reg.get("schema") == PROTOCOL and "max_turns_per_agent" in reg:
        budget = turn_budget(reg, summ)
        if audit and summ.get("complete"):
            audit.annotate(budget, comms)
            timeline = audit.check_timeline(reg, summ, timeline)
        elif audit:
            # Cancellation can leave a delivered tool result out of a transcript.
            # Preserve actual turn counts but do not infer interaction from partial evidence.
            budget["communication"] = None
            timeline = None
    elif audit:
        raise ValueError("Turn audits require a registered v5 turn budget")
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
    usage = aggregate_usage(uvals)
    tresp = usage.get("responses", 0)
    sc = {}
    if include_scores:
        if reg.get("schema") == PROTOCOL:
            if (not progress or progress["task"] != reg["task"]
                    or reg.get("objective") != OBJECTIVES[reg["task"]].metadata()
                    or progress["responses"] != tresp
                    or progress["tokens"] not in (None, sum(v["tokens"] for v in uvals))):
                raise ValueError(f"Missing or inconsistent progress evidence: {path}")
        elif progress is not None or reg.get("objective") is not None:
            raise ValueError(f"Unrecognized objective protocol: {path}")
        else:
            from swarmorg.legacy import project_scores
            sc = project_scores(path, reg["task"])
    sandbox_image_id = (reg.get("sandbox") or {}).get("image_id")
    served_models = summ.get("served_models")
    return {
        "model": reg["model_alias"], "task": reg["task"], "N": N, "repeat": int(reg.get("repeat", 1)),
        "pilot_stage": reg.get("pilot_stage"),
        **identity,
        **({"turn_budget": budget} if budget else {}),
        **({"timeline": timeline} if timeline else {}),
        **({"archive_sha256": digest} if digest else {}),
        **({"progress": progress} if progress is not None else {}),
        **({"catalog_id": reg["catalog_id"], "model_id": reg["model"], "matrix_sha256": reg["matrix_sha256"]}
           if "matrix_sha256" in reg else {}),
        **({"sandbox_image_id": sandbox_image_id} if sandbox_image_id else {}),
        **({"served_models": served_models} if served_models else {}),
        "complete": bool(summ.get("complete")),
        "protocol": reg.get("schema"), "reason": summ.get("reason"),
        "stop_counts": dict(Counter(summ.get("finished", {}).values())),
        "usage": usage, "performance": performance(usage, summ.get("elapsed_seconds")),
        "elapsed_seconds": summ.get("elapsed_seconds"),
        "prompt_cache": reg.get("prompt_cache"), "cache_hints": reg.get("cache_hints"),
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


@contextmanager
def _review_packets(directory: Path | None, *, export: bool):
    """Do not publish a partial review set if a later seal or the collection fails validation."""
    if directory is None:
        yield None
    elif not export:
        yield ReviewPackets(directory)
    else:
        if directory.exists():
            raise FileExistsError(f"Review directory already exists: {directory}")
        directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory.parent, prefix=".reviews-") as temp:
            staged = Path(temp) / "packets"
            yield ReviewPackets(staged, export=True)
            if directory.exists():
                raise FileExistsError(f"Review directory already exists: {directory}")
            staged.rename(directory)


def main() -> None:
    ap = argparse.ArgumentParser(description="Analyze SwarmOrg archives and replay research progress offline.")
    ap.add_argument("root", type=Path)
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--score", action="store_true", help="Compute constructions and apply independent proof reviews")
    ap.add_argument("--at-tokens", type=int, help="Also compare at a common reported response-token budget")
    ap.add_argument("--audit-turns", action="store_true",
                    help="Check v5 transcripts for peer reads and opportunities to respond before the turn cap")
    review = ap.add_mutually_exclusive_group()
    review.add_argument("--export-reviews", type=Path, help="Write proof packets to a new operator directory")
    review.add_argument("--reviews", type=Path, help="Apply decisions from a trusted operator directory")
    args = ap.parse_args()
    if not args.score and (args.reviews or args.export_reviews or args.at_tokens is not None):
        ap.error("Review and checkpoint options require --score")
    if args.at_tokens is not None and args.at_tokens <= 0:
        ap.error("--at-tokens must be positive")
    root = args.root.expanduser().resolve()
    # Older handoffs also wrote a matrix-wide summary.json beside the archives.
    # Only an individual attempt has its own registration.
    raw_attempt = root.is_dir() and (root / "registration.json").is_file()
    try:
        output = report_path(args.json_out) if args.json_out else None
        directory = args.export_reviews or args.reviews
        if directory:
            if raw_attempt:
                ap.error("Proof reviews require sealed archives")
            directory = directory.expanduser().resolve()
        if output and (output == root or (directory and output.is_relative_to(directory))):
            ap.error("Choose a report path separate from the source and review packets")
        targets = [root] if root.is_file() or raw_attempt else _archive_targets(root)
        if not targets:
            ap.error(f"No sealed cohorts found in {root}")
        with _review_packets(directory, export=bool(args.export_reviews)) as packets:
            rows = [analyze_cohort(path, include_scores=args.score, audit_turns=args.audit_turns, reviews=packets)
                    for path in targets]
            validate_report(rows)
        if args.at_tokens is not None:
            for row in rows:
                if progress := row.get("progress"):
                    progress["at_tokens"] = at_tokens(progress, args.at_tokens)
        if output:
            write_json(output, rows)
    except (OSError, EOFError, ValueError, tarfile.TarError) as exc:
        ap.error(str(exc))
    extra = " Complete | Best | Pending |" if args.score else ""
    if args.at_tokens is not None:
        extra += f" At {args.at_tokens} tokens |"
    if args.audit_turns:
        extra += " Reason | Median/cap | Stopped by cap | Capped on fresh read | Read-send-read |"
    print("| Model | Task | N | Repeat | Mode | Msgs | #Ch | Cent | TargLCC | Files | Code | Audits |" + extra)
    print("| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |" + " --- |" * extra.count("|"))
    for r in sorted(rows, key=lambda x: (x["model"], x["N"], x["task"], x["comms_mode"], x["repeat"])):
        values = ""
        if args.score:
            p = r.get("progress", {})
            value = p["best"]["value"] if p.get("best") else ("—" if p else "legacy")
            values = f" {r['complete']} | {value} | {p.get('counts', {}).get('pending', 0)} |"
            if args.at_tokens is not None:
                cp = p.get("at_tokens", {"status": "legacy"})
                values += f" {cp['best']['value'] if cp['status'] == 'scored' else cp['status']} |"
        if args.audit_turns:
            b = r["turn_budget"]
            c = b["communication"] or {}
            values += (f" {r['reason']} | {b['median_turns']:g}/{b['max_turns_per_agent']} | {b['stopped_by_cap']} |"
                       f" {c.get('capped_on_fresh_read', '—')} | {c.get('read_send_read', '—')} |")
        print(f"| {r['model']} | {r['task']} | {r['N']} | {r['repeat']} | {r['comms_mode']} | "
              f"{r['total_msgs']} | {r['channels_created']} | {r['centralization']:.3f} | "
              f"{r['targeted_lcc']}/{r['N']} | {r['proj_new']} | {r['code_files']} | {r['audit_docs']} |" + values)


if __name__ == "__main__":
    main()
