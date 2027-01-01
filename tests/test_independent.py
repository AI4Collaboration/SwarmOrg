"""Offline registration, admission, isolation, retries and resume for the independent controls."""
import asyncio
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import gzip
import io
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from swarmorg import axonhub_agent as gateway, environment, independent, research, run, settings
from swarmorg import portfolio_pilot as pilot
from swarmorg.client import RetryExhausted


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", dict(OPENAI_BASE_URL="http://localhost/v1",
                                                      OPENAI_API_KEY="test", SWARMORG_PROMPT_CACHE="openrouter"),
                                     clear=True))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_slots_match_solo_templates_and_prespecified_panel(self):
        base, cfgs = research.build("rishit")
        spec = settings.load_config()["independent_search"]
        models = ["neon", "gpt-6-luna", "ds-v4.1-flash", "ds-v4.1-flash-1214", "glm-flash", "lightning", "ultra"]
        rng = random.Random(7281)
        sample = models + rng.sample(models, 3)
        rng.shuffle(sample)
        panel, slots, counts, widths = {}, set(), Counter(), Counter()
        for key, job in spec["batches"].items():
            plan, configs = independent.build(key, (base, cfgs))
            task, model, k = job["task"], job["model"], job["width"]
            self.assertEqual((plan["models"], plan["tasks"], plan["populations"]), ([model], [task], [1]))
            self.assertEqual((plan["seeds"], plan["turns"], plan["seconds"], plan["thinking_level"]),
                             ([7281], 20, 7200, "high"))
            if plan["panel"]:
                self.assertEqual(k, 32)
                self.assertNotIn(task, panel)
                panel[task] = model
            self.assertEqual(len(plan["cells"]), k)
            widths[job["stage"], k] += 1
            counts[job["stage"], plan["route"]] += k
            old = next(c for c in base["cells"] if c["tasks"] == [task] and c["population"] == 1)
            for i, cell in enumerate(plan["cells"]):
                cfg = configs[cell["id"]]
                self.assertEqual((cell["population"], cell["arm"], cfg["comms"]["mode"]), (1, "solo", "solo"))
                self.assertEqual(cell["offset_seconds"], 25 * i / (k - 1))
                self.assertNotIn(cell["id"], slots)
                slots.add(cell["id"])
                for field in ("tools_sha256", "prompt_sha256", "opening_sha256", "objective_sha256"):
                    self.assertEqual(cell[field], old[field])
            self.assertEqual(research.inputs_for(cfg, 1), research.inputs_for(cfgs[old["id"]], 1))
        self.assertEqual(panel, dict(zip(base["tasks"], sample, strict=True)))
        self.assertEqual(widths, {(1, 4): 1, (1, 16): 4, (1, 32): 5, (2, 32): 9})
        self.assertEqual(counts, {(1, "original"): 164, (1, "openrouter"): 64,
                                  (2, "original"): 160, (2, "openrouter"): 128})
        self.assertEqual(len(slots), 516)

    def test_ayush_stops_at_the_main_study(self):
        formal = research.build("ayush")
        cells = formal[0]["cells"]
        self.assertEqual(len(cells), 250)
        self.assertEqual(Counter(c["population"] for c in cells), {k: 50 for k in (1, 4, 8, 16, 32)})
        self.assertEqual(formal[0]["max_member_responses"], 61000)
        spec = settings.load_config()["independent_search"]
        self.assertEqual(spec["owner"], "rishit")
        self.assertTrue(set(formal[0]["models"]).isdisjoint(job["model"] for job in spec["batches"].values()))
        with self.assertRaisesRegex(ValueError, "assigned to rishit"):
            independent.build(next(iter(spec["batches"])), formal)

    def test_preview_and_selection_cannot_queue_the_main_study(self):
        with patch.object(independent, "_collect") as paid, patch.object(run, "SwarmOrgSandbox") as sandbox:
            self.assertEqual(independent.main(["--stage", "1"]), 0)
            self.assertEqual(independent.main(["--stage", "2", "--check", str(self.root)]), 1)
            for args in (["--execute"], ["--allow-paid"], ["--out", str(self.root)],
                         ["--out", str(self.root), "--execute", "--allow-paid"],
                         ["--out", str(self.root), "--execute", "--allow-paid", "--route", "original"],
                         ["--out", str(self.root), "--execute", "--allow-paid", "--formal", "--populations", "1"],
                         ["--out", str(self.root), "--execute", "--allow-paid", "--formal", "--populations", "32"],
                         ["--model", ""], ["--model", "ultra"], ["--model", "neon", "--route", "openrouter"]):
                with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                    independent.main(["--stage", "1", *args])
            paid.assert_not_called()
            sandbox.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def _fake_host(self, name="T08-M03-N04"):
        self.plan, self.configs = independent.build(name)
        self.raw = self.root / name
        self.memory = self.enterContext(patch.object(run, "sandbox_budget_mb", return_value=64 * 1024))
        self.sandbox = self.enterContext(patch.object(run, "SwarmOrgSandbox"))
        self.sandbox.resolve_image.return_value = self.plan["image_id"]

        def export(folder):
            (folder / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (folder / "project.tar.gz").write_bytes(gzip.compress(bytes(1024)))
            return {"project_open_count": 0}

        self.boxes = []

        def box(*args, **kwargs):
            obj = Mock(kill_actor=AsyncMock(), exec_command=AsyncMock())
            obj.start.return_value = dict(image_id=self.plan["image_id"])
            obj.export_final.side_effect = export
            self.boxes.append(obj)
            return obj
        self.sandbox.side_effect = box
        self.client = self.enterContext(patch.object(gateway, "_client_for")).return_value
        self.requests = []

        async def chat(req):
            self.assertEqual(len(self.boxes), max(len(self.requests) + 1, self.plan["peak_members"]))
            self.assertEqual(len(req["messages"]), 1)
            self.assertEqual(req["reasoning"]["effort"], "high")
            self.assertEqual(req["model"], self.plan["deployment"])
            self.requests.append(req)
            return {"model": req["model"], "choices": [{"message": {"role": "assistant", "content": "done"},
                                                         "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 9, "completion_tokens": 2}}
        self.client.chat_completion = chat
        self.enterContext(patch.object(independent, "_Staggered", lambda make, due: environment._Adapter(make)))

    def collect(self):
        return asyncio.run(asyncio.wait_for(independent._collect(self.plan, self.configs, self.raw), 12))

    def test_reject_mismatched_host_before_inference(self):
        self._fake_host()
        self.memory.return_value = 4096
        with self.assertRaisesRegex(ValueError, "8192 MiB"):
            self.collect()
        self.memory.return_value = 65536
        with patch.dict("os.environ", OPENAI_BASE_URL="https://openrouter.ai/api/v1"):
            with self.assertRaisesRegex(ValueError, "original gateway"):
                self.collect()
        with patch.dict("os.environ", SWARMORG_CLIENT_MAX_INFLIGHT="3"):
            with self.assertRaisesRegex(ValueError, "INFLIGHT"):
                self.collect()
        self.sandbox.resolve_image.return_value = "another image"
        with self.assertRaisesRegex(ValueError, "image"):
            self.collect()
        self.sandbox.assert_not_called()

    def test_prepare_failure_releases_waiters_without_charging(self):
        self._fake_host()
        box = self.sandbox.side_effect

        def broken(*args, **kwargs):
            obj = box(*args, **kwargs)
            if args[1]["size_cell"]["id"].endswith("r02"):
                obj.start.side_effect = RuntimeError("start failed")
            return obj
        self.sandbox.side_effect = broken
        with self.assertRaisesRegex(RuntimeError, "start failed"):
            self.collect()
        self.assertFalse(self.requests)
        self.assertTrue(all(sb.close.called for sb in self.boxes))

    def test_32_isolated_solos_common_start_and_resume(self):
        self._fake_host("T10-M01-N32")
        state = self.collect()
        self.assertTrue(independent.audit(self.plan, self.raw, state)["synchronized"])
        self.assertEqual(len(state["complete"]), 32)
        self.assertTrue(self.collect()["ready"])
        self.assertEqual(len({id(r) for r in self.requests}), 32)
        self.assertEqual(len({req["session_id"] for req in self.requests}), 32)
        self.assertEqual(len(self.boxes), 32)
        self.assertTrue(all(sb.close.called for sb in self.boxes))
        for i, cell in enumerate(self.plan["cells"]):
            reg = pilot._read(self.raw / cell["id"] / "registration.json")
            self.assertEqual(reg["pilot_limits"]["offset_seconds"], 25 * i / 31)

    def test_audit_distinguishes_missing_usage_and_incorrect_model(self):
        self._fake_host()
        state = self.collect()
        cid = state["complete"][0]
        path = self.raw / cid / "summary.json"
        summary = pilot._read(path)
        summary["usage"]["Research01"]["completion_reports"] = 0
        path.write_text(json.dumps(summary))
        result = independent.audit(self.plan, self.raw, state)
        self.assertEqual(result["missing_usage"], [cid])
        self.assertTrue(result["synchronized"])
        summary["adapter_models"] = {"wrong-version": 1}
        path.write_text(json.dumps(summary))
        with self.assertRaisesRegex(ValueError, "response model"):
            independent.audit(self.plan, self.raw, state)

    def test_retry_keeps_attempt_and_invalidates_time_match(self):
        self._fake_host()
        success = self.client.chat_completion

        async def fail_once(req):
            self.client.chat_completion = success
            self.requests.append(req)
            raise RetryExhausted("fixture", 0)
        self.client.chat_completion = fail_once
        result = independent.audit(self.plan, self.raw, self.collect())
        self.assertTrue(result["ready"])
        self.assertFalse(result["synchronized"])
        self.assertEqual(len(list(self.raw.glob("*-attempt-01/summary.json"))), 1)
        self.assertEqual(len(self.requests), 5)
        self.assertTrue(self.collect()["ready"])
        self.assertEqual(len(self.requests), 5)
