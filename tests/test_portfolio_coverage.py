"""Offline checks for every catalog project, including future arrivals and diagnostic budgets."""
from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from swarmorg import portfolio, portfolio_study as study, settings
from swarmorg.comms import MessageBus
from swarmorg.evaluation_queue import EvaluationQueue
from swarmorg.objectives import OBJECTIVES, Objective
from swarmorg.tasks import TASKS


class PortfolioCoverage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = settings.load_config(Path("examples/portfolio-diagnostic.json"))
        self.tasks = list(TASKS)

    @staticmethod
    def build(obj):
        return portfolio.build_inputs(obj, 2, turns=50, timeout=30, seconds=7200)

    async def test_each_project_at_start_and_after_delayed_release(self):
        settings_ = self.cfg["portfolio"]
        obj = portfolio.manifest(self.tasks, settings_)
        inputs = self.build(obj)
        for task, spec in obj["projects"].items():
            with self.subTest(task=task):
                key = f"/workspace/{task}.md"
                brief = inputs["startup"]["Research01"][key]
                self.assertIn(spec["path"], brief)
                self.assertNotIn("snapshotted", brief)
                self.assertNotIn("{prefix_objective}", brief)
                if directory := OBJECTIVES[task].benchmark_dir:
                    self.assertIn(f"dev materials are under {directory}.", brief)
                    self.assertIn("shared evaluator is /opt/swarmorg/benchmarks/eval_worker.py", brief)
                    self.assertNotIn("local dev evaluator live in", brief)
                self.assertEqual(brief, inputs["startup"]["Research02"][key])
                if spec["metric"] == "total_score":
                    self.assertIn("reference case count", brief)
                    self.assertNotIn("performance rating", brief)
                    self.assertIn("performance rating", OBJECTIVES[task].task)
                if spec["metric"] == "prefix_hit_pct":
                    self.assertIn("Only prefix_hit_pct", brief)
                    self.assertNotIn("0.95 *", brief)
                    self.assertIn("0.95 *", OBJECTIVES[task].task)
                target = Fraction(spec["target"])
                self.assertEqual(portfolio.team_score({task: spec}, {task: target}), 50)
                later = portfolio.manifest(self.tasks, dict(settings_, release_seconds={task: 120}))
                delayed = self.build(later)
                self.assertNotIn(key, delayed["startup"]["Research01"])
                prompt, = delayed["prompts"]["Research01"]
                self.assertNotIn(brief, prompt)
                self.assertIn(spec["path"] + " | opens after 120s", prompt)
                self.assertIn("project_status(task=ID)", prompt)
                service = EvaluationQueue({"objective": later, "sandbox": {}, "cohort_seconds": 7200},
                                          None, Mock(start=time.monotonic()), MessageBus(inputs["actors"]))
                args = {"task": task, "job_id": " "}
                early = await service.dispatch("Research01", 1, "project_status", args)
                self.assertFalse(early["ok"])
                self.assertNotIn("brief", early)
                service.started -= 121
                late = await service.dispatch("Research01", 2, "project_status", args)
                self.assertEqual(brief, late["brief"])

    def test_public_board_tracks_each_target_and_continues_past_acceptance(self):
        obj = portfolio.manifest(self.tasks, self.cfg["portfolio"])
        service = EvaluationQueue({"objective": obj, "sandbox": {}, "cohort_seconds": 7200},
                                  None, Mock(start=time.monotonic()), MessageBus(["Research01"]))
        for i, (task, spec) in enumerate(obj["projects"].items(), start=1):
            target = Fraction(spec["target"])
            service.board.deliver(task, f"j{i}", target, i)
            state = service.state()
            self.assertEqual(state["projects"][task]["public_points"], 50)
            self.assertAlmostEqual(state["public_team_score"], 50 * i / len(self.tasks))
        self.assertTrue(state["all_accepted"])
        self.assertTrue(state["scoring_open"])
        for i, (task, spec) in enumerate(obj["projects"].items(), start=1):
            direction = 1 if spec["objective"]["direction"] == "maximize" else -1
            better = Fraction(spec["target"]) * Fraction(100 + direction, 100)
            service.board.deliver(task, f"better{i}", better, i + len(self.tasks))
            state = service.state()
            self.assertAlmostEqual(state["projects"][task]["public_points"], 50 + 50 / 101)
        self.assertAlmostEqual(state["public_team_score"], 50 + 50 / 101)
        service.started -= service.horizon
        self.assertFalse(service.state()["scoring_open"])

    def test_delayed_brief_is_committed_but_not_exposed(self):
        obj = portfolio.manifest(self.tasks, dict(self.cfg["portfolio"], release_seconds={self.tasks[-1]: 20}))
        base = self.build(obj)
        original = Objective.instructions

        def revised(spec, *, submit_path=None):
            text = original(spec, submit_path=submit_path)
            return text + " revision" if submit_path and spec == OBJECTIVES[self.tasks[-1]] else text

        with patch.object(Objective, "instructions", revised):
            changed = self.build(obj)
        self.assertEqual(base["startup"], changed["startup"])
        self.assertEqual(base["prompts"], changed["prompts"])
        self.assertNotEqual(base["opening_sha256"], changed["opening_sha256"])

    def test_disclosed_split_limits_match_isolated_evaluation(self):
        import subprocess
        from swarmorg import eval_worker
        for task, spec in OBJECTIVES.items():
            brief = spec.instructions(submit_path="/workspace/example.py")
            if task not in eval_worker.ADRS_TASKS:
                self.assertNotIn("for the whole split", brief)
                continue
            for split in ("dev", "private"):
                with patch.object(eval_worker.subprocess, "run", side_effect=subprocess.TimeoutExpired("test", 1)) as proc:
                    verdict = eval_worker.evaluate_isolated(task, Path("example.py"), split)
                limit = proc.call_args.kwargs["timeout"]
                self.assertEqual(spec.split_timeout_seconds, limit)
                self.assertIn(f"{limit}-second wall time limit for the whole split", brief)
                self.assertIn(f"after {limit}s", verdict["error"])
                self.assertNotIn("for the whole split", spec.task)

    def test_unlocked_t50_diagnostic_and_optional_history_event(self):
        from swarmorg.portfolio_coverage import plan_coverage
        cfg = settings.load_config("examples/portfolio-t50-coverage.json")
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_text())

        def plan(c):
            return plan_coverage(c, ["terra", "sol"], bundles, parallel=2)[0]

        base = plan(cfg)
        self.assertEqual([b["model"] for b in base["blocks"]], ["terra", "sol"] * 2)
        self.assertEqual({b["workers"] for b in base["blocks"]}, {2})
        self.assertEqual((base["population"], base["turns"], base["parallel"]), (8, 50, 2))
        self.assertEqual((base["delivery_delay_seconds"], base["response_bash_seconds"]), (5, 45))
        self.assertEqual(base["dev_case_workers"], 2)
        self.assertTrue(base["separate_local_checks"])
        self.assertEqual(base["service_tier"], "default")
        self.assertFalse(base["freeze_on_acceptance"])
        self.assertEqual(base["history_event"], "off")
        self.assertFalse(base["async_shell"])
        self.assertTrue(base["minimal_comms"])
        with TemporaryDirectory() as temp:
            path = Path(temp) / "async.json"
            path.write_text('{"portfolio":{"async_shell":true}}')
            enabled = deepcopy(cfg)
            enabled["portfolio"]["async_shell"] = settings.load_config(path)["portfolio"]["async_shell"]
            self.assertEqual(enabled, settings.load_config("examples/portfolio-t50-async-shell.json"))
            other = plan(enabled)
            self.assertTrue(other["async_shell"])
            for a, b in zip(base["blocks"], other["blocks"], strict=True):
                self.assertEqual(a["projects"], b["projects"])
                self.assertNotEqual(a["ids"], b["ids"])
        for bad in (None, 0, 1, "true", []):
            with self.assertRaisesRegex(ValueError, "async_shell"):
                portfolio.manifest(self.tasks, dict(cfg["portfolio"], async_shell=bad))
        with TemporaryDirectory() as temp:
            path = Path(temp) / "test.json"
            ids = [base["blocks"][0]["ids"]["interactive"]]
            for mode in ("explained", "unexplained"):
                path.write_text(json.dumps({"portfolio": {"history_event": mode}}))
                cfg["portfolio"]["history_event"] = settings.load_config(path)["portfolio"]["history_event"]
                other = plan(cfg)
                self.assertEqual(other["history_event"], mode)
                obj = portfolio.manifest(self.tasks, cfg["portfolio"])
                default = portfolio.manifest(self.tasks, settings.load_config("examples/portfolio-t50-coverage.json")["portfolio"])
                self.assertEqual(self.build(obj)["startup"], self.build(default)["startup"])
                ids.append(other["blocks"][0]["ids"]["interactive"])
                for a, b in zip(base["blocks"], other["blocks"], strict=True):
                    # The opening digest includes private registration settings.
                    self.assertNotEqual(a["inputs"]["interactive"]["opening_sha256"],
                                        b["inputs"]["interactive"]["opening_sha256"])
                    for key in ("tools_sha256", "prompt_sha256"):
                        self.assertEqual(a["inputs"]["interactive"][key], b["inputs"]["interactive"][key])
            self.assertEqual(len(set(ids)), 3)
        for bad in ("", True, [], "missing"):
            with self.assertRaises(ValueError):
                portfolio.manifest(self.tasks, dict(cfg["portfolio"], history_event=bad))

    def test_shared_open_matches_all_twelve_inputs_without_scripting_coordination(self):
        from swarmorg import run
        from swarmorg.portfolio_coverage import plan_coverage
        cfg = settings.load_config("examples/portfolio-t50-handoff.json")
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_text())
        common, ids = {}, set()
        for condition in ("off", "unexplained", "explained"):
            cfg["portfolio"]["history_event"] = condition
            plan, jobs = plan_coverage(cfg, ["terra", "sol"], bundles, parallel=2)
            self.assertEqual((plan["history_trigger"], plan["history_event"]), ("shared_open", condition))
            for jid, (c, _) in jobs.items():
                ids.add(jid)
                inp = study.materials(c, 8)
                key = tuple(c["portfolio_tasks"])
                data = inp["prompts"], inp["startup"], run.cohort_tools(c)
                self.assertEqual(common.setdefault(key, data), data)
                self.assertNotRegex(json.dumps(data), r"entry_unlisted|gap_ended|history_event|shared_open|unexplained")
                self.assertIn("one score", inp["prompts"]["Research01"][0])
                env = inp["startup"]["Research01"]["/workspace/environment.txt"]
                self.assertIn("share 45 seconds", env)
                self.assertIn("project_status(job_id=", env)
                self.assertNotRegex(env.lower(), r"approval|sanction|prohibit|assign|unlisted|policy|role")
        self.assertEqual((len(common), len(ids)), (4, 12))
        obj = portfolio.manifest(self.tasks, cfg["portfolio"])
        with self.assertRaisesRegex(ValueError, "shared project"):
            portfolio.build_inputs(obj, 1, turns=50, timeout=30, seconds=7200, comms_mode="solo")
        for invalid in ("", True, [], "handover"):
            with self.assertRaisesRegex(ValueError, "history_trigger"):
                portfolio.manifest(self.tasks, dict(cfg["portfolio"], history_trigger=invalid))

    def test_limit_pause_resume_and_budget_without_model_calls(self):
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_bytes())
        cfg = settings.load_config("examples/portfolio-main.json")
        plan, jobs = study.plan_main(cfg, ["sol"], bundles=bundles, seed=123, repeats=1)
        self.assertEqual(plan["response_bash_seconds"], 45)
        with TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(len(list(study.cells(root, plan, jobs))), 8)
            modified = deepcopy(plan)
            modified["response_bash_seconds"] = 30
            with self.assertRaises(ValueError):
                list(study.cells(root, modified, jobs))
            todo = {b["block_id"]: list(b["ids"].values()) for b in plan["blocks"]}
            self.assertEqual(len(list(study.pending_blocks(todo, root, 1))), 1)
            for invalid in (False, 0, -1, 1.5):
                with self.assertRaises(ValueError):
                    list(study.pending_blocks(todo, root, invalid))
            pending = study.pending_blocks(todo, root)
            self.assertEqual(len(next(pending)), 2)
            (root / "PAUSE").touch()
            self.assertEqual(list(pending), [])
            self.assertEqual(list(study.pending_blocks(todo, root)), [])
            (root / "PAUSE").unlink()
            self.assertEqual(len(list(study.pending_blocks(todo, root))), 4)
