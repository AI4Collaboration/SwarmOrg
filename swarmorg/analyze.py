"""Sub-second emergent-organization analyzer for SwarmOrg archives (native MessageBus + legacy mail.py + governance + Brooks's Law)."""
import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import re
import tarfile
from typing import Any

GOV_RE = re.compile(r"(?:index|readme|progress|contributors|status|manifest|toc|roster|plan|coord|protocol|convention|claim|assign|board|roadmap|charter|catalog)", re.I)
AUDIT_RE = re.compile(r"(?:audit|check|verif|test|crosscheck|correct|confirm|review|validate|referee|falsif|critique|bug|errata|retract|supersed)", re.I)
SYNTH_RE = re.compile(r"(?:final|master|synth|consol|summary|overview|report|paper|manuscript|theorem|survey|compendium|unified|executive)", re.I)


def gini(values: list[float]) -> float:
    xs = sorted(v for v in values if v >= 0)
    n, s = len(xs), sum(xs)
    return 0.0 if (n == 0 or s == 0) else sum((2 * (i + 1) - n - 1) * x for i, x in enumerate(xs)) / (n * s)


def freeman_centralization(degrees: list[int], n: int) -> float:
    if n < 3:
        return 0.0
    max_d = max(degrees) if degrees else 0
    denom = (n - 1) * (n - 2)
    return sum(max_d - d for d in degrees) / denom if denom > 0 else 0.0


