"""The control has the same team score and no peer channels."""
import asyncio
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from swarmorg import episodes, interaction, run, settings
from swarmorg.tasks import PROJECT, TASKS, build_cohort_inputs


class Resources(unittest.TestCase):
    def test_separate_matched_matrices(self):
        cfg = settings.load_config()
        plan, jobs = interaction.plan_pairs(cfg, ["terra", "sol"], seed=8989)
        self.assertEqual((len(plan["pairs"]), len(jobs)), (18, 36))
        self.assertEqual(plan, interaction.plan_pairs(cfg, ["terra", "sol"], seed=8989)[0])
        self.assertNotEqual(plan["pairs"], interaction.plan_pairs(cfg, ["terra", "sol"], seed=8990)[0]["pairs"])
        self.assertEqual(len(set(plan["matrix_sha256"].values())), 2)
        self.assertEqual({p["order"][0] for p in plan["pairs"]}, set(interaction.ARMS))
        self.assertEqual({(p["N"], p["task"], p["repeat"], p["model"]) for p in plan["pairs"]},
                         {(8, task, r, m) for task in cfg["pilot"]["tasks"]
                          for r in (1, 2, 3) for m in ("terra", "sol")})
        self.assertNotIn("terra", cfg["models"])
        self.assertNotIn("interaction_arm", cfg)
        self.assertEqual(cfg["pilot"]["populations"], [64, 128])
        for pair in plan["pairs"]:
            (c1, x), (c2, y) = (jobs[pair["cohort_ids"][a]] for a in interaction.ARMS)
            for k in ("model_cfg", "task", "repeat", "population"):
                self.assertEqual(x[k], y[k])
            self.assertEqual({k: v for k, v in c1.items() if k not in ("interaction_arm", "comms")},
                             {k: v for k, v in c2.items() if k not in ("interaction_arm", "comms")})
            self.assertEqual(c1["max_turns_per_agent"], 50)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(interaction.preflight(root, plan, jobs), (36, None))
            with self.assertRaises(ValueError):
                asyncio.run(interaction.execute(root, plan, jobs))
            self.assertFalse(list(root.iterdir()))
            (root / "plan.json").write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                interaction.preflight(root, {**plan, "seed": 2}, jobs)
            with self.assertRaises(ValueError):
                list(interaction.cells(root, {**plan, "pairs": plan["pairs"] * 2}))

    def test_matched_instructions_and_tools(self):
        for task in TASKS:
            a, b = [build_cohort_inputs(task, 8, comms_mode=m, max_turns=50, command_timeout=30)
                    for m in ("native", "independent")]
            self.assertEqual(a["objective"], b["objective"])
            self.assertNotEqual(a["opening_sha256"], b["opening_sha256"])
            self.assertEqual(b["project_artifacts"], {})
            for actor in a["actors"]:
                self.assertEqual(a["startup"][actor]["/workspace/task.md"], b["startup"][actor]["/workspace/task.md"])
                lhs, rhs = a["prompts"][actor][0], b["prompts"][actor][0]
                self.assertEqual(lhs.split("A final answer")[0], rhs.split("A final answer")[0])
                self.assertIn("Your team receives a single score.", rhs)
                self.assertIn("Messaging and shared files are unavailable", rhs)
                for s in (PROJECT, "send_message", "list_channels", "read_messages", "manuscript.md"):
                    self.assertNotIn(s, rhs + str(b["startup"][actor]))
        cfg = settings.load_config()
        cfg["comms"]["mode"] = "independent"
        with self.assertRaises(ValueError):
            run.cohort_tools(cfg)
        cfg["interaction_arm"] = "independent"
        with self.assertRaises(ValueError):
            run.cohort_tools(cfg)
        cfg["comms"]["unread_badge"] = False
        self.assertEqual([t["function"]["name"] for t in run.cohort_tools(cfg)], ["bash"])


