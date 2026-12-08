"""Host-side single-container Docker sandbox talking to persistent in-container execd over one stdio pipe."""
import asyncio
import json
import os
import secrets
import subprocess
import threading
import time
from typing import Any

from swarmorg.config import compute_account_memory_mb
from swarmorg.execd import EXECD_PY
from swarmorg.mail_tool import MAIL_PY
from swarmorg.open_research import account_ids


def resolve_docker_image(configured: str) -> str:
    """Resolve an available local Docker image (supports explicit ID/tag or fallback to swarmform-base)."""
    candidates = [configured]
    if configured == "swarmform-base:latest":
        # Auto-discover locally built swarmform-base:* or python:3.12-slim images
        try:
            out = subprocess.check_output(
                ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
                text=True, timeout=10,
            )
            for line in out.splitlines():
                if line.startswith("swarmform-base:"):
                    candidates.insert(0, line.strip())
                    break
            candidates.append("python:3.12-slim")
        except Exception:
            pass
    for img in candidates:
        res = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", img],
            capture_output=True, text=True, timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    raise RuntimeError(f"No suitable Docker image found (tried: {candidates}). Set SWARMORG_DOCKER_IMAGE or configs/env.default.json.")


class SwarmOrgSandbox:
    """One Docker container hosting all N isolated unprivileged agent views via persistent execd."""

    def __init__(self, cohort_inputs: dict[str, Any], env_cfg: dict[str, Any]):
        self.inputs = cohort_inputs
        self.env_cfg = env_cfg
        self.population = int(cohort_inputs["population"])
        self.name = f"swarmorg-{secrets.token_hex(6)}"
        self.image_id = resolve_docker_image(env_cfg["sandbox"]["image"])
        self.proc: subprocess.Popen | None = None
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, tuple[asyncio.AbstractEventLoop | None, Any]] = {}
        self._req_seq = 0
        self._reader_thread: threading.Thread | None = None
        self._closed = False
        self.startup_seconds = 0.0

    def start(self) -> dict[str, Any]:
        t0 = time.monotonic()
        sb = self.env_cfg["sandbox"]
        mem_mb = compute_account_memory_mb(self.env_cfg, self.population)
        pids_limit = int(sb.get("pids_per_agent", 64)) * self.population + 128

        # Check AppArmor presence for unshare --mount
        sec_opts = []
        try:
            sec = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .SecurityOptions}}"], text=True, timeout=10))
            if any(str(opt).split(",")[0] == "name=apparmor" for opt in (sec or [])):
                sec_opts.append("--security-opt=apparmor=unconfined")
        except Exception:
            pass

        run_cmd = [
            "docker", "run", "-d", "--rm", "--name", self.name,
            "--label", "org.swarmorg.managed=true",
            "--label", f"org.swarmorg.owner-pid={os.getpid()}",
            "--network=none", "--init",
            "--cap-drop=ALL", "--cap-add=SYS_ADMIN", "--cap-add=SYS_CHROOT", "--cap-add=SYS_PTRACE",
            "--cap-add=SETUID", "--cap-add=SETGID", "--cap-add=CHOWN", "--cap-add=FOWNER",
            "--cap-add=DAC_OVERRIDE", "--cap-add=DAC_READ_SEARCH", "--cap-add=KILL",
            "--security-opt=no-new-privileges", *sec_opts,
            f"--memory={mem_mb * self.population}m",
            f"--pids-limit={pids_limit}",
            "--tmpfs", "/run/swarmorg:rw,nosuid,nodev,size=4m,mode=0700",
            "--tmpfs", "/workspace:rw,nosuid,nodev,size=1m,mode=0700",
            "--tmpfs", "/var/tmp/exports:rw,nodev,size=1024m,mode=1777",
            self.image_id, "sleep", "infinity",
        ]
        res = subprocess.run(run_cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"docker run failed ({res.returncode}): {res.stderr[-1000:]}")

        # Launch single persistent execd inside the container (zero per-tool docker CLI forks!)
        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "python3", "-I", "-u", "-c", EXECD_PY],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

        uids = account_ids(self.population)
        actors_payload = [
            {"actor": actor, "uid": uid, "files": self.inputs["startup"][actor]}
            for actor, uid in zip(self.inputs["actors"], uids)
        ]
        boot = self._call_sync({
            "op": "bootstrap",
            "actors": actors_payload,
            "project": self.inputs["project_artifacts"],
            "mail_py": MAIL_PY,
            "workspace_tmpfs_mb": int(sb.get("workspace_tmpfs_mb", 32)),
            "tmp_tmpfs_mb": int(sb.get("tmp_tmpfs_mb", 32)),
        }, timeout=90.0)
        if not boot.get("ok"):
            self.close()
            raise RuntimeError(f"execd bootstrap failed: {boot}")
        self.startup_seconds = round(time.monotonic() - t0, 3)
        return {
            "container": self.name,
            "image_id": self.image_id,
            "population": self.population,
            "account_memory_mb": mem_mb,
            "startup_seconds": self.startup_seconds,
        }

    def _read_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            req_id = msg.get("id")
            with self._pending_lock:
                waiter = self._pending.pop(req_id, None)
            if waiter is None:
                continue
            loop, slot = waiter
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(lambda f=slot, m=msg: None if f.done() else f.set_result(m))
                except RuntimeError:
                    pass
            else:
                slot["result"] = msg
                slot["event"].set()

        # Fail any remaining waiters if execd exits unexpectedly
        with self._pending_lock:
            leftover = list(self._pending.values())
            self._pending.clear()
        err = {"ok": False, "error": "execd process closed"}
        for loop, slot in leftover:
            if loop is not None:
                try:
                    loop.call_soon_threadsafe(lambda f=slot, m=err: None if f.done() else f.set_result(m))
                except RuntimeError:
                    pass
            else:
                slot["result"] = err
                slot["event"].set()

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._write_lock:
            self.proc.stdin.write(raw)
            self.proc.stdin.flush()

    def _call_sync(self, payload: dict[str, Any], *, timeout: float = 60.0) -> dict[str, Any]:
        with self._pending_lock:
            self._req_seq += 1
            req_id = self._req_seq
            slot = {"event": threading.Event(), "result": None}
            self._pending[req_id] = (None, slot)
        self._send({"id": req_id, **payload})
        if not slot["event"].wait(timeout=timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(f"execd op {payload.get('op')} timed out after {timeout}s")
        return slot["result"]

    async def exec_command(self, actor: str, command: str, *, timeout: float = 30.0) -> dict[str, Any]:
        if "\x00" in command:
            return {"ok": True, "exit_code": 2, "stdout": "", "stderr": "NUL byte in command", "output_truncated": False}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._pending_lock:
            self._req_seq += 1
            req_id = self._req_seq
            self._pending[req_id] = (loop, fut)
        self._send({"id": req_id, "op": "exec", "actor": actor, "command": command, "timeout": timeout})
        return await asyncio.wait_for(fut, timeout=timeout + 15.0)

    def capture_final(self) -> dict[str, Any]:
        return self._call_sync({"op": "capture_final"}, timeout=120.0)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc is not None:
                if self.proc.poll() is None:
                    try:
                        self._send({"id": 0, "op": "shutdown"})
                        self.proc.wait(timeout=3)
                    except Exception:
                        self.proc.kill()
                        self.proc.wait(timeout=3)
                for s in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                    try:
                        if s:
                            s.close()
                    except OSError:
                        pass
        finally:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=30)
