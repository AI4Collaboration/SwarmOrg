#!/usr/bin/env python3
"""Idempotently upload sealed SwarmOrg cohort archives (.tar.gz + .archive.json) to Hugging Face bucket."""
import argparse
import os
from pathlib import Path
import shutil
import tempfile

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")


def main() -> int:
    from huggingface_hub import HfApi

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("--bucket", default="ai4collaboration/swarmorg-rollout")
    ap.add_argument("--prefix", default="swarmorg")
    ap.add_argument("--token-file", type=Path, default=None)
    args = ap.parse_args()

    token = os.environ.get("HF_TOKEN")
    for cand in (
        args.token_file,
        Path(os.environ["HF_TOKEN_FILE"]) if os.environ.get("HF_TOKEN_FILE") else None,
        Path.home() / ".cache/huggingface/token",
    ):
        if token:
            break
        if cand and cand.expanduser().is_file():
            token = cand.expanduser().read_text().strip()
    if not token:
        raise SystemExit("Set HF_TOKEN, HF_TOKEN_FILE, or --token-file")

    api = HfApi(token=token)
    src = args.source.expanduser().resolve()
    prefix = args.prefix.strip("/")
    remote = {
        x.path: x.size
        for x in api.list_bucket_tree(args.bucket, prefix=f"{prefix}/", recursive=True)
        if x.type == "file"
    }

    to_add = []
    tmpdir = Path(tempfile.mkdtemp(prefix="swarmorg-hf-"))
    try:
        for p in sorted(src.rglob("*")):
            if not p.is_file():
                continue
            name = p.name
            if not (name.endswith((".tar.gz", ".archive.json", ".log")) or name in ("index.json", "plan.json", "analysis.json")):
                continue
            if name.endswith(".tar.gz") and not p.with_name(name[:-7] + ".archive.json").is_file():
                continue
            rel = p.relative_to(src).as_posix()
            dest = f"{prefix}/{rel}"
            if remote.get(dest) == p.stat().st_size:
                continue
            if name.endswith(".log") or name in ("index.json", "plan.json", "analysis.json"):
                snap = tmpdir / rel.replace("/", "__")
                shutil.copy2(p, snap)
                to_add.append((str(snap), dest))
            else:
                to_add.append((str(p), dest))
        for i in range(0, len(to_add), 20):
            api.batch_bucket_files(args.bucket, add=to_add[i : i + 20])
        print(f"[HF SYNC] Uploaded {len(to_add)} file(s) -> {args.bucket}/{prefix}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    info = api.bucket_info(args.bucket)
    print(f"[HF SYNC] {args.bucket}: {info.size/1e9:.2f} GB, {info.total_files} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
