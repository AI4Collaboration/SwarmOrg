"""Validate version-bound handoffs and predict their endpoints from past local work only."""
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from statistics import mean
import re

from swarmorg import dynamics, semantic


def matched_fragments(source, target):
    """Count distinct non-overlapping 96-character matches of nontrivial source spans."""
    locations = []
    for i in range(0, len(source)-95, 96):
        piece = source[i:i+96]
        if len(set(re.findall(r"\w+", piece))) < 10 or len(set(piece)) < 14:
            continue
        j = target.find(piece)
        if j >= 0 and all(abs(j-k) >= 96 for k in locations):
            locations.append(j)
    return len(locations)


def checked_copy(commands, path, task, *, origin=None):
    """Look for simple evaluator commands before a new private snapshot.

    Each command is (turn, exit, text, output_complete, changed_snapshot).
    For a same-turn test require a direct copy from the bound shared path.
    """
    evaluate = (r"python3?\s+/opt/swarmorg/benchmarks/eval_worker\.py\s+--task\s+" + re.escape(task)
                + r"\s+--solution\s+" + re.escape(path) + r"\s+--split\s+dev(?:\s+--dev-cases\s+\d+)?")
    last = 0
    for i, (turn, status, text, complete, changed) in enumerate(commands):
        if turn <= last:
            raise ValueError("Nonmonotone candidate history")
        last = turn
        if i and changed:
            break
        if not i and (not changed or status != 0):
            return None
        pattern = evaluate
        if not i:
            if not origin:
                continue
            pattern = r"cp\s+" + re.escape(origin) + r"\s+" + re.escape(path) + r"\s*(?:;|\n)\s*" + evaluate
        if status == 0 and complete and re.fullmatch(pattern, text.strip()):
            return turn
    return None


@dataclass(frozen=True)
class Transfer:
    writer: str
    reader: str
    version: str
    received: str
    close_seq: int
    open_seq: int
    first_contact: int       # earliest response containing the read, not its completion
    kind: str
    success: bool

    def verify(self, producer, consumer, *, source_text, target_text, copied, checked=False):
        """Rows must be bound to the same archive by the caller's verified version log."""
        if producer["sha"] != consumer["sha"] or self.writer == self.reader:
            raise ValueError("Not a cross-member event in one archive")
        a, b = producer["event"], consumer["event"]
        if (a["actor"], b["actor"]) != (self.writer, self.reader):
            raise ValueError("Incorrect endpoints")
        if not 0 < self.close_seq < self.open_seq or not 0 < self.first_contact <= b["end"]:
            raise ValueError("Chronology")
        for text, version in ((source_text, self.version), (target_text, self.received)):
            if sha256(text.encode()).hexdigest() != version:
                raise ValueError("Wrong artifact digest")
        if any(x["source"] not in ("local", "extra") for x in (producer, consumer)):
            raise ValueError("Non-work endpoint")
        if not (self.success and a["success"] and b["success"] and a["end"] < b["start"]):
            return False
        if self.kind == "retest":
            return bool(checked and self.received == self.version)
        if self.kind not in ("edited_code", "copied_input_changed_snapshot"):
            return False
        if not copied or self.received == self.version:
            return False
        # A changed output after copying data is weaker evidence than an edited source.
        return self.kind != "edited_code" or matched_fragments(source_text, target_text) >= 2


def reliable_function(row, supported):
    a, b = row["A"][0], row["B"][0]
    if (row["source"] in ("local", "extra") and row["event"]["success"] and
            a == b and a in supported and a in semantic.FUNCTIONS):
        return a
    return None


def prefer_at(history, before, *, total, mode):
    if mode == "previous":
        # The *entire* preceding team window must have finished before this event.
        phase = (4*before-1) // total
        if phase == 0:
            return {}
        return dynamics.past(history, 1+phase*total//4, after=(phase-1)*total//4, minimum=1)
    if mode not in ("all", "recent"):
        raise ValueError("Unknown training window")
    return dynamics.past(history, before, limit=8 if mode == "recent" else None)


def endpoint(profile, actor, function):
    """Preference above the mean of available identities, in percentage points."""
    if actor not in profile or len(profile) < 3:
        return None
    return 100 * (profile[actor][function] - mean(p[function] for p in profile.values()))


def score(history, transfer, producer, consumer, *, total, supported, mode="recent"):
    """Compute only for verified events. Both endpoints must have prospective evidence."""
    x, y = (reliable_function(r, supported) for r in (producer, consumer))
    if not x or not y or x == y:
        return None
    ta = producer["event"]["start"]
    tb = min(consumer["event"]["start"], transfer.first_contact)
    if ta >= tb or producer["event"]["end"] >= consumer["event"]["start"]:
        return None
    a = prefer_at(history, ta, total=total, mode=mode)
    b = prefer_at(history, tb, total=total, mode=mode)
    left, right = endpoint(a, transfer.writer, x), endpoint(b, transfer.reader, y)
    joint = None
    if left is not None and right is not None:
        joint = int(left > 1e-10 and right > 1e-10)
    return dict(source=left, downstream=right, both=joint, before_source=ta, before_reader=tb)


def unique_transfers(records):
    """A particular reader-version is one unit in its own swarm."""
    keys = Counter((sha, event.reader, event.version) for sha, event in records)
    if any(n != 1 for n in keys.values()):
        raise ValueError("Repeated reader-version")
    return len(keys)
