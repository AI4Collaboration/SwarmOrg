"""Host-side single-container Docker sandbox with persistent execd, per-command RLIMITs, and O(1)-RAM artifact export."""
import asyncio
import gzip
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import time
from typing import Any

from swarmorg.config import compute_account_memory_mb
from swarmorg.execd import EXECD_PY
from swarmorg.mail_tool import MAIL_PY

_IMAGE_ID_CACHE: dict[str, str] = {}
_APPARMOR_SEC_OPTS: list[str] | None = None


def resolve_docker_image(configured: str) -> str:
    """Resolve an available local Docker image (prefers swarmorg-sci:latest, falls back cleanly to swarmform-base or python:3.12-slim)."""
    cached = _IMAGE_ID_CACHE.get(configured)
    if cached is not None:
        return cached
    candidates = [configured]
    if configured in ("swarmorg-sci:latest", "swarmform-base:latest"):
        try:
            out = subprocess.check_output(
                ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
                text=True, timeout=10,
            )
            for line in out.splitlines():
                if line.startswith("swarmform-base:"):
                    candidates.append(line.strip())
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
            resolved = res.stdout.strip()
            _IMAGE_ID_CACHE[configured] = resolved
            return resolved
    raise RuntimeError(f"No suitable Docker image found (tried: {candidates}). Set SWARMORG_DOCKER_IMAGE or configs/env.default.json.")


def _docker_sec_opts() -> list[str]:
    global _APPARMOR_SEC_OPTS
    if _APPARMOR_SEC_OPTS is not None:
        return list(_APPARMOR_SEC_OPTS)
    opts: list[str] = []
    try:
        sec = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .SecurityOptions}}"], text=True, timeout=10))
        if any(str(opt).split(",")[0] == "name=apparmor" for opt in (sec or [])):
            opts.append("--security-opt=apparmor=unconfined")
    except Exception:
        pass
    _APPARMOR_SEC_OPTS = opts
    return list(opts)


