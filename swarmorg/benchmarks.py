"""Offline Docker evaluator for ADRS and ALE-Bench code candidates.

Untrusted model code never executes on the host. Each evaluation batch runs in a
disposable, network-disabled, read-only container with held-out data mounted
read-only from outside the repository.
"""
import hashlib
import json
from pathlib import Path
import subprocess
from typing import Any

from swarmorg.evidence import file_sha256, write_json


def verify_private_benchmarks(private_root: Path) -> str:
    """Verify every held-out benchmark file against its recorded manifest."""
    root = private_root.expanduser().resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Missing private benchmark manifest: {manifest_path}. Run `python3.12 scripts/prepare-benchmarks`.")
    meta = json.loads(manifest_path.read_bytes())
    files = meta.get("files")
    if meta.get("schema") != "swarmorg-benchmarks-v1" or not isinstance(files, dict) or not files:
        raise ValueError(f"Invalid benchmark manifest: {manifest_path}")
    for rel, expected in files.items():
        path = root / rel
        if not path.is_file() or path.is_symlink() or file_sha256(path) != expected:
            raise ValueError(f"Benchmark checksum mismatch: {path}")
    return file_sha256(manifest_path)


class BenchmarkEvaluator:
    """Batch-evaluate ADRS and ALE-Bench candidates in one isolated Docker container."""

    def __init__(self, private_root: Path, *, image: str = "swarmorg-sci:latest", cache_path: Path | None = None):
        self.private_root = private_root.expanduser().resolve()
        self.manifest_sha256 = verify_private_benchmarks(self.private_root)
        self.image = image
        self.cache_path = cache_path or (self.private_root / ".eval-cache.json")
        self._cache: dict[str, dict[str, Any]] = (
            json.loads(self.cache_path.read_bytes()) if self.cache_path.is_file() else {}
        )
        self._dirty = False
        self._proc: subprocess.Popen | None = None

    def __enter__(self) -> "BenchmarkEvaluator":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _ensure_worker(self) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        cmd = [
            "docker", "run", "--rm", "-i",
            "--network=none", "--read-only",
            "--user", "65534:65534",
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--memory=4g", "--pids-limit=128",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=512m",
            "-v", f"{self.private_root}:/opt/swarmorg/private:ro",
            self.image,
            "python3", "-I", "/opt/swarmorg/benchmarks/eval_worker.py", "--batch",
        ]
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        return self._proc

    def evaluate(self, task: str, split: str, code: str, *, digest: str | None = None) -> dict[str, Any]:
        code_sha = digest or hashlib.sha256(code.encode("utf-8")).hexdigest()
        key = f"{self.manifest_sha256}:{task}:{split}:{code_sha}"
        if key in self._cache:
            return dict(self._cache[key])
        proc = self._ensure_worker()
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({"task": task, "split": split, "code": code}, separators=(",", ":")) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            err = proc.stderr.read().strip()[-300:] if proc.stderr else ""
            self._terminate()
            raise RuntimeError(f"Isolated benchmark evaluator exited unexpectedly: {err}")
        result = json.loads(line)
        self._cache[key] = result
        self._dirty = True
        return dict(result)

    def _terminate(self) -> None:
        if self._proc is None:
            return
        proc, self._proc = self._proc, None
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
        for s in (proc.stdout, proc.stderr):
            try:
                if s:
                    s.close()
            except OSError:
                pass

    def close(self) -> None:
        self._terminate()
        if self._dirty:
            write_json(self.cache_path, self._cache)
            self._dirty = False
