"""Interactive portfolio dispatch, evidence and permissions without provider calls."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from swarmorg import episodes, evidence, portfolio, portfolio_coverage, portfolio_study as study
from swarmorg import reallocation, run, script_context, semantic, settings
from swarmorg.tasks import TASKS, build_cohort_inputs


class StudyDesign(unittest.TestCase):
    def test_accept_only_solo_or_full_swarm_before_launch(self):
        cfg = settings.load_config("examples/portfolio-main.json")
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_bytes())
        plan, jobs = study.plan_main(cfg, ["sol"], bundles=bundles, seed=80, repeats=1)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())) / "study"
        self.assertEqual(len(study.preflight(tmp, plan, jobs)[0]), 4)
        self.assertFalse(tmp.exists())
        for field, value in (("order", ["interactive"] * 2), ("projects", list(TASKS)[:2])):
            altered = deepcopy(plan)
            altered["blocks"][0][field] = value
            with self.assertRaises(ValueError):
                study.preflight(tmp, altered, jobs)
        c, _ = jobs[plan["blocks"][0]["ids"]["interactive"]]
        obj = run._portfolio(c)
        for mode in ("independent", "artifacts", "unknown"):
            bad = dict(c, interaction_arm=mode, comms=dict(c["comms"], mode=mode, minimal=False))
            with self.assertRaises(ValueError):
                run.cohort_tools(bad)
            with self.assertRaises(ValueError):
                run.cohort_tools(dict(c, comms=bad["comms"]))
            with self.assertRaises(ValueError):
                portfolio.build_inputs(obj, 2, turns=50, timeout=30, seconds=7200, comms_mode=mode)
            with self.assertRaises(ValueError):
                build_cohort_inputs(TASKS[0], 2, comms_mode=mode)
        with self.assertRaises(ValueError):
            portfolio.build_inputs(obj, 2, turns=50, timeout=30, seconds=7200, comms_mode="solo")
        with self.assertRaises(ValueError):
            study.preflight(tmp, dict(plan, schema="swarmorg-portfolio-main-v1"), jobs)


from tests._docker import docker_test


@docker_test
class StudyDocker(unittest.IsolatedAsyncioTestCase):
    async def test_public_queue_and_single_swarm_archive(self):
        cfg = settings.load_config(for_portfolio=True)
        cfg["models"] = {"fixture": {"model_id": "fixture"}}
        cfg["portfolio_main"]["interactive"] = 2
        cfg["portfolio"].update(delivery_delay_seconds=0)
        cfg.update(api_base="https://example.invalid/v1", max_turns_per_agent=6, max_attempts=1)
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_bytes())
        plan, jobs = portfolio_coverage.plan_coverage(cfg, ["fixture"], bundles)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        block = plan["blocks"][0]
        c, row = jobs[block["ids"]["interactive"]]
        dest = root / block["name"]
        results = []

        async def respond(req):
            self.assertEqual(req["service_tier"], "default")
            steps = [("send", {"to": "all", "body": "hello"}),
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
                self.assertTrue(reply["ok"])
            if n >= 3:
                self.assertTrue(reply["ok"], reply)
            if n == 5:
                self.assertIn("brief", reply)
        run.archive_cohort(path, dest / "fixture" / "n2", require_complete=True)
        report = study.verify(dest, block, "interactive", c)
        self.assertEqual(report["portfolio"]["jobs"]["delivered"], 1)
        self.assertEqual(report["total_msgs"], 2)
        archive, = evidence.archive_targets(dest)
        audit = reallocation.analyze(archive)
        self.assertEqual(audit["archive_sha256"], report["archive_sha256"])
        self.assertIsNone(audit["changes"])
        self.assertIsNone(audit["first_two_switch_share"])
        self.assertIsNotNone(audit["contacts"])
        coding = reallocation.analyze(archive, export=True)
        self.assertNotIn("jobs", coding)
        mid = next(iter(coding["messages"]))
        notes = dict(archive_sha256=coding["archive_sha256"], through_turn=1,
                     labels=[dict(id=mid, commit=coding["projects"][0])])
        self.assertEqual(reallocation.analyze(archive, annotations=notes)["changes"], [])
        notes["archive_sha256"] = "a" * 64
        with self.assertRaises(ValueError):
            reallocation.analyze(archive, annotations=notes)
        measured = episodes.analyze(dest)
        team, = measured["runs"]
        self.assertEqual((team["sha"], team["N"], team["responses"]), (audit["archive_sha256"], 2, 12))
        self.assertEqual(len(team["episodes"]), 2)
        counts = semantic.prepare(dest, root / "masked", seed=4)
        self.assertEqual(counts["message"], 2)
        self.assertEqual(script_context.prepare(dest, root / "context", seed=3)["local"], counts["local"])
        for suffix in ("archive.json", "tar.gz"):
            path = archive.with_name(archive.name.removesuffix("tar.gz") + suffix)
            (path.parent / "copy").mkdir(exist_ok=True)
            (path.parent / "copy" / path.name).hardlink_to(path)
        with self.assertRaisesRegex(ValueError, "Repeated archive"):
            episodes.analyze(dest)
