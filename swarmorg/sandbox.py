"""Single-container Docker sandbox with embedded multi-UID execd daemon and streaming artifact export."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import resource
import secrets
import select
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

from swarmorg.objectives import CANDIDATE_PATH, MAX_CANDIDATE_BYTES, OBJECTIVES


EXECD_PY = r'''#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor
import ctypes, gzip, hashlib, json, os, resource, select, signal, stat, struct, subprocess, sys, tempfile, threading, time
from pathlib import Path

PROJECT = Path("/var/tmp/exports/project")
PROJECT_PREFIX = "/var/tmp/exports/project/"
WRITE_LOCK, PROCS_LOCK = threading.Lock(), threading.Lock()
NS_PIDS: dict[str, tuple[int, int]] = {}
ANCHOR_PIDS: set[int] = set()
LAST_CAPTURE = {}
ANCHORS: list[subprocess.Popen] = []
ACTIVE_PROCS: set[subprocess.Popen] = set()
ACTIVE_BY_ACTOR: dict[str, int] = {}
ACTOR_LOCKS: dict[str, threading.Lock] = {}
ACTOR_TURNS = {}
MASKED: dict[str, dict[str, int]] = {}
STOPPING = threading.Event()
ISOLATED = False
REMOTE = None
SHARED_GID: int | None = None

CHMOD_SHIM_PY = r"""#!/usr/bin/env python3
import os, re, stat, subprocess, sys

REAL = "/usr/bin/chmod"
PREFIX = "/var/tmp/exports/project"

def _fallback():
    os.execv(REAL, [REAL, *sys.argv[1:]])

def _target_rwx(mode_str: str, cur_mode: int) -> int | None:
    if re.fullmatch(r"[0-7]{3,4}", mode_str):
        val = int(mode_str, 8)
        if len(mode_str) == 4 and (val & 0o7000) and (cur_mode & 0o7000) != (val & 0o7000):
            return None
        return val & 0o777
    if not re.fullmatch(r"[ugoa]*\+[rwxX]+(?:,[ugoa]*\+[rwxX]+)*", mode_str):
        return None
    add = 0
    is_dir = stat.S_ISDIR(cur_mode)
    has_exec = bool(cur_mode & 0o111)
    for clause in mode_str.split(","):
        who, perms = clause.split("+", 1)
        who = who or "a"
        mask = (4 if "r" in perms else 0) | (2 if "w" in perms else 0)
        if "x" in perms or ("X" in perms and (is_dir or has_exec)):
            mask |= 1
        if "u" in who or "a" in who: add |= mask << 6
        if "g" in who or "a" in who: add |= mask << 3
        if "o" in who or "a" in who: add |= mask
    return (cur_mode & 0o777) | add

def _in_project(path: str) -> bool:
    real = os.path.realpath(path)
    return real == PREFIX or real.startswith(PREFIX + "/")

def main() -> int:
    args = sys.argv[1:]
    rec = quiet = end_opts = False
    mode_str = None
    paths: list[str] = []
    for a in args:
        if not end_opts and mode_str is None and a == "--":
            end_opts = True
        elif not end_opts and mode_str is None and a.startswith("-") and len(a) > 1 and not re.fullmatch(r"-[rwxXstugoa,+=0-7]+", a):
            if a in ("-R", "--recursive"): rec = True
            elif a in ("-f", "--silent", "--quiet"): quiet = True
            elif a in ("-Rf", "-fR"): rec = quiet = True
            else: _fallback()
        elif mode_str is None:
            mode_str = a
        else:
            paths.append(a)
    if mode_str is None or not paths or not all(_in_project(p) for p in paths):
        _fallback()
    uid = os.geteuid()
    todo: list[str] = []
    def visit(p: str, is_root: bool) -> bool:
        try:
            st = os.stat(p) if is_root else os.lstat(p)
        except OSError:
            return False
        if not is_root and stat.S_ISLNK(st.st_mode):
            return True
        if not _in_project(p):
            return False
        tgt = _target_rwx(mode_str, st.st_mode)
        if tgt is None:
            return False
        if (st.st_mode & 0o777) != tgt:
            if st.st_uid != uid:
                return False
            todo.append(p)
        if rec and stat.S_ISDIR(st.st_mode):
            try:
                with os.scandir(p) as it:
                    entries = list(it)
            except OSError:
                return False
            for entry in entries:
                if not entry.is_symlink() and not visit(entry.path, False):
                    return False
        return True
    for p in paths:
        if not visit(p, True):
            _fallback()
    if not todo:
        return 0
    flags = (["-f"] if quiet else []) + [mode_str, "--"]
    rc = 0
    for i in range(0, len(todo), 500):
        r = subprocess.run([REAL, *flags, *todo[i:i + 500]])
        if r.returncode:
            rc = r.returncode
    return rc

if __name__ == "__main__":
    sys.exit(main())
