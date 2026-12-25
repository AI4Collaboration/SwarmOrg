"""Operator-only host observation order for a single concurrent swarm."""
import json
import re
import threading
import time
from collections import Counter
from typing import BinaryIO

TIMELINE = "timeline.jsonl"
CLOCK = "swarmorg-monotonic-v1"


class CommandOpens:
    """Join file snapshots to sequential portfolio tools on the journal clock."""
    def __init__(self):
        self.pending = {}
        self.completed = {}

    def observe(self, row):
        key = row["actor"], row["turn"]
        if row["event"] == "project_open" and row.get("snapshot") == "hashed":
            self.pending.setdefault(key, []).append(row)
        elif row["event"] == "project_close_write":
            # OPEN_PERM can see old bytes just before a truncate. Conservatively
            # discard opens of that inode, including concurrent edits by peers.
            for batch in self.pending.values():
                batch[:] = [e for e in batch if e["inode"] != row["inode"]]
        elif row["event"] == "tool_end":
            # A yielded command's opens belong to the later reply carrying
            # its result, even if unrelated tools ran between those replies.
            batch = []
            if launch := row.get("shell_return"):
                batch.extend(self.pending.pop((row["actor"], launch), ()))
            if not row.get("shell_yield"):
                batch.extend(self.pending.pop(key, ()))
            if batch:
                self.completed[row["seq"]] = batch


class Timeline:
    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.start_ns = time.monotonic_ns()
        self.seq = 0
        self._lock = threading.Lock()
        self._tracker = None
        self.command_opens = {}

    def track_command_opens(self):
        self._tracker = CommandOpens()
        self.command_opens = self._tracker.completed

    def record(self, event: str, actor: str | None, turn: int | None, **fields) -> dict:
        # Sandbox observations arrive on the RPC reader thread. Timestamp and
        # append under the same lock so ties cannot reorder concurrent events.
        with self._lock:
            self.seq += 1
            stamp = {"seq": self.seq, "elapsed_ns": time.monotonic_ns() - self.start_ns, "turn": turn}
            row = {**stamp, "actor": actor, "event": event, **fields}
            if self._tracker:
                self._tracker.observe(row)
            self.stream.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
            return stamp

    def project_open(self, event: dict):
        self.record("project_open", event["actor"], event["turn"], **_file_fields(event))

    def project_close_write(self, event: dict):
        # This is an asynchronous observation. A writable descriptor may have
        # been closed without modifying any bytes, or after another writer.
        self.record("project_close_write", None, None, **_file_fields(event))


def _file_fields(event: dict) -> dict:
    fields = ("path", "inode", "pid", "bytes", "mtime_ns", "ctime_ns", "snapshot", "sha256", "git_oid")
    return {k: event[k] for k in fields if k in event}


def _valid_snapshot(row: dict) -> bool:
    status = row.get("snapshot")
    return (isinstance(row.get("path"), str)
            and all(type(row.get(k)) is int for k in ("inode", "pid", "bytes", "mtime_ns", "ctime_ns"))
            and ("git_oid" not in row or (status == "hashed" and row["path"].startswith("shared.git/refs/")
                 and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(row["git_oid"]))))
            and row["bytes"] >= 0 and status in ("hashed", "unlinked", "too_large", "unavailable", "changed")
            and (status == "hashed") == ("sha256" in row)
            and ("sha256" not in row or (isinstance(row["sha256"], str)
                                         and bool(re.fullmatch("[0-9a-f]{64}", row["sha256"])))))


def audit_timeline(stream: BinaryIO, *, keep_opens=False) -> dict:
    """Read the journal once. Preserve observed order, not tool completion order."""
    messages, running, exits, first = {}, {}, {}, {}
    shells, ready = {}, {}
    tracker = CommandOpens() if keep_opens else None
    turns, bash, snapshots = Counter(), Counter(), Counter()
    seq, last, opens = 0, -1, 0
    for line in stream:
        row = json.loads(line)
        seq += 1
        now, actor, turn = row["elapsed_ns"], row["actor"], row["turn"]
        event = row["event"]
        if tracker:
            tracker.observe(row)
        if row["seq"] != seq or now < last or actor in exits:
            raise ValueError("Inconsistent timeline order")
        last = now
        if event == "project_close_write":
            if actor is not None or turn is not None or not _valid_snapshot(row):
                raise ValueError("Invalid project writable-close observation")
            snapshots[row["snapshot"]] += 1
            continue
        if event == "response":
            turns[actor] += 1
        if event == "shell_end":
            if actor not in shells or shells.pop(actor) != (turn, row["start_seq"]):
                raise ValueError("Unmatched background shell")
            bash[actor, turn] -= 1
            ready[actor] = turn
            continue
        prior_open = event == "project_open" and actor in shells and shells[actor][0] == turn
        if turn != turns[actor] and not prior_open:
            raise ValueError("Inconsistent timeline turn")
        if event == "tool_start":
            running[seq] = (actor, turn, row["call_id"], row["tool"])
            if row["tool"] == "bash":
                bash[actor, turn] += 1
        elif event == "tool_end":
            start = running.pop(row["start_seq"], None)
            if not start or start[:3] != (actor, turn, row["call_id"]):
                raise ValueError("Unmatched tool on timeline")
            if ("shell_return" in row) != (actor in ready) or (
                    actor in ready and ready.pop(actor) != row["shell_return"]):
                raise ValueError("Unmatched shell result")
            if row.get("shell_yield"):
                if start[3] != "bash" or actor in shells or actor in ready:
                    raise ValueError("Invalid background shell start")
                shells[actor] = (turn, row["start_seq"])
            elif start[3] == "bash":
                bash[actor, turn] -= 1
        elif event == "project_open":
            if not bash[actor, turn]:
                raise ValueError("File open outside active command")
            # Historical records have only a path and inode.
            if ("snapshot" in row or "sha256" in row) and not _valid_snapshot(row):
                raise ValueError("Invalid project open snapshot")
            opens += 1
            first.setdefault(row["path"], {k: row[k] for k in ("actor", "turn", "seq", "elapsed_ns", "inode")})
        elif event == "exit":
            exits[actor] = {k: v for k, v in row.items() if k not in ("actor", "event")}
        elif event != "response":
            raise ValueError("Unknown timeline event")
        if event in ("response", "tool_end"):
            messages[seq] = (actor, turn, now, row.get("call_id"))
    if running or shells:
        raise ValueError("Unfinished tools on completed timeline")
    return {"messages": messages, "exits": exits, "events": seq, "opens": opens, "first": first,
            "close_write_snapshots": dict(snapshots), "command_opens": tracker.completed if tracker else {}}
