"""Offline subscription coverage. No installed Claude Code, account or model calls."""
import asyncio
from contextlib import redirect_stderr, redirect_stdout
import gzip
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from swarmorg import claude, run


TASK = "open-heilbronn-triangle"


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "result"
        self.args = ["--model", "haiku", "--task", TASK, "--out", str(self.root), "--population", "16"]

    def test_preview_offline_and_explicit(self):
        with patch.object(claude, "collect") as collect, redirect_stdout(io.StringIO()) as out, \
                patch.dict(os.environ, OPENAI_BASE_URL="https://unused.invalid"):
            claude.main(self.args)
        preview = json.loads(out.getvalue())
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["model"], "claude-haiku-5-5")
        self.assertEqual(claude.plan(run.load_config(), "opus", TASK, 64)["model"], "claude-opus-5-5")
        collect.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_rejects_partial_opt_in_stress_other_models_and_unsafe_outputs(self):
        for extra in (["--execute"], ["--allow-subscription"], ["--model", "hydrogen"],
                      ["--population", "128"], ["--out", str(run.REPO / "temp")],
                      ["--out", str(self.root.parent)], ["--formal"], ["--pilot", "check"]):
            with self.subTest(extra=extra), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                claude.main(self.args + extra)
        self.assertFalse(self.root.exists())


# A real pipe exercises the opening barrier, parallel tool dispatch, response
# routing, closure and early exits without starting Node or reading any credentials.
BRIDGE = r"""
import json, os, sys
from pathlib import Path
def emit(**event):
    print(json.dumps(event), flush=True)
init = json.loads(input())
actors = init["actors"]
assert init["type"] == "init" and len(actors) == 16
assert not any(k in os.environ for k in ("ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "NODE_OPTIONS"))
assert [t["function"]["name"] for t in init["tools"]] == ["bash", "send_message", "read_messages", "list_channels"]
for actor in actors:
    if not MISSING:
        Path(actor + ".jsonl").write_text("{}\n")
emit(type="ready", count=len(actors), harness={"sdk": "fixture", "cli": "fixture"})
start = json.loads(input())
assert start["type"] == "start" and set(start["prompts"]) == set(actors)
if FAIL:
    sys.exit(1)
def turn(actor, number, **message):
    choice = dict(message=dict(role="assistant", **message), finish_reason="tool_calls" if number == 1 else "stop")
    emit(type="turn", actor=actor, number=number, data=dict(model=init["model"], choices=[choice]))
for actor in reversed(actors):
    emit(type="tick", actor=actor)
    turn(actor, 1, content="", tool_calls=[
        dict(id=actor, function=dict(name="bash", arguments=json.dumps({"command": actor}))),
        dict(id=actor+"-list", function=dict(name="list_channels", arguments="{}"))])
for line in sys.stdin:
    command = json.loads(line)
    if command["type"] == "retire":
        continue
    actor = command["actor"]
    first, second = command["replies"]
    assert first["tool_call_id"] == actor and second["tool_call_id"] == actor+"-list"
    assert json.loads(first["content"])["stdout"] == actor
    turn(actor, 2, content="Done.")
"""


class SubscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "result"
        self.cfg = run.load_config()
        self.selection = claude.plan(self.cfg, "haiku", TASK, 16)
        self.enterContext(patch.dict(os.environ, ANTHROPIC_API_KEY="fixture", NODE_OPTIONS="unused",
                                     OPENAI_BASE_URL="https://unused.invalid"))
        self.enterContext(patch.object(run.settings, "make_client", side_effect=AssertionError("gateway")))
        self.enterContext(patch.object(run, "sandbox_budget_mb", return_value=4096))
        sandbox = self.enterContext(patch.object(run, "SwarmOrgSandbox")).return_value
        sandbox.start.return_value = {"image_id": "fixture"}
        sandbox.kill_actor = AsyncMock()
        sandbox.exec_command = AsyncMock(side_effect=lambda actor, command, **kw: {"stdout": command, "exit_code": 0})

        def export(out):
            (out / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (out / "project.tar.gz").write_bytes(gzip.compress(bytes(1024)))
            return {"project_open_count": 0}

        sandbox.export_final.side_effect = export

    async def exercise(self, fail=False, missing=False):
        spawn = asyncio.create_subprocess_exec
        script = f"FAIL={fail}\nMISSING={missing}\n" + BRIDGE

        async def fixture(*args, **kwargs):
            return await spawn(sys.executable, "-c", script, **kwargs)

        with patch.object(asyncio, "create_subprocess_exec", fixture), patch.object(claude, "shutil") as lookup:
            lookup.which.return_value = sys.executable
            return await claude.collect(self.cfg, self.selection, self.root)

    async def test_complete_subscription_archive_and_audit(self):
        archive = await self.exercise()
        self.assertTrue(archive.is_file())
        raw = self.root / "raw" / claude.SUITE
        reg = json.loads((raw / "registration.json").read_bytes())
        self.assertEqual(reg["suite"], claude.SUITE)
        self.assertNotEqual(reg["matrix_sha256"], run._matrix_digest(self.cfg))
        self.assertEqual(reg["swarmorg_catalog_id"], self.selection["catalog_id"])
        self.assertIsNone(reg["gateway_limits"])
        review = json.loads((self.root / "review.json").read_bytes())
        self.assertTrue(review["complete"])
        self.assertEqual(review["model_identity"], "matched")
        self.assertEqual(review["N"], 16)
        self.assertEqual(len(list((raw / "native").glob("*.jsonl"))), 16)
        with self.assertRaises(FileExistsError):
            await self.exercise()

    async def test_early_exit_preserves_partial_attempt(self):
        with self.assertRaisesRegex(RuntimeError, "exited early"):
            await self.exercise(fail=True)
        manifest, = (self.root / "archives").glob("*.archive.json")
        self.assertFalse(json.loads(manifest.read_bytes())["cohort_complete"])
        self.assertFalse((self.root / "review.json").exists())

    async def test_missing_native_events_cannot_seal_as_complete(self):
        with self.assertRaisesRegex(RuntimeError, "Missing native events"):
            await self.exercise(missing=True)
        manifest, = (self.root / "archives").glob("*.archive.json")
        self.assertFalse(json.loads(manifest.read_bytes())["cohort_complete"])
