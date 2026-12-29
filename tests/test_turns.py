"""Turn limits, response opportunities and offline message accounting."""
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from swarmorg.analyze import analyze_cohort, main
from swarmorg.comms import MessageBus
from swarmorg.evidence import archive_cohort
from swarmorg.progress import PROTOCOL
from swarmorg.timeline import CLOCK, TIMELINE, Timeline
from swarmorg.turns import TurnAudit


def packed(data):
    return gzip.compress(json.dumps(data).encode())


class TurnAuditTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.root / "attempt"
        traces = self.src / "transcripts"
        traces.mkdir(parents=True)
        actors = ["A", "B", "C", "D"]
        stream = io.BytesIO()
        clock = Timeline(stream)
        bus = MessageBus(actors, start=clock.start_ns / 1e9)
        logs = {a: [] for a in actors}
        turns = {a: 0 for a in actors}

        def step(actor, *tools):
            turns[actor] += 1
            turn = turns[actor]
            calls = [{"id": str(i), "function": {"name": name}} for i, (name, _) in enumerate(tools)]
            logs[actor].append({"role": "assistant", "tool_calls": calls,
                                "_clock": clock.record("response", actor, turn)})
            for i, (name, result) in enumerate(tools):
                start = clock.record("tool_start", actor, turn, tool=name, call_id=str(i))
                end = clock.record("tool_end", actor, turn, call_id=str(i), start_seq=start["seq"])
                result["turn"] = f"{turn}/4"
                logs[actor].append({"role": "tool", "tool_call_id": str(i), "content": json.dumps(result), "_clock": end})

        def send(a, to):
            return "send_message", bus.send_message(a, to, "private message fixture")

        def read(a, **kwargs):
            return "read_messages", bus.read_messages(a, **kwargs)

        step("B", send("B", "all"))
        step("A", read("A"))
        step("D", read("D"))
        step("A", send("A", "B,#lab"))  # two envelopes, one turn
        step("A", read("A", scope="public", unread_only=False))  # only the old B message
        step("B", read("B"), send("B", "A,D"))  # not a reply to a same-turn read
        step("D", send("D", "B"))
        step("D", read("D"))
        step("B", read("B"))
        step("A", read("A"))  # fresh message, no next turn
        step("C", send("C", "C"))
        step("C", read("C", scope="direct", unread_only=False), read("C", scope="direct"))
        for a in ("B", "C", "D"):
            step(a)
        finished = {a: "turn_limit" if a == "A" else "final_answer" for a in actors}
        exits = {}
        for a in actors:
            (traces / f"{a}.json.gz").write_bytes(packed(logs[a]))
            detail = {"reason": finished[a], "messages_at_exit": bus.total_messages}
            exits[a] = {**clock.record("exit", a, turns[a], **detail), **detail}
        (self.src / TIMELINE).write_bytes(stream.getvalue())
        self.registration = {"schema": PROTOCOL, "model_alias": "fixture", "catalog_id": "fixture", "model": "fixture",
                             "population": len(actors), "task": "open-heilbronn-triangle", "clock": CLOCK,
                             "max_turns_per_agent": 4, "cohort_seconds": 60}
        self.summary = {"complete": True, "reason": "all_finished", "served_models": {"fixture": sum(turns.values())},
                        "finished": finished, "timeline_events": clock.seq, "exit_details": exits,
                        "final": {"project_open_count": 0},
                        "usage": {a: {"responses": turns[a]} for a in actors}}
        self.comms = bus.export()
        (self.src / "registration.json").write_text(json.dumps(self.registration))
        (self.src / "summary.json").write_text(json.dumps(self.summary))
        (self.src / "comms.json.gz").write_bytes(packed(self.comms))
        (self.src / "final_state.json.gz").write_bytes(packed({"project": {}}))

    def test_intact_ids_cannot_hide_a_shortened_read(self):
        self.comms["messages"][0]["body"] += " missing suffix"
        (self.src / "comms.json.gz").write_bytes(packed(self.comms))
        with self.assertRaisesRegex(ValueError, "Message payload"):
            analyze_cohort(self.src, audit_turns=True)

    def test_turns_do_not_confuse_the_last_answer_with_a_forced_stop(self):
        budget = analyze_cohort(self.src)["turn_budget"]
        self.assertEqual((budget["min_turns"], budget["median_turns"], budget["max_turns"]), (3, 4, 4))
        self.assertEqual((budget["reached_cap"], budget["stopped_by_cap"]), (3, 1))
        actor = budget["agents"]["B"]
        self.assertEqual((actor["turns"], actor["unused_turns"], actor["stop"]), (4, 0, "final_answer"))
        self.assertNotIn("communication", budget)

    def test_audit_matches_raw_and_sealed_and_counts_distinct_turns(self):
        budget = analyze_cohort(self.src, audit_turns=True)["turn_budget"]
        delivery = budget["message_delivery"]
        self.assertEqual(delivery["truncated"], 0)
        self.assertGreater(delivery["peer_first_reads"], delivery["with_next_response"])
        self.assertEqual(budget["communication"], {
            "peer_readers": 3, "median_turns_after_first_read": 3,
            "read_send_read": 2, "read_send_read_with_followup": 1, "capped_on_fresh_read": 1,
            "read_send_new_read_with_followup": 0,
        })
        agents = budget["agents"]
        self.assertEqual((agents["A"]["peer_read_turns"], agents["A"]["send_turns"]), (2, 1))
        self.assertEqual(agents["A"]["first_read_send_read"], 4)
        self.assertIsNone(agents["B"]["first_read_send_read"])
        self.assertIsNone(agents["C"]["turns_after_first_read"])
        self.assertEqual(agents["C"]["send_turns"], 0)
        self.assertEqual(agents["D"]["first_read_send_read"], 3)
        # D first saw B's older DM after sending. A saw a new DM only on its final turn.
        self.assertIsNone(agents["D"]["first_read_send_new_read"])
        self.assertEqual(agents["A"]["first_read_send_new_read"], 4)
        dest = self.root / "sealed"
        archive = dest / archive_cohort(self.src, dest)["archive"]
        original = archive.read_bytes()
        out = self.root / "report.json"
        with patch("sys.argv", ["swarmorg-analyze", str(dest), "--audit-turns", "--json-out", str(out)]), \
                patch("sys.stdout", new_callable=io.StringIO) as text:
            main()
        self.assertIn("Capped on fresh read", text.getvalue())
        self.assertEqual(json.loads(out.read_bytes())[0]["turn_budget"], budget)
        self.assertNotIn("private message fixture", out.read_text())
        self.assertEqual(archive.read_bytes(), original)

    def test_scope_specific_graphs_exclude_empty_polls_and_self_reads(self):
        bus = MessageBus(["A", "B", "C", "D"])
        bus.send_message("A", "#lab", "one")
        bus.send_message("B", "#lab", "two")
        bus.read_messages("A")
        bus.read_messages("B")
        bus.read_messages("C", scope="direct")
        bus.send_message("D", "D", "note")
        bus.read_messages("D", scope="direct", unread_only=False)
        bus.mark_exited("C")
        bus.send_message("A", "C", "late")
        (self.src / "comms.json.gz").write_bytes(packed(bus.export()))
        row = analyze_cohort(self.src)
        self.assertEqual((row["read_calls"], row["empty_read_calls"]), (4, 1))
        self.assertEqual((row["readers_pct"], row["peer_readers_pct"]), (100, 50))
        self.assertEqual((row["channel_reciprocal_pairs"], row["channel_lcc"]), (1, 2))
        self.assertEqual((row["dm_reciprocal_pairs"], row["public_reciprocal_pairs"]), (0, 0))
        self.assertEqual((row["targeted_lcc"], row["dm_lcc"]), (2, 1))
        self.assertEqual(row["direct_exited_targets"], 1)

    def test_channel_first_read_uses_reader_scope_once_per_post_and_peer(self):
        bus = MessageBus(["A", "B", "C", "D"])
        bus.send_message("A", "#lab", "first")
        bus.send_message("A", "#lab", "second")
        bus.send_message("A", "all,B", "other scopes")
        bus.read_messages("A", unread_only=False)  # self history
        bus.read_messages("B")
        bus.read_messages("B", scope="#lab", unread_only=False)  # already seen via all
        bus.read_messages("C", scope="#lab", limit=1)
        bus.read_messages("C", scope="channel")
        bus.read_messages("C", unread_only=False)
        bus.read_messages("D", limit=1)
        log = bus.export()
        legacy = log["receipts"][-1]
        del legacy["scope"]
        del legacy["messages"][0]["scope"]  # the publication still identifies the channel
        (self.src / "comms.json.gz").write_bytes(packed(log))
        row = analyze_cohort(self.src)
        self.assertEqual(row["channel_first_reads_by_scope"], {"all": 2, "channel": 2, "unknown": 1})

    def test_new_traffic_requires_a_later_publication_and_a_followup_turn(self):
        bus = MessageBus(["A", "B", "C"])
        logs = {"A": [], "B": [], "C": []}

        def step(actor, name=None, result=None):
            log = logs[actor]
            turn = 1 + sum(m["role"] == "assistant" for m in log)
            log.append({"role": "assistant", "tool_calls": [{"id": "t", "function": {"name": name}}] if name else []})
            if result is not None:
                log.append({"role": "tool", "tool_call_id": "t",
                            "content": json.dumps(dict(result, turn=f"{turn}/6"))})

        step("B", "send_message", bus.send_message("B", "all", "first"))
        step("B", "send_message", bus.send_message("B", "all", "backlog"))
        step("A", "read_messages", bus.read_messages("A", limit=1))
        step("A", "send_message", bus.send_message("A", "B", "sent"))
        step("A", "read_messages", bus.read_messages("A"))
        bus.mark_exited("C")
        step("B", "send_message", bus.send_message("B", "C", "too late"))
        step("B", "send_message", bus.send_message("B", "all", "new"))
        step("A", "read_messages", bus.read_messages("A"))
        step("A")
        audit = TurnAudit()
        for actor, log in logs.items():
            audit.add(actor, packed(log))
        budget = {"max_turns_per_agent": 6,
                  "agents": {a: {"turns": n, "stop": "final_answer"} for a, n in audit.responses.items()}}
        audit.annotate(budget, bus.export())
        self.assertEqual(budget["agents"]["A"]["first_read_send_read"], 3)
        self.assertEqual(budget["agents"]["A"]["first_read_send_new_read"], 4)
        self.assertEqual(budget["communication"]["read_send_new_read_with_followup"], 1)
        log = bus.export()
        log["receipts"] = [r for r in log["receipts"] if r["op"] != "direct_exited"]
        with self.assertRaisesRegex(ValueError, "receipts"):
            audit.annotate(budget, log)

    def test_legacy_late_direct_target_uses_exit_position(self):
        bus = MessageBus(["A", "B", "C", "D"])
        bus.send_message("A", "B,C", "legacy")
        self.summary["exit_details"]["B"]["messages_at_exit"] = 0
        self.summary["exit_details"]["C"]["messages_at_exit"] = 1
        (self.src / "summary.json").write_text(json.dumps(self.summary))
        (self.src / "comms.json.gz").write_bytes(packed(bus.export()))
        row = analyze_cohort(self.src)
        self.assertEqual((row["dm_msgs"], row["direct_exited_targets"]), (1, 1))

    def test_partial_attempt_never_implies_zero_interaction(self):
        self.summary.update(complete=False, reason="time_limit")
        self.summary["finished"]["A"] = "cancelled"
        self.summary["exit_details"]["A"]["reason"] = "cancelled"
        (self.src / "summary.json").write_text(json.dumps(self.summary))
        row = analyze_cohort(self.src, audit_turns=True)
        self.assertFalse(row["complete"])
        self.assertEqual(row["turn_budget"]["stopped_by_cap"], 0)
        self.assertIsNone(row["turn_budget"]["communication"])

    def test_unclocked_transcripts_cannot_pass_the_audit(self):
        (self.src / TIMELINE).unlink()
        del self.registration["clock"]
        (self.src / "registration.json").write_text(json.dumps(self.registration))
        for path in (self.src / "transcripts").glob("*.json.gz"):
            messages = json.loads(gzip.decompress(path.read_bytes()))
            for message in messages:
                del message["_clock"]
            path.write_bytes(packed(messages))
        with self.assertRaisesRegex(ValueError, "timeline"):
            analyze_cohort(self.src, audit_turns=True)

    def test_missing_trace_and_mismatched_receipts_do_not_pass(self):
        self.comms["receipts"].pop(next(i for i, r in enumerate(self.comms["receipts"]) if r["op"] == "read"))
        (self.src / "comms.json.gz").write_bytes(packed(self.comms))
        with self.assertRaisesRegex(ValueError, "receipts"):
            analyze_cohort(self.src, audit_turns=True)
        (self.src / "transcripts/A.json.gz").unlink()
        self.assertEqual(analyze_cohort(self.src)["turn_budget"]["stopped_by_cap"], 1)
        with self.assertRaisesRegex(ValueError, "turn evidence"):
            analyze_cohort(self.src, audit_turns=True)

    def test_registered_budget_not_inferred_from_current_defaults(self):
        self.registration["max_turns_per_agent"] = 3
        (self.src / "registration.json").write_text(json.dumps(self.registration))
        with self.assertRaisesRegex(ValueError, "turn counts"):
            analyze_cohort(self.src)

    def test_tool_turns_must_match_the_response_and_registered_cap(self):
        path = self.src / "transcripts/D.json.gz"
        trace = json.loads(gzip.decompress(path.read_bytes()))
        tool = next(m for m in trace if m["role"] == "tool")
        for label in ("2/4", "1/5"):
            tool["content"] = json.dumps({**json.loads(tool["content"]), "turn": label})
            path.write_bytes(packed(trace))
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "turn"):
                analyze_cohort(self.src, audit_turns=True)
