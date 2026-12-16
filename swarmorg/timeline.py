"""Operator-only host observation order for a single concurrent swarm."""
import json
import threading
import time
from collections import Counter
from typing import BinaryIO

TIMELINE = "timeline.jsonl"
CLOCK = "swarmorg-monotonic-v1"


class Timeline:
    def __init__(self, stream: BinaryIO):
        self.stream = stream
        self.start_ns = time.monotonic_ns()
        self.seq = 0
        self._lock = threading.Lock()

    def record(self, event: str, actor: str, turn: int, **fields) -> dict:
        # Sandbox observations arrive on the RPC reader thread. Timestamp and
        # append under the same lock so ties cannot reorder concurrent events.
        with self._lock:
            self.seq += 1
            stamp = {"seq": self.seq, "elapsed_ns": time.monotonic_ns() - self.start_ns, "turn": turn}
            row = {**stamp, "actor": actor, "event": event, **fields}
            self.stream.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
            return stamp

    def project_open(self, event: dict):
        self.record("project_open", event["actor"], event["turn"], path=event["path"], inode=event["inode"])


def audit_timeline(stream: BinaryIO) -> dict:
    """Read the journal once. Preserve observed order, not tool completion order."""
    messages, running, exits, first = {}, {}, {}, {}
    turns, bash = Counter(), Counter()
    seq, last, opens = 0, -1, 0
    for line in stream:
        row = json.loads(line)
        seq += 1
        now, actor, turn = row["elapsed_ns"], row["actor"], row["turn"]
        event = row["event"]
        if row["seq"] != seq or now < last or actor in exits:
            raise ValueError("Inconsistent timeline order")
        last = now
        if event == "response":
            turns[actor] += 1
        if turn != turns[actor]:
            raise ValueError("Inconsistent timeline turn")
        if event == "tool_start":
            running[seq] = (actor, turn, row["call_id"], row["tool"])
            if row["tool"] == "bash":
                bash[actor, turn] += 1
        elif event == "tool_end":
            start = running.pop(row["start_seq"], None)
            if not start or start[:3] != (actor, turn, row["call_id"]):
                raise ValueError("Unmatched tool on timeline")
            if start[3] == "bash":
                bash[actor, turn] -= 1
        elif event == "project_open":
            if not bash[actor, turn]:
                raise ValueError("File open outside active command")
            opens += 1
            first.setdefault(row["path"], {k: row[k] for k in ("actor", "turn", "seq", "elapsed_ns", "inode")})
        elif event == "exit":
            exits[actor] = {k: v for k, v in row.items() if k not in ("actor", "event")}
        elif event != "response":
            raise ValueError("Unknown timeline event")
        if event in ("response", "tool_end"):
            messages[seq] = (actor, turn, now, row.get("call_id"))
    if running:
        raise ValueError("Unfinished tools on completed timeline")
    return {"messages": messages, "exits": exits, "events": seq, "opens": opens, "first": first}
