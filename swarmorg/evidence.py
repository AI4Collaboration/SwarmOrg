"""Sealing, verification and recovery of immutable attempts, including external scratch."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Any

from swarmorg.identity import ModelIdentityError, check_model_report, model_report
from swarmorg.progress import JOURNAL, PROTOCOL, checked_outcome
from swarmorg.timeline import CLOCK, TIMELINE


_PACKAGE_DIR = Path(__file__).parent
_PACKAGE_SHA256: dict[tuple[str, int, int, int], str] = {}


def json_digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_sha256(p: Path) -> str:
    if p.parent == _PACKAGE_DIR:
        st = p.stat()
        key = (p.name, st.st_ino, st.st_size, st.st_mtime_ns)
        cached = _PACKAGE_SHA256.get(key)
        if cached is not None:
            return cached
        with p.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        _PACKAGE_SHA256[key] = digest
        return digest
    with p.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def write_json(path: Path, data: Any):
    """Publish a complete document or leave the previous file untouched."""
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp",
                                         mode="w", encoding="utf-8", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            # A heartbeat can contain hundreds of receipts. Avoid the slower
            # indented encoder on the scheduling loop.
            if path.name == "index.json":
                stream.write(json.dumps(data, separators=(",", ":")))
            else:
                json.dump(data, stream, indent=2)
            stream.write("\n")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def require_complete_source(folder: Path, summary: dict, expected_model: dict | None = None):
    """A completion flag on its own is not a recoverable experiment."""
    outcome = checked_outcome(summary)
    if outcome.get("reason") == "all_participants_limited":
        raise ValueError(f"All participants were limited in {folder}; preserve it and use a fresh --out")
    stops = outcome.get("finished")
    if (outcome.get("complete") is not True or not stops or len(stops) != outcome.get("population")
            or set(stops) != set(outcome.get("usage", {}))):
        raise ValueError(f"Incomplete participant evidence in {folder}; restore before resuming")
    required = ["registration.json", JOURNAL, TIMELINE, "comms.json.gz", "final_state.json.gz", "project.tar.gz"]
    required.extend(f"transcripts/{actor}.json.gz" for actor in stops)
    for name in required:
        path = folder / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError(f"Missing evidence for completed attempt: {path}; restore before resuming")
    if "transcript_files" in summary:
        for actor in stops:
            path = folder / "transcripts" / f"{actor}.json.gz"
            if path.stat().st_size != summary["transcript_files"].get(actor, {}).get("bytes"):
                raise ValueError(f"Transcript size mismatch: {path}")
    registration = json.loads((folder / "registration.json").read_bytes())
    if (registration.get("clock") != CLOCK or not summary.get("timeline_events")
            or "project_open_count" not in summary.get("final", {})
            or set(summary.get("exit_details", {})) != set(stops)):
        raise ValueError(f"Missing timeline evidence for completed attempt: {folder}; restore before resuming")
    check_model_report(model_report(registration, outcome), expected_model)


def archive_cohort(src: Path, dest: Path, *, archive_name: str | None = None, hash_workers: int = 16,
                   remove_source: bool = True, require_complete: bool = False) -> dict[str, Any]:
    src, dest = src.resolve(), dest.resolve()
    if dest.is_relative_to(src):
        raise ValueError("Archive destination must be outside the source directory")
    dest.mkdir(parents=True, exist_ok=True)
    stem = archive_name or src.name
    arc, man = dest / f"{stem}.tar.gz", dest / f"{stem}.archive.json"
    if arc.exists() or man.exists():
        raise FileExistsError(f"Refusing to replace archive or manifest for {stem}")
    if require_complete:
        # Automatic seals must have a complete export, including after a scratch remount.
        summary = json.loads((src / "summary.json").read_bytes())
        require_complete_source(src, summary)
    # Pack small metadata members first so streaming analyzers can stop before large project/transcript payloads.
    head = ("registration.json", "summary.json", "final_state.json.gz", "comms.json.gz", JOURNAL, TIMELINE)
    rank = {name: i for i, name in enumerate(head)}
    files = {p.relative_to(src).as_posix(): p for p in src.rglob("*") if p.is_file() and not p.is_symlink()}
    ordered = sorted(files, key=lambda name: (rank.get(name, len(head)), name))
    with ThreadPoolExecutor(max_workers=max(1, min(hash_workers, len(files)))) as pool:
        inv = dict(zip(ordered, pool.map(file_sha256, (files[name] for name in ordered)), strict=True))
    if require_complete:
        for actor, receipt in summary.get("transcript_files", {}).items():
            if inv.get(f"transcripts/{actor}.json.gz") != receipt["sha256"]:
                raise ValueError(f"Transcript checksum mismatch: {src.name}/{actor}")
    # A previous compressor may have left a partial file. Never truncate it.
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f".{stem}.tar.gz.", suffix=".partial", delete=False) as f:
        tmp = Path(f.name)
    # BSD tar interprets GNU -I differently and can silently create a plain tar.
    if sys.platform == "linux" and ordered and (comp := (shutil.which("pigz") or shutil.which("gzip"))):
        listing = b"\0".join(name.encode("utf-8") for name in ordered)
        subprocess.run(["tar", "-C", str(src), "-I", f"{comp} -1", "-cf", str(tmp), "--null", "-T", "-"],
                       input=listing, check=True)
    else:
        with tarfile.open(tmp, "w:gz", compresslevel=1) as tf:
            for name in ordered:
                tf.add(files[name], arcname=name)
    manifest = {"schema": "swarmorg-archive-v1", "archive": arc.name, "archive_bytes": tmp.stat().st_size,
                "archive_sha256": file_sha256(tmp), "files": inv}
    if "registration.json" in inv:
        registration = json.loads((src / "registration.json").read_bytes())
        manifest["protocol"] = registration.get("schema")
        manifest["matrix_sha256"] = registration.get("matrix_sha256")
        if image_id := (registration.get("sandbox") or {}).get("image_id"):
            manifest["sandbox_image_id"] = image_id
        if manifest["protocol"] == PROTOCOL and "summary.json" in inv:
            summary = checked_outcome(json.loads((src / "summary.json").read_bytes()))
            manifest["cohort_complete"] = summary.get("complete") is True
            manifest["model_report"] = model_report(registration, summary)
    # Write both files before publishing either, and roll back the archive link
    # if publishing the manifest fails (e.g. ENOSPC).
    with tempfile.NamedTemporaryFile(dir=dest, prefix=f".{stem}.archive.", suffix=".tmp", delete=False) as f:
        f.write(json.dumps(manifest, indent=2).encode() + b"\n")
        f.flush()
        os.fsync(f.fileno())
        man_tmp = Path(f.name)
    os.link(tmp, arc)
    try:
        os.link(man_tmp, man)
    except OSError:
        arc.unlink(missing_ok=True)
        raise
    tmp.unlink()
    man_tmp.unlink()
    if remove_source:
        shutil.rmtree(src, ignore_errors=True)
    return manifest


def verified_archive_digest(archive: Path, *, require_complete: bool = False,
                            expected_model: dict | None = None) -> str:
    """Bind scores and resumptions to the bytes named by the seal, not just the filename."""
    manifest = archive.with_name(archive.name.removesuffix(".tar.gz") + ".archive.json")
    meta = json.loads(manifest.read_bytes())
    if meta.get("archive") != archive.name or meta.get("archive_bytes") != archive.stat().st_size:
        raise ValueError(f"Archive checksum mismatch: {archive}")
    digest = file_sha256(archive)
    if meta.get("archive_sha256") != digest:
        raise ValueError(f"Archive checksum mismatch: {archive}")
    if require_complete:
        if meta.get("cohort_complete") is not True:
            raise ValueError(f"Archive has no completed cohort: {archive}; preserve it and use a fresh --out")
        if expected_model is not None or meta.get("protocol") == PROTOCOL:
            try:
                check_model_report(meta.get("model_report"), expected_model)
            except ModelIdentityError as exc:
                raise ModelIdentityError(f"Cannot verify model in {archive}: {exc}") from exc
        if expected_model is not None and TIMELINE not in meta.get("files", {}):
            raise ValueError(f"Missing timeline evidence in {archive}; preserve it and use a fresh --out")
    return digest


def archive_targets(root: Path) -> list[Path]:
    """Keep orphan manifests as evidence, not as a second result after resealing."""
    targets, recovered, missing = [], set(), {}
    for manifest in sorted(root.rglob("*.archive.json")):
        stem = manifest.name.removesuffix(".archive.json")
        cohort = (manifest.parent, re.sub(r"-attempt-\d+$", "", stem))
        arc = manifest.with_name(stem + ".tar.gz")
        if arc.is_file():
            if cohort in recovered:
                raise ValueError(f"Multiple sealed attempts for {cohort[1]}; analyze them separately")
            targets.append(arc)
            recovered.add(cohort)
        else:
            missing[cohort] = arc
    for cohort, arc in missing.items():
        if cohort not in recovered:
            raise ValueError(f"Missing archive: {arc}; restore it or reseal the completed source")
    return targets


def scratch_root(root: Path, cfg: dict) -> Path:
    scratch = cfg["archiving"].get("scratch_dir")
    if scratch and cfg["archiving"]["enabled"]:
        # Separate independent runs even when TMPDIR is shared.
        scope = hashlib.sha256(str(root).encode()).hexdigest()[:16]
        return Path(scratch).expanduser().resolve() / scope
    return root


def attempt_paths(root: Path, cfg: dict, row: dict) -> tuple[Path, Path]:
    rel = Path(row["alias"]) / f"n{row['population']}"
    return root / rel, scratch_root(root, cfg) / rel


_ATTEMPT = re.compile(
    r"\.?((.+-n\d+-[a-f0-9]{12}(?:-r\d+)?)(?:-attempt-\d+)?)"
    r"(?:\.tar\.gz(?:\.(?:\w+\.)?partial)?|\.archive\.(?:json|(?:\w+\.)?tmp))?"
)


_SCRATCH_LEDGER = ".swarmorg-scratch.json"
DEADLINES = frozenset({"idle_timeout", "time_limit"})


def report_path(path: Path) -> Path:
    """Only aggregate reports may be replaced, never run evidence or receipts."""
    path = path.expanduser()
    target = path.resolve()
    if (path.is_symlink() or target.name in {"index.json", "plan.json", "registration.json", JOURNAL, TIMELINE, _SCRATCH_LEDGER}
            or target.name.endswith((".archive.json", ".gz", ".partial", ".tmp"))
            or re.fullmatch(r"[0-9a-f]{64}-[0-9a-f]{64}\.json", target.name)
            or any(parent.name == "invocations" or _ATTEMPT.fullmatch(parent.name)
                   or (parent / "registration.json").is_file()
                   or ((parent / "basis.json").is_file() and re.fullmatch(r"[0-9a-f]{64}", parent.name))
                   for parent in target.parents)):
        raise ValueError(f"Refusing to overwrite evidence: {path}; choose a separate report path")
    return target


def validate_report(rows: list[dict]) -> None:
    """Do not pool different conditions or count a copied successful cell twice."""
    if not any(row["protocol"] == PROTOCOL for row in rows):
        return
    pilot_flags = {isinstance(r.get("size_cell"), dict) for r in rows}
    if len(pilot_flags) > 1:
        raise ValueError("Mixed experiment fingerprints or sandbox images; analyze each root separately")
    is_pilot = True in pilot_flags
    if is_pilot:
        conditions = {(r["protocol"], r.get("sandbox_image_id"), r["size_cell"].get("phase")) for r in rows}
        if len(conditions) > 1:
            raise ValueError("Mixed experiment fingerprints or sandbox images; analyze each root separately")
        by_bundle: dict[Any, set] = defaultdict(set)
        for row in rows:
            if row.get("task") == "portfolio" and (p := row.get("progress")):
                by_bundle[row["size_cell"].get("bundle")].add((
                    p.get("benchmark_edition"), p.get("benchmark_manifest_sha256"),
                    json.dumps(p.get("normalization"), sort_keys=True),
                ))
        if any(len(v) > 1 for v in by_bundle.values()):
            raise ValueError("Mixed portfolio reference scales or benchmark splits")
        seen = set()
        for row in rows:
            if not row["complete"]:
                continue
            cid = row["size_cell"].get("id")
            if cid in seen:
                raise ValueError(f"Duplicate completed cell {cid}; analyze the attempts separately")
            seen.add(cid)
        return

    conditions = {(r["protocol"], r.get("matrix_sha256"), r.get("sandbox_image_id")) for r in rows}
    if len(conditions) > 1:
        raise ValueError("Mixed experiment fingerprints or sandbox images; analyze each root separately")
    bases = {
        (p.get("benchmark_edition"), p.get("benchmark_manifest_sha256"),
         json.dumps(p.get("normalization"), sort_keys=True))
        for row in rows if row.get("task") == "portfolio" and (p := row.get("progress"))
    }
    if len(bases) > 1:
        raise ValueError("Mixed portfolio reference scales or benchmark splits")
    seen = set()
    for row in rows:
        if not row["complete"]:
            continue
        cell = row["model"], row["task"], row["N"], row["repeat"]
        if cell in seen:
            raise ValueError(f"Duplicate completed cell {cell}; analyze the attempts separately")
        seen.add(cell)


class RunHistory:
    """Receipts survive scratch loss and later invocations on other subsets."""

    def __init__(self, root: Path):
        ledger = root / _SCRATCH_LEDGER
        found = json.loads(ledger.read_bytes()) if ledger.is_file() else []
        self.completed = {}
        self.deadlines = {}
        self.started = defaultdict(set)
        indexes = [root / "index.json", *(root / "invocations").glob("*.json")]
        seen_index = False
        for path in indexes:
            if not path.is_file():
                continue
            seen_index = True
            index = json.loads(path.read_bytes())
            found.extend(index.get("scratch_roots") or ())
            runs = index.get("runs", [])
            for entry in (*runs, *index.get("in_progress", {}).values(), *index.get("retry_history", [])):
                status = entry["status"]
                cid = entry["cohort_id"]
                if status in DEADLINES or (entry.get("summary") or {}).get("reason") in DEADLINES:
                    self.deadlines[cid] = entry.get("path") or status
                if status in ("archived", "skipped_archived", "complete", "pending_archive", "archive_error"):
                    self.completed[cid] = entry.get("path") or status
                elif status in ("running", "retry_wait"):
                    self.started[cid].add(Path(entry["path"]).name)
        self.scratch = [Path(p) for p in dict.fromkeys(found) if isinstance(p, str) and p]
        self.unknown = (not seen_index) and any(
            not p.is_dir() or not any(p.iterdir()) for p in self.scratch
        )

    def check_pending(self, cid: str, folders: list[Path]):
        if cid in self.deadlines:
            raise ValueError(f"Missing timeout evidence for {cid}: {self.deadlines[cid]}. "
                             "Restore the recorded summary before resuming")
        # Only a verified pair or a complete source can discharge a completion
        # receipt. An empty remount is just as inconclusive as a missing disk.
        if cid in self.completed:
            raise ValueError(f"Missing archive or missing unarchived cohort {cid}: {self.completed[cid]}. "
                             "Restore the recorded evidence before resuming")
        for stem in self.started.get(cid, ()):
            if not any((folder / stem / filename).is_file() for folder in folders
                       for filename in ("registration.json", "summary.json")):
                raise ValueError(f"Missing started attempt {stem}; restore its working directory before resuming")
        if self.unknown:
            raise ValueError("Recorded scratch is missing or empty after an interrupted run; restore it before resuming")


def remember_scratch_root(out_root: Path, scratch_root: Path, previous: list[Path]) -> list[str]:
    recorded = [str(p) for p in previous]
    if scratch_root != out_root and str(scratch_root) not in recorded:
        recorded.append(str(scratch_root))
        write_json(out_root / _SCRATCH_LEDGER, recorded)
    return recorded


def _check_protocol(path, matrix_digest, *, image_id: str | None = None) -> str | None:
    meta = json.loads(path.read_bytes())
    protocol = meta.get("schema") if path.name == "registration.json" else meta.get("protocol")
    if protocol != PROTOCOL or meta.get("matrix_sha256") != matrix_digest:
        raise ValueError(f"Different or unverified experiment in {path}; use a separate --out")
    recorded = (meta.get("sandbox") or {}).get("image_id") if path.name == "registration.json" else meta.get("sandbox_image_id")
    recorded = recorded if isinstance(recorded, str) and recorded else None
    if image_id and recorded and recorded != image_id:
        raise ValueError(f"Sandbox image changed in {path} ({recorded} != {image_id}); use a separate --out")
    return recorded


def inventory(roots, matrix_digest, *, image_id: str | None = None):
    """Index each run directory once, including retries and orphaned files."""
    attempts = defaultdict(set)
    seen_image = image_id
    for root in roots:
        if not root.exists():
            continue
        if (root / "index.json").is_file():
            if img := _check_protocol(root / "index.json", matrix_digest, image_id=seen_image):
                seen_image = img
        for folder, dirs, files in root.walk():
            # Analysis discovers seals recursively, even outside selected models.
            for name in files:
                if name == "registration.json" or name.endswith(".archive.json"):
                    if img := _check_protocol(folder / name, matrix_digest, image_id=seen_image):
                        seen_image = img
            if not re.fullmatch(r"n\d+", folder.name):
                continue
            for name in (*dirs, *files):
                if match := _ATTEMPT.fullmatch(name):
                    attempts[match[2]].add(folder / match[1])
    return attempts, seen_image


def resume_state(dest: Path, work: Path, cid: str, names: set[str], *,
                  expected_model: dict, search_dirs: list[Path] | None = None) -> tuple[str, Path]:
    """Recognize successful retries even after scratch cleanup. Never reuse a partial name."""
    folders = list(dict.fromkeys(search_dirs or [dest, work]))
    sealed = orphan = None
    for name in sorted(names):
        arc, man = dest / f"{name}.tar.gz", dest / f"{name}.archive.json"
        if arc.is_file() and man.is_file():
            if sealed is not None:
                raise ValueError(f"Multiple sealed attempts for {cid}; preserve both and resolve before resuming")
            sealed = arc
        elif arc.exists() or man.exists():
            orphan = arc if arc.exists() else man
    deadline = source = None
    for name in sorted(names):
        for folder in folders:
            summary = folder / name / "summary.json"
            if not summary.is_file():
                continue
            outcome = json.loads(summary.read_bytes())
            if outcome.get("complete") is True and source is None:
                source = summary.parent, outcome
            if outcome.get("reason") in DEADLINES and deadline is None:
                deadline = outcome["reason"], summary.parent
    if deadline and (sealed or source):
        raise ValueError(f"Conflicting timeout and completion for {cid}. Preserve both attempts for review")
    if sealed is not None:
        verified_archive_digest(sealed, require_complete=True, expected_model=expected_model)
        return "skipped_archived", sealed
    if source:
        require_complete_source(*source, expected_model)
        return "complete", source[0]
    if orphan is not None:
        raise ValueError(f"Unpaired archive evidence: {orphan}. Restore the missing file or complete source before resuming")
    if deadline:
        return deadline
    attempt = 1
    name = cid
    while name in names:
        attempt += 1
        name = f"{cid}-attempt-{attempt:02d}"
    return "pending", work / name


def free_archive_stem(dest: Path, cid: str, preferred: str, extra_dirs: tuple[Path, ...] = ()) -> str:
    if not (dest / f"{preferred}.tar.gz").exists() and not (dest / f"{preferred}.archive.json").exists():
        return preferred
    existing = {
        m[1] for folder in {dest, *extra_dirs} if folder.is_dir() for item in folder.iterdir()
        if (m := _ATTEMPT.fullmatch(item.name)) and m[2] == cid
    }
    attempt = 2
    while (stem := f"{cid}-attempt-{attempt:02d}") in existing or (
        (dest / f"{stem}.tar.gz").exists() or (dest / f"{stem}.archive.json").exists()
    ):
        attempt += 1
    return stem


def retry_state(root, cfg, row, scratch):
    """The root is already locked and preflighted. Other cohorts may be sealing concurrently."""
    dest, work = attempt_paths(root, cfg, row)
    rel = Path(row["alias"]) / f"n{row['population']}"
    search_dirs = list(dict.fromkeys([dest, work, *(p / rel for p in scratch if p.exists())]))
    cid = row["cohort_id"]
    names = {
        match[1] for folder in search_dirs if folder.is_dir() for item in folder.iterdir()
        if (match := _ATTEMPT.fullmatch(item.name)) and match[2] == cid
    }
    return resume_state(dest, work, cid, names, expected_model=row["model_cfg"], search_dirs=search_dirs)
