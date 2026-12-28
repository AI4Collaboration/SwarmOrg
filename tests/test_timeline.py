"""Real shared-file order, private transcript clocks and incomplete evidence."""
import asyncio
import gzip
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from swarmorg.analyze import analyze_cohort
from swarmorg.evidence import require_complete_source
from swarmorg.run import load_config, run_cohort, select_models
from swarmorg.timeline import CLOCK, TIMELINE, Timeline, audit_timeline
from swarmorg.turns import TurnAudit
from tests._docker import docker_test


class TimelineValidationTests(unittest.TestCase):
    def test_async_shell_must_finish_and_return_to_the_right_member(self):
        buf = io.BytesIO()
        clock = Timeline(buf)
        clock.record("response", "A", 1)
        clock.record("tool_start", "A", 1, tool="bash", call_id="c")
        clock.record("tool_end", "A", 1, start_seq=2, call_id="c", shell_yield=True)
        clock.record("response", "A", 2)
        clock.project_open(dict(actor="A", turn=1, path="notes", inode=1))
        with self.assertRaisesRegex(ValueError, "Unfinished tools"):
            audit_timeline(io.BytesIO(buf.getvalue()))
        clock.record("shell_end", "A", 1, start_seq=2, exit_code=0, timed_out=False)
        clock.record("tool_start", "A", 2, tool="project_status", call_id="p")
        clock.record("tool_end", "A", 2, start_seq=7, call_id="p", shell_return=1)
        self.assertEqual(audit_timeline(io.BytesIO(buf.getvalue()))["opens"], 1)
        for seq, key, value in ((6, "actor", "B"), (6, "start_seq", 5), (8, "shell_return", 2),
                                (8, "shell_return", None)):
            rows = list(map(json.loads, buf.getvalue().splitlines()))
            if value is None:
                del rows[seq-1][key]
            else:
                rows[seq-1][key] = value
            with self.assertRaisesRegex(ValueError, "Unmatched"):
                audit_timeline(io.BytesIO(b"\n".join(json.dumps(r).encode() for r in rows)))

    def test_handoff_discards_pre_overwrite_bytes_and_keeps_parallel_commands_separate(self):
        stream = io.BytesIO()
        clock = Timeline(stream)
        clock.track_command_opens()
        starts = {}
        for actor in ("A", "B"):
            clock.record("response", actor, 1)
            starts[actor] = clock.record("tool_start", actor, 1, tool="bash", call_id="a")
        obs = dict(path="draft", inode=7, pid=10, bytes=12, mtime_ns=1, ctime_ns=2,
                   snapshot="hashed", sha256="1" * 64)
        clock.project_open(dict(obs, actor="A", turn=1))
        clock.project_open(dict(obs, actor="B", turn=1))
        clock.project_open(dict(obs, actor="B", turn=1, path="other", inode=8))
        clock.project_close_write(dict(obs, sha256="2" * 64))
        for actor in ("A", "B"):
            end = clock.record("tool_end", actor, 1, call_id="a", start_seq=starts[actor]["seq"])
        self.assertEqual(list(clock.command_opens), [end["seq"]])
        row, = clock.command_opens[end["seq"]]
        self.assertEqual((row["actor"], row["path"]), ("B", "other"))
        replay = audit_timeline(io.BytesIO(stream.getvalue()), keep_opens=True)
        self.assertEqual(replay["command_opens"], clock.command_opens)

    def test_legacy_opens_still_require_a_live_command(self):
        stream = io.BytesIO()
        clock = Timeline(stream)
        clock.record("response", "A", 1)
        start = clock.record("tool_start", "A", 1, tool="bash", call_id="c")
        event = {"actor": "A", "turn": 1, "path": "old", "inode": 7}
        clock.project_open(event)
        clock.record("tool_end", "A", 1, call_id="c", start_seq=start["seq"])
        legacy = audit_timeline(io.BytesIO(stream.getvalue()))
        self.assertEqual(legacy["first"]["old"]["actor"], "A")
        self.assertEqual(legacy["close_write_snapshots"], {})
        clock.project_open(event)
        with self.assertRaisesRegex(ValueError, "outside active command"):
            audit_timeline(io.BytesIO(stream.getvalue()))

    def test_close_notifications_are_unattributed_and_counted_separately(self):
        stream = io.BytesIO()
        clock = Timeline(stream)
        obs = {"path": "joint", "inode": 42, "pid": 0, "bytes": 8, "mtime_ns": 1, "ctime_ns": 2}
        clock.project_close_write({**obs, "snapshot": "hashed", "sha256": "a" * 64})
        clock.project_close_write({**obs, "snapshot": "changed"})
        audit = audit_timeline(io.BytesIO(stream.getvalue()))
        summary = {"timeline_events": 2, "exit_details": {},
                   "final": {"project_open_count": 0, "project_close_write_count": 2}}
        report = TurnAudit().check_timeline({"clock": CLOCK}, summary, audit)
        self.assertEqual(report["project_close_write_snapshots"], {"hashed": 1, "changed": 1})
        self.assertEqual(report["first_project_open"], {})
        summary["final"]["project_close_write_count"] = 1
        with self.assertRaisesRegex(ValueError, "timeline"):
            TurnAudit().check_timeline({"clock": CLOCK}, summary, audit)
        row = json.loads(stream.getvalue().splitlines()[0])
        for altered in ({"actor": "Research01"}, {"turn": 2}, {"sha256": "short"},
                        {"snapshot": "unavailable"}, {"bytes": -1}):
            with self.subTest(altered=altered), self.assertRaisesRegex(ValueError, "writable-close"):
                audit_timeline(io.BytesIO(json.dumps({**row, **altered}).encode()))