"""

def emit(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=obj.get("id") == 0, separators=(",", ":")) + "\n"
    with WRITE_LOCK:
        sys.stdout.write(line); sys.stdout.flush()

class ProjectOpens:
    """Ordered permission checks and writable-close notifications on the shared tmpfs."""
    META = struct.Struct("=IBBHQii")  # linux/fanotify.h: fanotify_event_metadata
    CONTENT, NONBLOCK, CLOEXEC, UNLIMITED_QUEUE = 0x04, 0x02, 0x01, 0x10
    MARK_FILESYSTEM, MARK_ADD, AT_FDCWD = 0x100, 1, -100
    OPEN_PERM, CLOSE_WRITE, OVERFLOW, ALLOW = 0x10000, 0x08, 0x4000, 1
    HASH_LIMIT = 128 * 1024

    def start(self):
        self.actors = {uid: a for a, (uid, _) in NS_PIDS.items()}
        self.seen, self.count, self.close_count, self.error = {}, 0, 0, None
        libc = ctypes.CDLL(None, use_errno=True)
        # OPEN_PERM keeps even a short-lived process present for UID lookup.
        # Mark only the sandbox export tmpfs, never the host or private workspaces.
        flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOATIME
        fd = libc.fanotify_init(self.CONTENT | self.NONBLOCK | self.CLOEXEC | self.UNLIMITED_QUEUE, flags)
        if fd < 0:
            fd = libc.fanotify_init(self.CONTENT | self.NONBLOCK | self.CLOEXEC, flags)
        mask = ctypes.c_uint64(self.OPEN_PERM | self.CLOSE_WRITE)
        if fd < 0 or libc.fanotify_mark(fd, self.MARK_FILESYSTEM | self.MARK_ADD, mask,
                                       self.AT_FDCWD, os.fsencode(PROJECT)) < 0:
            err = ctypes.get_errno()
            if fd >= 0: os.close(fd)
            raise RuntimeError(f"Shared project tracing needs fanotify: {os.strerror(err)}")
        self.wake_r, self.wake_w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.cond = threading.Condition()
        self.epoch = self.requested = 0
        self.done = threading.Event()
        self.worker = threading.Thread(target=self._watch, args=(fd,), daemon=True)
        self.worker.start()

    def _snapshot(self, target, info, relative):
        # Only inspect the kernel-provided regular-file descriptor. Opening the
        # path from this thread would deadlock on our own OPEN_PERM request.
        if not info.st_nlink:
            return {"snapshot": "unlinked"}
        if info.st_size > self.HASH_LIMIT:
            return {"snapshot": "too_large"}
        try:
            data = os.pread(target, info.st_size + 1, 0)
            end = os.fstat(target)
        except OSError:
            return {"snapshot": "unavailable"}
        if (len(data) != info.st_size or end.st_size != info.st_size or
                end.st_ctime_ns != info.st_ctime_ns or end.st_mtime_ns != info.st_mtime_ns):
            return {"snapshot": "changed"}
        evidence = {"snapshot": "hashed", "sha256": hashlib.sha256(data).hexdigest()}
        if REMOTE and relative.startswith("shared.git/refs/"):
            oid = data.strip()
            if len(oid) in (40, 64) and not oid.strip(b"0123456789abcdef"):
                evidence["git_oid"] = oid.decode("ascii")
        return evidence

    def _handle(self, fd, size, version, mask, target, pid):
        if mask & self.OVERFLOW or target < 0:
            raise RuntimeError("Lost project open events")
        try:
            if version != 3 or size < self.META.size or mask not in (self.OPEN_PERM, self.CLOSE_WRITE):
                raise RuntimeError("Unexpected fanotify event")
            raw_path = os.readlink(f"/proc/self/fd/{target}")
            info = os.fstat(target)
            if not raw_path.startswith(PROJECT_PREFIX) or not stat.S_ISREG(info.st_mode):
                return
            relative = raw_path[len(PROJECT_PREFIX):]
            if mask == self.CLOSE_WRITE:
                # The process may already be gone. Never infer a writer from
                # the file owner, a recycled PID, or the last observed opener.
                emit({"id": 0, "op": "project_close_write", "path": relative,
                      "inode": info.st_ino, "pid": pid, "bytes": info.st_size,
                      "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
                      **self._snapshot(target, info, relative)})
                self.close_count += 1
                return
            try:
                uid = os.stat(f"/proc/{pid}").st_uid
            except (FileNotFoundError, ProcessLookupError):
                # A detached child killed during OPEN_PERM never completed open().
                return
            actor = self.actors.get(uid)
            if actor is None:
                return
            turn = ACTOR_TURNS[actor]
            if actor not in self.seen or self.seen[actor][0] != turn:
                self.seen[actor] = (turn, set())
            key = (relative, info.st_ino)
            seen = self.seen[actor][1]
            if key not in seen:
                seen.add(key)
                emit({"id": 0, "op": "project_open", "actor": actor, "turn": turn,
                      "path": relative, "inode": info.st_ino, "pid": pid, "bytes": info.st_size,
                      "mtime_ns": info.st_mtime_ns, "ctime_ns": info.st_ctime_ns,
                      **self._snapshot(target, info, relative)})
                self.count += 1
        finally:
            # Never decide access based on file, actor or study outcome.
            try:
                if mask & self.OPEN_PERM:
                    os.write(fd, struct.pack("=iI", target, self.ALLOW))
            except OSError:
                pass
            finally:
                os.close(target)

    def _watch(self, fd):
        try:
            while True:
                stopping = self.done.is_set()
                with self.cond:
                    target_epoch = self.requested
                while True:
                    try:
                        buf = os.read(fd, 65536)
                    except BlockingIOError:
                        break
                    if not buf:
                        break
                    mv = memoryview(buf)
                    offset, total = 0, len(mv)
                    try:
                        while offset < total:
                            if total - offset < self.META.size:
                                raise RuntimeError("Truncated fanotify event")
                            size, version, _, _, mask, target, pid = self.META.unpack_from(mv, offset)
                            if size < self.META.size or offset + size > total:
                                raise RuntimeError("Invalid fanotify event length")
                            offset += size
                            self._handle(fd, size, version, mask, target, pid)
                    finally:
                        while offset + self.META.size <= total:
                            size, _, _, _, mask, target, _ = self.META.unpack_from(mv, offset)
                            offset += max(size, self.META.size)
                            if target >= 0:
                                try:
                                    if mask & self.OPEN_PERM:
                                        os.write(fd, struct.pack("=iI", target, self.ALLOW))
                                except OSError:
                                    pass
                                finally:
                                    try: os.close(target)
                                    except OSError: pass
                if target_epoch > self.epoch:
                    with self.cond:
                        self.epoch = target_epoch
                        self.cond.notify_all()
                if stopping:
                    break
                ready, _, _ = select.select([fd, self.wake_r], [], [], 0.05)
                if self.wake_r in ready:
                    try:
                        os.read(self.wake_r, 4096)
                    except BlockingIOError:
                        pass
        except BaseException as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            with self.cond:
                self.epoch = -1
                self.cond.notify_all()
            os.close(fd)

    def drain(self):
        if not hasattr(self, "cond"):
            return
        with self.cond:
            if self.epoch < 0:
                return
            self.requested += 1
            want = self.requested
            try:
                os.write(self.wake_w, b"x")
            except OSError:
                pass
            while 0 <= self.epoch < want:
                self.cond.wait(timeout=0.1)

    def stop(self):
        if hasattr(self, "done"):
            self.done.set()
            with self.cond:
                if self.epoch >= 0:
                    try:
                        os.write(self.wake_w, b"x")
                    except OSError:
                        pass
            self.worker.join()
            for pipe_fd in (self.wake_r, self.wake_w):
                try:
                    os.close(pipe_fd)
                except OSError:
                    pass

OPENS = ProjectOpens()

def _setup_one(actor: str, uid: int, encoded_files: list[tuple[str, bytes]], ws_mb: int, tmp_mb: int,
               arm: str | None, masked: dict[str, int]) -> tuple[str, int, int]:
    home = Path(f"/run/swarmorg/{uid}")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    err_file = home / "err.log"
    sh = f"set -eu; mkdir -p /workspace /tmp; mount -t tmpfs -o size={ws_mb}m,nosuid,nodev,mode=1777 tmpfs /workspace; mount -t tmpfs -o size={tmp_mb}m,nosuid,nodev,mode=1777 tmpfs /tmp; echo $$; exec sleep 172900 >/dev/null"
    # Portfolio members get private scratch, sockets and IPC. Only the
    # project directory is shared across members.
    namespaces = ["--mount", "--propagation", "private"]
    if arm:
        namespaces.extend(["--net", "--ipc"])
        private = "set -eu; "
        if arm == "interactive":
            private += f"mkdir {home}/project; mount --bind {PROJECT} {home}/project; "
        for path, size in (("/var/tmp", tmp_mb), ("/dev/shm", 64)):
            private += f"mount -t tmpfs -o size={size}m,nosuid,nodev,mode=1777 tmpfs {path}; "
        private += "mount -t mqueue mqueue /dev/mqueue; "
        if arm == "interactive":
            private += f"mkdir -p {PROJECT}; mount --bind {home}/project {PROJECT}; "
        sh = private + sh
    # Cover the entire task-specific subtree before the first actor can run.
    # Private mounts leave the evaluator's immutable image unchanged. Paths
    # are trusted catalog entries passed as arguments, never shell snippets.
    if masked:
        sh = ('set -e; for dir do mount -t tmpfs -o ro,nosuid,nodev,noexec,size=4k,mode=0555 '
              'tmpfs "$dir"; done; ' + sh)
    with err_file.open("wb") as ef:
        anchor = subprocess.Popen(["unshare", *namespaces, "sh", "-c", sh, "setup", *masked],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=ef, start_new_session=True)
    # Keep live anchors out of subprocess's orphan list (scanned on every Popen).
    ANCHORS.append(anchor)
    with anchor.stdout as ready:
        poller = select.poll()
        poller.register(ready, select.POLLIN)
        pid = ready.readline().strip() if poller.poll(30000) else b""
    if not pid.isdigit():
        err = err_file.read_text(errors='replace')[:300] if err_file.is_file() else ''
        raise RuntimeError(f"Namespace anchor failed for {actor} (rc={anchor.poll()}): {err}")
    ns_pid = int(pid)
    root = Path(f"/proc/{ns_pid}/root")
    ws = root / "workspace"
    owned_dirs: set[Path] = set()
    for rel, raw in encoded_files:
        tgt = root / rel
        parent = tgt.parent
        if parent != ws and parent not in owned_dirs:
            parent.mkdir(parents=True, exist_ok=True)
            cur = parent
            while cur != ws and ws in cur.parents and cur not in owned_dirs:
                os.chown(cur, uid, uid)
                owned_dirs.add(cur)
                cur = cur.parent
        tgt.write_bytes(raw)
        os.chown(tgt, uid, uid); os.chmod(tgt, 0o644)
    os.chown(ws, uid, uid); os.chmod(ws, 0o700)
    return actor, uid, ns_pid

def _read_proc_stat(pid: int) -> bytes | None:
    try:
        fd = os.open(f"/proc/{pid}/stat", os.O_RDONLY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        return os.read(fd, 512)
    except OSError:
        return None
    finally:
        os.close(fd)

def _kill_tree(root_pid: int, target_uid: int | None = None) -> None:
    for _ in range(2):
        children, same_sid = {}, set()
        try:
            sc = os.scandir("/proc")
        except OSError:
            sc = ()
        with sc as entries:
            for e in entries:
                if not e.name.isdigit(): continue
                pid = int(e.name)
                try:
                    if target_uid is not None and pid != root_pid and e.stat(follow_symlinks=False).st_uid != target_uid:
                        continue
                    st = _read_proc_stat(pid)
                    if not st: continue
                    rparen = st.rfind(b")")
                    if rparen < 0: continue
                    f = st[rparen + 2:].split(None, 4)
                    ppid, pgid, sid = int(f[1]), int(f[2]), int(f[3])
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

def _kill_uids(target_uids: set[int], *, wait: bool = False, timeout: float = 5.0) -> int:
    anchors = ANCHOR_PIDS or ({p for _, p in NS_PIDS.values()} | {1, os.getpid()})
    killed = 0
    deadline = time.monotonic() + timeout
    while True:
        alive = 0
        with os.scandir("/proc") as entries:
            for e in entries:
                if not e.name.isdigit(): continue
                pid = int(e.name)
                if pid in anchors: continue
                try:
                    if e.stat(follow_symlinks=False).st_uid not in target_uids: continue
                    st = _read_proc_stat(pid)
                    if not st: continue
                    rparen = st.rfind(b")")
                    if rparen < 0 or st[rparen + 2:rparen + 3] == b"Z": continue
                    alive += 1
                    os.kill(pid, signal.SIGKILL); killed += 1
                except OSError: pass
        if not wait or not alive or time.monotonic() >= deadline:
            return killed
        time.sleep(0.005)

def handle_bootstrap(msg: dict) -> dict:
    global ISOLATED, REMOTE, SHARED_GID
    arm = msg.get("interaction_arm")
    ISOLATED = bool(arm)
    SHARED_GID = int(msg["shared_gid"]) if msg.get("shared_gid") is not None else None
    run_root = Path("/run/swarmorg")
    run_root.mkdir(mode=0o711, parents=True, exist_ok=True)
    os.chmod(run_root, 0o711)
    if SHARED_GID is not None:
        bin_dir = run_root / "bin"
        bin_dir.mkdir(mode=0o711, exist_ok=True)
        os.chmod(bin_dir, 0o711)
        shim = bin_dir / "chmod"
        shim.write_text(CHMOD_SHIM_PY, encoding="utf-8")
        os.chown(shim, 0, 0); os.chmod(shim, 0o555)
    subprocess.run(["mount", "-o", "remount,hidepid=2", "/proc"], capture_output=True)
    PROJECT.mkdir(parents=True, exist_ok=True)
    os.chmod("/var/tmp/exports", 0o1777)
    dir_mode = 0o2777 if SHARED_GID is not None else 0o0777
    if SHARED_GID is not None:
        os.chown(PROJECT, 0, SHARED_GID)
    os.chmod(PROJECT, dir_mode)  # non-sticky so Linux fs.protected_regular=2 allows cross-UID co-authoring
    if msg.get("repository"):
        # Bootstrap an empty bare remote before any participant runs. No host
        # checkout, hook or credential is exposed to the shared workspace.
        REMOTE = str(PROJECT / "shared.git")
        if msg["repository"] != REMOTE or arm != "interactive":
            raise ValueError("Invalid shared repository")
        git = ["git", "-C", REMOTE]
        subprocess.run(["git", "init", "--bare", "--shared=0666", "--initial-branch=main", "--template=", REMOTE],
                       check=True, capture_output=True)
        for name, value in (("core.logAllRefUpdates", "always"), ("gc.auto", "0"), ("receive.autogc", "false")):
            subprocess.run([*git, "config", name, value], check=True, capture_output=True)
        if SHARED_GID is not None:
            os.chown(REMOTE, 0, SHARED_GID)
        os.chmod(REMOTE, dir_mode)
        for item in Path(REMOTE).rglob("*"):
            if SHARED_GID is not None:
                os.chown(item, 0, SHARED_GID)
            os.chmod(item, dir_mode if item.is_dir() else 0o666)
    for rel, body in msg["project"].items():
        p = PROJECT / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        cur = p.parent
        while cur != PROJECT and PROJECT in cur.parents:
            if SHARED_GID is not None:
                os.chown(cur, 0, SHARED_GID)
            os.chmod(cur, dir_mode)
            cur = cur.parent
        p.write_text(body, encoding="utf-8")
        if SHARED_GID is not None:
            os.chown(p, 0, SHARED_GID)
        os.chmod(p, 0o666)
    actors, masked = msg["actors"], msg["masked"]
    ws_mb, tmp_mb = int(msg.get("workspace_tmpfs_mb", 128)), int(msg.get("tmp_tmpfs_mb", 128))
    shared_encoded = [(rel.lstrip("/"), body.encode("utf-8")) for rel, body in msg["shared_files"].items()]
    def setup(it):
        encoded = ([(rel.lstrip("/"), body.encode("utf-8")) for rel, body in it["files"].items()]
                   if "files" in it else shared_encoded)
        return _setup_one(it["actor"], int(it["uid"]), encoded, ws_mb, tmp_mb, arm, masked)
    with ThreadPoolExecutor(max_workers=min(64, max(4, len(actors)))) as pool:
        for actor, uid, ns_pid in pool.map(setup, actors):
            NS_PIDS[actor] = (uid, ns_pid)
            ACTOR_LOCKS[actor] = threading.Lock()
            MASKED[actor] = masked.copy()
    ANCHOR_PIDS.update(ns_pid for _, ns_pid in NS_PIDS.values())
    ANCHOR_PIDS.update((1, os.getpid()))
    OPENS.start()
    result = {"ok": True, "accounts": len(NS_PIDS)}
    if msg["portfolio"]:
        manifest = Path("/opt/swarmorg/benchmarks/manifest.json")
        result["public_sha256"] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    return result

def _kill_group(proc):
    try: os.killpg(proc.pid, signal.SIGKILL)
    except OSError: pass

def capture_candidate(msg):
    """Only inspect the caller's fixed, top-level private result file."""
    actor = msg["actor"]
    uid, pid = NS_PIDS[actor]
    path = f"/proc/{pid}/root" + msg["candidate_path"]
    limit = msg["candidate_bytes"]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != uid:
                return {"candidate_error": "Expected a private regular file"}
            if st.st_size > limit:
                return {"candidate_error": f"Oversized candidate ({st.st_size} bytes, limit {limit})"}
            data = os.read(fd, limit + 1)
            end = os.fstat(fd)
            if len(data) != st.st_size or end.st_ctime_ns != st.st_ctime_ns:
                return {"candidate_error": "Candidate changed during capture"}
        finally:
            os.close(fd)
        text = data.decode("utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as exc:
        return {"candidate_error": f"Cannot read candidate: {type(exc).__name__}"}
    digest = hashlib.sha256(data).digest()
    if msg.get("op") == "snapshot":
        return {"candidate": text}
    if LAST_CAPTURE.get(actor) == digest:
        return {}
    LAST_CAPTURE[actor] = digest
    return {"candidate": text}

def output_stream(result, name, raw, limit, ns_pid, uid):
    text = raw.decode("utf-8", "replace")
    if limit and len(text) > limit:
        # Store the actual bytes privately. Only a bounded preview crosses the
        # daemon socket and enters the member's accumulating prompt.
        ws = f"/proc/{ns_pid}/root/workspace"
        try:
            with tempfile.NamedTemporaryFile(dir=ws, prefix=f".{name}-", delete=False) as out:
                out.write(raw)
                out.flush()
                os.fchown(out.fileno(), uid, uid)
            result.setdefault("output_files", {})[name] = "/workspace/" + Path(out.name).name
        except OSError as exc:
            result.setdefault("output_save_error", {})[name] = exc.strerror
        marker = "\n...[preview]...\n"
        keep = limit - len(marker)
        text = (text[:keep // 2] + marker + text[-(keep - keep // 2):]) if keep > 0 else text[:limit]
        result["output_truncated"] = True
    result[name] = text

def handle_exec(msg: dict) -> dict:
    if STOPPING.is_set():
        return {"ok": False, "error": "execd process closed"}
    actor = msg["actor"]
    uid, ns_pid = NS_PIDS[actor]
    actor_lock = ACTOR_LOCKS[actor]
    timeout_s = float(msg.get("timeout", 30.0))
    max_b, kill_b = int(msg.get("max_output_bytes", 65536)), int(msg.get("hard_kill_output_bytes", 4 * 1024 * 1024))
    preview = msg.get("preview_chars")
    if preview:
        max_b = kill_b
    pre = ["umask 000"]
    if SHARED_GID is not None:
        pre.insert(0, 'export PATH="/run/swarmorg/bin:$PATH"')
    if (ml := int(msg.get("command_memory_limit_mb", 0))) > 0: pre.append(f"ulimit -v {ml * 1024} 2>/dev/null || true")
    if (nl := int(msg.get("command_nproc_limit", 0))) > 0: pre.append(f"ulimit -u {nl} 2>/dev/null || true")
    script = ("; ".join(pre) + "\n" + msg["command"] + "\n").encode("utf-8")
    sfd = os.memfd_create("cmd", os.MFD_CLOEXEC)
    ro, wo = os.pipe2(os.O_CLOEXEC)
    re_fd, we = os.pipe2(os.O_CLOEXEC)
    try:
        view = memoryview(script)
        while view:
            view = view[os.write(sfd, view):]
        os.lseek(sfd, 0, os.SEEK_SET)
        os.fchown(sfd, uid, uid); os.fchmod(sfd, 0o400)
        os.fchown(wo, uid, uid)
        os.fchown(we, uid, uid)
        argv = [
            "nsenter", f"--mount=/proc/{ns_pid}/ns/mnt",
            *([f"--net=/proc/{ns_pid}/ns/net", f"--ipc=/proc/{ns_pid}/ns/ipc"] if ISOLATED else []),
            "--wdns=/workspace", "--",
            "setpriv", f"--reuid={uid}", f"--regid={uid}",
            *([f"--groups={SHARED_GID}"] if SHARED_GID is not None else ["--clear-groups"]),
            "--no-new-privs",
            "env", "-i", "HOME=/workspace", "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            *([f"GIT_AUTHOR_NAME={actor}", f"GIT_COMMITTER_NAME={actor}",
               f"GIT_AUTHOR_EMAIL={actor}@swarm.invalid", f"GIT_COMMITTER_EMAIL={actor}@swarm.invalid"] if REMOTE else []),
            "TERM=xterm", "LANG=C.UTF-8", "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1",
            "MKL_NUM_THREADS=1", "NUMEXPR_NUM_THREADS=1",
            "NPY_DISABLE_CPU_FEATURES=X86_V3,X86_V4,AVX512_ICL,AVX512_SPR",
            "PYTHONDONTWRITEBYTECODE=1", "MPLBACKEND=Agg",
            "bash", "-l", f"/proc/self/fd/{sfd}",
        ]
        t0 = time.monotonic()
        with actor_lock:
            # Eligibility uses the runner's queue clock. A command launched
            # before opening sees the old view until its next shell call.
            masked = MASKED[actor]
            for path, release in list(masked.items()):
                if msg["cohort_elapsed"] >= release:
                    subprocess.run(["nsenter", f"--mount=/proc/{ns_pid}/ns/mnt", "--",
                                    "umount", "-inl", "--", path], check=True,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
                    del masked[path]
            ACTOR_TURNS[actor] = msg["turn"]
            if msg.get("per_command_opens"):
                # A failed first shell and a successful retry may open the
                # same inode in a single turn. Drain occurs before actor unlock.
                OPENS.seen.pop(actor, None)
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=wo, stderr=we, pass_fds=(sfd,), start_new_session=True)
            with PROCS_LOCK:
                ACTIVE_PROCS.add(proc)
                ACTIVE_BY_ACTOR[actor] = ACTIVE_BY_ACTOR.get(actor, 0) + 1
                if STOPPING.is_set(): _kill_group(proc)  # Capture raced Popen.
    except BaseException:
        for fd in (ro, re_fd):
            try: os.close(fd)
            except OSError: pass
        raise
    finally:
        for fd in (wo, we, sfd):
            try: os.close(fd)
            except OSError: pass
    out_b, err_b, tot_o, tot_e, timed_out, flood = bytearray(), bytearray(), 0, 0, False, False
    fo, fe = ro, re_fd
    try:
        os.set_blocking(fo, False); os.set_blocking(fe, False)
        open_fds, poller, deadline = {fo, fe}, select.poll(), time.monotonic() + timeout_s
        for fd in open_fds: poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
        while open_fds and not STOPPING.is_set():
            rem = deadline - time.monotonic()
            if rem <= 0: timed_out = True; break
            exited = proc.poll() is not None
            try: evs = poller.poll(max(1, int(min(0.05 if exited else 0.2, rem) * 1000)))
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
        # Redirecting or closing both streams is not the end of the command.
        if not (timed_out or flood):
            try: proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired: timed_out = True
        if timed_out or flood:
            _kill_group(proc)
            for _ in range(2):
                _kill_tree(proc.pid, uid)
                try:
                    proc.wait(timeout=2.0)
                    break
                except subprocess.TimeoutExpired: pass
    except BaseException:
        _kill_group(proc)
        try: proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired: pass
        raise
    finally:
        # Enforce the per-command timeout even when a command detaches background jobs.
        _kill_group(proc)
        if proc.poll() is None:
            try: proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired: pass
        with actor_lock:
            with PROCS_LOCK:
                ACTIVE_PROCS.discard(proc)
                rem_actor = ACTIVE_BY_ACTOR.get(actor, 1) - 1
                if rem_actor <= 0:
                    ACTIVE_BY_ACTOR.pop(actor, None)
                else:
                    ACTIVE_BY_ACTOR[actor] = rem_actor
            if rem_actor <= 0:
                _kill_uids({uid}, wait=True)
                OPENS.drain()
        for fd in (fo, fe):
            try: os.close(fd)
            except OSError: pass
    rc = 124 if timed_out else (137 if flood else (proc.returncode if proc.returncode is not None else -1))
    result = {"ok": True, "exit_code": rc, "output_truncated": (tot_o > max_b or tot_e > max_b or flood),
              "timed_out": timed_out, "output_flood": flood, "elapsed_ms": round((time.monotonic() - t0) * 1000, 1)}
    output_stream(result, "stdout", out_b, preview, ns_pid, uid)
    output_stream(result, "stderr", err_b, preview, ns_pid, uid)
    if timed_out:
        result["stderr"] += f"\n[command timed out after {int(timeout_s)}s]"
    elif flood:
        result["stderr"] += "\n[command terminated: output exceeded 4 MiB safety limit]"
    return result

def stop_commands(pool, kill_pool=None, snap_pool=None) -> None:
    if STOPPING.is_set(): return
    STOPPING.set()
    with PROCS_LOCK:
        for p in ACTIVE_PROCS: _kill_group(p)
    # Drain queued and mid-launch requests before the last sweep and snapshot.
    if pool is not None:
        pool.shutdown(wait=True)
    if snap_pool is not None:
        snap_pool.shutdown(wait=True)
    if kill_pool is not None:
        kill_pool.shutdown(wait=True)
    _kill_uids({u for u, _ in NS_PIDS.values()}, wait=True)
    OPENS.stop()

def handle_capture_final() -> dict:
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
        with ThreadPoolExecutor(max_workers=min(32, max(1, len(paths)))) as hp:
            for r in hp.map(_h, paths):
                if r: proj[r[0]] = r[1]
    def _scan_ws(item: tuple[str, tuple[int, int]]) -> tuple[str, dict]:
        actor, (_, ns_pid) = item
        ws, inv = Path(f"/proc/{ns_pid}/root/workspace"), {}
        if ws.is_dir():
            for root, dirs, files in os.walk(ws, followlinks=False):
                dirs[:] = [d for d in dirs if d not in (".venv", "venv", "__pycache__") and not Path(root, d).is_symlink()]
                for f in files:
                    p = Path(root, f)
                    if not p.is_symlink() and p.is_file():
                        try: inv[p.relative_to(ws).as_posix()] = {"bytes": p.stat().st_size}
                        except OSError: pass
        return actor, inv
    items = sorted(NS_PIDS.items())
    if len(items) > 8:
        with ThreadPoolExecutor(max_workers=min(32, len(items))) as wp:
            ws_map = dict(wp.map(_scan_ws, items))
    else:
        ws_map = dict(map(_scan_ws, items))
    fpath = Path("/var/tmp/exports/.swarmorg_final.json.gz")
    with gzip.open(fpath, "wt", compresslevel=1, encoding="utf-8") as gz:
        json.dump({"project": proj, "workspaces": ws_map}, gz, ensure_ascii=False, separators=(",", ":"))
    return {"ok": True, "final_path": str(fpath), "project_count": len(proj),
            "project_open_count": OPENS.count, "project_close_write_count": OPENS.close_count,
            "project_open_error": OPENS.error}

def _raise_nofile(minimum: int = 65536) -> None:
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = minimum if hard == resource.RLIM_INFINITY else min(hard, max(soft, minimum))
        if target > soft:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    except (OSError, ValueError):
        pass

def main() -> None:
    _raise_nofile()
    pool: ThreadPoolExecutor | None = None
    snap_pool: ThreadPoolExecutor | None = None
    kill_pool: ThreadPoolExecutor | None = None
    def _ensure_pools(n_actors: int = 64) -> None:
        nonlocal pool, snap_pool, kill_pool
        if pool is None:
            pool = ThreadPoolExecutor(max_workers=max(256, n_actors + 64))
            snap_pool = ThreadPoolExecutor(max_workers=min(128, max(16, n_actors // 4)))
            kill_pool = ThreadPoolExecutor(max_workers=min(64, max(16, n_actors // 8)))
    def _go(m: dict) -> None:
        op = m.get("op")
        try:
            if op == "bootstrap":
                res = handle_bootstrap(m)
                _ensure_pools(len(NS_PIDS))
            elif op == "exec":
                res = handle_exec(m)
                if res["ok"] and m.get("candidate_path"):
                    res.update(capture_candidate(m))
            elif op == "snapshot":
                res = {"ok": True, **capture_candidate(m)}
            elif op == "kill_actor" and m["actor"] in NS_PIDS:
                res = {"ok": True, "killed": _kill_uids({NS_PIDS[m["actor"]][0]})}
            elif op == "capture_final":
                stop_commands(pool, kill_pool, snap_pool)
                res = handle_capture_final()
            else:
                res = {"ok": False, "error": f"Unknown op: {op}"}
        except BaseException as exc:
            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        emit({"id": m.get("id"), **res})
    try:
        for raw in sys.stdin:
            if not (line := raw.strip()): continue
            m = json.loads(line)
            op = m.get("op")
            if op == "shutdown":
                emit({"id": m.get("id"), "ok": True}); break
            if STOPPING.is_set():
                emit({"id": m.get("id"), "ok": False, "error": "execd process closed"})
            elif op in ("bootstrap", "capture_final"):
                _go(m)
            elif op == "kill_actor":
                _ensure_pools()
                kill_pool.submit(_go, m)
            elif op == "snapshot":
                _ensure_pools()
                snap_pool.submit(_go, m)
            else:
                _ensure_pools()
                pool.submit(_go, m)
    finally:
        stop_commands(pool, kill_pool, snap_pool)
        for anchor in ANCHORS: anchor.kill()
        for anchor in ANCHORS: anchor.wait()

if __name__ == "__main__":
    main()
'''

_DOCKER_CACHE_LOCK = threading.Lock()
_IMAGE_CACHE: dict[str, str] = {}
_SEC_OPTS: list[str] | None = None
_UID_LOCK = threading.Lock()
_NEXT_UID = 100_000 + (os.getpid() % 16_384) * 65_536 + secrets.randbelow(32_768)


def _alloc_uid_block(count: int) -> int:
    """Allocate non-overlapping host-kernel UID ranges so RLIMIT_NPROC never collides across concurrent cohorts."""
    global _NEXT_UID
    with _UID_LOCK:
        base = _NEXT_UID
        _NEXT_UID += max(256, count + 16)
        if _NEXT_UID > 1_800_000_000:
            _NEXT_UID = 100_000 + secrets.randbelow(65_536)
        return base


def resolve_docker_image(configured: str) -> str:
    # Cohorts start on different worker threads, often all with the same image.
    with _DOCKER_CACHE_LOCK:
        if configured not in _IMAGE_CACHE:
            _IMAGE_CACHE[configured] = _inspect_image(configured)
        return _IMAGE_CACHE[configured]


def _inspect_image(configured: str) -> str:
    # A plain Python image lacks the scientific toolchain and is not an equivalent study condition.
    res = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", configured],
                         capture_output=True, text=True, timeout=10)
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    raise RuntimeError(f"Cannot inspect Docker image {configured!r}: {res.stderr.strip()[:300]}. "
                       "Build the default with `docker build -t swarmorg-sci:latest .`.")


def _sec_opts() -> list[str]:
    global _SEC_OPTS
    with _DOCKER_CACHE_LOCK:
        if _SEC_OPTS is None:
            _SEC_OPTS = []
            try:
                sec = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .SecurityOptions}}"], text=True, timeout=10))
                if any(str(o).split(",")[0] == "name=apparmor" for o in (sec or [])):
                    _SEC_OPTS.append("--security-opt=apparmor=unconfined")
            except Exception:
                pass
        return list(_SEC_OPTS)


def _cgroup_limits() -> list[int]:
    """Finite memory ceilings on the runner and its ancestors (v2 or v1)."""
    root = Path("/sys/fs/cgroup")
    paths = {root / "memory.max", root / "memory/memory.limit_in_bytes"}
    try:
        groups = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        groups = []
    for line in groups:
        _, controllers, relative = line.split(":", 2)
        if controllers and "memory" not in controllers.split(","):
            continue
        mount, name = (root / "memory", "memory.limit_in_bytes") if controllers else (root, "memory.max")
        if ".." in Path(relative).parts:
            continue
        group = mount / relative.lstrip("/")
        while group != mount:
            paths.add(group / name)
            group = group.parent
    limits = []
    for path in paths:
        try:
            limits.append(int(path.read_text().strip()))
        except (OSError, ValueError):  # No controller, or an unbounded "max".
            pass
    return limits


def sandbox_budget_mb(cfg: dict[str, Any], *, docker: bool = False) -> int:
    """One pool per invocation; preview works without contacting Docker."""
    ceilings = [os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"), *_cgroup_limits()]
    if docker:
        try:
            ceilings.append(int(subprocess.check_output(
                ["docker", "info", "--format", "{{.MemTotal}}"], text=True, timeout=10)))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise RuntimeError("Cannot determine Docker memory capacity") from exc
    return int(min(ceilings) * cfg["sandbox"]["host_memory_fraction"]) // (1024 * 1024)


def compute_account_memory_mb(cfg: dict[str, Any], population: int, *, budget_mb: int | None = None) -> int:
    sb = cfg["sandbox"]
    if budget_mb is None:
        budget_mb = sandbox_budget_mb(cfg)
    sched_cap = int((cfg.get("scheduler") or {}).get("max_concurrent_agents", population))
    share = budget_mb // max(population, sched_cap)
    return max(sb["account_memory_min_mb"], min(sb["account_memory_default_mb"], share))


def compute_container_memory_mb(cfg: dict[str, Any], population: int, *, budget_mb: int | None = None) -> int:
    total = compute_account_memory_mb(cfg, population, budget_mb=budget_mb) * population
    return max(total, cfg["sandbox"]["command_memory_limit_mb"])


@contextmanager
def _export_file(path: Path):
    """Preserve partial output, but publish only a successful, closed stream."""
    if path.exists():
        raise FileExistsError(path)
    partial = path.with_name(f".{path.name}.partial")
    with partial.open("xb") as fh:
        yield fh
    os.link(partial, path)
    partial.unlink()


class SwarmOrgSandbox:
    @staticmethod
    def resolve_image(cfg: dict[str, Any]) -> str:
        return resolve_docker_image(cfg["sandbox"]["image"])

    def __init__(self, cohort_inputs: dict[str, Any], cfg: dict[str, Any], *, budget_mb: int | None = None):
        self.inputs, self.cfg = cohort_inputs, cfg
        self._portfolio = cohort_inputs["task_id"] == "portfolio"
        self._release_start: float | None = None
        self.budget_mb = budget_mb
        self.population = int(cohort_inputs["population"])
        self.name = f"swarmorg-{secrets.token_hex(6)}"
        self.image_id = resolve_docker_image(cfg["sandbox"]["image"])
        self.proc: subprocess.Popen | None = None
        self._wlock, self._plock = threading.Lock(), threading.Lock()
        self._send_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="swarmorg-rpc")
        self._pending: dict[int, tuple[asyncio.AbstractEventLoop | None, Any]] = {}
        self._disconnected = False
        self.on_project_open = None
        self.on_project_close_write = None
        self._open_count = 0
        self._close_write_count = 0
        self._seq, self._closed, self.startup_seconds = 0, False, 0.0

    def start(self) -> dict[str, Any]:
        if self._closed or self.proc:
            raise RuntimeError("Sandbox already started or closed")
        try:
            return self._start()
        except BaseException:
            self.close()
            raise

    def _start(self) -> dict[str, Any]:
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            want = max(65536, self.population * 8)
            target = want if hard == resource.RLIM_INFINITY else min(hard, max(soft, want))
            if target > soft:
                resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
        except (OSError, ValueError):
            pass
        t0, sb = time.monotonic(), self.cfg["sandbox"]
        isolated = self._portfolio or "research_task" in self.cfg
        arm = ("solo" if self.population == 1 else "interactive") if isolated else None
        mode = "solo" if arm == "solo" else "native"
        if (self.cfg.get("interaction_arm", arm) != arm or self.inputs["comms_mode"] != mode
                or self.cfg["comms"]["mode"] != mode
                or bool(self.inputs.get("repository")) != (arm == "interactive")):
            raise ValueError("Mismatched workspace isolation")
        masked = {}
        if self._portfolio:
            for task, project in self.inputs["objective"]["projects"].items():
                directory = OBJECTIVES[task].benchmark_dir
                if directory and project["release_seconds"]:
                    masked[directory] = project["release_seconds"]
        mem_mb = compute_account_memory_mb(self.cfg, self.population, budget_mb=self.budget_mb)
        container_mem_mb = compute_container_memory_mb(self.cfg, self.population, budget_mb=self.budget_mb)
        run_mb = max(4, (self.population * 32 + 1023) // 1024)
        cmd = [
            "docker", "run", "-d", "--rm", "--name", self.name,
            "--label", "org.swarmorg.managed=true", "--label", f"org.swarmorg.owner-pid={os.getpid()}",
            "--network=none", "--init", "--cap-drop=ALL",
            *(["--read-only"] if arm else []),
            "--cap-add=SYS_ADMIN", "--cap-add=SYS_CHROOT", "--cap-add=SYS_PTRACE",
            "--cap-add=SETUID", "--cap-add=SETGID", "--cap-add=CHOWN", "--cap-add=FOWNER",
            "--cap-add=DAC_OVERRIDE", "--cap-add=DAC_READ_SEARCH", "--cap-add=KILL",
            "--security-opt=no-new-privileges", *_sec_opts(),
            f"--memory={container_mem_mb}m",
            f"--pids-limit={int(sb.get('pids_per_agent', 64)) * self.population + 128}",
            "--tmpfs", f"/run/swarmorg:rw,exec,nosuid,nodev,size={run_mb}m,mode=0711",
            "--tmpfs", "/workspace:rw,exec,nosuid,nodev,size=1m,mode=0700",
            "--tmpfs", f"/var/tmp/exports:rw,exec,nodev,size={int(sb.get('exports_tmpfs_mb', 1024))}m,mode=1777",
            self.image_id, "sleep", "infinity",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError(f"docker run failed: {res.stderr[-800:]}")
        stage = subprocess.run(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "sh", "-c", "mkdir -p /run/swarmorg && chmod 711 /run/swarmorg && cat > /run/swarmorg/execd.py && chmod 700 /run/swarmorg/execd.py"],
            input=EXECD_PY.encode(), capture_output=True, timeout=30,
        )
        if stage.returncode != 0:
            raise RuntimeError(f"Failed staging execd: {stage.stderr.decode('utf-8', 'replace')[-400:]}")
        self.proc = subprocess.Popen(
            ["docker", "exec", "-i", "--user", "0:0", self.name, "python3", "-I", "-u", "/run/swarmorg/execd.py"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        # Buffer stdout so reading a long JSONL reply doesn't issue a syscall per byte.
        os.set_blocking(self.proc.stdin.fileno(), False)
        threading.Thread(target=self._read_loop, daemon=True).start()
        use_shared_gid = arm != "solo" and self.population > 1
        uid_block = _alloc_uid_block(self.population + (1 if use_shared_gid else 0))
        shared_gid = uid_block if use_shared_gid else None
        uid_base = uid_block + (1 if use_shared_gid else 0)
        # Identical inputs travel once, but are written into each private workspace.
        startup = self.inputs["startup"]
        shared = startup[self.inputs["actors"][0]]
        actors = []
        for i, actor in enumerate(self.inputs["actors"]):
            entry = {"actor": actor, "uid": uid_base + i}
            if startup[actor] != shared:
                entry["files"] = startup[actor]
            actors.append(entry)
        boot = self._call_sync({
            "op": "bootstrap",
            "interaction_arm": arm,
            "shared_gid": shared_gid,
            "portfolio": self._portfolio, "masked": masked,
            "actors": actors, "shared_files": shared,
            "project": self.inputs["project_artifacts"],
            "repository": self.inputs.get("repository"),
            "workspace_tmpfs_mb": int(sb.get("workspace_tmpfs_mb", 128)),
            "tmp_tmpfs_mb": int(sb.get("tmp_tmpfs_mb", 128)),
        }, timeout=max(90.0, 0.25 * self.population))
        if not boot.get("ok"):
            raise RuntimeError(f"execd bootstrap failed: {boot}")
        self.startup_seconds = round(time.monotonic() - t0, 3)
        return {"container": self.name, "image_id": self.image_id, "population": self.population,
                "account_memory_mb": mem_mb, "container_memory_mb": container_mem_mb,
                **({"public_sha256": boot["public_sha256"]} if self._portfolio else {}),
                "startup_seconds": self.startup_seconds}

    @staticmethod
    def _deliver(loop, slot, msg: dict) -> None:
        if loop:
            try:
                loop.call_soon_threadsafe(lambda: None if slot.done() else slot.set_result(msg))
            except RuntimeError:
                pass
        else:
            slot["result"] = msg
            slot["event"].set()

    def _disconnect(self) -> None:
        with self._plock:
            self._disconnected = True
            pending, self._pending = self._pending, {}
        for loop, slot in pending.values():
            self._deliver(loop, slot, {"ok": False, "error": "execd process closed"})

    def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            for raw in self.proc.stdout:
                if raw.isspace():
                    continue
                msg = json.loads(raw)
                if not isinstance(msg, dict) or not isinstance(msg.get("id"), int):
                    break
                if msg["id"] == 0 and msg.get("op") == "project_open":
                    if self.on_project_open is not None:
                        self.on_project_open(msg)
                    self._open_count += 1
                    continue
                if msg["id"] == 0 and msg.get("op") == "project_close_write":
                    if self.on_project_close_write is not None:
                        self.on_project_close_write(msg)
                    self._close_write_count += 1
                    continue
                with self._plock:
                    waiter = self._pending.pop(msg["id"], None)
                if waiter:
                    self._deliver(*waiter, msg)
        except (OSError, ValueError):
            pass
        finally:
            self._disconnect()

    def _register(self, loop, slot) -> int:
        with self._plock:
            if self._closed or self._disconnected:
                raise RuntimeError("execd process closed")
            self._seq += 1
            self._pending[self._seq] = (loop, slot)
            return self._seq

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc and self.proc.stdin
        raw = memoryview((json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        with self._wlock:
            # A cancelled to_thread caller can leave its worker queued on this lock.
            with self._plock:
                if payload["id"] and payload["id"] not in self._pending:
                    return
            fd = self.proc.stdin.fileno()
            deadline = time.monotonic() + 15
            while raw:
                try:
                    raw = raw[os.write(fd, raw):]
                except BlockingIOError:
                    pass
                if not raw:
                    break
                remaining = deadline - time.monotonic()
                poller = select.poll()
                poller.register(fd, select.POLLOUT)
                if remaining <= 0 or not poller.poll(int(remaining * 1000)):
                    # An incomplete JSON line cannot be safely retried on this pipe.
                    self.proc.kill()
                    raise TimeoutError("execd stopped accepting requests")

    def _call_sync(self, payload: dict[str, Any], *, timeout: float = 60.0) -> dict[str, Any]:
        slot = {"event": threading.Event(), "result": None}
        rid = self._register(None, slot)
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
        rid = self._register(loop, fut)
        try:
            async with asyncio.timeout(timeout):
                await loop.run_in_executor(self._send_pool, self._send, {"id": rid, **payload})
                return await fut
        finally:
            with self._plock:
                self._pending.pop(rid, None)

    def start_releases(self, started: float) -> None:
        """Use the same monotonic epoch as EvaluationQueue, excluding sandbox setup."""
        if self._release_start is not None:
            raise RuntimeError("Release clock already started")
        self._release_start = started

    async def exec_command(self, actor: str, command: str, *, timeout: float = 30.0, turn: int = 0,
                           candidate_path: str | None = CANDIDATE_PATH) -> dict[str, Any]:
        if "\x00" in command:
            return {"ok": True, "exit_code": 2, "stdout": "", "stderr": "NUL byte in command", "output_truncated": False}
        sb = self.cfg["sandbox"]
        return await self._call({
            "op": "exec", "actor": actor, "turn": turn, "command": command, "timeout": timeout,
            "preview_chars": self.cfg["max_tool_output_chars"] if "research_task" in self.cfg else None,
            "per_command_opens": self.cfg.get("portfolio", {}).get("history_trigger") == "shared_open",
            "cohort_elapsed": 0 if self._release_start is None else time.monotonic() - self._release_start,
            "candidate_path": candidate_path,
            "candidate_bytes": self.inputs.get("objective", {}).get("candidate_bytes", MAX_CANDIDATE_BYTES),
            "command_memory_limit_mb": sb["command_memory_limit_mb"],
            "command_nproc_limit": sb["command_nproc_limit"],
        }, timeout + max(60.0, timeout))

    async def snapshot(self, actor: str, task: str) -> dict:
        """Use only a registered top-level private path, never an agent path."""
        path = self.inputs["objective"]["projects"][task]["path"]
        if not self._portfolio or Path(path).parent != Path("/workspace"):
            raise ValueError("Invalid submission path")
        return await self._call({"op": "snapshot", "actor": actor, "candidate_path": path,
                                 "candidate_bytes": MAX_CANDIDATE_BYTES}, 30)

    async def kill_actor(self, actor: str) -> dict[str, Any]:
        if self._closed or not self.proc or self.proc.poll() is not None:
            return {"ok": True, "killed": 0}
        return await self._call({"op": "kill_actor", "actor": actor}, 30)

    def export_final(self, out_dir: Path) -> dict[str, Any]:
        scale_timeout = max(120.0, 0.25 * self.population)
        res = self._call_sync({"op": "capture_final"}, timeout=scale_timeout)
        if not res.get("ok"):
            raise RuntimeError(f"capture_final failed: {res}")
        with _export_file(out_dir / "final_state.json.gz") as fh:
            subprocess.run(["docker", "exec", self.name, "cat", res["final_path"]], stdout=fh, stderr=subprocess.PIPE, check=True, timeout=max(60, int(0.15 * self.population)))
        with _export_file(out_dir / "project.tar.gz") as fh:
            self._export_project(fh)
        if res.get("project_open_error") or res.get("project_open_count") != self._open_count:
            raise RuntimeError(f"Incomplete project open history: {res.get('project_open_error') or 'count mismatch'}")
        if res.get("project_close_write_count") != self._close_write_count:
            raise RuntimeError("Incomplete project writable-close history")
        return res

    def _export_project(self, fh) -> None:
        tar_timeout = max(120, int(0.25 * self.population))
        cmd = ["docker", "exec", self.name, "tar", "-C", "/var/tmp/exports"]
        comp = shutil.which("pigz") or shutil.which("gzip")
        if not comp:
            subprocess.run([*cmd, "-czf", "-", "project"], stdout=fh, stderr=subprocess.PIPE, check=True, timeout=tar_timeout)
            return

        # Tar can fill its stderr pipe before gzip sees EOF. Spool diagnostics
        # separately; run() reaps gzip on timeout, and the context reaps tar.
        with tempfile.TemporaryFile() as err, subprocess.Popen(
            [*cmd, "-cf", "-", "project"], stdout=subprocess.PIPE, stderr=err,
        ) as tar:
            try:
                cp = subprocess.run([comp, "-1"], stdin=tar.stdout, stdout=fh, stderr=subprocess.PIPE, timeout=tar_timeout)
                tar.stdout.close()
                if cp.returncode:
                    tar.kill()
                tar.wait(timeout=60)
            except BaseException:
                tar.kill()
                raise
            if tar.returncode or cp.returncode:
                err.seek(0)
                detail = err.read(200).decode("utf-8", "replace")
                raise RuntimeError(f"project.tar.gz export failed: {detail} {cp.stderr[:200].decode('utf-8', 'replace')}")

    def close(self) -> None:
        with self._plock:
            if self._closed:
                return
            self._closed = True
        self._disconnect()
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
            self._send_pool.shutdown(wait=False, cancel_futures=True)
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=30)