def analyze_cohort(path: Path, *, include_scores: bool = False) -> dict[str, Any]:
    """Analyze either an unpacked cohort dir or a .tar.gz archive in <1s."""
    reg = summ = final = comms = None
    proj_tar_bytes: bytes | None = None
    if path.is_dir():
        reg = json.loads((path / "registration.json").read_text())
        summ = json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()).decode("utf-8"))
        if (path / "comms.json.gz").is_file():
            comms = json.loads(gzip.decompress((path / "comms.json.gz").read_bytes()).decode("utf-8"))
        if include_scores and (path / "project.tar.gz").is_file():
            proj_tar_bytes = (path / "project.tar.gz").read_bytes()
    else:
        with tarfile.open(path, "r|gz") as tf:
            for mem in tf:
                name = mem.name.lstrip("./")
                if name == "registration.json":
                    reg = json.loads(tf.extractfile(mem).read())
                elif name == "summary.json":
                    summ = json.loads(tf.extractfile(mem).read())
                elif name == "final_state.json.gz":
                    final = json.loads(gzip.decompress(tf.extractfile(mem).read()).decode("utf-8"))
                elif name == "comms.json.gz":
                    comms = json.loads(gzip.decompress(tf.extractfile(mem).read()).decode("utf-8"))
                elif include_scores and name == "project.tar.gz":
                    proj_tar_bytes = tf.extractfile(mem).read()
    assert reg and summ and final is not None
    N = int(reg["population"])
    actors = sorted(summ.get("usage", {}).keys())
    actor_set = set(actors)
    seeds = set(reg.get("initial_project_sha256", {}).keys())

    send_counts = Counter()
    bcast_count = 0
    dm_count = 0
    chan_count = 0
    channels_list: list[str] = []
    directed_pairs: set[tuple[str, str]] = set()
    targeted_pairs: set[tuple[str, str]] = set()  # DM + #channel only (excludes all-hands public broadcast!)
    dm_pairs: set[tuple[str, str]] = set()
    readers: set[str] = set()

    if comms is not None:
        channels_list = [c["name"] for c in comms.get("channels", [])]
        for m in comms.get("messages", []):
            snd = m.get("sender")
            scope = m.get("scope")
            if snd in actor_set:
                send_counts[snd] += 1
                if scope == "public":
                    bcast_count += 1
                elif scope == "channel":
                    chan_count += 1
                elif scope == "direct":
                    dm_count += 1
                    for rec in m.get("recipients", []):
                        if rec in actor_set and rec != snd:
                            dm_pairs.add((snd, rec))
        for ev in comms.get("receipts", []):
            if ev.get("op") in ("read", "read_empty"):
                reader = ev.get("actor")
                if reader in actor_set:
                    readers.add(reader)
                for m in ev.get("messages", []):
                    snd = m.get("sender")
                    if snd in actor_set and snd != reader:
                        directed_pairs.add((snd, reader))
                        if m.get("scope") in ("direct", "channel"):
                            targeted_pairs.add((snd, reader))
    else:
        # Legacy mail.py receipts inside final_state.json.gz
        for m in final.get("messages", []):
            snd = m.get("sender")
            rec = m.get("recipient")
            if snd in actor_set:
                send_counts[snd] += 1
                if rec == "all":
                    bcast_count += 1
                else:
                    dm_count += 1
                    if rec in actor_set and rec != snd:
                        dm_pairs.add((snd, rec))
        for reader, evs in final.get("receipts", {}).items():
            for ev in evs:
                if ev.get("op") == "inbox":
                    readers.add(reader)
                    for m in ev.get("messages", []):
                        snd = m.get("sender")
                        if snd in actor_set and snd != reader:
                            directed_pairs.add((snd, reader))

    def _lcc_and_deg(pairs_set):
        rp = {tuple(sorted((u, v))) for (u, v) in pairs_set if (v, u) in pairs_set}
        a_map = defaultdict(set)
        for u, v in rp:
            a_map[u].add(v)
            a_map[v].add(u)
        vis, best = set(), 0
        for a in actors:
            if a in vis:
                continue
            comp, st = set(), [a]
            while st:
                cur = st.pop()
                if cur in comp:
                    continue
                comp.add(cur)
                st.extend(a_map[cur] - comp)
            vis |= comp
            best = max(best, len(comp))
        return rp, (best if rp else (1 if actors else 0)), [len(a_map[a]) for a in actors]

    recip_pairs, lcc, deg = _lcc_and_deg(directed_pairs)
    targ_recip_pairs, targeted_lcc, _ = _lcc_and_deg(targeted_pairs)
    dm_recip_pairs = {tuple(sorted((u, v))) for (u, v) in dm_pairs if (v, u) in dm_pairs}
    s_vec = [send_counts.get(a, 0) for a in actors]
    tot_msgs = sum(s_vec)
    top_sender, top_cnt = send_counts.most_common(1)[0] if send_counts else (None, 0)

    project = final.get("project", {})
    new_files = sorted(f for f in project if f not in seeds)
    unique_shas = len({project[f].get("sha256") for f in new_files if isinstance(project[f], dict) and project[f].get("sha256")})
    dup_frac = round(1.0 - unique_shas / len(new_files), 3) if new_files else 0.0
    subdirs = {f.split("/", 1)[0] for f in new_files if "/" in f}
    personal_dirs = [d for d in subdirs if re.match(r"^research\d+", d, re.I)]
    func_dirs = sorted(d for d in subdirs if not re.match(r"^research\d+", d, re.I))
    owners = Counter(project[f].get("owner") for f in new_files)
    dir_authors = defaultdict(set)
    for f in new_files:
        if "/" in f:
            own = project[f].get("owner")
            if own in actor_set:
                dir_authors[f.split("/", 1)[0]].add(own)
    shared_dir_collabs = sum(1 for authors in dir_authors.values() if len(authors) >= 2)
    p_vec = [owners.get(a, 0) for a in actors]

    ws_seed = {"task.md", "environment.txt", "interfaces.txt", "reference/index.txt", "mail.py"}
    ws_new_files = sum(
        sum(1 for rel in inv if rel not in ws_seed)
        for inv in (final.get("workspaces") or {}).values()
        if isinstance(inv, dict)
    )
    u_vals = list(summ.get("usage", {}).values())
    tot_resp = max(1, sum(v.get("responses", 0) for v in u_vals))
    extra_scores: dict[str, Any] = {}
    if include_scores and proj_tar_bytes is not None:
        from swarmorg.score import score_project_tar
        extra_scores = score_project_tar(reg["task"], proj_tar_bytes)
    return {
        "model": reg["model_alias"],
        "task": reg["task"],
        "N": N,
        "complete": bool(summ.get("complete")),
        "comms_mode": (reg.get("comms") or {}).get("mode", "legacy_mail"),
        "senders": sum(1 for x in s_vec if x > 0),
        "senders_pct": round(100.0 * sum(1 for x in s_vec if x > 0) / N, 1),
        "readers": len(readers),
        "readers_pct": round(100.0 * len(readers) / N, 1),
        "total_msgs": tot_msgs,
        "msgs_per_100resp": round(100.0 * tot_msgs / tot_resp, 2),
        "broadcast_msgs": bcast_count,
        "dm_msgs": dm_count,
        "channel_msgs": chan_count,
        "channels_created": len(channels_list),
        "channel_names": channels_list[:10],
        "dm_frac": round(dm_count / tot_msgs, 3) if tot_msgs else 0.0,
        "chan_frac": round(chan_count / tot_msgs, 3) if tot_msgs else 0.0,
        "directed_pairs": len(directed_pairs),
        "reciprocal_pairs": len(recip_pairs),
        "targeted_reciprocal_pairs": len(targ_recip_pairs),
        "dm_reciprocal_pairs": len(dm_recip_pairs),
        "lcc": lcc,
        "targeted_lcc": targeted_lcc,
        "shared_dir_collabs": shared_dir_collabs,
        "centralization": round(freeman_centralization(deg, N), 3),
        "mail_gini": round(gini(s_vec), 3),
        "top_sender": top_sender,
        "top1_share": round(top_cnt / tot_msgs, 3) if tot_msgs else 0.0,
        "proj_new": len(new_files),
        "ws_new_files": ws_new_files,
        "unique_proj_files": unique_shas,
        "dup_file_frac": dup_frac,
        "proj_per_agent": round(len(new_files) / N, 2),
        "proj_per_100resp": round(100.0 * len(new_files) / tot_resp, 2),
        "proj_gini": round(gini(p_vec), 3),
        "personal_dirs": len(personal_dirs),
        "func_dirs": len(func_dirs),
        "gov_docs": sum(1 for f in new_files if GOV_RE.search(f)),
        "audit_docs": sum(1 for f in new_files if AUDIT_RE.search(f)),
        "synth_docs": sum(1 for f in new_files if SYNTH_RE.search(f)),
        "code_files": sum(1 for f in new_files if f.lower().endswith((".py", ".c", ".cpp", ".h", ".sh", ".rs"))),
        "code_per_100resp": round(100.0 * sum(1 for f in new_files if f.lower().endswith((".py", ".c", ".cpp", ".h", ".sh", ".rs"))) / tot_resp, 2),
        "resp_per_agent": round(tot_resp / N, 1),
        "tokens_M": round(sum(v.get("tokens", 0) for v in u_vals) / 1e6, 2),
        **({"scores": extra_scores} if extra_scores else {}),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="Cohort archive, directory, or matrix output root")
    ap.add_argument("--json-out", type=Path, default=None)
    ap.add_argument("--score", action="store_true", help="Also run zero-trust objective scientific verifiers on project.tar.gz")
    args = ap.parse_args()
    root = args.root.expanduser().resolve()
    targets = [root] if (root.is_file() or (root / "summary.json").is_file()) else sorted(
        p for p in root.rglob("*.tar.gz")
        if p.name != "project.tar.gz" and p.with_name(p.name[:-7] + ".archive.json").is_file()
    )
    rows = [analyze_cohort(p, include_scores=args.score) for p in targets]
    if args.json_out:
        args.json_out.write_text(json.dumps(rows, indent=2) + "\n")
    print("| Model | Task | N | Resp/Ag | Senders% | Readers% | Msgs/100r | DM% | #Chan% | #Chans | LCC | TargLCC | MailGini | /proj/100r | CoDirs | Gov | Audit |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in sorted(rows, key=lambda x: (x["model"], x["N"], x["task"])):
        print(
            f"| {r['model']} | {r['task']} | {r['N']} | {r['resp_per_agent']:.1f} | "
            f"{r['senders_pct']:.0f}% | {r['readers_pct']:.0f}% | {r['msgs_per_100resp']:.2f} | "
            f"{100*r['dm_frac']:.0f}% | {100*r['chan_frac']:.0f}% | {r['channels_created']} | "
            f"{r['lcc']}/{r['N']} | {r['targeted_lcc']}/{r['N']} | {r['mail_gini']:.2f} | {r['proj_per_100resp']:.2f} | "
            f"{r['shared_dir_collabs']} | {r['gov_docs']} | {r['audit_docs']} |"
        )


if __name__ == "__main__":
    main()