@docker_test
class TimelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_order_is_not_completion_order_or_command_text(self):
        cfg = load_config()
        cfg["models"] = {"fixture": {"model_id": "fixture"}}
        cfg["api_base"] = "https://gateway.invalid/v1"
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "trial"
        # First actor creates a file through a computed path and stays in the command.
        # Second opens it twice and finishes before the creator.
        done = asyncio.Event()

        async def respond(req):
            msgs = req["messages"]
            self.assertTrue(all("_clock" not in m for m in msgs))
            first = "Research01," in msgs[0]["content"]
            if len(msgs) == 1:
                command = "cd /var/tmp/exports/project; "
                if first:
                    command += ("mkdir nested; f=joint; echo value > nested/$f.txt; "
                                "until test -s ack; do sleep .01; done")
                else:
                    command += ("until test -s nested/joint.txt; do sleep .01; done; "
                                "cat nested/joint.txt; cat nested/joint.txt")
                message = {"role": "assistant", "tool_calls": [{"id": "read-or-write", "function": {
                    "name": "bash", "arguments": json.dumps({"command": command})}}]}
            elif not first and len(msgs) == 3:
                self.assertIn("value", msgs[-1]["content"])
                done.set()
                message = {"role": "assistant", "tool_calls": [{"id": "done", "function": {
                    "name": "bash", "arguments": '{"command":"echo ok > /var/tmp/exports/project/ack"}'}}]}
            else:
                self.assertTrue(done.is_set())
                message = {"role": "assistant", "content": "done"}
            return {"model": "fixture", "usage": {"total_tokens": 10},
                    "choices": [{"message": message, "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}]}

        async with asyncio.timeout(15):
            summary = await run_cohort(task_id="open-heilbronn-triangle", population=2, cfg=cfg, api_key="fixture",
                                       model_cfg=select_models(cfg)[0], out_dir=out, client=Mock(chat_completion=respond))
        self.assertTrue(summary["complete"], summary.get("errors"))
        path = out / TIMELINE
        lines = path.read_bytes().splitlines(keepends=True)
        events = list(map(json.loads, lines))
        self.assertEqual([e["seq"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual([e["elapsed_ns"] for e in events], sorted(e["elapsed_ns"] for e in events))
        joint = [e for e in events if e.get("path") == "nested/joint.txt"]
        opens = [e for e in joint if e["event"] == "project_open"]
        self.assertEqual([e["actor"] for e in opens], ["Research01", "Research02"])
        closes = [e for e in joint if e["event"] == "project_close_write"]
        self.assertEqual(len(closes), 1)
        self.assertIsNone(closes[0]["actor"])
        self.assertEqual(closes[0]["sha256"], hashlib.sha256(b"value\n").hexdigest())
        self.assertLess(opens[0]["seq"], closes[0]["seq"])
        self.assertEqual(opens[1]["bytes"], 6)
        self.assertEqual(opens[1]["sha256"], closes[0]["sha256"])
        self.assertEqual(closes[0]["inode"], opens[1]["inode"])
        self.assertEqual(next(e["actor"] for e in events if e["event"] == "tool_end"), "Research02")
        report = analyze_cohort(out, audit_turns=True, include_scores=True)
        self.assertEqual(report["timeline"]["project_close_write_snapshots"], {"hashed": 2})
        first = report["timeline"]["first_project_open"]["nested/joint.txt"]
        self.assertEqual((first["seq"], first["actor"]), (opens[0]["seq"], "Research01"))
        for file in (out / "transcripts").glob("*.json.gz"):
            for msg in json.loads(gzip.decompress(file.read_bytes())):
                if msg["role"] == "user":
                    continue
                stamp = msg["_clock"]
                matching = events[stamp["seq"] - 1]
                self.assertEqual(matching["actor"], file.name.split(".")[0])
                self.assertEqual(matching["elapsed_ns"], stamp["elapsed_ns"])
        path.write_bytes(b"".join(lines[1:]))
        with self.assertRaisesRegex(ValueError, "timeline"):
            analyze_cohort(out, audit_turns=True)
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing evidence"):
            require_complete_source(out, summary)

    async def test_detached_background_project_opens_drain_before_tool_end_without_crashing_monitor(self):
        cfg = load_config()
        cfg["models"] = {"fixture": {"model_id": "fixture"}}
        cfg["api_base"] = "https://gateway.invalid/v1"
        out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "detached"
        command = (
            "nohup setsid sh -c 'i=0; while [ $i -lt 500 ]; do "
            "echo x > /var/tmp/exports/project/bg_${$}_$i.txt; i=$((i+1)); done' "
            "</dev/null >/dev/null 2>&1 & sleep 0.05"
        )

        async def respond(req):
            turn = sum(m["role"] == "assistant" for m in req["messages"])
            if turn < 5:
                message = {"role": "assistant", "tool_calls": [{"id": f"c{turn}", "function": {
                    "name": "bash", "arguments": json.dumps({"command": command})}}]}
                reason = "tool_calls"
            else:
                message, reason = {"role": "assistant", "content": "done"}, "stop"
            return {"model": "fixture", "usage": {"total_tokens": 10},
                    "choices": [{"message": message, "finish_reason": reason}]}

        async with asyncio.timeout(30):
            summary = await run_cohort(task_id="open-heilbronn-triangle", population=8, cfg=cfg, api_key="fixture",
                                       model_cfg=select_models(cfg)[0], out_dir=out, client=Mock(chat_completion=respond))
        self.assertTrue(summary["complete"], summary.get("errors"))
        self.assertIsNone(summary["final"].get("project_open_error"))
        self.assertGreater(summary["final"]["project_open_count"], 0)
        self.assertGreater(summary["final"]["project_close_write_count"], 0)
        report = analyze_cohort(out, include_scores=True, audit_turns=True)
        self.assertEqual(report["timeline"]["project_opens"], summary["final"]["project_open_count"])
        self.assertEqual(report["timeline"]["project_close_write_count"],
                         summary["final"]["project_close_write_count"])
