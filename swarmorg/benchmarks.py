"""Offline Docker evaluator for ADRS and ALE-Bench code candidates.

The dev and held-out splits have separate workers. Only the latter sees the
private data. Both use the same immutable image and verified dev materials.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from typing import Any

from swarmorg.eval_worker import ADRS_TASKS, ALE_TASKS, verify_assets
from swarmorg.evidence import file_sha256, write_json
from swarmorg.sandbox import resolve_docker_image
from swarmorg.scoring import checked_verdict, unique_fields


def verify_private_benchmarks(private_root: Path) -> str:
    """Verify the full held-out inventory against its recorded manifest."""
    return verify_assets(private_root.expanduser().resolve(), private=True)[0]


class BenchmarkEvaluator:
    """Batch-evaluate code candidates, keeping each split in its own sandbox."""

    def __init__(self, private_root: Path, *, image: str | None = None, cache_path: Path | None = None):
        self.private_root = private_root.expanduser().resolve()
        self.manifest_sha256, meta = verify_assets(self.private_root, private=True)
        self.public_sha256 = meta["public_manifest_sha256"]
        self.edition = meta["edition"]
        self.worker_sha256 = file_sha256(Path(__file__).with_name("eval_worker.py"))
        self.image_id = resolve_docker_image(image or os.environ.get("SWARMORG_DOCKER_IMAGE") or "swarmorg-sci:latest")
        self.cache_path = cache_path or (self.private_root / ".eval-cache.json")
        self._cache: dict[str, dict[str, Any]] = (
            json.loads(self.cache_path.read_bytes(), object_pairs_hook=unique_fields) if self.cache_path.is_file() else {}
        )
        self._dirty = False
        self._workers: dict[str, subprocess.Popen] = {}

    def __enter__(self) -> "BenchmarkEvaluator":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _ensure_worker(self, split: str) -> subprocess.Popen:
        proc = self._workers.get(split)
        if proc is not None and proc.poll() is None:
            return proc
        cmd = [
            "docker", "run", "--rm", "--init", "-i",
            "--network=none", "--read-only",
            "--user", "65534:65534",
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--memory=4g", "--pids-limit=128",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m",
        ]
        if split == "private":
            cmd += ["-v", f"{self.private_root}:/opt/swarmorg/private:ro"]
        cmd += [
            self.image_id, "python3", "-I", "-B", "/opt/swarmorg/benchmarks/eval_worker.py",
            "--batch", "--split", split, "--public-manifest", self.public_sha256,
            "--worker-sha256", self.worker_sha256,
        ]
        self._workers[split] = proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        return proc

    def evaluate(self, task: str, split: str, code: str, *, digest: str | None = None) -> dict[str, Any]:
        if split not in ("dev", "private") or task not in ADRS_TASKS | ALE_TASKS:
            raise ValueError("Unsupported benchmark task or split")
        code_sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
        if digest is not None and digest != code_sha:
            raise ValueError("Code digest mismatch")
        key = ":".join((self.manifest_sha256, self.image_id, self.worker_sha256, task, split, code_sha))
        if key in self._cache:
            return dict(checked_verdict(self._cache[key]))
        proc = self._ensure_worker(split)
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({"task": task, "split": split, "code": code}, separators=(",", ":")) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read().strip()[-500:] if proc.stderr else ""
            rc = proc.poll()
            self._terminate(split)
            if rc in (137, -9):
                oom_verdict = {"valid": False, "score": None, "error": "Evaluation exceeded memory limit"}
                self._cache[key] = oom_verdict
                write_json(self.cache_path, self._cache)
                self._dirty = False
                return dict(oom_verdict)
            raise RuntimeError(f"Isolated benchmark evaluator exited unexpectedly: {err}")
        result = checked_verdict(json.loads(line, object_pairs_hook=unique_fields))
        self._cache[key] = result
        write_json(self.cache_path, self._cache)
        self._dirty = False
        return dict(result)

    def _terminate(self, split: str) -> None:
        proc = self._workers.pop(split)
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()

    def close(self) -> None:
        for split in list(self._workers):
            self._terminate(split)
        if self._dirty:
            write_json(self.cache_path, self._cache)
            self._dirty = False
