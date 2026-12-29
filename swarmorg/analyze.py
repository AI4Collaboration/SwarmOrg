"""Analyze communications and replay candidate evidence offline."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import gzip
import json
from pathlib import Path
import re
import tarfile
from typing import Any

from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.evidence import (
    archive_targets as _archive_targets, report_path, validate_report, verified_archive_digest, write_json,
)
from swarmorg.identity import ModelIdentityError, check_model_report, model_report
from swarmorg.objectives import OBJECTIVES
from swarmorg.ownership import measure as measure_ownership, work_turns
from swarmorg.progress import JOURNAL, PROTOCOL, at_tokens, checked_outcome, score_progress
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


def _portfolio_subscores(objective: dict[str, Any], progress: dict[str, Any]) -> dict[str, Any]:
    """Separate open-headroom code projects from ceiling-bounded exact-math items."""
    from fractions import Fraction
    from swarmorg import portfolio

    projects = objective["projects"]
    by_job = {c["job_id"]: c for c in progress.get("candidates", ())}
    incumbents = ((progress.get("best") or {}).get("incumbents")) or {}

    def _summarize(specs: dict[str, Any], values: dict[str, Fraction]) -> dict[str, Any]:
        pts = {t: round(float(portfolio.project_points(spec, values[t])), 4) if t in values else 0.0
               for t, spec in specs.items()}
        code_t = [t for t, spec in specs.items() if not portfolio.separate_check(spec)]
        exact_t = [t for t, spec in specs.items() if portfolio.separate_check(spec)]
        return {
            "per_project": pts,
            "code_mean": round(sum(pts[t] for t in code_t) / len(code_t), 4) if code_t else None,
            "exact_mean": round(sum(pts[t] for t in exact_t) / len(exact_t), 4) if exact_t else None,
        }

    pub_vals = {
        t: Fraction(by_job[jid]["public_quality"])
        for t, jid in incumbents.items() if jid in by_job and "public_quality" in by_job[jid]
    }
    out_summary = None
    refs = (progress.get("normalization") or {}).get("references")
    if progress.get("team_score") is not None and refs:
        out_specs = {t: ({**spec, "target": refs[t]["target"]} if t in refs else spec)
                     for t, spec in projects.items()}
        out_vals = {}
        for t, jid in incumbents.items():
            cand = by_job.get(jid)
            if not cand:
                continue
            spec = projects[t]
            if portfolio.separate_check(spec):
                out_vals[t] = Fraction(cand["public_quality"])
            elif isinstance(cand.get("held_out"), dict) and cand["held_out"].get("valid"):
                out_vals[t] = portfolio.measure(spec, cand["held_out"])
        out_summary = _summarize(out_specs, out_vals)
    return {"public": _summarize(projects, pub_vals), "outcome": out_summary}


def analyze_cohort(path: Path, *, include_scores: bool = False, audit_turns: bool = False,
                   evaluator: Any = None, score_archive: Path | None = None) -> dict[str, Any]:
    reg = summ = final = comms = progress = digest = None
    timeline = None
    audit = TurnAudit() if audit_turns else None

    project_work = {}

    def read_transcript(actor, compressed):
        messages = audit.add(actor, compressed)
        if include_scores and (not reg or reg["task"] == "portfolio"):
            projects = reg["objective"]["projects"] if reg else OBJECTIVES
            project_work[actor] = work_turns(messages, projects)

    def read_timeline(stream):
        settings = (reg or {}).get("objective", {}).get("settings", {})
        return audit_timeline(stream, keep_opens=not reg or settings.get("history_trigger") == "shared_open")

    if evaluator is not None and not include_scores:
        raise ValueError("Benchmark evaluation requires --score")
    # Preflight the sealed public evidence before evaluating or publishing a single private grade.
    if include_scores and evaluator is not None and path.is_file():
        if score_archive is None and isinstance(evaluator, BenchmarkEvaluator):
            score_archive = evaluator.private_root.with_name(evaluator.private_root.name + ".scores")
        if score_archive is not None:
            with tarfile.open(path) as arc:
                header = json.load(arc.extractfile("registration.json"))
            if header["task"] == "portfolio":
                from swarmorg.score_history import rescore
                public = analyze_cohort(path, include_scores=True, audit_turns=audit_turns)
                if (evaluator.image_id != header["sandbox"]["image_id"]
                        or evaluator.public_sha256 != header["sandbox"]["public_sha256"]):
                    raise ValueError("Different evaluator image or public assets for portfolio")
                root = score_archive.expanduser().resolve()
                if isinstance(evaluator, BenchmarkEvaluator) and root.is_relative_to(evaluator.private_root):
                    raise ValueError("Keep score history outside the benchmark directory")
                return rescore(path, public, evaluator, root)
    if path.is_dir():
        reg, summ = json.loads((path / "registration.json").read_text()), json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()))
        if (path / "comms.json.gz").is_file(): comms = json.loads(gzip.decompress((path / "comms.json.gz").read_bytes()))
        if include_scores and (path / JOURNAL).is_file():
            with (path / JOURNAL).open("rb") as log:
                progress = score_progress(log, evaluator=evaluator)
        if audit and summ.get("complete"):
            if (path / TIMELINE).is_file():
                with (path / TIMELINE).open("rb") as stream:
                    timeline = read_timeline(stream)
            transcript_files = sorted((path / "transcripts").glob("*.json.gz"))
            if len(transcript_files) > 8:
                def _load_tr(p: Path) -> list:
                    return json.loads(gzip.decompress(p.read_bytes()))
                with ThreadPoolExecutor(max_workers=min(8, len(transcript_files))) as pool:
                    parsed = list(pool.map(_load_tr, transcript_files))
                for transcript, msgs in zip(transcript_files, parsed, strict=True):
                    read_transcript(transcript.name.removesuffix(".json.gz"), msgs)
            else:
                for transcript in transcript_files:
                    read_transcript(transcript.name.removesuffix(".json.gz"), transcript.read_bytes())
    else:
        digest = verified_archive_digest(path)
        with tarfile.open(path, "r|gz") as tf:
            for m in tf:
                n = m.name.lstrip("./")
                if n == "registration.json": reg = json.loads(tf.extractfile(m).read())
                elif n == "summary.json": summ = json.loads(tf.extractfile(m).read())
                elif n == "final_state.json.gz": final = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif n == "comms.json.gz": comms = json.loads(gzip.decompress(tf.extractfile(m).read()))
                elif include_scores and n == JOURNAL:
                    progress = score_progress(tf.extractfile(m), evaluator=evaluator)
                elif audit and n == TIMELINE and (not summ or summ.get("complete")):
                    timeline = read_timeline(tf.extractfile(m))
                elif audit and m.isfile() and n.startswith("transcripts/") and n.endswith(".json.gz"):
                    read_transcript(n.removeprefix("transcripts/").removesuffix(".json.gz"), tf.extractfile(m).read())
                if not audit and reg is not None and summ is not None and final is not None and comms is not None and (
                    not include_scores or progress is not None
                ):
                    break
    if not reg or not summ or final is None:
        raise ValueError(f"Incomplete cohort evidence: {path}")
    if include_scores and reg.get("schema") != PROTOCOL:
        raise ValueError(f"Scoring requires {PROTOCOL} evidence; use the original analyzer for {path}")
    identity = {}
    if reg.get("schema") == PROTOCOL:
        summ = checked_outcome(summ)
        if summ.get("complete"):
            try:
                check_model_report(model_report(reg, summ))
                identity["model_identity"] = "external" if reg.get("external_agent") else "matched"
            except ModelIdentityError as exc:
                # Keep unverified evidence inspectable without counting it as complete.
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
    readers, peer_readers, dpairs = set(), set(), set()
    read_calls = empty_read_calls = direct_exited_targets = 0
    by_scope = {"direct": set(), "channel": set(), "public": set()}
    channel_first_reads = {"all": 0, "channel": 0, "unknown": 0}
    channel_ids, seen_channel_reads = set(), set()
    if comms:
        ch_names = [c["name"] for c in comms.get("channels", [])]
        exits = summ.get("exit_details", {})
        for pos, m in enumerate(comms.get("messages", []), 1):
            if (s := m.get("sender")) in aset:
                sends[s] += 1
                if m.get("scope") == "public": bc += 1
                elif m.get("scope") == "channel":
                    ch += 1
                    if m.get("id"):
                        channel_ids.add(m["id"])
                elif m.get("scope") == "direct":
                    dm += 1
                    # Older buses posted DMs even after an inbox closed.
                    # New buses exclude those targets and record a receipt.
                    direct_exited_targets += sum(
                        peer != s and exits.get(peer, {}).get("messages_at_exit", pos) < pos
                        for peer in m.get("recipients", [])
                    )
        for ev in comms.get("receipts", []):
            if ev.get("op") == "direct_exited":
                direct_exited_targets += len(ev["recipients"])
            if ev.get("op") in ("read", "read_empty") and (r := ev.get("actor")) in aset:
                readers.add(r)
                read_calls += 1
                empty_read_calls += int(ev["op"] == "read_empty")
                for m in ev.get("messages", []):
                    if (s := m.get("sender")) in aset and s != r:
                        peer_readers.add(r)
                        dpairs.add((s, r))
                        if m.get("scope") in by_scope:
                            by_scope[m["scope"]].add((s, r))
                        # The channel is the publication scope. The receipt
                        # records how the reader first retrieved that post.
                        mid = m.get("id")
                        if mid and (mid in channel_ids or m.get("scope") == "channel") and (mid, r) not in seen_channel_reads:
                            seen_channel_reads.add((mid, r))
                            scope = str(ev.get("scope") or "").strip().lower()
                            if scope in ("channel", "channels") or scope.startswith("#"):
                                scope = "channel"
                            channel_first_reads[scope if scope in ("all", "channel") else "unknown"] += 1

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
    # Preserve historical targeted_* (DM plus open topics) and readers_pct
    # (including empty polls). Use separate scopes for new comparisons.
    trp, tlcc, _ = _lcc(by_scope["direct"] | by_scope["channel"])
    scope_stats = {}
    for scope, edges in by_scope.items():
        prefix = "dm" if scope == "direct" else scope
        mutual, largest, _ = _lcc(edges)
        scope_stats[f"{prefix}_reciprocal_pairs"] = len(mutual)
        scope_stats[f"{prefix}_lcc"] = largest
    svec = [sends.get(a, 0) for a in actors]
    tot = sum(svec)
    proj = final.get("project", {})
    joint = reg["task"] == "portfolio"
    nfiles = sorted(f for f in proj if f not in seeds and not (joint and f.startswith("shared.git/")))
    ushas = len({proj[f].get("sha256") for f in nfiles if isinstance(proj[f], dict) and proj[f].get("sha256")})
    owners = Counter(proj[f].get("owner") for f in nfiles)
    uvals = list(summ.get("usage", {}).values())
    usage = aggregate_usage(uvals)
    tresp = usage.get("responses", 0)
    ownership = subscores = None
    if include_scores and joint:
        if (not progress or reg["objective"] != progress.get("objective")
                or summ.get("portfolio") != progress.get("portfolio")):
            raise ValueError("Portfolio evidence does not match registration or summary")
        if evaluator is not None and (evaluator.image_id != reg["sandbox"]["image_id"]
                                      or evaluator.public_sha256 != reg["sandbox"]["public_sha256"]):
            raise ValueError("Different evaluator image or public assets for portfolio")
        subscores = _portfolio_subscores(reg["objective"], progress)
        if budget and summ.get("complete"):
            actor_turns = {a: v["turns"] for a, v in budget["agents"].items()}
            ownership = measure_ownership(progress, actors, budget["max_turns_per_agent"],
                                          project_work if audit else None, turns=actor_turns)
        if audit and budget and summ.get("complete"):
            progress["feedback"] = audit.feedback.timing(progress, budget)
    if include_scores and (not progress or progress["task"] != reg["task"]
                           or (not joint and reg.get("objective") != OBJECTIVES[reg["task"]].metadata())
                           or progress["responses"] != tresp
                           or progress["tokens"] not in (None, sum(v["tokens"] for v in uvals))):
        raise ValueError(f"Missing or inconsistent progress evidence: {path}")
    sandbox_image_id = (reg.get("sandbox") or {}).get("image_id")
    served_models = summ.get("served_models")
    return {
        "model": reg["model_alias"], "task": reg["task"], "N": N, "repeat": int(reg.get("repeat", 1)),
        **({"size_cell": reg["size_cell"]} if "size_cell" in reg else {}),
        **({"portfolio": summ["portfolio"]} if joint else {}),
        **({"subscores": subscores} if subscores else {}),
        **({"ownership": ownership} if ownership else {}),
        **({"interaction_arm": reg["interaction_arm"]} if joint and "interaction_arm" in reg else {}),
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
        "peer_readers_pct": round(100 * len(peer_readers) / N, 1),
        "read_calls": read_calls, "empty_read_calls": empty_read_calls,
        "channel_first_reads_by_scope": channel_first_reads,
        "direct_exited_targets": direct_exited_targets, **scope_stats,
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
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Analyze SwarmOrg archives and replay research progress offline.")
    ap.add_argument("root", type=Path)
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--score", action="store_true", help="Compute exact math scores and evaluate ADRS/ALE code")
    ap.add_argument("--benchmarks", type=Path, default=None,
                    help="Path to private held-out benchmarks (e.g. ../swarmorg-benchmarks-private) for ADRS/ALE scoring")
    ap.add_argument("--score-archive", type=Path,
                    help="Directory for resumable portfolio receipts (default: sibling of private benchmarks)")
    ap.add_argument("--at-tokens", type=int, action="append", metavar="N",
                    help="Report a group token checkpoint. Repeat for additional budgets.")
    ap.add_argument("--audit-turns", action="store_true",
                    help="Check v5 transcripts for peer reads and opportunities to respond before the turn cap")
    args = ap.parse_args()
    if args.score_archive and not args.benchmarks:
        ap.error("--score-archive requires --benchmarks")
    if not args.score and (args.benchmarks is not None or args.at_tokens is not None):
        ap.error("--benchmarks and --at-tokens require --score")
    if args.at_tokens and any(b <= 0 for b in args.at_tokens):
        ap.error("--at-tokens must be positive")
    root = args.root.expanduser().resolve()
    raw_attempt = root.is_dir() and (root / "registration.json").is_file()
    try:
        output = report_path(args.json_out) if args.json_out else None
        bench_dir = args.benchmarks.expanduser().resolve() if args.benchmarks else None
        if output and (output == root or (bench_dir and output.is_relative_to(bench_dir))):
            ap.error("Choose a report path separate from the source and benchmark data")
        if args.score_archive and (raw_attempt or args.score_archive.resolve().is_relative_to(bench_dir)):
            ap.error("Choose a sealed source and a score archive outside private benchmarks")
        if bench_dir and output and output.is_relative_to(
                (args.score_archive or bench_dir.with_name(bench_dir.name + ".scores")).resolve()):
            ap.error("Choose an aggregate report outside the score archive")
        targets = [root] if root.is_file() or raw_attempt else _archive_targets(root)
        if not targets:
            ap.error(f"No sealed cohorts found in {root}")
        ctx = BenchmarkEvaluator(bench_dir) if bench_dir else nullcontext()
        with ctx as evaluator:
            rows = [analyze_cohort(path, include_scores=args.score, audit_turns=args.audit_turns,
                                   evaluator=evaluator, score_archive=args.score_archive) for path in targets]
            validate_report(rows)
        if args.at_tokens is not None:
            for row in rows:
                progress = row["progress"]
                checkpoints = [at_tokens(progress, n) for n in dict.fromkeys(args.at_tokens)]
                # Keep the single-budget field for existing downstream readers.
                progress["at_tokens"] = checkpoints[0]
                if len(checkpoints) > 1:
                    progress["token_checkpoints"] = checkpoints
        if output:
            write_json(output, rows)
    except (OSError, EOFError, ValueError, RuntimeError, tarfile.TarError) as exc:
        ap.error(str(exc))
    extra = " Complete | Score | First feasible (tokens) | Selection gains | Outcome +/=/-/? | Pending |" if args.score else ""
    if args.at_tokens is not None:
        extra += "".join(f" At {n} tokens |" for n in dict.fromkeys(args.at_tokens))
    if args.audit_turns:
        extra += " Reason | Median/cap | Stopped by cap | Capped on fresh read | New peer message after send + next turn |"
    print("| Model | Task | N | Repeat | Mode | Msgs | #Ch | Cent | DM LCC | Files | Code | Audits |" + extra)
    print("| --- | --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |" + " --- |" * extra.count("|"))
    for r in sorted(rows, key=lambda x: (x["model"], x["N"], x["task"], x["comms_mode"], x["repeat"])):
        values = ""
        if args.score:
            p = r["progress"]
            best_val = p["best"]["value"] if p["best"] else p.get("team_score")
            value = best_val if best_val is not None else "—"
            summary = p["incremental"]
            gains = summary["selection_improvements"]
            counts = summary.get("outcome", {}).get("changes")
            first = (summary["first_feasible"] or {}).get("tokens")
            changes = "/".join(str(counts[k]) for k in ("better", "equal", "worse", "unavailable")) if counts else "—"
            values = (f" {r['complete']} | {value} | {first if first is not None else '—'} |"
                      f" {gains if gains is not None else '—'} | {changes} |"
                      f" {p['counts'].get('pending_eval', 0)} |")
            if args.at_tokens is not None:
                for cp in p.get("token_checkpoints", [p["at_tokens"]]):
                    cp_val = cp["best"]["value"] if cp["status"] == "scored" and cp["best"] else None
                    values += f" {cp_val if cp_val is not None else cp['status']} |"
        if args.audit_turns:
            b = r["turn_budget"]
            c = b["communication"] or {}
            values += (f" {r['reason']} | {b['median_turns']:g}/{b['max_turns_per_agent']} | {b['stopped_by_cap']} |"
                       f" {c.get('capped_on_fresh_read', '—')} | {c.get('read_send_new_read_with_followup', '—')} |")
        print(f"| {r['model']} | {r['task']} | {r['N']} | {r['repeat']} | {r['comms_mode']} | "
              f"{r['total_msgs']} | {r['channels_created']} | {r['centralization']:.3f} | "
              f"{r['dm_lcc']}/{r['N']} | {r['proj_new']} | {r['code_files']} | {r['audit_docs']} |" + values)


if __name__ == "__main__":
    main()
