"""Real shared-file order, private transcript clocks and incomplete evidence."""
import asyncio
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from swarmorg.analyze import analyze_cohort
from swarmorg.evidence import require_complete_source
from swarmorg.run import load_config, run_cohort, select_models
from swarmorg.timeline import TIMELINE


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
        opens = [e for e in events if e.get("path") == "nested/joint.txt"]
        self.assertEqual([e["actor"] for e in opens], ["Research01", "Research02"])
        self.assertEqual(next(e["actor"] for e in events if e["event"] == "tool_end"), "Research02")
        report = analyze_cohort(out, audit_turns=True, include_scores=True)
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
            "nohup sh -c 'i=0; while [ $i -lt 500 ]; do "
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
        report = analyze_cohort(out, include_scores=True, audit_turns=True)
        self.assertEqual(report["timeline"]["project_opens"], summary["final"]["project_open_count"])