def sweep_dead_containers() -> int:
    """Remove any managed swarmorg containers whose owning host PID no longer exists."""
    removed = 0
    try:
        out = subprocess.check_output(
            ["docker", "ps", "-aq", "--filter", "label=org.swarmorg.managed=true"],
            text=True, timeout=10,
        ).split()
        for cid in out:
            pid_str = subprocess.check_output(
                ["docker", "inspect", "--format", "{{index .Config.Labels \"org.swarmorg.owner-pid\"}}", cid],
                text=True, timeout=5,
            ).strip()
            if pid_str.isdigit():
                try:
                    os.kill(int(pid_str), 0)
                    continue
                except ProcessLookupError:
                    pass
                except PermissionError:
                    continue
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True, timeout=15)
            removed += 1
    except Exception:
        pass
    return removed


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
        exports_mb = int(sb.get("exports_tmpfs_mb", 1024))

        sec_opts = _docker_sec_opts()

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
            "--tmpfs", "/workspace:rw,exec,nosuid,nodev,size=1m,mode=0700",
            "--tmpfs", f"/var/tmp/exports:rw,exec,nodev,size={exports_mb}m,mode=1777",
            self.image_id, "sleep", "infinity",
        ]
        res = subprocess.run(run_cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"docker run failed ({res.returncode}): {res.stderr[-1000:]}")

        # Stage execd.py inside root-only /run/swarmorg/execd.py so /proc/<pid>/cmdline never leaks daemon source code!
        stage = subprocess.run(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "sh", "-c", "mkdir -p /run/swarmorg && cat > /run/swarmorg/execd.py && chmod 700 /run/swarmorg/execd.py"],
            input=EXECD_PY.encode("utf-8"), capture_output=True, timeout=30,
        )
        if stage.returncode != 0:
            self.close()
            raise RuntimeError(f"Failed to stage execd.py ({stage.returncode}): {stage.stderr.decode('utf-8', 'replace')[-500:]}")

        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "python3", "-I", "-u", "/run/swarmorg/execd.py"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._reader_thread.start()

        # Allocate a container-unique unprivileged UID block so parallel cohorts on the same host
        # (e.g. Aurora multi-model nodes) never collide on kernel host-wide per-UID RLIMIT_NPROC!
        uid_base = 100_000 + secrets.randbelow(200_000) * 256
        uids = [uid_base + i for i in range(self.population)]
        actors_payload = [
            {"actor": actor, "uid": uid, "files": self.inputs["startup"][actor]}
            for actor, uid in zip(self.inputs["actors"], uids)
        ]
        comms_mode = str(self.inputs.get("comms_mode") or (self.env_cfg.get("comms") or {}).get("mode") or "native")
        boot = self._call_sync({
            "op": "bootstrap",
            "actors": actors_payload,
            "project": self.inputs["project_artifacts"],
            "mail_py": MAIL_PY if comms_mode == "legacy_mail" else None,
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
        sb = self.env_cfg["sandbox"]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._pending_lock:
            self._req_seq += 1
            req_id = self._req_seq
            self._pending[req_id] = (loop, fut)
        self._send({
            "id": req_id,
            "op": "exec",
            "actor": actor,
            "command": command,
            "timeout": timeout,
            "command_memory_limit_mb": int(sb.get("command_memory_limit_mb", 1024)),
            "command_nproc_limit": int(sb.get("command_nproc_limit", 64)),
        })
        return await asyncio.wait_for(fut, timeout=timeout + 20.0)

    async def kill_actor(self, actor: str) -> dict[str, Any]:
        """Reap any orphaned background jobs owned by a finished actor so remaining agents get full CPU/RAM."""
        if self._closed or self.proc is None or self.proc.poll() is not None:
            return {"ok": True, "killed": 0}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._pending_lock:
            self._req_seq += 1
            req_id = self._req_seq
            self._pending[req_id] = (loop, fut)
        try:
            self._send({"id": req_id, "op": "kill_actor", "actor": actor})
            return await asyncio.wait_for(fut, timeout=10.0)
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            return {"ok": False, "killed": 0}

    def export_final(self, out_dir: Path) -> dict[str, Any]:
        """O(1)-RAM export: stream final_state.json.gz and full lossless project.tar.gz out of container."""
        res = self._call_sync({"op": "capture_final"}, timeout=120.0)
        if not res.get("ok"):
            raise RuntimeError(f"capture_final failed: {res}")
        final_dest = out_dir / "final_state.json.gz"
        with final_dest.open("wb") as fh:
            subprocess.run(["docker", "exec", self.name, "cat", res["final_path"]], stdout=fh, stderr=subprocess.PIPE, check=True, timeout=60)
        # Stream the complete raw /var/tmp/exports/project tree compressed with fast pigz -1 / gzip -1!
        proj_tar = out_dir / "project.tar.gz"
        comp_bin = shutil.which("pigz") or shutil.which("gzip")
        if comp_bin:
            tar_proc = subprocess.Popen(
                ["docker", "exec", self.name, "tar", "-C", "/var/tmp/exports", "-cf", "-", "project"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            try:
                with proj_tar.open("wb") as fh:
                    comp_proc = subprocess.Popen(
                        [comp_bin, "-1"],
                        stdin=tar_proc.stdout, stdout=fh, stderr=subprocess.PIPE,
                    )
                    assert tar_proc.stdout is not None
                    tar_proc.stdout.close()
                    _, comp_err = comp_proc.communicate(timeout=120)
                _, tar_err = tar_proc.communicate(timeout=60)
                if tar_proc.returncode != 0 or comp_proc.returncode != 0:
                    raise RuntimeError(
                        f"project.tar.gz export failed (tar={tar_proc.returncode}, comp={comp_proc.returncode}): "
                        f"{(tar_err or b'').decode('utf-8', 'replace')[:300]} {(comp_err or b'').decode('utf-8', 'replace')[:300]}"
                    )
            finally:
                if tar_proc.poll() is None:
                    tar_proc.kill()
        else:
            with proj_tar.open("wb") as fh:
                subprocess.run(
                    ["docker", "exec", self.name, "tar", "-C", "/var/tmp/exports", "-czf", "-", "project"],
                    stdout=fh, stderr=subprocess.PIPE, check=True, timeout=120,
                )
        return res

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
