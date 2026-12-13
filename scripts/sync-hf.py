#!/usr/bin/env python3
"""Idempotently upload sealed SwarmOrg cohort archives (.tar.gz + .archive.json) to Hugging Face bucket."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")


def plan_uploads(src, prefix, remote, tmpdir, hash_files, *, include_logs=False):
    """Validate the full plan before uploading. Publish manifests after their archives."""
    groups = [[], [], []]  # archives, manifests, mutable snapshots
    existing = []

    def add(path, group):
        rel = path.relative_to(src)
        dest = f"{prefix}/{rel.as_posix()}" if prefix else rel.as_posix()
        if group == 2:
            snap = tmpdir / rel
            snap.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, snap)
            path = snap
        if dest in remote:
            existing.append((path, dest, group))
        else:
            groups[group].append((path, dest))

    for path in sorted(src.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.endswith(".archive.json"):
            arc = path.with_name(path.name.removesuffix(".archive.json") + ".tar.gz")
            if arc.is_symlink() or not arc.is_file():
                raise ValueError(f"Missing regular archive for {path}")
            meta = json.loads(path.read_bytes())
            with arc.open("rb") as fh:
                if (meta["archive"] != arc.name or meta["archive_bytes"] != arc.stat().st_size
                        or meta["archive_sha256"] != hashlib.file_digest(fh, "sha256").hexdigest()):
                    raise ValueError(f"Archive checksum mismatch: {arc}")
            add(arc, 0)
            add(path, 1)
        elif path.name in ("index.json", "plan.json", "analysis.json") or (include_logs and path.suffix == ".log"):
            add(path, 2)

    # Equal size alone misses updated indexes and cannot establish archive identity.
    if existing:
        hashes = hash_files([str(p) for p, _, _ in existing])
        for (path, dest, group), info in zip(existing, hashes, strict=True):
            if info.hash == remote[dest].xet_hash:
                continue
            if group != 2:
                raise ValueError(f"Refusing to overwrite different sealed evidence: {dest}")
            groups[group].append((path, dest))
    return groups


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", type=Path)
    ap.add_argument("--bucket", default="ai4collaboration/swarmorg-rollout")
    ap.add_argument("--prefix", default="swarmorg")
    ap.add_argument("--token-file", type=Path, default=None)
    ap.add_argument("--include-logs", action="store_true", help="Include reviewed .log files")
    ap.add_argument("--dry-run", action="store_true", help="Compare against the bucket without uploading")
    args = ap.parse_args()
    src = args.source.expanduser().resolve()
    if not src.is_dir():
        ap.error(f"Missing run directory: {src}")

    from hf_xet import hash_files
    from huggingface_hub import HfApi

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
    prefix = args.prefix.strip("/")
    remote = {
        x.path: x
        for x in api.list_bucket_tree(args.bucket, prefix=f"{prefix}/" if prefix else None, recursive=True)
        if x.type == "file"
    }

    with tempfile.TemporaryDirectory(prefix="swarmorg-hf-") as tmp:
        groups = plan_uploads(src, prefix, remote, Path(tmp), hash_files, include_logs=args.include_logs)
        if args.dry_run:
            print(f"[HF SYNC] Would upload {sum(map(len, groups))} file(s) -> {args.bucket}/{prefix}")
            return 0
        for group in groups:
            for i in range(0, len(group), 20):
                api.batch_bucket_files(args.bucket, add=group[i : i + 20])
        print(f"[HF SYNC] Uploaded {sum(map(len, groups))} file(s) -> {args.bucket}/{prefix}")
    info = api.bucket_info(args.bucket)
    print(f"[HF SYNC] {args.bucket}: {info.size/1e9:.2f} GB, {info.total_files} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
