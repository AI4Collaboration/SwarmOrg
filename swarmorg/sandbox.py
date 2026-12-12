"""Single-container Docker sandbox with embedded multi-UID execd daemon and streaming artifact export."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import subprocess
import threading
import time
from typing import Any

EXECD_PY = r'''#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
import gzip, hashlib, json, os, select, signal, subprocess, sys, threading, time
from pathlib import Path

PROJECT = Path("/var/tmp/exports/project")
WRITE_LOCK, PROCS_LOCK = threading.Lock(), threading.Lock()
NS_PIDS: dict[str, tuple[int, int]] = {}
ACTIVE_PROCS: set[subprocess.Popen] = set()

def emit(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    with WRITE_LOCK:
        sys.stdout.write(line); sys.stdout.flush()

def _setup_one(actor: str, uid: int, files: dict[str, str], ws_mb: int, tmp_mb: int) -> tuple[str, int, int]:
    home = Path(f"/run/swarmorg/{uid}")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    pid_file, err_file = home / "pid", home / "err.log"
    sh = f"set -eu; mkdir -p /workspace /tmp; mount -t tmpfs -o size={ws_mb}m,nosuid,nodev,mode=1777 tmpfs /workspace; mount -t tmpfs -o size={tmp_mb}m,nosuid,nodev,mode=1777 tmpfs /tmp; echo $$ > {pid_file}; exec sleep 172900"
    with err_file.open("wb") as ef:
        subprocess.Popen(["unshare", "--mount", "--propagation", "private", "sh", "-c", sh], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=ef, start_new_session=True)
    deadline, ns_pid = time.monotonic() + 15.0, 0
    while time.monotonic() < deadline:
        if pid_file.is_file() and (t := pid_file.read_text().strip()).isdigit():
            ns_pid = int(t); break
        time.sleep(0.01)
    if not ns_pid:
        raise RuntimeError(f"Namespace anchor failed for {actor}: {err_file.read_text(errors='replace')[:300] if err_file.is_file() else ''}")
    root = Path(f"/proc/{ns_pid}/root")
    for rel, body in files.items():
        tgt = root / rel.lstrip("/")
        tgt.parent.mkdir(parents=True, exist_ok=True)
        tgt.write_text(body, encoding="utf-8")
        os.chown(tgt, uid, uid); os.chmod(tgt, 0o644)
        cur, ws = tgt.parent, root / "workspace"
        while cur != ws and ws in cur.parents:
            os.chown(cur, uid, uid); cur = cur.parent
    os.chown(root / "workspace", uid, uid); os.chmod(root / "workspace", 0o700)
    return actor, uid, ns_pid

def _kill_tree(root_pid: int) -> None:
    for _ in range(2):
        children, same_sid = {}, set()
        for e in Path("/proc").iterdir():
            if not e.name.isdigit(): continue
            try:
                st = (e / "stat").read_text()
                f = st[st.rfind(")") + 2:].split()
                pid, ppid, pgid, sid = int(e.name), int(f[1]), int(f[2]), int(f[3])
                children.setdefault(ppid, []).append(pid)
                if pgid == root_pid or sid == root_pid: same_sid.add(pid)
            except (OSError, ValueError, IndexError): pass
        stack, seen, victims = [root_pid, *same_sid], set(), []
        while stack:
            cur = stack.pop()
            if cur in seen: continue
            seen.add(cur); victims.append(cur)
            stack.extend(c for c in children.get(cur, ()) if c not in seen)
        for pid in reversed(victims):
            try: os.kill(pid, signal.SIGKILL)
            except OSError: pass
        try: os.killpg(root_pid, signal.SIGKILL)
        except OSError: pass

def _kill_uids(target_uids: set[int]) -> int:
    anchors, killed = {p for _, p in NS_PIDS.values()}, 0
    for e in Path("/proc").iterdir():
        if not e.name.isdigit(): continue
        pid = int(e.name)
        if pid in (1, os.getpid()) or pid in anchors: continue
        try:
            if e.stat().st_uid in target_uids:
                os.kill(pid, signal.SIGKILL); killed += 1
        except OSError: pass
    return killed

def handle_bootstrap(msg: dict) -> dict:
    Path("/run/swarmorg").mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.run(["mount", "-o", "remount,hidepid=2", "/proc"], capture_output=True)
    PROJECT.mkdir(parents=True, exist_ok=True)
    os.chmod("/var/tmp/exports", 0o1777)
    os.chmod(PROJECT, 0o0777)  # non-sticky so Linux fs.protected_regular=2 allows cross-UID co-authoring
    for rel, body in msg["project"].items():
        p = PROJECT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8"); os.chmod(p, 0o666)
    actors = msg["actors"]
    with ThreadPoolExecutor(max_workers=min(32, max(4, len(actors)))) as pool:
        for actor, uid, ns_pid in pool.map(lambda it: _setup_one(it["actor"], int(it["uid"]), it["files"], int(msg.get("workspace_tmpfs_mb", 128)), int(msg.get("tmp_tmpfs_mb", 128))), actors):
            NS_PIDS[actor] = (uid, ns_pid)
    return {"ok": True, "accounts": len(NS_PIDS)}

def handle_exec(msg: dict) -> dict:
    uid, ns_pid = NS_PIDS[msg["actor"]]
    timeout_s = float(msg.get("timeout", 30.0))
    max_b, kill_b = int(msg.get("max_output_bytes", 65536)), int(msg.get("hard_kill_output_bytes", 4 * 1024 * 1024))
    pre = ["umask 000"]
    if (ml := int(msg.get("command_memory_limit_mb", 0))) > 0: pre.append(f"ulimit -v {ml * 1024} 2>/dev/null || true")
    if (nl := int(msg.get("command_nproc_limit", 0))) > 0: pre.append(f"ulimit -u {nl} 2>/dev/null || true")
    script = ("; ".join(pre) + "\n" + msg["command"] + "\n").encode("utf-8")
    sfd = os.memfd_create("cmd", os.MFD_CLOEXEC)
    try:
        view = memoryview(script)
        while view:
            view = view[os.write(sfd, view):]
        os.lseek(sfd, 0, os.SEEK_SET)
        os.fchown(sfd, uid, uid); os.fchmod(sfd, 0o400)
        argv = [
            "nsenter", f"--mount=/proc/{ns_pid}/ns/mnt", "--wdns=/workspace", "--",
            "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs",
            "env", "-i", "HOME=/workspace", "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "TERM=xterm", "LANG=C.UTF-8", "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1",
            "MKL_NUM_THREADS=1", "NUMEXPR_NUM_THREADS=1", "PYTHONDONTWRITEBYTECODE=1", "MPLBACKEND=Agg",
            "bash", "-l", f"/proc/self/fd/{sfd}",
        ]
        t0 = time.monotonic()
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(sfd,), start_new_session=True)
    finally:
        try: os.close(sfd)
        except OSError: pass
    with PROCS_LOCK: ACTIVE_PROCS.add(proc)
    out_b, err_b, tot_o, tot_e, timed_out, flood = bytearray(), bytearray(), 0, 0, False, False
    try:
        fo, fe = proc.stdout.fileno(), proc.stderr.fileno()
        os.set_blocking(fo, False); os.set_blocking(fe, False)
        open_fds, poller, deadline = {fo, fe}, select.poll(), time.monotonic() + timeout_s
        for fd in open_fds: poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        while open_fds:
            rem = deadline - time.monotonic()
            if rem <= 0: timed_out = True; break
            exited = proc.poll() is not None
            try: evs = poller.poll(50 if exited else int(min(0.2, rem) * 1000))
            except OSError: break
            if not evs:
                if exited: break
                continue
            for fd, _ in evs:
                if fd not in open_fds: continue
                try: chunk = os.read(fd, 65536)
                except BlockingIOError: continue
                except OSError: chunk = b""
                if not chunk:
                    open_fds.discard(fd)
                    try: poller.unregister(fd)
                    except KeyError: pass
                    continue
                if fd == fo:
                    tot_o += len(chunk)
                    if len(out_b) < max_b: out_b.extend(chunk[:max_b - len(out_b)])
                else:
                    tot_e += len(chunk)
                    if len(err_b) < max_b: err_b.extend(chunk[:max_b - len(err_b)])
                if tot_o + tot_e > kill_b: flood = True; break
            if flood: break
        if timed_out or flood: _kill_tree(proc.pid)
        try: proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            try: proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired: pass
    finally:
        with PROCS_LOCK: ACTIVE_PROCS.discard(proc)
        for s in (proc.stdout, proc.stderr):
            try:
                if s: s.close()
            except OSError: pass
    rc = 124 if timed_out else (137 if flood else (proc.returncode if proc.returncode is not None else -1))
    stxt = err_b.decode("utf-8", "replace") + (f"\n[command timed out after {int(timeout_s)}s]" if timed_out else ("\n[command terminated: output exceeded 4 MiB safety limit]" if flood else ""))
    return {"ok": True, "exit_code": rc, "stdout": out_b.decode("utf-8", "replace"), "stderr": stxt, "output_truncated": (tot_o > max_b or tot_e > max_b or flood), "timed_out": timed_out, "output_flood": flood, "elapsed_ms": round((time.monotonic() - t0) * 1000, 1)}

def handle_capture_final() -> dict:
    with PROCS_LOCK:
        for p in list(ACTIVE_PROCS):
            try: os.killpg(p.pid, signal.SIGKILL)
            except OSError: pass
    _kill_uids({u for u, _ in NS_PIDS.values()})
    time.sleep(0.05)
    uid_map = {u: a for a, (u, _) in NS_PIDS.items()}
    proj, paths = {}, []
    if PROJECT.is_dir():
        for root, dirs, files in os.walk(PROJECT, followlinks=False):
            dirs[:] = [d for d in dirs if not Path(root, d).is_symlink()]
            paths.extend(Path(root, f) for f in files if not Path(root, f).is_symlink() and Path(root, f).is_file())
        def _h(p: Path):
            try:
                st, h = p.stat(), hashlib.sha256()
                with p.open("rb") as fh:
                    while c := fh.read(1048576): h.update(c)
                return p.relative_to(PROJECT).as_posix(), {"bytes": st.st_size, "sha256": h.hexdigest(), "owner": uid_map.get(st.st_uid, f"uid:{st.st_uid}"), "mtime": st.st_mtime}
            except OSError: return None
        with ThreadPoolExecutor(max_workers=min(16, max(1, len(paths)))) as hp:
            for r in hp.map(_h, paths):
                if r: proj[r[0]] = r[1]
    ws_map = {}
    for actor, (_, ns_pid) in sorted(NS_PIDS.items()):
        ws, inv = Path(f"/proc/{ns_pid}/root/workspace"), {}
        if ws.is_dir():
            for root, dirs, files in os.walk(ws, followlinks=False):
                dirs[:] = [d for d in dirs if d not in (".venv", "venv", "__pycache__") and not Path(root, d).is_symlink()]
                for f in files:
                    p = Path(root, f)
                    if not p.is_symlink() and p.is_file():
                        try: inv[p.relative_to(ws).as_posix()] = {"bytes": p.stat().st_size}
                        except OSError: pass
        ws_map[actor] = inv
    fpath = Path("/var/tmp/exports/.swarmorg_final.json.gz")
    with gzip.open(fpath, "wt", compresslevel=1, encoding="utf-8") as gz:
        json.dump({"project": proj, "workspaces": ws_map}, gz, ensure_ascii=False, separators=(",", ":"))
    return {"ok": True, "final_path": str(fpath), "project_count": len(proj)}

def main() -> None:
    pool = ThreadPoolExecutor(max_workers=128)
    def _go(m: dict) -> None:
        op = m.get("op")
        try:
            res = handle_bootstrap(m) if op == "bootstrap" else (handle_exec(m) if op == "exec" else ({"ok": True, "killed": _kill_uids({NS_PIDS[m["actor"]][0]})} if op == "kill_actor" and m["actor"] in NS_PIDS else (handle_capture_final() if op == "capture_final" else {"ok": False, "error": f"Unknown op: {op}"})))
        except BaseException as exc:
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        emit({"id": m.get("id"), **res})
    for raw in sys.stdin:
        if not (line := raw.strip()): continue
        m = json.loads(line)
        if m.get("op") == "shutdown":
            _kill_uids({u for u, _ in NS_PIDS.values()}); emit({"id": m.get("id"), "ok": True}); break
        _go(m) if m.get("op") in ("bootstrap", "capture_final") else pool.submit(_go, m)
    pool.shutdown(wait=False)

if __name__ == "__main__":
    main()
'''

_IMAGE_CACHE: dict[str, str] = {}
_SEC_OPTS: list[str] | None = None


def resolve_docker_image(configured: str) -> str:
    if configured in _IMAGE_CACHE:
        return _IMAGE_CACHE[configured]
    cands = [configured, "python:3.12-slim"] if configured == "swarmorg-sci:latest" else [configured]
    for img in cands:
        res = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", img], capture_output=True, text=True, timeout=10)
        if res.returncode == 0 and res.stdout.strip():
            _IMAGE_CACHE[configured] = res.stdout.strip()
            return _IMAGE_CACHE[configured]
    raise RuntimeError(f"No suitable Docker image found (tried {cands}). Build swarmorg-sci:latest with `docker build -t swarmorg-sci:latest .`.")


def _sec_opts() -> list[str]:
    global _SEC_OPTS
    if _SEC_OPTS is None:
        _SEC_OPTS = []
        try:
            sec = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .SecurityOptions}}"], text=True, timeout=10))
            if any(str(o).split(",")[0] == "name=apparmor" for o in (sec or [])):
                _SEC_OPTS.append("--security-opt=apparmor=unconfined")
        except Exception:
            pass
    return list(_SEC_OPTS)


def compute_account_memory_mb(cfg: dict[str, Any], population: int) -> int:
    sb = cfg["sandbox"]
    default_mb, min_mb = int(sb.get("account_memory_default_mb", 512)), int(sb.get("account_memory_min_mb", 64))
    if population > 32:
        try:
            host_mb = (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) // (1024 * 1024)
            return max(min_mb, min(default_mb, int(host_mb * float(sb.get("host_memory_fraction", 0.75))) // population))
        except (OSError, ValueError, AttributeError):
            pass
    return default_mb


def compute_container_memory_mb(cfg: dict[str, Any], population: int) -> int:
    sb = cfg["sandbox"]
    total = compute_account_memory_mb(cfg, population) * population
    cmd_mb = int(sb.get("command_memory_limit_mb", 2048))
    try:
        host_mb = (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) // (1024 * 1024)
        floor = min(cmd_mb, max(total, int(host_mb * float(sb.get("host_memory_fraction", 0.75)))))
    except (OSError, ValueError, AttributeError):
        floor = cmd_mb
    return max(total, floor)


class SwarmOrgSandbox:
    def __init__(self, cohort_inputs: dict[str, Any], cfg: dict[str, Any]):
        self.inputs, self.cfg = cohort_inputs, cfg
        self.population = int(cohort_inputs["population"])
        self.name = f"swarmorg-{secrets.token_hex(6)}"
        self.image_id = resolve_docker_image(cfg["sandbox"]["image"])
        self.proc: subprocess.Popen | None = None
        self._wlock, self._plock = threading.Lock(), threading.Lock()
        self._pending: dict[int, tuple[asyncio.AbstractEventLoop | None, Any]] = {}
        self._seq, self._closed, self.startup_seconds = 0, False, 0.0

    def start(self) -> dict[str, Any]:
        t0, sb = time.monotonic(), self.cfg["sandbox"]
        mem_mb = compute_account_memory_mb(self.cfg, self.population)
        container_mem_mb = compute_container_memory_mb(self.cfg, self.population)
        cmd = [
            "docker", "run", "-d", "--rm", "--name", self.name,
            "--label", "org.swarmorg.managed=true", "--label", f"org.swarmorg.owner-pid={os.getpid()}",
            "--network=none", "--init", "--cap-drop=ALL",
            "--cap-add=SYS_ADMIN", "--cap-add=SYS_CHROOT", "--cap-add=SYS_PTRACE",
            "--cap-add=SETUID", "--cap-add=SETGID", "--cap-add=CHOWN", "--cap-add=FOWNER",
            "--cap-add=DAC_OVERRIDE", "--cap-add=DAC_READ_SEARCH", "--cap-add=KILL",
            "--security-opt=no-new-privileges", *_sec_opts(),
            f"--memory={container_mem_mb}m",
            f"--pids-limit={int(sb.get('pids_per_agent', 64)) * self.population + 128}",
            "--tmpfs", "/run/swarmorg:rw,nosuid,nodev,size=4m,mode=0700",
            "--tmpfs", "/workspace:rw,exec,nosuid,nodev,size=1m,mode=0700",
            "--tmpfs", f"/var/tmp/exports:rw,exec,nodev,size={int(sb.get('exports_tmpfs_mb', 1024))}m,mode=1777",
            self.image_id, "sleep", "infinity",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"docker run failed: {res.stderr[-800:]}")
        stage = subprocess.run(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "sh", "-c", "mkdir -p /run/swarmorg && cat > /run/swarmorg/execd.py && chmod 700 /run/swarmorg/execd.py"],
            input=EXECD_PY.encode(), capture_output=True, timeout=30,
        )
        if stage.returncode != 0:
            self.close()
            raise RuntimeError(f"Failed staging execd: {stage.stderr.decode('utf-8', 'replace')[-400:]}")
        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "python3", "-I", "-u", "/run/swarmorg/execd.py"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        # Buffer stdout so reading a long JSONL reply doesn't issue a syscall per byte.
        os.set_blocking(self.proc.stdin.fileno(), False)
        threading.Thread(target=self._read_loop, daemon=True).start()
        uid_base = 100_000 + secrets.randbelow(200_000) * 256
        boot = self._call_sync({
            "op": "bootstrap",
            "actors": [{"actor": a, "uid": uid_base + i, "files": self.inputs["startup"][a]} for i, a in enumerate(self.inputs["actors"])],
            "project": self.inputs["project_artifacts"],
            "workspace_tmpfs_mb": int(sb.get("workspace_tmpfs_mb", 128)),
            "tmp_tmpfs_mb": int(sb.get("tmp_tmpfs_mb", 128)),
        }, timeout=90.0)
        if not boot.get("ok"):
            self.close()
            raise RuntimeError(f"execd bootstrap failed: {boot}")
        self.startup_seconds = round(time.monotonic() - t0, 3)
        return {"container": self.name, "image_id": self.image_id, "population": self.population, "account_memory_mb": mem_mb, "container_memory_mb": container_mem_mb, "startup_seconds": self.startup_seconds}

    def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        for raw in self.proc.stdout:
            if not (line := raw.strip()):
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            with self._plock:
                waiter = self._pending.pop(msg.get("id"), None)
            if waiter:
                loop, slot = waiter
                if loop:
                    try:
                        loop.call_soon_threadsafe(lambda f=slot, m=msg: None if f.done() else f.set_result(m))
                    except RuntimeError:
                        pass
                else:
                    slot["result"] = msg; slot["event"].set()
        with self._plock:
            rem = list(self._pending.values()); self._pending.clear()
        err = {"ok": False, "error": "execd process closed"}
        for loop, slot in rem:
            if loop:
                try:
                    loop.call_soon_threadsafe(lambda f=slot, m=err: None if f.done() else f.set_result(m))
                except RuntimeError:
                    pass
            else:
                slot["result"] = err; slot["event"].set()

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc and self.proc.stdin
        raw = memoryview((json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        with self._wlock:
            fd = self.proc.stdin.fileno()
            deadline = time.monotonic() + 5
            poller = select.poll()
            poller.register(fd, select.POLLOUT)
            while raw:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not poller.poll(int(remaining * 1000)):
                    # An incomplete JSON line cannot be safely retried on this pipe.
                    self.proc.kill()
                    raise TimeoutError("execd stopped accepting requests")
                raw = raw[os.write(fd, raw):]

    def _call_sync(self, payload: dict[str, Any], *, timeout: float = 60.0) -> dict[str, Any]:
        with self._plock:
            self._seq += 1; rid = self._seq
            slot = {"event": threading.Event(), "result": None}
            self._pending[rid] = (None, slot)
        try:
            self._send({"id": rid, **payload})
            if not slot["event"].wait(timeout=timeout):
                raise TimeoutError(f"execd op {payload.get('op')} timed out")
            return slot["result"]
        finally:
            with self._plock:
                self._pending.pop(rid, None)

    async def _call(self, payload: dict, timeout: float) -> dict:
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        with self._plock:
            self._seq += 1
            rid = self._seq
            self._pending[rid] = (loop, fut)
        try:
            async with asyncio.timeout(timeout):
                await asyncio.to_thread(self._send, {"id": rid, **payload})
                return await fut
        finally:
            with self._plock:
                self._pending.pop(rid, None)

    async def exec_command(self, actor: str, command: str, *, timeout: float = 30.0) -> dict[str, Any]:
        if "\x00" in command:
            return {"ok": True, "exit_code": 2, "stdout": "", "stderr": "NUL byte in command", "output_truncated": False}
        sb = self.cfg["sandbox"]
        return await self._call({
            "op": "exec", "actor": actor, "command": command, "timeout": timeout,
            "command_memory_limit_mb": sb["command_memory_limit_mb"],
            "command_nproc_limit": sb["command_nproc_limit"],
        }, timeout + 20)

    async def kill_actor(self, actor: str) -> dict[str, Any]:
        if self._closed or not self.proc or self.proc.poll() is not None:
            return {"ok": True, "killed": 0}
        return await self._call({"op": "kill_actor", "actor": actor}, 10)

    def export_final(self, out_dir: Path) -> dict[str, Any]:
        res = self._call_sync({"op": "capture_final"}, timeout=120.0)
        if not res.get("ok"):
            raise RuntimeError(f"capture_final failed: {res}")
        with (out_dir / "final_state.json.gz").open("wb") as fh:
            subprocess.run(["docker", "exec", self.name, "cat", res["final_path"]], stdout=fh, stderr=subprocess.PIPE, check=True, timeout=60)
        proj_tar, comp = out_dir / "project.tar.gz", shutil.which("pigz") or shutil.which("gzip")
        if comp:
            tp = subprocess.Popen(["docker", "exec", self.name, "tar", "-C", "/var/tmp/exports", "-cf", "-", "project"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                with proj_tar.open("wb") as fh:
                    cp = subprocess.Popen([comp, "-1"], stdin=tp.stdout, stdout=fh, stderr=subprocess.PIPE)
                    assert tp.stdout; tp.stdout.close()
                    _, cerr = cp.communicate(timeout=120)
                _, terr = tp.communicate(timeout=60)
                if tp.returncode != 0 or cp.returncode != 0:
                    raise RuntimeError(f"project.tar.gz export failed: {(terr or b'').decode()[:200]} {(cerr or b'').decode()[:200]}")
            finally:
                if tp.poll() is None: tp.kill()
        else:
            with proj_tar.open("wb") as fh:
                subprocess.run(["docker", "exec", self.name, "tar", "-C", "/var/tmp/exports", "-czf", "-", "project"], stdout=fh, stderr=subprocess.PIPE, check=True, timeout=120)
        return res

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc:
                if self.proc.poll() is None:
                    try:
                        self._send({"id": 0, "op": "shutdown"}); self.proc.wait(timeout=3)
                    except Exception:
                        self.proc.kill(); self.proc.wait(timeout=3)
                for s in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                    try:
                        if s: s.close()
                    except OSError: pass
        finally:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=30)
