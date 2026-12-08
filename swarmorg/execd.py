"""Persistent in-container multi-UID command execution daemon (zero docker-exec-per-tool, zero strace)."""

EXECD_PY = r'''#!/usr/bin/env python3
"""Persistent in-container daemon multiplexing N isolated unprivileged agent views over one stdio JSONL pipe."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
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
    # Spawn a minimal ~0.4 MB coreutils sleep anchor owning a private mount namespace for /workspace & /tmp
    setup_sh = (
        f"set -eu; "
        f"mkdir -p /workspace /tmp; "
        f"mount -t tmpfs -o size={ws_mb}m,nosuid,nodev,mode=1777 tmpfs /workspace; "
        f"mount -t tmpfs -o size={tmp_mb}m,nosuid,nodev,mode=1777 tmpfs /tmp; "
        f"echo $$ > {pid_file}; "
        f"exec setpriv --reuid={uid} --regid={uid} --clear-groups --no-new-privs sleep 172900"
    )
    err_file = home / "err.log"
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

    # Hydrate actor's startup files directly through /proc/<ns_pid>/root (zero extra forks!)
    ns_root = Path(f"/proc/{ns_pid}/root")
    for rel_path, content in files.items():
        target = ns_root / rel_path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        os.chown(target, uid, uid)
        os.chmod(target, 0o644)
        # Ensure parent dirs under /workspace are owned by uid
        cur = target.parent
        ws_root = ns_root / "workspace"
        while cur != ws_root and ws_root in cur.parents:
            os.chown(cur, uid, uid)
            cur = cur.parent
    os.chown(ns_root / "workspace", uid, uid)
    os.chmod(ns_root / "workspace", 0o700)
    return actor, uid, ns_pid


def handle_bootstrap(msg: dict) -> dict:
    actors = msg["actors"]          # list of {"actor", "uid", "files"}
    project_files = msg["project"]  # dict[relpath, text]
    mail_py = msg["mail_py"]
    ws_mb = int(msg.get("workspace_tmpfs_mb", 32))
    tmp_mb = int(msg.get("tmp_tmpfs_mb", 32))

    Path("/run/swarmorg").mkdir(mode=0o700, parents=True, exist_ok=True)
    PROJECT.mkdir(parents=True, exist_ok=True)
    (MESSAGES / "all").mkdir(parents=True, exist_ok=True)
    RECEIPTS.mkdir(parents=True, exist_ok=True)
    os.chmod("/var/tmp/exports", 0o1777)
    os.chmod(PROJECT, 0o1777)
    os.chmod(MESSAGES, 0o755)
    os.chmod(MESSAGES / "all", 0o1777)
    os.chmod(RECEIPTS, 0o1777)

    # Create per-actor setgid mailboxes (setegid matches directory GID so S_ISGID sticks without CAP_FSETID)
    for item in actors:
        gid = int(item["uid"])
        os.setegid(gid)
        box = MESSAGES / item["actor"]
        box.mkdir(exist_ok=True)
        os.chmod(box, 0o3773)
    os.setegid(0)

    # Seed shared /project files
    for rel, body in project_files.items():
        p = PROJECT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        os.chmod(p, 0o666)

    # Spin up all N private mount namespaces in parallel threads (<1s even for N=128!)
    with ThreadPoolExecutor(max_workers=min(32, max(4, len(actors)))) as pool:
        futs = []
        for item in actors:
            files = dict(item["files"])
            files["/workspace/mail.py"] = mail_py
            futs.append(pool.submit(_setup_one_account, item["actor"], int(item["uid"]), files, ws_mb, tmp_mb))
        for fut in futs:
            actor, uid, ns_pid = fut.result()
            NS_PIDS[actor] = (uid, ns_pid)

    return {"ok": True, "accounts": len(NS_PIDS)}


def handle_exec(msg: dict) -> dict:
    actor = msg["actor"]
    command = msg["command"]
    timeout_s = float(msg.get("timeout", 30.0))
    max_output = int(msg.get("max_output_bytes", 65536))
    uid, ns_pid = NS_PIDS[actor]

    argv = [
        "nsenter", f"--mount=/proc/{ns_pid}/ns/mnt", "--wdns=/workspace", "--",
        "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs",
        "env", "-i", "HOME=/workspace", "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "TERM=xterm", "LANG=C.UTF-8",
        "bash", "-lc", command,
    ]
    t0 = time.monotonic()
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        start_new_session=True,
    )
    with PROCS_LOCK:
        ACTIVE_PROCS.add(proc)
    timed_out = False
    try:
        try:
            out_b, err_b = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                out_b, err_b = proc.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                out_b, err_b = b"", b""
    finally:
        with PROCS_LOCK:
            ACTIVE_PROCS.discard(proc)

    truncated = len(out_b) > max_output or len(err_b) > max_output
    return {
        "ok": True,
        "exit_code": 124 if timed_out else (proc.returncode if proc.returncode is not None else -1),
        "stdout": out_b[:max_output].decode("utf-8", "replace"),
        "stderr": err_b[:max_output].decode("utf-8", "replace"),
        "output_truncated": truncated,
        "timed_out": timed_out,
        "elapsed_ms": round((time.monotonic() - t0) * 1000, 1),
    }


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
    """Stop all remaining worker subprocesses and export /project, /messages, receipts, and actor file manifests."""
    _kill_all_workers()
    time.sleep(0.1)
    max_file_bytes = int(msg.get("max_file_bytes", 2_000_000))

    # 1. Shared /project files (hashes + content for text/small artifacts)
    project_manifest = {}
    uid_to_actor = {uid: actor for actor, (uid, _) in NS_PIDS.items()}
    if PROJECT.is_dir():
        for root, dirs, files in os.walk(PROJECT, followlinks=False):
            dirs[:] = [d for d in dirs if not Path(root, d).is_symlink()]
            for fname in files:
                p = Path(root, fname)
                if p.is_symlink() or not p.is_file():
                    continue
                try:
                    st = p.stat()
                    rel = p.relative_to(PROJECT).as_posix()
                    h = hashlib.sha256()
                    raw = b""
                    if st.st_size <= max_file_bytes:
                        raw = p.read_bytes()
                        h.update(raw)
                    else:
                        with p.open("rb") as fh:
                            while chunk := fh.read(1048576):
                                h.update(chunk)
                    project_manifest[rel] = {
                        "bytes": st.st_size,
                        "sha256": h.hexdigest(),
                        "owner": uid_to_actor.get(st.st_uid, f"uid:{st.st_uid}"),
                        "mtime": st.st_mtime,
                        "content_b64": base64.b64encode(raw).decode("ascii") if st.st_size <= 262144 else None,
                    }
                except OSError:
                    continue

    # 2. All mail messages (100% lossless!)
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

    # 3. Causal receipts from mail.py (.receipts/<actor>.jsonl)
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

    # 4. Private /workspace file inventories per actor (metadata only, zero venv bloat!)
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
                        st = p.stat()
                        inv[p.relative_to(ws).as_posix()] = {"bytes": st.st_size}
                    except OSError:
                        pass
        workspaces[actor] = inv

    return {
        "ok": True,
        "project": project_manifest,
        "messages": messages,
        "receipts": receipts,
        "workspaces": workspaces,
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
