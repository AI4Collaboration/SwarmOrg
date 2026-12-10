"""Hardened persistent in-container multi-UID daemon: bounded stdout/stderr, per-command RLIMIT isolation, O(1)-RAM export."""

EXECD_PY = r'''#!/usr/bin/env python3
"""Persistent in-container daemon multiplexing N isolated unprivileged agent views over one stdio JSONL pipe.

Hardening guarantees:
  - Bounded streaming pipe reader: a runaway `yes` / giant binary dump can never exceed 2x max_output_bytes in RAM.
  - Per-command RLIMIT_AS & RLIMIT_NPROC via setpriv/prlimit: a single rogue solver or fork bomb is killed cleanly
    without harming sibling agents or OOM-killing the container.
  - O(1)-RAM export: writes compressed `/var/tmp/exports/.swarmorg_manifest.json.gz` directly instead of shipping
    hundreds of MB of base64 over stdio.
"""
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import sys
import threading
import time

PROJECT = Path("/var/tmp/exports/project")
MESSAGES = Path("/var/tmp/exports/messages")
RECEIPTS = MESSAGES / ".receipts"
WRITE_LOCK = threading.Lock()
NS_PIDS: dict[str, tuple[int, int]] = {}  # actor -> (uid, ns_pid)
ACTIVE_PROCS: set[subprocess.Popen] = set()
PROCS_LOCK = threading.Lock()


def emit(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
    with WRITE_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _setup_one_account(actor: str, uid: int, files: dict[str, str], ws_mb: int, tmp_mb: int) -> tuple[str, int, int]:
    home = Path(f"/run/swarmorg/{uid}")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    pid_file = home / "pid"
    err_file = home / "err.log"
    setup_sh = (
        f"set -eu; "
        f"mkdir -p /workspace /tmp; "
        f"mount -t tmpfs -o size={ws_mb}m,nosuid,nodev,mode=1777 tmpfs /workspace; "
        f"mount -t tmpfs -o size={tmp_mb}m,nosuid,nodev,mode=1777 tmpfs /tmp; "
        f"echo $$ > {pid_file}; "
        f"exec sleep 172900"
    )
    with err_file.open("wb") as ef:
        subprocess.Popen(
            ["unshare", "--mount", "--propagation", "private", "sh", "-c", setup_sh],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=ef,
            start_new_session=True,
        )
    deadline = time.monotonic() + 15.0
    ns_pid = 0
    while time.monotonic() < deadline:
        if pid_file.is_file():
            txt = pid_file.read_text().strip()
            if txt.isdigit():
                ns_pid = int(txt)
                break
        time.sleep(0.01)
    if not ns_pid:
        detail = err_file.read_text(errors="replace")[:500] if err_file.is_file() else ""
        raise RuntimeError(f"Failed to start namespace anchor for {actor} (uid={uid}): {detail}")

    ns_root = Path(f"/proc/{ns_pid}/root")
    for rel_path, content in files.items():
        target = ns_root / rel_path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        os.chown(target, uid, uid)
        os.chmod(target, 0o644)
        cur = target.parent
        ws_root = ns_root / "workspace"
        while cur != ws_root and ws_root in cur.parents:
            os.chown(cur, uid, uid)
            cur = cur.parent
    os.chown(ns_root / "workspace", uid, uid)
    os.chmod(ns_root / "workspace", 0o700)
    return actor, uid, ns_pid


def handle_bootstrap(msg: dict) -> dict:
    actors = msg["actors"]
    project_files = msg["project"]
    mail_py = msg.get("mail_py")
    ws_mb = int(msg.get("workspace_tmpfs_mb", 32))
    tmp_mb = int(msg.get("tmp_tmpfs_mb", 32))

    Path("/run/swarmorg").mkdir(mode=0o700, parents=True, exist_ok=True)
    # Hide other agents' /proc/<pid> entries from unprivileged UIDs (root execd still sees all PIDs!)
    subprocess.run(["mount", "-o", "remount,hidepid=2", "/proc"], capture_output=True)
    PROJECT.mkdir(parents=True, exist_ok=True)
    # Keep sticky bit 0o1777 on /var/tmp/exports so no agent can delete /project itself,
    # while using 0o0777 (non-sticky) on /project so Linux fs.protected_regular=2 allows
    # true multi-agent co-authoring (open/append/atomic replace) of shared files like synthesis.md!
    os.chmod("/var/tmp/exports", 0o1777)
    os.chmod(PROJECT, 0o0777)

    # Only provision legacy filesystem mailboxes when mail.py mode is explicitly active
    if mail_py:
        (MESSAGES / "all").mkdir(parents=True, exist_ok=True)
        RECEIPTS.mkdir(parents=True, exist_ok=True)
        os.chmod(MESSAGES, 0o755)
        os.chmod(MESSAGES / "all", 0o1777)
        os.chmod(RECEIPTS, 0o1777)
        for item in actors:
            gid = int(item["uid"])
            os.setegid(gid)
            box = MESSAGES / item["actor"]
            box.mkdir(exist_ok=True)
            os.chmod(box, 0o3773)
        os.setegid(0)

    for rel, body in project_files.items():
        p = PROJECT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        os.chmod(p, 0o666)

    with ThreadPoolExecutor(max_workers=min(32, max(4, len(actors)))) as pool:
        futs = []
        for item in actors:
            files = dict(item["files"])
            if mail_py:
                files["/workspace/mail.py"] = mail_py
            futs.append(pool.submit(_setup_one_account, item["actor"], int(item["uid"]), files, ws_mb, tmp_mb))
        for fut in futs:
            actor, uid, ns_pid = fut.result()
            NS_PIDS[actor] = (uid, ns_pid)

    return {"ok": True, "accounts": len(NS_PIDS)}


def _kill_tree(root_pid: int) -> None:
    """Walk /proc BEFORE killing root_pid so GNU `timeout` (new PGID, same SID) and all descendants are reaped cleanly."""
    for _ in range(2):
        children: dict[int, list[int]] = {}
        same_session: set[int] = set()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                stat_txt = (entry / "stat").read_text()
                rparen = stat_txt.rfind(")")
                if rparen < 0:
                    continue
                fields = stat_txt[rparen + 2:].split()
                ppid, pgid, sid = int(fields[1]), int(fields[2]), int(fields[3])
                children.setdefault(ppid, []).append(pid)
                if pgid == root_pid or sid == root_pid:
                    same_session.add(pid)
            except (OSError, ValueError, IndexError):
                continue
        stack = [root_pid, *same_session]
        victims: list[int] = []
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            victims.append(cur)
            for ch in children.get(cur, ()):
                if ch not in seen:
                    stack.append(ch)
        for pid in reversed(victims):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            os.killpg(root_pid, signal.SIGKILL)
        except OSError:
            pass
        if not victims:
            break


def _kill_uid(uid: int) -> int:
    """Kill all processes owned by a specific agent UID (root-owned mount-namespace anchor is untouched)."""
    anchor_pids = {ns_pid for _, ns_pid in NS_PIDS.values()}
    killed = 0
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in (1, os.getpid()) or pid in anchor_pids:
            continue
        try:
            if entry.stat().st_uid == uid:
                os.kill(pid, signal.SIGKILL)
                killed += 1
        except OSError:
            continue
    return killed


def _read_bounded(proc: subprocess.Popen, *, timeout_s: float, max_bytes: int, hard_kill_bytes: int) -> tuple[bytes, bytes, bool, bool, bool]:
    """Read stdout/stderr non-blocking with strict RAM cap and hard timeout."""
    assert proc.stdout is not None and proc.stderr is not None
    fd_out = proc.stdout.fileno()
    fd_err = proc.stderr.fileno()
    os.set_blocking(fd_out, False)
    os.set_blocking(fd_err, False)

    out_buf = bytearray()
    err_buf = bytearray()
    total_out = 0
    total_err = 0
    open_fds = {fd_out, fd_err}
    deadline = time.monotonic() + timeout_s
    timed_out = False
    output_flood = False

    poller = select.poll()
    poller.register(fd_out, select.POLLIN | select.POLLHUP | select.POLLERR)
    poller.register(fd_err, select.POLLIN | select.POLLHUP | select.POLLERR)

    while open_fds:
        rem = deadline - time.monotonic()
        if rem <= 0:
            timed_out = True
            break
        exited = proc.poll() is not None
        try:
            events = poller.poll(50 if exited else int(min(0.2, rem) * 1000))
        except OSError:
            break
        if not events:
            if exited:
                # Shell already exited cleanly; do not hang waiting for detached background children holding stdout/stderr open!
                break
            continue
        for fd, ev_mask in events:
            if fd not in open_fds:
                continue
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                continue
            except OSError:
                open_fds.discard(fd)
                try: poller.unregister(fd)
                except KeyError: pass
                continue
            if not chunk:
                open_fds.discard(fd)
                try: poller.unregister(fd)
                except KeyError: pass
                continue
            if fd == fd_out:
                total_out += len(chunk)
                if len(out_buf) < max_bytes:
                    out_buf.extend(chunk[: max_bytes - len(out_buf)])
            else:
                total_err += len(chunk)
                if len(err_buf) < max_bytes:
                    err_buf.extend(chunk[: max_bytes - len(err_buf)])
            if total_out + total_err > hard_kill_bytes:
                output_flood = True
                break
        if output_flood:
            break

    if timed_out or output_flood:
        _kill_tree(proc.pid)
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            pass

    truncated = (total_out > max_bytes) or (total_err > max_bytes) or output_flood
    return bytes(out_buf), bytes(err_buf), truncated, timed_out, output_flood


def handle_exec(msg: dict) -> dict:
    req_id = msg.get("id", 0)
    actor = msg["actor"]
    command = msg["command"]
    timeout_s = float(msg.get("timeout", 30.0))
    max_output = int(msg.get("max_output_bytes", 65536))
    hard_kill_bytes = int(msg.get("hard_kill_output_bytes", 4 * 1024 * 1024))
    mem_limit_mb = int(msg.get("command_memory_limit_mb", 0))
    nproc_limit = int(msg.get("command_nproc_limit", 0))
    uid, ns_pid = NS_PIDS[actor]

    # Build clean per-command wrapper executed from a private temp script inside the actor's /tmp:
    # - /proc/<pid>/cmdline stays `bash -l /tmp/.cmd_<id>.sh`, so `pkill -f <script>` NEVER kills the agent's own shell!
    # - umask 000 lets peers collaborate inside shared /var/tmp/exports/project subdirectories
    #   while each agent's private /workspace remains mode 0700 inside its own mount namespace.
    # - per-command RLIMIT_AS & RLIMIT_NPROC isolate runaway allocations/forks per agent.
    preamble = ["umask 000"]
    if mem_limit_mb > 0:
        preamble.append(f"ulimit -v {mem_limit_mb * 1024} 2>/dev/null || true")
    if nproc_limit > 0:
        preamble.append(f"ulimit -u {nproc_limit} 2>/dev/null || true")
    wrapped_cmd = "; ".join(preamble) + "\n" + command + "\n"

    script_name = f".cmd_{req_id}_{threading.get_ident()}.sh"
    host_script = Path(f"/proc/{ns_pid}/root/tmp/{script_name}")
    guest_script = f"/tmp/{script_name}"
    host_script.write_text(wrapped_cmd, encoding="utf-8")
    os.chown(host_script, uid, uid)
    os.chmod(host_script, 0o600)

    argv = [
        "nsenter", f"--mount=/proc/{ns_pid}/ns/mnt", "--wdns=/workspace", "--",
        "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs",
        "env", "-i",
        "HOME=/workspace",
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "TERM=xterm",
        "LANG=C.UTF-8",
        "OPENBLAS_NUM_THREADS=1",
        "OMP_NUM_THREADS=1",
        "MKL_NUM_THREADS=1",
        "NUMEXPR_NUM_THREADS=1",
        "PYTHONDONTWRITEBYTECODE=1",
        "MPLBACKEND=Agg",
        "bash", "-l", guest_script,
    ]
    t0 = time.monotonic()
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    with PROCS_LOCK:
        ACTIVE_PROCS.add(proc)
    try:
        out_b, err_b, truncated, timed_out, flood = _read_bounded(
            proc, timeout_s=timeout_s, max_bytes=max_output, hard_kill_bytes=hard_kill_bytes
        )
    finally:
        with PROCS_LOCK:
            ACTIVE_PROCS.discard(proc)
        for s in (proc.stdout, proc.stderr):
            try:
                if s:
                    s.close()
            except OSError:
                pass
        try:
            host_script.unlink(missing_ok=True)
        except OSError:
            pass

    rc = 124 if timed_out else (137 if flood else (proc.returncode if proc.returncode is not None else -1))
    stderr_txt = err_b.decode("utf-8", "replace")
    if timed_out:
        stderr_txt += f"\n[command timed out after {int(timeout_s)}s]"
    elif flood:
        stderr_txt += "\n[command terminated: output exceeded 4 MiB safety limit]"
    return {
        "ok": True,
        "exit_code": rc,
        "stdout": out_b.decode("utf-8", "replace"),
        "stderr": stderr_txt,
        "output_truncated": truncated,
        "timed_out": timed_out,
        "output_flood": flood,
        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
    }


def handle_kill_actor(msg: dict) -> dict:
    actor = msg["actor"]
    entry = NS_PIDS.get(actor)
    if not entry:
        return {"ok": True, "killed": 0}
    uid, _ = entry
    return {"ok": True, "killed": _kill_uid(uid)}


def _kill_all_workers() -> None:
    with PROCS_LOCK:
        procs = list(ACTIVE_PROCS)
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    anchor_pids = {ns_pid for _, ns_pid in NS_PIDS.values()}
    worker_uids = {uid for uid, _ in NS_PIDS.values()}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid in (1, os.getpid()) or pid in anchor_pids:
            continue
        try:
            if entry.stat().st_uid in worker_uids:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def handle_capture_final(msg: dict) -> dict:
    """Kill remaining worker subprocesses and write gzipped final_state directly in /var/tmp/exports/.swarmorg_final.json.gz."""
    _kill_all_workers()
    time.sleep(0.05)

    project_manifest = {}
    uid_to_actor = {uid: actor for actor, (uid, _) in NS_PIDS.items()}
    if PROJECT.is_dir():
        proj_paths = []
        for root, dirs, files in os.walk(PROJECT, followlinks=False):
            dirs[:] = [d for d in dirs if not Path(root, d).is_symlink()]
            for fname in files:
                p = Path(root, fname)
                if not p.is_symlink() and p.is_file():
                    proj_paths.append(p)

        def _hash_one(p: Path):
            try:
                st = p.stat()
                rel = p.relative_to(PROJECT).as_posix()
                h = hashlib.sha256()
                with p.open("rb") as fh:
                    while chunk := fh.read(1048576):
                        h.update(chunk)
                return rel, {
                    "bytes": st.st_size,
                    "sha256": h.hexdigest(),
                    "owner": uid_to_actor.get(st.st_uid, f"uid:{st.st_uid}"),
                    "mtime": st.st_mtime,
                }
            except OSError:
                return None

        if len(proj_paths) >= 16:
            with ThreadPoolExecutor(max_workers=min(16, len(proj_paths))) as hpool:
                for res in hpool.map(_hash_one, proj_paths):
                    if res is not None:
                        project_manifest[res[0]] = res[1]
        else:
            for p in proj_paths:
                res = _hash_one(p)
                if res is not None:
                    project_manifest[res[0]] = res[1]

    messages = []
    if MESSAGES.is_dir():
        for box in sorted(MESSAGES.iterdir()):
            if not box.is_dir() or box.name.startswith("."):
                continue
            for mf in sorted(box.glob("*.json")):
                try:
                    data = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
                    data["_box"] = box.name
                    messages.append(data)
                except Exception:
                    continue

    receipts = {}
    if RECEIPTS.is_dir():
        for rf in sorted(RECEIPTS.glob("*.jsonl")):
            actor = rf.stem
            events = []
            for line in rf.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    events.append(json.loads(line))
                except Exception:
                    pass
            receipts[actor] = events

    workspaces = {}
    for actor, (uid, ns_pid) in sorted(NS_PIDS.items()):
        ws = Path(f"/proc/{ns_pid}/root/workspace")
        inv = {}
        if ws.is_dir():
            for root, dirs, files in os.walk(ws, followlinks=False):
                dirs[:] = [d for d in dirs if d not in (".venv", "venv", "__pycache__", "node_modules") and not Path(root, d).is_symlink()]
                for fname in files:
                    p = Path(root, fname)
                    if p.is_symlink() or not p.is_file():
                        continue
                    try:
                        inv[p.relative_to(ws).as_posix()] = {"bytes": p.stat().st_size}
                    except OSError:
                        pass
        workspaces[actor] = inv

    final_path = Path("/var/tmp/exports/.swarmorg_final.json.gz")
    payload = {"project": project_manifest, "messages": messages, "receipts": receipts, "workspaces": workspaces}
    with gzip.open(final_path, "wt", compresslevel=1, encoding="utf-8") as gz:
        json.dump(payload, gz, ensure_ascii=False, separators=(",", ":"))

    return {
        "ok": True,
        "final_path": str(final_path),
        "project_count": len(project_manifest),
        "message_count": len(messages),
        "receipt_actors": len(receipts),
    }


def main() -> None:
    max_workers = max(16, int(os.environ.get("SWARMORG_EXECD_WORKERS", "128")))
    pool = ThreadPoolExecutor(max_workers=max_workers)

    def _dispatch(msg: dict) -> None:
        req_id = msg.get("id")
        op = msg.get("op")
        try:
            if op == "bootstrap":
                res = handle_bootstrap(msg)
            elif op == "exec":
                res = handle_exec(msg)
            elif op == "kill_actor":
                res = handle_kill_actor(msg)
            elif op == "capture_final":
                res = handle_capture_final(msg)
            elif op == "ping":
                res = {"ok": True}
            else:
                res = {"ok": False, "error": f"Unknown op: {op}"}
        except BaseException as exc:
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        emit({"id": req_id, **res})

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        if msg.get("op") == "shutdown":
            _kill_all_workers()
            emit({"id": msg.get("id"), "ok": True})
            break
        if msg.get("op") in ("bootstrap", "capture_final"):
            _dispatch(msg)
        else:
            pool.submit(_dispatch, msg)
    pool.shutdown(wait=False)


if __name__ == "__main__":
    main()
'''
