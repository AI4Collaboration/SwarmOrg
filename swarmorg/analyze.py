"""Sub-second emergent-organization analyzer for SwarmOrg archives (causal receipts + governance + Brooks's Law)."""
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


def analyze_cohort(path: Path) -> dict[str, Any]:
    """Analyze either an unpacked cohort dir or a .tar.gz archive in <1s."""
    if path.is_dir():
        reg = json.loads((path / "registration.json").read_text())
        summ = json.loads((path / "summary.json").read_text())
        final = json.loads(gzip.decompress((path / "final_state.json.gz").read_bytes()).decode("utf-8"))
    else:
        reg = summ = final = None
        with tarfile.open(path, "r|gz") as tf:
            for mem in tf:
                name = mem.name.lstrip("./")
                if name == "registration.json":
                    reg = json.loads(tf.extractfile(mem).read())
                elif name == "summary.json":
                    summ = json.loads(tf.extractfile(mem).read())
                elif name == "final_state.json.gz":
                    final = json.loads(gzip.decompress(tf.extractfile(mem).read()).decode("utf-8"))
    assert reg and summ and final is not None
    N = int(reg["population"])
    actors = sorted(summ.get("usage", {}).keys())
    seeds = set(reg.get("initial_project_sha256", {}).keys())

    # 1. Exact causal mail topology from messages + .receipts
    messages = final.get("messages", [])
    receipts = final.get("receipts", {})
    send_counts = Counter()
    bcast_count = 0
    dm_count = 0
    directed_pairs: set[tuple[str, str]] = set()
    dm_pairs: set[tuple[str, str]] = set()
    readers = set()

    for m in messages:
        snd = m.get("sender")
        rec = m.get("recipient")
        if snd:
            send_counts[snd] += 1
            if rec == "all":
                bcast_count += 1
            else:
                dm_count += 1
                if rec in actors and rec != snd:
                    dm_pairs.add((snd, rec))

    for reader, evs in receipts.items():
        for ev in evs:
            if ev.get("op") == "inbox":
                readers.add(reader)
                for m in ev.get("messages", []):
                    snd = m.get("sender")
                    if snd and snd != reader and snd in actors:
                        directed_pairs.add((snd, reader))

    recip_pairs = {tuple(sorted((u, v))) for (u, v) in directed_pairs if (v, u) in directed_pairs}
    adj = defaultdict(set)
    for u, v in recip_pairs:
        adj[u].add(v); adj[v].add(u)
    visited, lcc = set(), 0
    for a in actors:
        if a in visited:
            continue
        comp, stack = set(), [a]
        while stack:
            cur = stack.pop()
            if cur in comp:
                continue
            comp.add(cur)
            stack.extend(adj[cur] - comp)
        visited |= comp
        lcc = max(lcc, len(comp))
    deg = [len(adj[a]) for a in actors]
    s_vec = [send_counts.get(a, 0) for a in actors]
    tot_msgs = sum(s_vec)
    top_sender, top_cnt = send_counts.most_common(1)[0] if send_counts else (None, 0)

    # 2. Shared /project governance & output taxonomy
    project = final.get("project", {})
    new_files = sorted(f for f in project if f not in seeds)
    subdirs = {f.split("/", 1)[0] for f in new_files if "/" in f}
    personal_dirs = [d for d in subdirs if re.match(r"^research\d+", d, re.I)]
    func_dirs = sorted(d for d in subdirs if not re.match(r"^research\d+", d, re.I))
    owners = Counter(project[f].get("owner") for f in new_files)
    p_vec = [owners.get(a, 0) for a in actors]

    u_vals = list(summ.get("usage", {}).values())
    return {
        "model": reg["model_alias"],
        "task": reg["task"],
        "N": N,
        "complete": bool(summ.get("complete")),
        "senders": sum(1 for x in s_vec if x > 0),
        "readers": len(readers),
        "total_msgs": tot_msgs,
        "broadcast_msgs": bcast_count,
        "dm_msgs": dm_count,
        "dm_frac": round(dm_count / tot_msgs, 3) if tot_msgs else 0.0,
        "directed_pairs": len(directed_pairs),
        "reciprocal_pairs": len(recip_pairs),
        "lcc": lcc if recip_pairs else (1 if actors else 0),
        "centralization": round(freeman_centralization(deg, N), 3),
        "mail_gini": round(gini(s_vec), 3),
        "top_sender": top_sender,
        "top1_share": round(top_cnt / tot_msgs, 3) if tot_msgs else 0.0,
        "proj_new": len(new_files),
        "proj_per_agent": round(len(new_files) / N, 2),
        "proj_gini": round(gini(p_vec), 3),
        "personal_dirs": len(personal_dirs),
        "func_dirs": len(func_dirs),
        "gov_docs": sum(1 for f in new_files if GOV_RE.search(f)),
        "audit_docs": sum(1 for f in new_files if AUDIT_RE.search(f)),
        "synth_docs": sum(1 for f in new_files if SYNTH_RE.search(f)),
        "code_files": sum(1 for f in new_files if f.lower().endswith((".py", ".c", ".cpp", ".h", ".sh", ".rs"))),
        "resp_per_agent": round(sum(v.get("responses", 0) for v in u_vals) / N, 1),
        "tokens_M": round(sum(v.get("tokens", 0) for v in u_vals) / 1e6, 2),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="Cohort archive, directory, or matrix output root")
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args()
    root = args.root.expanduser().resolve()
    targets = [root] if (root.is_file() or (root / "summary.json").is_file()) else sorted(root.rglob("*.tar.gz"))
    rows = [analyze_cohort(p) for p in targets]
    if args.json_out:
        args.json_out.write_text(json.dumps(rows, indent=2) + "\n")
    print("| Model | Task | N | Senders | Readers | Msgs | DM% | LCC | Cent | MailGini | /proj | /proj/Ag | Gov | Audit | Synth | Code |")
    print("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in sorted(rows, key=lambda x: (x["N"], x["model"], x["task"])):
        print(
            f"| {r['model']} | {r['task']} | {r['N']} | {r['senders']}/{r['N']} | {r['readers']}/{r['N']} | "
            f"{r['total_msgs']} | {100*r['dm_frac']:.0f}% | {r['lcc']}/{r['N']} | {r['centralization']:.3f} | "
            f"{r['mail_gini']:.2f} | {r['proj_new']} | {r['proj_per_agent']:.2f} | "
            f"{r['gov_docs']} | {r['audit_docs']} | {r['synth_docs']} | {r['code_files']} |"
        )


if __name__ == "__main__":
    main()
