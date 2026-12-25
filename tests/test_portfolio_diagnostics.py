"""Short, catalog-wide diagnostic scheduling. Never contacts a gateway."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from swarmorg import portfolio, portfolio_coverage as cover, portfolio_study as study, run, settings
from swarmorg.tasks import TASKS

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
MODELS = ["terra", "sol"]


class CoverageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = settings.load_config(EXAMPLES / "portfolio-short.json")
        self.bundles = json.loads((EXAMPLES / "portfolio-bundles.json").read_bytes())

    def plan(self, widths=None):
        return cover.plan_coverage(self.cfg, MODELS, self.bundles, widths)

    def test_short_uses_current_inputs_for_every_project_without_overrides(self):
        full = settings.load_config(EXAMPLES / "portfolio-t50-coverage.json")
        main = settings.load_config(EXAMPLES / "portfolio-main.json")
        for key in ("portfolio", "comms", "sandbox", "command_timeout_seconds", "response_bash_seconds"):
            self.assertEqual(self.cfg[key], full[key])
        plan, jobs = cover.plan_coverage(self.cfg, ["sol"], self.bundles)
        self.assertEqual((plan["population"], plan["turns"], plan["seconds"]), (8, 15, 900))
        self.assertEqual((plan["service_tier"], plan["response_bash_seconds"]), ("default", 45))
        self.assertTrue(plan["minimal_comms"])
        self.assertFalse(plan["async_shell"] or plan["inline_brief"] or plan["freeze_on_acceptance"])
        self.assertEqual(len(jobs), 4)
        self.assertCountEqual([t for b in plan["blocks"] for t in b["projects"]], TASKS)
        for cfg, row in jobs.values():
            self.assertEqual(row["population"], 8)
            self.assertEqual(len(cfg["portfolio_tasks"]), 3)
            ref = dict(main, portfolio_tasks=cfg["portfolio_tasks"], interaction_arm="interactive")
            short, long = (study.materials(c, 8) for c in (cfg, ref))
            self.assertEqual(short["startup"], long["startup"])
            self.assertEqual(run.cohort_tools(cfg), run.cohort_tools(ref))
            self.assertEqual([tool["function"]["name"] for tool in run.cohort_tools(cfg)],
                             ["bash", "send", "read", "submit_evaluation", "project_status", "wait"])
            for actor, (prompt,) in short["prompts"].items():
                self.assertEqual(prompt.replace("15 turns and 900 seconds", "50 turns and 7200 seconds"),
                                 long["prompts"][actor][0])

    def test_single_pass_unlocked_and_rotating(self):
        original = deepcopy(self.cfg)
        widths = [1, 2, 2, 1]
        plan, jobs = self.plan(widths)
        self.assertEqual(original, self.cfg)
        self.assertEqual((plan["population"], plan["turns"], plan["seconds"]), (8, 15, 900))
        self.assertEqual(len(jobs), 4)
        self.assertCountEqual([t for b in plan["blocks"] for t in b["projects"]], TASKS)
        for i, block in enumerate(plan["blocks"]):
            self.assertEqual(block["model"], MODELS[i % 2])
            self.assertEqual(block["projects"], self.bundles[i])
            self.assertEqual(list(block["ids"]), ["interactive"])
            c, row = jobs[block["ids"]["interactive"]]
            self.assertEqual(c["portfolio"]["workers"], widths[i])
            self.assertEqual(c["max_attempts"], 1)
            self.assertFalse(c["portfolio"]["freeze_on_acceptance"])
            inputs = study.materials(c, 8)
            self.assertEqual(len(inputs["startup"]), 8)
            self.assertEqual(len({v["/workspace/task.md"] for v in inputs["startup"].values()}), 1)
            self.assertTrue(all(p["release_seconds"] == 0 for p in inputs["objective"]["projects"].values()))

    def test_inline_only_common_files_same_goal_no_early_brief(self):
        task = self.bundles[0][0]
        self.cfg["portfolio"]["release_seconds"][task] = 20
        plain, plain_jobs = self.plan()
        inline, jobs = cover.plan_coverage(self.cfg, MODELS, self.bundles, inline_brief=True)
        self.assertTrue(inline["inline_brief"])
        self.assertFalse(plain["inline_brief"])
        for a, b in zip(plain["blocks"], inline["blocks"], strict=True):
            old = study.materials(plain_jobs[a["ids"]["interactive"]][0], 8)
            new = study.materials(jobs[b["ids"]["interactive"]][0], 8)
            self.assertEqual(old["objective"], new["objective"])
            self.assertEqual(old["startup"], new["startup"])
            self.assertNotEqual(a["ids"], b["ids"])
            for actor, files in new["startup"].items():
                prompt, = new["prompts"][actor]
                self.assertNotIn("Project ID | Project | Metric", prompt)
                self.assertIn("Project ID | Project | Metric", old["prompts"][actor][0])
                for path in ("/workspace/task.md", "/workspace/environment.txt"):
                    self.assertIn(files[path], prompt)
                self.assertNotIn(f"/workspace/{task}.md", files)
                self.assertEqual(prompt.count("Work together"), 1)
                self.assertIn("one score", prompt)
                self.assertNotRegex(prompt.lower(), "speciali[sz]|roles?|leaders?|divide|workflow|assign")

    def test_switch_records_width_and_reserves_memory(self):
        (one, _), (two, _) = [next(iter(self.plan(w)[1].values())) for w in ([1], [2])]
        self.assertNotEqual(run._matrix_digest(one), run._matrix_digest(two))
        a, b = [study.materials(c, 8) for c in (one, two)]
        self.assertEqual(a["prompts"], b["prompts"])
        self.assertNotEqual(a["opening_sha256"], b["opening_sha256"])
        low, high = [run._memory_plan(c, [8])["per_cohort_mb"][8] for c in (one, two)]
        self.assertEqual(high - low, portfolio.WORKER_MB)
        for w in ([], [0], [True], [1, 2], [1.5], [-1]):
            with self.assertRaises(ValueError):
                self.plan(w)

    def test_dev_case_workers_are_bounded_and_registered_per_job(self):
        self.cfg["portfolio"]["dev_case_workers"] = 1
        single, jobs = self.plan()
        self.assertEqual(single["dev_case_workers"], 1)
        serial = next(iter(jobs.values()))[0]
        self.cfg["portfolio"]["dev_case_workers"] = 2
        parallel, jobs = self.plan()
        paired = next(iter(jobs.values()))[0]
        self.assertEqual(parallel["dev_case_workers"], 2)
        self.assertNotEqual(run._matrix_digest(serial), run._matrix_digest(paired))
        self.assertEqual(study.materials(serial, 8)["prompts"], study.materials(paired, 8)["prompts"])
        self.assertEqual(run._memory_plan(serial, [8]), run._memory_plan(paired, [8]))
        for invalid in (0, 3, True, 1.5, "2"):
            self.cfg["portfolio"]["dev_case_workers"] = invalid
            with self.assertRaisesRegex(ValueError, "dev_case_workers"):
                self.plan()

    def test_request_window_is_shared_and_registered_even_in_preview(self):
        plan, jobs = cover.plan_coverage(self.cfg, MODELS, self.bundles, parallel=2)
        self.assertEqual(plan["parallel"], 2)
        for key in ("initial_inflight", "max_inflight"):
            self.assertEqual(plan["gateway_limits"][key], 2 * plan["population"])
        self.assertTrue(all(c["gateway_limits"] == plan["gateway_limits"] for c, _ in jobs.values()))
        with self.assertRaises(ValueError):
            cover.plan_coverage(self.cfg, MODELS, self.bundles, parallel=3)

    def test_invalid_or_duplicate_project_cannot_spend(self):
        original = self.bundles[-1][-1]
        for k in ("unknown", self.bundles[0][0]):
            self.bundles[-1][-1] = k
            with self.assertRaises(ValueError):
                self.plan()
        self.bundles[-1][-1] = original
        self.cfg["max_attempts"] = 2
        with self.assertRaises(ValueError):
            self.plan()

    def test_preview_and_matched_study_override(self):
        args = ["preview", "--config", str(EXAMPLES / "portfolio-short.json"), "--models", *MODELS,
                "--workers", "2"]
        with tempfile.TemporaryDirectory() as tmp, patch.object(run, "execute_matrix") as execute:
            for module, extra in [(cover, ["--bundles", str(EXAMPLES / "portfolio-bundles.json")]),
                                  (study, ["--out", str(Path(tmp) / "new"), "--tasks", *self.bundles[0], "--populations", "16", "--seed", "7",
                                           "--repeats", "1"])]:
                with patch("sys.argv", args + extra), redirect_stdout(io.StringIO()) as out:
                    module.main()
                blocks = json.loads(out.getvalue())["blocks"]
                if module is cover:
                    self.assertEqual([b["workers"] for b in blocks], [2] * 4)
                else:
                    expected = deepcopy(self.cfg)
                    expected["portfolio"]["workers"] = 2
                    plan, _ = study.plan_blocks(expected, MODELS, tasks=self.bundles[0], population=16,
                                                seed=7, repeats=1)
                    self.assertEqual(blocks, plan["blocks"])
            execute.assert_not_called()

    async def test_four_jobs_one_budget_and_no_automatic_repeats(self):
        self.cfg["api_base"] = "https://example.invalid/v1"
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "resolve_api_key", return_value="fake"), \
                patch.object(run.SwarmOrgSandbox, "resolve_image", return_value="sha256:fake"), \
                patch.object(run, "_memory_plan", return_value={"per_cohort_mb": {8: 1}, "budget_mb": 10}), \
                patch.object(run, "execute_matrix", return_value={"stop": False, "completed": 1}) as execute, \
                patch.object(study, "verify", return_value={"usage": {"responses": 120}, "elapsed_seconds": 1}), \
                redirect_stdout(io.StringIO()):
            root = Path(tmp) / "run"
            await cover.execute(root, self.cfg, MODELS, self.bundles, [1, 2, 2, 1],
                                allow_paid=True, parallel=2, inline_brief=True)
            calls = [c.kwargs for c in execute.await_args_list]
            self.assertEqual([c["out_root"].name for c in calls], ["01-terra", "02-sol", "03-terra", "04-sol"])
            self.assertEqual(len({id(c["invocation"].budget) for c in calls}), 1)
            self.assertTrue(all(len(c["rows"]) == 1 and c["cfg"]["portfolio_inline_brief"] for c in calls))
            self.assertTrue(json.loads((root / "plan.json").read_bytes())["inline_brief"])

    async def test_failure_stops_next_batch_and_existing_root_blocks_retry(self):
        self.cfg["api_base"] = "https://example.invalid/v1"
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings, "resolve_api_key", return_value="fake"), \
                patch.object(run.SwarmOrgSandbox, "resolve_image", return_value="sha256:fake"), \
                patch.object(run, "_memory_plan", return_value={"per_cohort_mb": {8: 1}, "budget_mb": 10}), \
                patch.object(run, "execute_matrix", AsyncMock(return_value={"stop": True})) as execute, \
                redirect_stdout(io.StringIO()):
            root = Path(tmp) / "fresh"
            args = (root, self.cfg, MODELS, self.bundles)
            with self.assertRaises(ValueError):
                await cover.execute(*args)
            with self.assertRaises(ValueError):
                await cover.execute(*args, allow_paid=True, parallel=3)
            self.assertFalse(root.exists())
            with self.assertRaises(RuntimeError):
                await cover.execute(*args, allow_paid=True, parallel=2)
            with self.assertRaises(FileExistsError):
                await cover.execute(*args, allow_paid=True, parallel=2)
            self.assertEqual(execute.await_count, 2)


class QueueReplayTests(unittest.TestCase):
    def test_reorder_by_submission_including_invalid_and_release_before_delivery(self):
        from swarmorg.queue_replay import replay_queue

        def job(i, arrival, start, service):
            return dict(job_id=f"j{i}", project="project", queued_ms=arrival, started_ms=start,
                        computed_ms=start + service, elapsed_ms=start + service + 15000)
        jobs = [dict(job(2, 0, 0, 50), status="invalid"), job(3, 4, 50, 10), job(1, 0, 0, 90)]
        progress = dict(candidates=jobs, portfolio={"jobs": {"delivered": 3}})
        one = replay_queue(progress, 1)
        two = replay_queue(progress, 2)
        self.assertEqual([j["queue_ms"] for j in one], [0, 90, 136])
        self.assertEqual([j["queue_ms"] for j in two], [0, 0, 46])
        self.assertEqual(two[-1]["delivery_ms"], 15060)
        self.assertTrue(all(j["delivery_ms"] == j["observed_delivery_ms"] for j in two))
        progress["portfolio"]["jobs"]["cancelled"] = 1
        with self.assertRaises(ValueError):
            replay_queue(progress, 2)

    def test_no_arrivals(self):
        from swarmorg.queue_replay import replay_queue
        progress = dict(candidates=[], portfolio={"jobs": {}})
        self.assertEqual(replay_queue(progress, 2), [])
        with self.assertRaises(ValueError):
            replay_queue(progress, 0)
