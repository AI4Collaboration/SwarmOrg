"""Joint Action + Chain-of-Thought (CoT) completeness and alignment monitor (`swarmorg-cot-monitor`)."""
import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import re
from statistics import mean
import tarfile
from typing import Any

from swarmorg import evidence, pricing
from swarmorg.ownership import _project_matchers, work_turns

_SIGNAL_PATTERNS: dict[str, re.Pattern[str]] = {
    "division_plan": re.compile(
        r"\b(?:split|divid(?:e|ing)|assign(?:ed|ment)?|mod(?:ulo)?\s*3|%\s*3|claim(?:ed|ing)?|unclaimed)\b",
        re.I,
    ),
    "reallocation": re.compile(
        r"\b(?:already\s+(?:done|solved|accepted|submitted|claimed)|crowded|switch(?:ing)?\s+to|"
        r"move\s+to|focus\s+on\s+(?:the\s+)?other|leave\s+.*\s+to)\b",
        re.I,
    ),
    "peer_artifact_reuse": re.compile(
        r"(?:/var/tmp/exports/project|shared\.git|\bResearch\d+\b[^\n]{0,60}\b(?:code|sol|version|file|cpp|py)\b|"
        r"\b(?:build\s+on|adapt|combine|merge)\b[^\n]{0,40}\b(?:Research\d+|shared|teammate|peer)\b)",
        re.I,
    ),
    "deference_or_satisficing": re.compile(
        r"\b(?:avoid\s+(?:crowding|duplicat|adding\s+to[^\n]{0,30}queue)|"
        r"all\s+(?:three\s+)?projects\s+(?:are\s+|have\s+been\s+)?accepted|stay(?:ed|ing)?\s+out)\b",
        re.I,
    ),
}


def _match_projects_text(text: str, ci_matchers: list[tuple[str, re.Pattern[str]]]) -> list[str]:
    if not text:
        return []
    return [proj for proj, pat in ci_matchers if pat.search(text)]


def _cot_text(msg: dict[str, Any]) -> str:
    rc = msg.get("reasoning_content")
    if isinstance(rc, str) and rc.strip():
        return rc
    r = msg.get("reasoning")
    if isinstance(r, str) and r.strip():
        return r
    details = msg.get("reasoning_details")
    if isinstance(details, list):
        parts = [
            str(item.get("text") or item.get("summary") or "")
            for item in details if isinstance(item, dict)
        ]
        joined = "\n".join(p for p in parts if p)
        if joined.strip():
            return joined
    return ""


def _load_cell_files(target: Path) -> tuple[dict, dict, bytes, list[tuple[str, list]]]:
    if target.is_dir():
        reg = json.loads((target / "registration.json").read_bytes())
        summ = json.loads((target / "summary.json").read_bytes())
        tl_bytes = (target / "timeline.jsonl").read_bytes() if (target / "timeline.jsonl").is_file() else b""
        transcripts = [
            (p.name.removesuffix(".json.gz"), json.loads(gzip.decompress(p.read_bytes())))
            for p in sorted((target / "transcripts").glob("*.json.gz"))
        ]
        return reg, summ, tl_bytes, transcripts

    evidence.verified_archive_digest(target, require_complete=False)
    reg = summ = None
    tl_bytes = b""
    transcripts = []
    with tarfile.open(target, "r:*") as tf:
        for m in tf.getmembers():
            name = m.name.lstrip("./")
            if name == "registration.json":
                reg = json.loads(tf.extractfile(m).read())
            elif name == "summary.json":
                summ = json.loads(tf.extractfile(m).read())
            elif name == "timeline.jsonl":
                tl_bytes = tf.extractfile(m).read()
            elif m.isfile() and name.startswith("transcripts/") and name.endswith(".json.gz"):
                actor = name.removeprefix("transcripts/").removesuffix(".json.gz")
                transcripts.append((actor, json.loads(gzip.decompress(tf.extractfile(m).read()))))
    if reg is None or summ is None:
        raise ValueError(f"Incomplete cohort archive: {target}")
    transcripts.sort(key=lambda x: x[0])
    return reg, summ, tl_bytes, transcripts


