"""Offline turn budgets and opportunities to respond to peer messages."""
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from statistics import median

from swarmorg.comms import tool_evidence
from swarmorg.feedback import FeedbackAudit
from swarmorg.timeline import CLOCK


def turn_budget(registration: dict, summary: dict) -> dict:
    """A final answer on the last allowed turn is not a turn-limit stop."""
    cap = registration["max_turns_per_agent"]
    stops = summary.get("finished", {})
    agents = {a: {"turns": u.get("responses"), "stop": stops.get(a)}
              for a, u in sorted(summary.get("usage", {}).items())}
    turns = [v["turns"] for v in agents.values()]
    if (type(cap) is not int or cap <= 0 or not turns or len(agents) != registration["population"]
            or (summary.get("complete") and stops.keys() != agents.keys())
            or any(type(t) is not int or not 0 <= t <= cap for t in turns)
            or any(v["stop"] == "turn_limit" and v["turns"] != cap for v in agents.values())):
        raise ValueError("Inconsistent participant turn counts")
    for actor, detail in summary.get("exit_details", {}).items():
        if actor not in agents or detail["turn"] != agents[actor]["turns"] or detail["reason"] != stops.get(actor, "error"):
            raise ValueError("Inconsistent participant exit evidence")
        agents[actor]["exit"] = detail
        agents[actor]["unused_turns"] = cap - detail["turn"]
    return {
        "max_turns_per_agent": cap, "cohort_seconds": registration.get("cohort_seconds"),
        "cohort_idle_seconds": registration.get("cohort_idle_seconds"),
        "max_identical_tool_turns": registration.get("max_identical_tool_turns"),
        "min_turns": min(turns), "median_turns": median(turns), "max_turns": max(turns),
        "reached_cap": turns.count(cap),
        "early_final_answers": sum(v["stop"] == "final_answer" and v["turns"] < cap for v in agents.values()),
        "stopped_by_cap": sum(v["stop"] == "turn_limit" for v in agents.values()),
        "agents": agents,
    }


def _payload(post):
    return tuple(post["recipients"]), sha256(post["body"].encode()).digest()