class PairedDocker(unittest.TestCase):
    def test_pair_to_archive_and_measurement(self):
        cfg = settings.load_config()
        cfg.update(api_base="https://example.invalid/v1", max_turns_per_agent=4)
        cfg["interaction"]["population"] = 2
        cfg["models"] = {"fixture": {"model_id": "fixture"}}
        plan, jobs = interaction.plan_pairs(cfg, ["fixture"], seed=1, tasks=[TASKS[0]], repeats=1)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "plan.json").write_text(json.dumps(plan))
        for pair, arm, folder in interaction.cells(root, plan):
            c, row = jobs[pair["cohort_ids"][arm]]
            async def respond(req):
                t = sum(m["role"] == "assistant" for m in req["messages"])
                self.assertEqual([a["function"]["name"] for a in req["tools"]][0], "bash")
                if arm == "independent":
                    self.assertEqual(len(req["tools"]), 1)
                if t == 0:
                    tool, args = "send_message", {"to": "all", "body": "test"}
                elif t == 1:
                    tool, args = "bash", {"command": "cat /workspace/task.md"}
                elif t == 2:
                    tool, args = "bash", {"command": "echo hi > /workspace/local.txt"}
                else:
                    tool, args = "bash", {"command": "python3 -c 'print(17)'"}
                msg = {"role": "assistant", "tool_calls": [{"id": f"c{t}", "function": {
                    "name": tool, "arguments": json.dumps(args)}}]}
                return {"model": "fixture", "usage": {"total_tokens": 10},
                        "choices": [{"message": msg, "finish_reason": "tool_calls"}]}
            path = root / row["cohort_id"]
            summary = asyncio.run(run.run_cohort(task_id=row["task"], population=2, model_cfg=row["model_cfg"],
                                                 cfg=c, api_key="unused", out_dir=path,
                                                 client=Mock(chat_completion=respond)))
            self.assertTrue(summary["complete"], summary.get("errors"))
            if arm == "independent":
                with gzip.open(path / "comms.json.gz") as f:
                    self.assertEqual(json.load(f)["messages"], [])
                with gzip.open(path / "transcripts/Research01.json.gz") as f:
                    replies = [json.loads(m["content"]) for m in json.load(f) if m["role"] == "tool"]
                    self.assertFalse(replies[0]["ok"])
                    self.assertFalse(any("notifications" in msg for msg in replies))
            run.archive_cohort(path, folder)
        data = episodes.analyze(root)
        self.assertEqual(data["tests"]["main"]["missing_pairs"], 1)
        for row in data["runs"]:
            self.assertEqual(row["responses"], 8)
            self.assertEqual([x["tags"] for x in row["episodes"]], [("inspect", "implement", "compute")] * 2)
        (root / "plan.json").write_text(json.dumps({**plan, "measurement_sha256": "other"}))
        with self.assertRaises(ValueError):
            episodes.analyze(root)

    def test_private_scratch_and_project(self):
        for arm in ("independent", "interactive"):
            cfg = settings.load_config()
            cfg["interaction_arm"] = arm
            if arm == "independent":
                cfg["comms"].update(mode=arm, unread_badge=False)
            inputs = build_cohort_inputs(TASKS[0], 2, comms_mode=cfg["comms"]["mode"])
            sb = run.SwarmOrgSandbox(inputs, cfg)
            opens = []
            sb.on_project_open = opens.append
            try:
                sb.start()
                async def check(actor, cmd, turn):
                    result = await sb.exec_command(actor, cmd, turn=turn)
                    self.assertEqual(result["exit_code"], 0, result)
                    return result["stdout"]
                private = "for d in /workspace /tmp /var/tmp /dev/shm; do echo 17 > $d/test-data; done"
                shared = f"echo 42 > {PROJECT}/shared" if arm == "interactive" else f"test ! -e {PROJECT}"
                asyncio.run(check("Research01", f"set -e; {private}; {shared}", 1))
                other = "for d in /workspace /tmp /var/tmp /dev/shm; do test ! -e $d/test-data; done"
                see = f"cat {PROJECT}/shared" if arm == "interactive" else f"test ! -e {PROJECT}"
                result = asyncio.run(check("Research02", f"set -e; {other}; {see}", 2))
                self.assertEqual(result.strip(), "42" if arm == "interactive" else "")
                self.assertEqual(bool(opens), arm == "interactive")
                self.assertEqual(asyncio.run(check("Research01", "cat /workspace/test-data", 3)), "17\n")
            finally:
                sb.close()