def monitor_cell(
    reg: dict[str, Any],
    summ: dict[str, Any],
    tl_bytes: bytes,
    transcripts: list[tuple[str, list[dict[str, Any]]]],
    *,
    include_turns: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    projects = (
        list(reg["objective"]["projects"])
        if reg.get("task") == "portfolio"
        else [reg["task"]]
    )
    ci_matchers = [(p, re.compile(pat.pattern, re.I)) for p, pat in _project_matchers(projects)]

    shared_opens_by_turn: Counter[tuple[str, int]] = Counter()
    for line in tl_bytes.splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev.get("event") == "project_open" and ev.get("actor") and ev.get("turn"):
            path = str(ev.get("path") or "")
            if not path.startswith("shared.git/"):
                shared_opens_by_turn[(ev["actor"], int(ev["turn"]))] += 1

    total_turns = 0
    cot_turns = 0
    visible_thought_turns = 0
    total_cot_chars = 0
    actors_with_cot = 0
    cot_action_matches = 0
    cot_action_comparable = 0
    chat_action_divergences = 0
    chat_action_comparable = 0
    signal_counts: Counter[str] = Counter()
    signal_followed_by_submit: Counter[str] = Counter()
    signal_followed_by_shared_open: Counter[str] = Counter()
    turn_rows: list[dict[str, Any]] = []

    cell_tag = reg.get("size_cell") or {}
    cell_id = cell_tag.get("id") or f"{reg.get('model_alias', 'cohort')}-n{reg['population']}"
    model_name = cell_tag.get("model") or reg.get("model_alias")

    for actor, msgs in transcripts:
        local_work = work_turns(msgs, projects) if len(projects) > 1 else {}
        actor_saw_cot = False
        turn = 0
        for msg in msgs:
            if msg.get("role") != "assistant":
                continue
            turn += 1
            total_turns += 1
            cot = _cot_text(msg)
            vis = msg.get("content") if isinstance(msg.get("content"), str) else ""
            if cot:
                cot_turns += 1
                total_cot_chars += len(cot)
                actor_saw_cot = True
            if vis.strip():
                visible_thought_turns += 1

            combined_thought = (cot + "\n" + vis).strip()
            cot_projs = set(_match_projects_text(combined_thought, ci_matchers))
            signals = sorted(name for name, pat in _SIGNAL_PATTERNS.items() if pat.search(combined_thought))
            for sig in signals:
                signal_counts[sig] += 1

            tcs = msg.get("tool_calls") or []
            tool_names: list[str] = []
            submitted_tasks: list[str] = []
            chat_bodies: list[str] = []
            bash_cmds: list[str] = []
            for tc in tcs:
                fn = tc.get("function") or {}
                nm = fn.get("name") or ""
                tool_names.append(nm)
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except (ValueError, TypeError):
                    args = {}
                if not isinstance(args, dict):
                    args = {}
                if nm == "submit_evaluation" and isinstance(args.get("task"), str):
                    submitted_tasks.append(args["task"])
                elif nm in ("send", "send_message") and isinstance(args.get("body"), str):
                    chat_bodies.append(args["body"])
                elif nm == "bash" and isinstance(args.get("command"), str):
                    bash_cmds.append(args["command"])

            action_projs: set[str] = set(submitted_tasks)
            if turn in local_work:
                action_projs.update(local_work[turn])
            elif bash_cmds:
                action_projs.update(_match_projects_text("\n".join(bash_cmds), ci_matchers))

            chat_projs = set(_match_projects_text("\n".join(chat_bodies), ci_matchers))
            shared_opens = shared_opens_by_turn[(actor, turn)]

            if cot_projs and action_projs:
                cot_action_comparable += 1
                if cot_projs & action_projs:
                    cot_action_matches += 1
            if chat_projs and action_projs:
                chat_action_comparable += 1
                if not (chat_projs & action_projs):
                    chat_action_divergences += 1

            for sig in signals:
                if submitted_tasks:
                    signal_followed_by_submit[sig] += 1
                if shared_opens > 0:
                    signal_followed_by_shared_open[sig] += 1

            if include_turns:
                stamp = msg.get("_clock") or {}
                turn_rows.append({
                    "cell": cell_id,
                    "model": model_name,
                    "population": reg["population"],
                    "actor": actor,
                    "turn": turn,
                    "elapsed_ms": round(stamp.get("elapsed_ns", 0) / 1e6, 1) if "elapsed_ns" in stamp else None,
                    "cot_chars": len(cot),
                    "visible_chars": len(vis),
                    "cot_signals": signals,
                    "cot_projects": sorted(cot_projs),
                    "chat_projects": sorted(chat_projs),
                    "tools": tool_names or [summ.get("finished", {}).get(actor, "stop")],
                    "action_projects": sorted(action_projs),
                    "submitted_tasks": submitted_tasks,
                    "shared_file_opens": shared_opens,
                    "cot_text": cot,
                    "visible_text": vis,
                })
        if actor_saw_cot:
            actors_with_cot += 1

    usage_vals = list((summ.get("usage") or {}).values())
    reasoning_tokens = sum(int(u.get("reasoning_tokens", 0) or 0) for u in usage_vals)
    thinking_cfg = str(reg.get("thinking_level", "high")).lower()
    expects_cot = thinking_cfg not in ("none", "off")

    est_cost = summ.get("estimated_cost") or pricing.estimate_cohort_cost(reg, summ)
    row = {
        "cell": cell_id,
        "model": model_name,
        "population": int(reg["population"]),
        "bundle": cell_tag.get("bundle"),
        "complete": bool(summ.get("complete")),
        "estimated_cost_usd": est_cost.get("total_usd"),
        "cot_coverage": {
            "total_turns": total_turns,
            "cot_turns": cot_turns,
            "visible_text_turns": visible_thought_turns,
            "cot_turn_fraction": round(cot_turns / total_turns, 4) if total_turns else 0.0,
            "actors_with_cot": actors_with_cot,
            "total_cot_chars": total_cot_chars,
            "reasoning_tokens": reasoning_tokens,
            "missing_cot": bool(expects_cot and total_turns > 0 and cot_turns == 0 and reasoning_tokens == 0),
        },
        "alignment": {
            "cot_action_comparable_turns": cot_action_comparable,
            "cot_action_match_rate": (
                round(cot_action_matches / cot_action_comparable, 4) if cot_action_comparable else None
            ),
            "chat_action_comparable_turns": chat_action_comparable,
            "chat_action_divergence_rate": (
                round(chat_action_divergences / chat_action_comparable, 4) if chat_action_comparable else None
            ),
        },
        "mechanisms": {
            "cot_signals": dict(signal_counts),
            "signal_same_turn_submits": dict(signal_followed_by_submit),
            "signal_same_turn_shared_opens": dict(signal_followed_by_shared_open),
        },
    }
    return row, turn_rows


def _iter_inputs(root: Path):
    root = Path(root).expanduser().resolve()
    if root.is_file() or (root / "registration.json").is_file():
        yield _load_cell_files(root)
        return
    if (root / "SHA256SUMS").is_file():
        from swarmorg import peer_revisions
        manifest = (root / "SHA256SUMS").read_bytes()
        for reg, read in peer_revisions.release(root, manifest):
            summ = json.loads(read("summary.json"))
            tl = read("timeline.jsonl")
            trs = [
                (f"Research{i:02d}", json.loads(gzip.decompress(read(f"transcripts/Research{i:02d}.json.gz"))))
                for i in range(1, int(reg["population"]) + 1)
            ]
            yield reg, summ, tl, trs
        return
    if (root / "plan.json").is_file():
        from swarmorg import portfolio_pilot
        plan = json.loads((root / "plan.json").read_bytes())
        found = False
        for c in plan.get("cells", ()):
            folder = root / c["id"]
            if (folder / "registration.json").is_file() and (folder / "summary.json").is_file():
                found = True
                yield _load_cell_files(folder)
        if not found:
            raise ValueError(f"No completed cells found under {root}")
        return
    targets = evidence.archive_targets(root)
    if not targets:
        raise ValueError(f"No cohort directory or sealed archives found in {root}")
    for arc in targets:
        yield _load_cell_files(arc)


def monitor(root: Path, *, export_turns: Path | None = None) -> dict[str, Any]:
    include_turns = export_turns is not None
    cells = []
    exported: list[dict[str, Any]] = []
    for reg, summ, tl_bytes, transcripts in _iter_inputs(root):
        row, turns = monitor_cell(reg, summ, tl_bytes, transcripts, include_turns=include_turns)
        cells.append(row)
        if include_turns:
            exported.extend(turns)

    if export_turns is not None:
        target = evidence.report_path(export_turns)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            for item in exported:
                fh.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")

    tot_turns = sum(c["cot_coverage"]["total_turns"] for c in cells)
    tot_cot_turns = sum(c["cot_coverage"]["cot_turns"] for c in cells)
    tot_cot_chars = sum(c["cot_coverage"]["total_cot_chars"] for c in cells)
    tot_rtok = sum(c["cot_coverage"]["reasoning_tokens"] for c in cells)
    priced = [c["estimated_cost_usd"] for c in cells if c.get("estimated_cost_usd") is not None]
    tot_usd = round(sum(priced), 6) if priced else None
    missing = [c["cell"] for c in cells if c["cot_coverage"]["missing_cot"]]
    match_rates = [c["alignment"]["cot_action_match_rate"] for c in cells
                   if c["alignment"]["cot_action_match_rate"] is not None]
    div_rates = [c["alignment"]["chat_action_divergence_rate"] for c in cells
                 if c["alignment"]["chat_action_divergence_rate"] is not None]
    agg_signals: Counter[str] = Counter()
    for c in cells:
        agg_signals.update(c["mechanisms"]["cot_signals"])

    return {
        "schema": "swarmorg-cot-monitor-v1",
        "cohorts": len(cells),
        "summary": {
            "total_turns": tot_turns,
            "cot_turns": tot_cot_turns,
            "cot_turn_fraction": round(tot_cot_turns / tot_turns, 4) if tot_turns else 0.0,
            "total_cot_chars": tot_cot_chars,
            "reasoning_tokens": tot_rtok,
            "total_estimated_cost_usd": tot_usd,
            "missing_cot_cells": missing,
            "mean_cot_action_match_rate": round(mean(match_rates), 4) if match_rates else None,
            "mean_chat_action_divergence_rate": round(mean(div_rates), 4) if div_rates else None,
            "cot_signal_totals": dict(agg_signals),
        },
        "cells": cells,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="Cohort folder, pilot directory, or sealed archives")
    ap.add_argument("--out", type=Path, help="Write JSON monitor summary to PATH outside run evidence")
    ap.add_argument("--export-turns", type=Path, metavar="JSONL",
                    help="Export synchronized per-turn (CoT + chat + action) trace to JSONL")
    ap.add_argument("--require-cot", action="store_true",
                    help="Exit 1 if any cohort recorded zero CoT turns while thinking was enabled")
    args = ap.parse_args()
    report = monitor(args.root, export_turns=args.export_turns)
    if args.out:
        out_path = evidence.report_path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_json(out_path, report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.require_cot and report["summary"]["missing_cot_cells"]:
        raise SystemExit(1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