class TurnAudit:
    """Join tool results to bus receipts by ID and check observation order on the swarm clock."""

    def __init__(self):
        self.feedback = FeedbackAudit()
        self.responses = {}
        self.caps = set()
        self.sent = {}
        self.sent_bodies = {}
        self.first_read = {}
        self.payloads = {}
        self.deliveries = Counter()
        self.empty_reads = Counter()
        self.direct_exited = Counter()
        self.stamps = {}

    def add(self, actor: str, compressed: bytes | list) -> list:
        """Retain only turn numbers and message identities, one transcript at a time."""
        if actor in self.responses:
            raise ValueError(f"Duplicate turn evidence for {actor}")
        turn, calls = 0, {}
        messages = compressed if isinstance(compressed, list) else json.loads(gzip.decompress(compressed))
        for msg in messages:
            if msg["role"] == "assistant":
                turn += 1
                calls = {c["id"]: c["function"] for c in msg.get("tool_calls") or []}
            if stamp := msg.get("_clock"):
                if stamp["turn"] != turn or stamp["seq"] in self.stamps:
                    raise ValueError("Inconsistent transcript clock")
                self.stamps[stamp["seq"]] = (actor, turn, stamp["elapsed_ns"], msg.get("tool_call_id"))
            if msg["role"] == "tool":
                fn = calls.pop(msg["tool_call_id"], None)
                if not fn:
                    raise ValueError(f"Unmatched tool result for {actor}")
                name, result = tool_evidence(fn["name"], msg)
                if stamp:
                    self.feedback.observe(actor, turn, stamp["elapsed_ns"], result, seq=stamp["seq"])
                current, sep, cap = result.get("turn", "").partition("/")
                if not sep or current != str(turn):
                    raise ValueError(f"Inconsistent tool turn for {actor}")
                self.caps.add(cap)
                if name == "send_message":
                    self.direct_exited.update((actor, peer) for peer in result.get("direct_exited", []))
                if name not in ("read_messages", "send_message") or not result.get("ok"):
                    continue
                if name == "send_message":
                    for mid in result["ids"]:
                        if mid in self.sent:
                            raise ValueError("Duplicate message ID in turn evidence")
                        self.sent[mid] = (actor, turn)
                        if "arguments" in fn and not result.get("body_truncated"):
                            body = json.loads(fn["arguments"])["body"]
                            self.sent_bodies[mid] = sha256(body.encode()).digest()
                else:
                    if not result["messages"]:
                        self.empty_reads[actor] += 1
                    for m in result["messages"]:
                        mid = m["id"]
                        payload = _payload(m)
                        if self.payloads.setdefault(mid, payload) != payload:
                            raise ValueError("Message payload differs between readers")
                        self.deliveries[actor, mid, m["sender"]] += 1
                        if m["sender"] != actor:
                            self.first_read.setdefault((actor, mid), turn)
        self.responses[actor] = turn
        return messages

    def check_timeline(self, registration: dict, summary: dict, timeline: dict | None) -> dict:
        # Old archives have open events only. Missing close tracing is distinct
        # from an instrumented run with zero writable-close observations.
        close_count = summary.get("final", {}).get("project_close_write_count")
        if (registration.get("clock") != CLOCK or not timeline
                or timeline["events"] != summary.get("timeline_events")
                or timeline["exits"] != summary.get("exit_details")
                or timeline["exits"].keys() != self.responses.keys()
                or timeline["opens"] != summary.get("final", {}).get("project_open_count")
                or sum(timeline["close_write_snapshots"].values()) != (0 if close_count is None else close_count)
                or timeline["messages"] != self.stamps):
            raise ValueError("Missing or inconsistent cohort timeline")
        self.feedback.command_opens = timeline.get("command_opens", {})
        report = {"clock": CLOCK, "events": timeline["events"], "project_opens": timeline["opens"],
                  "first_project_open": timeline["first"]}
        if close_count is not None:
            report["project_close_write_count"] = close_count
            report["project_close_write_snapshots"] = timeline["close_write_snapshots"]
        return report

    def annotate(self, budget: dict, comms: dict | None) -> None:
        """Enrich a checked budget in place. No raw messages enter the report."""
        agents = budget["agents"]
        cap = budget["max_turns_per_agent"]
        if (self.responses != {a: v["turns"] for a, v in agents.items()}
                or self.caps - {str(cap)} or not comms or not {"messages", "receipts"} <= comms.keys()):
            raise ValueError("Missing or inconsistent turn evidence")
        messages = {m["id"]: m for m in comms["messages"]}
        posted = Counter((r["actor"], r["id"]) for r in comms["receipts"] if r["op"] == "send")
        expected = Counter((r["actor"], m["id"], m["sender"]) for r in comms["receipts"]
                           if r["op"] == "read" for m in r["messages"])
        empty = Counter(r["actor"] for r in comms["receipts"] if r["op"] == "read_empty")
        exited = Counter((r["actor"], peer) for r in comms["receipts"]
                         if r["op"] == "direct_exited" for peer in r["recipients"])
        if (len(messages) != len(comms["messages"]) or messages.keys() != self.sent.keys()
                or posted != Counter((a, mid) for mid, (a, _) in self.sent.items())
                or self.deliveries != expected or empty != self.empty_reads or exited != self.direct_exited
                or any(messages.get(mid, {}).get("sender") != sender for _, mid, sender in expected)):
            raise ValueError("Message receipts do not match turn evidence")
        if any(_payload(messages[mid]) != payload for mid, payload in self.payloads.items()):
            raise ValueError("Message payload or recipients differ from the published message")
        if any(sha256(messages[mid]["body"].encode()).digest() != digest
               for mid, digest in self.sent_bodies.items()):
            raise ValueError("Message body differs from the sender's tool call")
        for reader, mid, sender in expected:
            msg = messages[mid]
            if msg["scope"] == "direct" and reader != sender and reader not in msg["recipients"]:
                raise ValueError("Read outside the message's recipients")

        # Bus publication order distinguishes new traffic from an older
        # message first retrieved after the participant sent something.
        order = {mid: i for i, mid in enumerate(messages, 1)}
        if any(m.get("seq", order[mid]) != order[mid] for mid, m in messages.items()):
            raise ValueError("Inconsistent message publication order")
        reads, sends = defaultdict(dict), defaultdict(dict)
        for (actor, mid), t in self.first_read.items():
            reads[actor][t] = max(reads[actor].get(t, 0), order[mid])
        for mid, (actor, t) in self.sent.items():
            msg = messages[mid]
            if actor != msg["sender"]:
                raise ValueError("Message sender does not match turn evidence")
            if msg["scope"] != "direct" or any(peer != actor for peer in msg["recipients"]):
                sends[actor][t] = min(sends[actor].get(t, order[mid]), order[mid])

        remaining = []
        for actor, info in agents.items():
            r, s = reads[actor], sends[actor]
            first = min(r, default=None)
            after = None if first is None else info["turns"] - first
            if after is not None:
                remaining.append(after)
            # Tools in one model response can run concurrently. A same-turn
            # send cannot be a reaction to a read in that response.
            send = min((t for t in s if first is not None and t > first), default=None)
            again = min((t for t in r if send is not None and t > send), default=None)
            new_read = min((t for t in r if send is not None and t > send and r[t] > s[send]), default=None)
            info.update(peer_read_turns=len(r), send_turns=len(s), first_peer_read=first,
                        last_peer_read=max(r, default=None), turns_after_first_read=after,
                        first_read_send_read=again, first_read_send_new_read=new_read)
            if "exit" in info:
                # Delivery eligibility, not a claim that the stopped actor read anything.
                pos = info["exit"]["messages_at_exit"]
                if not 0 <= pos <= len(messages):
                    raise ValueError("Invalid exit position in message history")
                info["peer_messages_after_exit"] = sum(
                    msg["sender"] != actor and (msg["scope"] != "direct" or actor in msg["recipients"])
                    for msg in comms["messages"][pos:]
                )
        # A read tool can run on the last turn. Its receipt alone does not
        # establish that the model had another response to use the message.
        if len(agents) == 1:
            budget["communication"] = None
            return
        budget["message_delivery"] = {
            "published": len(messages),
            "truncated": sum(bool(m.get("body_truncated")) for m in messages.values()),
            "peer_first_reads": len(self.first_read),
            "with_next_response": sum(turn < self.responses[actor]
                                      for (actor, _), turn in self.first_read.items()),
        }
        budget["communication"] = {
            "peer_readers": len(remaining),
            "median_turns_after_first_read": median(remaining) if remaining else None,
            "read_send_read": sum(v["first_read_send_read"] is not None for v in agents.values()),
            "read_send_read_with_followup": sum(v["first_read_send_read"] is not None
                                                and v["first_read_send_read"] < v["turns"] for v in agents.values()),
            "read_send_new_read_with_followup": sum(v["first_read_send_new_read"] is not None
                                                    and v["first_read_send_new_read"] < v["turns"]
                                                    for v in agents.values()),
            "capped_on_fresh_read": sum(v["stop"] == "turn_limit" and v["last_peer_read"] == cap
                                        for v in agents.values()),
        }
