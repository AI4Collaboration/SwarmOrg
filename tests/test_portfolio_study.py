"""End-to-end tests for counterbalanced portfolio treatments, without provider calls."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from swarmorg import evidence, portfolio_study as study, reallocation, run, settings
from swarmorg.tasks import PROJECT, TASKS


class StudyDesign(unittest.TestCase):
    def test_balanced_triplets_and_matched_team_inputs(self):
        cfg = settings.load_config(Path("examples/portfolio-study.json"))
        args = dict(tasks=cfg["pilot"]["tasks"], population=16, seed=78)
        before = deepcopy(cfg)
        plan, jobs = study.plan_blocks(cfg, ["terra", "sol"], **args)
        self.assertEqual(cfg, before)
        self.assertEqual(study.plan_blocks(cfg, ["terra", "sol"], **args)[0], plan)
        self.assertEqual(len(jobs), 18)
        self.assertEqual(len({tuple(b["projects"]) for b in plan["blocks"]}), 6)
        for deployment in ("terra", "sol"):
            blocks = [b for b in plan["blocks"] if b["model"] == deployment]
            for col in zip(*(b["projects"] for b in blocks)):
                self.assertEqual(Counter(col), Counter(args["tasks"]))
        for b in plan["blocks"]:
            self.assertEqual(set(b["ids"]), set(study.ARMS))
            self.assertEqual(len({x["prompt_sha256"] for x in b["inputs"].values()}), 1)
            self.assertEqual(len({x["opening_sha256"] for x in b["inputs"].values()}), 3)
            by_arm = {}
            for arm, ident in b["ids"].items():
                c, row = jobs[ident]
                mat = study.materials(c, 16)
                self.assertEqual(list(mat["objective"]["projects"]), b["projects"])
                self.assertEqual(row["repeat"], b["repeat"])
                self.assertFalse(c["portfolio"]["freeze_on_acceptance"])
                self.assertEqual(c["max_turns_per_agent"], 50)
                self.assertEqual(mat["startup"]["Research01"], mat["startup"]["Research16"])
                prompt = mat["prompts"]["Research01"][0]
                self.assertIn("Work together", prompt)
                self.assertIn("one score", prompt)
                self.assertNotRegex(prompt.lower(), "speciali[sz]|roles?|leaders?|divide|workflow|assign")
                self.assertEqual(bool(mat["repository"]), arm != "independent")
                files = mat["startup"]["Research01"]
                self.assertEqual(PROJECT in files["/workspace/environment.txt"], arm != "independent")
                self.assertEqual(c["comms"]["unread_badge"], arm == "interactive")
                self.assertIn("separate /workspace", files["/workspace/task.md"])
                self.assertIn("snapshots your own file", files["/workspace/task.md"])
                bash = run.cohort_tools(c)[0]["function"]["description"]
                self.assertIn("separate /workspace", bash)
                self.assertEqual(PROJECT in bash, arm != "independent")
                self.assertEqual("shared.git" in bash, arm != "independent")
                tools = [t["function"]["name"] for t in run.cohort_tools(c)]
                self.assertEqual(tools[-3:], ["submit_evaluation", "project_status", "wait"])
                self.assertEqual(tools[1:-3], ["send", "read"] if arm == "interactive" else [])
                by_arm[arm] = {k: v for k, v in files.items() if k.endswith(".md")}
            self.assertEqual(by_arm["artifacts"], by_arm["independent"])
            self.assertEqual(by_arm["artifacts"], by_arm["interactive"])

    def test_preflight_rejects_mixed_designs_or_reused_cells(self):
        cfg = settings.load_config()
        plan, jobs = study.plan_blocks(cfg, ["haiku"], tasks=list(TASKS), population=16, seed=80, repeats=1)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())) / "study"
        self.assertEqual(len(study.preflight(tmp, plan, jobs)[0]), 1)
        self.assertFalse(tmp.exists())
        for field, value in (("order", ["artifacts"] * 3), ("projects", list(TASKS)[:2])):
            altered = deepcopy(plan)
            altered["blocks"][0][field] = value
            with self.assertRaises(ValueError):
                study.preflight(tmp, altered, jobs)
        cfg["portfolio"]["freeze_on_acceptance"] = True
        with self.assertRaises(ValueError):
            study.plan_blocks(cfg, ["haiku"], tasks=list(TASKS), population=16, seed=1)
        c, _ = jobs[plan["blocks"][0]["ids"]["artifacts"]]
        c["comms"]["unread_badge"] = True
        with self.assertRaises(ValueError):
            run.cohort_tools(c)
        del c["portfolio_tasks"]
        c["comms"]["unread_badge"] = False
        with self.assertRaises(ValueError):
            run.cohort_tools(c)


class StudyDocker(unittest.IsolatedAsyncioTestCase):
    async def test_real_archived_triplet_dispatches_public_queue_in_all_conditions(self):
        cfg = settings.load_config()
        cfg["models"] = {"fixture": {"model_id": "fixture"}}
        cfg["focused"]["populations"] = [2]
        cfg["portfolio"].update(delivery_delay_seconds=0)
        cfg.update(api_base="https://example.invalid/v1", max_turns_per_agent=6)
        plan, jobs = study.plan_blocks(cfg, ["fixture"], tasks=["open-cap-set", "open-extremal-girth5"],
                                       population=2, repeats=1, seed=3)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "plan.json").write_text(json.dumps(plan))
        for block, arm, dest in study.cells(root, plan, jobs):
            c, row = jobs[block["ids"][arm]]
            results = []

            async def respond(req):
                self.assertEqual(req["service_tier"], "default")
                steps = [("send_message", {"to": "all", "body": "hello"}),
                         ("bash", {"command": """echo '{"vectors":["00000000"]}' > /workspace/open-cap-set.json"""}),
                         ("submit_evaluation", {"task": "open-cap-set", "replace_if_tied_with": ""}),
                         ("wait", {"job_id": "", "seconds": 0.05}),
                         ("project_status", {"job_id": "", "task": "open-cap-set"})]
                n = sum(x["role"] == "assistant" for x in req["messages"])
                if n:
                    results.append((n, json.loads(req["messages"][-1]["content"])))
                msg = {"role": "assistant", "content": "Done."}
                if n < len(steps):
                    name, args = steps[n]
                    msg["tool_calls"] = [{"id": f"t{n}", "function": {"name": name, "arguments": json.dumps(args)}}]
                return {"model": "fixture", "usage": {"total_tokens": 10},
                        "choices": [{"message": msg, "finish_reason": "tool_calls" if n < len(steps) else "stop"}]}

            path = root / row["cohort_id"]
            await run.run_cohort(task_id="portfolio", population=2, model_cfg=row["model_cfg"], cfg=c,
                                 api_key="unused", client=Mock(chat_completion=respond), out_dir=path)
            self.assertEqual(len(results), 10)
            for n, reply in results:
                if n == 1:
                    self.assertEqual(reply["ok"], arm == "interactive")
                if n >= 3:
                    self.assertTrue(reply["ok"], reply)
                if n == 5:
                    self.assertIn("brief", reply)
            run.archive_cohort(path, dest / "fixture" / "n2", require_complete=True)
            report = study.verify(dest, block, arm, c)
            self.assertEqual(report["portfolio"]["jobs"]["delivered"], 1)
            self.assertEqual(bool(report["total_msgs"]), arm == "interactive")
            archive, = evidence.archive_targets(dest)
            audit = reallocation.analyze(archive)
            self.assertEqual(audit["archive_sha256"], report["archive_sha256"])
            self.assertIsNone(audit["changes"])
            self.assertIsNone(audit["first_two_switch_share"])
            self.assertEqual(audit["contacts"] is not None, arm == "interactive")
            if arm == "interactive":
                coding = reallocation.analyze(archive, export=True)
                self.assertNotIn("jobs", coding)
                mid = next(iter(coding["messages"]))
                notes = dict(archive_sha256=coding["archive_sha256"], through_turn=1,
                             labels=[dict(id=mid, commit=coding["projects"][0])])
                self.assertEqual(reallocation.analyze(archive, annotations=notes)["changes"], [])
                notes["archive_sha256"] = "a" * 64
                with self.assertRaises(ValueError):
                    reallocation.analyze(archive, annotations=notes)
        self.assertEqual(study.preflight(root, plan, jobs)[0], {})
