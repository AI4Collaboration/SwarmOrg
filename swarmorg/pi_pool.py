"""Sharded Node.js Pi SDK session pool with zero-thread asyncio event routing."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any

REPO = Path(__file__).resolve().parents[1]
PI_DIR = REPO / "pi"
POOL_JS = PI_DIR / "pool.mjs"

PREAMBLE = (
    "You help the user complete their work by reading files, running commands "
    "and using the available tools."
)
SETTINGS = {
    "compaction": {"enabled": False},
    "cacheWarming": "off",
    "enableInstallTelemetry": False,
    "retry": {
        "enabled": True,
        "maxRetries": 2,
        "baseDelayMs": 3000,
        "maxAgentDelayMs": 30000,
        "provider": {"maxRetries": 0},
    },
}
COMPAT = {
    "supportsStrictMode": True,
    "supportsLongCacheRetention": False,
    "supportsDeveloperRole": True,
}


def node_binary() -> str:
    val = os.environ.get("SWARMORG_NODE") or shutil.which("node")
    if not val:
        raise RuntimeError("Node.js >= 22.19 is required for pi-sdk harness")
    return val


class _Shard:
    def __init__(self, shard_idx: int):
        self.shard_idx = shard_idx
        self.lock = threading.Lock()
        self.slots: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = {}
        self.closed_events: dict[str, threading.Event] = {}
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", "/tmp"),
            "PI_OFFLINE": "1",
            "PI_TELEMETRY": "0",
            "PI_SKIP_VERSION_CHECK": "1",
        }
        self.proc = subprocess.Popen(
            [node_binary(), str(POOL_JS)],
            cwd=PI_DIR, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._err_drain = threading.Thread(target=self._drain_stderr, daemon=True)
        self._reader.start()
        self._err_drain.start()

    def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        for _ in self.proc.stderr:
            pass

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get("type") == "pool_closed":
                break
            slot_id = msg.pop("slot", None)
            if not slot_id:
                continue
            with self.lock:
                entry = self.slots.get(slot_id)
                cev = self.closed_events.get(slot_id)
            if msg.get("type") == "closed":
                if cev is not None:
                    cev.set()
                continue
            if entry is not None:
                loop, q = entry
                try:
                    loop.call_soon_threadsafe(q.put_nowait, msg)
                except RuntimeError:
                    pass
        rc = self.proc.wait()
        with self.lock:
            rem = list(self.slots.values())
            self.slots.clear()
            for cev in self.closed_events.values():
                cev.set()
        for loop, q in rem:
            try:
                loop.call_soon_threadsafe(q.put_nowait, {"type": "exited", "returncode": rc})
            except RuntimeError:
                pass

    def send(self, slot_id: str, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        data = (json.dumps({**msg, "slot": slot_id}, separators=(",", ":")) + "\n").encode("utf-8")
        with self.lock:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def attach(self, slot_id: str, loop: asyncio.AbstractEventLoop, q: asyncio.Queue) -> None:
        with self.lock:
            self.slots[slot_id] = (loop, q)
            self.closed_events[slot_id] = threading.Event()

    def detach(self, slot_id: str, timeout: float = 15.0) -> None:
        with self.lock:
            cev = self.closed_events.get(slot_id)
            alive = self.proc.poll() is None
        if alive:
            try:
                self.send(slot_id, {"type": "shutdown"})
            except (BrokenPipeError, OSError):
                pass
            if cev is not None:
                cev.wait(timeout=timeout)
        with self.lock:
            self.slots.pop(slot_id, None)
            self.closed_events.pop(slot_id, None)

    def shutdown(self) -> None:
        try:
            if self.proc.poll() is None and self.proc.stdin is not None:
                with self.lock:
                    self.proc.stdin.write(b'{"type":"pool_shutdown"}\n')
                    self.proc.stdin.flush()
                self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()
            self.proc.wait()
        finally:
            self._reader.join(timeout=3)
            self._err_drain.join(timeout=1)
            for s in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                try:
                    if s:
                        s.close()
                except OSError:
                    pass


class PiSessionPool:
    """Cohort-scoped sharded Node.js Pi pool (default 4 shards x 32 slots -> N=128 in ~500 MB RAM)."""

    def __init__(self, *, max_shards: int = 4, slots_per_shard: int = 32):
        self.max_shards = max(1, int(max_shards))
        self.slots_per_shard = max(1, int(slots_per_shard))
        self._shards: list[_Shard] = []
        self._lock = threading.Lock()
        self._seq = 0

    def spawn_session(
        self,
        *,
        actor: str,
        folder: Path,
        model: str,
        api_base: str,
        api_key: str,
        thinking_level: str,
        max_output_tokens: int,
        context_window: int,
        request_timeout_ms: int,
        tools: list[dict[str, Any]],
        loop: asyncio.AbstractEventLoop,
    ) -> "PooledPiSession":
        folder.mkdir(parents=True, exist_ok=True)
        q: asyncio.Queue = asyncio.Queue()
        with self._lock:
            self._seq += 1
            slot_id = f"s{self._seq}"
            chosen = min(self._shards, key=lambda s: len(s.slots), default=None)
            if chosen is None or (len(chosen.slots) >= self.slots_per_shard and len(self._shards) < self.max_shards):
                chosen = _Shard(len(self._shards))
                self._shards.append(chosen)
            chosen.attach(slot_id, loop, q)
        chosen.send(slot_id, {
            "type": "init",
            "model": model,
            "api_base": api_base,
            "api_key": api_key,
            "thinking_level": thinking_level,
            "max_output_tokens": max_output_tokens,
            "context_window": context_window,
            "compat": COMPAT,
            "settings": {
                **SETTINGS,
                "retry": {**SETTINGS["retry"], "provider": {**SETTINGS["retry"]["provider"], "timeoutMs": request_timeout_ms}},
            },
            "preamble": PREAMBLE,
            "workspace": "/workspace",
            "append_system_prompt": [],
            "tools": tools,
            "active_tools": [t["name"] for t in tools],
            "extension_paths": [],
            "agent_dir": str(folder / "agent"),
            "session_dir": str(folder / "session"),
            "empty_cwd": str(folder / "empty-cwd"),
        })
        return PooledPiSession(actor=actor, shard=chosen, slot_id=slot_id, queue=q)

    def close_all(self) -> None:
        with self._lock:
            shards = list(self._shards)
            self._shards.clear()
        if not shards:
            return
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            list(pool.map(lambda sh: sh.shutdown(), shards))


class PooledPiSession:
    def __init__(self, *, actor: str, shard: _Shard, slot_id: str, queue: asyncio.Queue):
        self.actor = actor
        self._shard = shard
        self._slot_id = slot_id
        self.queue = queue
        self._epoch = 0
        self._closed = False

    def prompt(self, *texts: str) -> int:
        self._epoch += 1
        self._shard.send(self._slot_id, {"type": "prompt", "texts": list(texts), "control_epoch": self._epoch})
        return self._epoch

    def reply(self, req_id: str, *, output: str) -> None:
        self._shard.send(self._slot_id, {"reply_to": req_id, "output": output})

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._shard.detach(self._slot_id)
