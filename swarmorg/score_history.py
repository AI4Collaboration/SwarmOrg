"""Durable operator-only results for each selected version in a sealed portfolio."""
import hashlib
import json
import os
from pathlib import Path
import tarfile
import tempfile

from swarmorg import evidence, portfolio
from swarmorg.progress import JOURNAL, score_progress
from swarmorg.scoring import checked_verdict, unique_fields

SCHEMA = "swarmorg-score-history-v1"


def checksum(value):
    data = json.dumps(value, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def read(path):
    row = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
    if not isinstance(row, dict) or row.pop("checksum", None) != checksum(row):
        raise ValueError(f"Damaged score history at {path}")
    return row


def store(path, row):
    """Publish a complete receipt once. Identical concurrent writes are harmless."""
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        source = Path(tmp) / "receipt"
        evidence.write_json(source, dict(row, checksum=checksum(row)))
        try:
            os.link(source, path)
        except FileExistsError:
            if path.is_symlink() or read(path) != row:
                raise ValueError(f"Conflicting score history at {path}") from None


class History:
    """Cache individual grades immediately, even before a long replay has finished."""
    def __init__(self, root, digest, evaluator, complete):
        self.evaluator = evaluator
        self.image_id = evaluator.image_id
        self.manifest_sha256 = evaluator.manifest_sha256
        self.edition = evaluator.edition
        basis = dict(schema=SCHEMA, archive_sha256=digest, complete=complete,
                     image=self.image_id, worker_sha256=evaluator.worker_sha256,
                     public_sha256=evaluator.public_sha256, benchmark_manifest_sha256=self.manifest_sha256,
                     benchmark_edition=self.edition, normalization=portfolio.NORMALIZATION,
                     baselines_sha256=evidence.file_sha256(Path(__file__).with_name("baselines.json")),
                     scorer={f: evidence.file_sha256(Path(__file__).with_name(f))
                             for f in ("portfolio.py", "increments.py", "scoring.py")})
        self.key = checksum(basis)
        self.path = Path(root) / digest / self.key
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.resolve() != Path(root).resolve() / digest / self.key:
            raise ValueError("Redirected score archive")
        store(self.path / "basis.json", basis)

    def evaluate(self, task, split, code, *, digest):
        if split != "private" or hashlib.sha256(code.encode()).hexdigest() != digest:
            raise ValueError("Inconsistent score history input")
        identity = dict(basis=self.key, project=task, split=split, candidate_sha256=digest)
        path = self.path / f"grade-{checksum(identity)}.json"
        if path.exists():
            receipt = read(path)
            grade = receipt.pop("verdict")
            if receipt != identity or path.is_symlink():
                raise ValueError("Inconsistent score history provenance")
        else:
            grade = checked_verdict(self.evaluator.evaluate(task, split, code, digest=digest))
            store(path, dict(identity, verdict=grade))
        return checked_verdict(grade)

    def record(self, item, public, target, quality):
        # Keep failures distinct from pending evaluations and unsubmitted projects.
        store(self.path / f"record-{item['job_id']}.json",
              dict(basis=self.key, record=item, public_verdict=public,
                   final_target=target, final_quality=str(quality) if quality is not None else None))

    def finish(self, progress):
        ids = [r["job_id"] for r in progress["best_so_far"]]
        store(self.path / "index.json", dict(basis=self.key, jobs=ids, normalization=progress["normalization"],
                                             team_score=progress["team_score"]))
        return dict(schema=SCHEMA, basis=self.key, records=len(ids))


def rescore(path, report, evaluator, root):
    """Only run after the original seal, selection, registration and sandbox have been checked."""
    public = report["progress"]
    digest = report["archive_sha256"]
    if evidence.verified_archive_digest(path) != digest:
        raise ValueError("Changed scoring source")
    history = History(root, digest, evaluator, report["complete"])
    with tarfile.open(path) as arc:
        scored = score_progress(arc.extractfile(JOURNAL), evaluator=history, history=history)
    if (scored["portfolio"] != public["portfolio"]
            or [r["job_id"] for r in scored["best_so_far"]] != [r["job_id"] for r in public["best_so_far"]]):
        raise ValueError("Changed public selection")
    if "feedback" in public:
        scored["feedback"] = public["feedback"]
    scored["history"] = history.finish(scored)
    return dict(report, progress=scored)
