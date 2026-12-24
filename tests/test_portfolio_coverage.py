"""Offline checks for every catalog project, including future arrivals and diagnostic budgets."""
from copy import deepcopy
from fractions import Fraction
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
    def build(obj, mode="native"):
        return portfolio.build_inputs(obj, 2, turns=50, timeout=30, seconds=7200, comms_mode=mode)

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
                for mode in ("independent", "artifacts"):
                    self.assertEqual(brief, self.build(obj, mode)["startup"]["Research02"][key])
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
                service = EvaluationQueue({"objective": later, "sandbox": {}, "cohort_seconds": 7200},
                                          None, Mock(start=time.monotonic()), MessageBus(inputs["actors"]))
                args = {"task": task, "job_id": " "}
                early = await service.dispatch("Research01", 1, "project_status", args)
                self.assertFalse(early["ok"])
                self.assertNotIn("brief", early)
                service.started -= 121
                late = await service.dispatch("Research01", 2, "project_status", args)
                self.assertEqual(brief, late["brief"])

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

    def test_limit_pause_resume_and_budget_without_model_calls(self):
        plan, jobs = study.plan_blocks(self.cfg, ["terra", "sol"], tasks=self.tasks, population=16, seed=123)
        self.assertEqual(plan["response_bash_seconds"], 45)
        with TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(len(list(study.cells(root, plan, jobs))), 18)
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
            self.assertEqual(len(next(pending)), 3)
            (root / "PAUSE").touch()
            self.assertEqual(list(pending), [])
            self.assertEqual(list(study.pending_blocks(todo, root)), [])
            (root / "PAUSE").unlink()
            self.assertEqual(len(list(study.pending_blocks(todo, root))), 6)
