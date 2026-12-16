"""Keep the published run instructions in sync with the packaged defaults."""
from collections import Counter
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

from swarmorg.run import load_config
from swarmorg.tasks import TASKS


ROOT = Path(__file__).resolve().parents[1]


class HandoffTests(unittest.TestCase):
    def test_documented_roster_and_commands(self):
        text = (ROOT / "README.md").read_text()
        config = json.loads((ROOT / "config.json").read_bytes())
        self.assertEqual(config["models"], load_config()["models"])
        lineup = text.split("## Model lineup\n", 1)[1].split("\n## ", 1)[0]
        labels = re.findall(r"^\| ([^|]+) \| ([^|]+) \| `([^`]+)` \| `([^`]+)` \|$", lineup, re.M)
        roster = [(alias, mid) for _, _, alias, mid in labels]
        self.assertEqual(roster, [(name, model["model_id"]) for name, model in config["models"].items()])
        self.assertEqual({name.strip("*"): mid for family, name, _, mid in labels if family == "DeepSeek"},
                         {"DeepSeek V4.1 Flash 1017": "deepseek/deepseek-v4.1-flash-1017",
                          "DeepSeek V4 Flash": "deepseek/deepseek-v4-flash"})
        self.assertIn(f"{len(roster)} models from {len({row[0] for row in labels})} families", lineup)
        self.assertIn("--json-out ../swarmorg-v5/matrix-summary.json", text)
        self.assertNotIn("--json-out ../swarmorg-v5/summary.json", text)
        pilot, formal = text.split("### Step 5:", 1)
        command_pattern = re.compile(r"^python3\.12 -m swarmorg\.run .+$", re.M)
        pilot_commands = command_pattern.findall(pilot)
        self.assertEqual(len(pilot_commands), 4)
        for preview, live in zip(pilot_commands[::2], pilot_commands[1::2], strict=True):
            self.assertEqual(live, preview + " --execute --allow-paid")
        self.assertIn("lineup confirmation", pilot.split(pilot_commands[1])[0])
        self.assertIn("swarmorg.analyze ../swarmorg-pilot-50 --audit-turns --score", pilot)
        self.assertIn("--json-out ../swarmorg-pilot-50/turn-audit.json", pilot)
        commands = pilot_commands[::2] + command_pattern.findall(formal)
        suite = config["focused"]
        cells = len(TASKS) * len(suite["populations"]) + len(suite["stress_tasks"])
        total = cells * len(roster) * config["repeats"]
        extension = len(suite["stress_tasks"]) * len(roster) * config["repeats"]
        pilot_tasks = {"open-circle-packing", "open-collatz"}
        self.assertEqual(config["pilot"], {"population": 16, "tasks": ["open-circle-packing", "open-collatz"]})
        pilot_total = len(roster) * len(pilot_tasks) * config["repeats"]
        top = text.split("## Model lineup", 1)[0]
        self.assertIn("Tonight's assignment: PILOT ONLY", top)
        for command in pilot_commands[::2]:
            self.assertIn(f"`{command}`", top)
        self.assertLess(top.index("before any paid call"), top.index("--execute --allow-paid"))
        self.assertLess(top.index("--pilot check"), top.index("--pilot complete"))
        self.assertLess(top.index("--pilot complete"), top.index("--audit-turns --score"))
        self.assertIn(f"N={config['pilot']['population']}, up to {config['max_turns_per_agent']} turns", top)
        self.assertIn(f"{config['cohort_seconds']:,} seconds per swarm", top)
        self.assertIn(f"{config['max_identical_tool_turns']} consecutive identical tool turns", top)
        self.assertIn(f"Do not launch the {total}-rollout study", top)
        self.assertIn(f"{pilot_total - len(roster)} more rollouts", top)
        self.assertIn(f"{pilot_total} total", top)
        self.assertIn("stop and wait for approval", top)
        self.assertIn(f"{pilot_total} pilot rollouts total, including the first {len(roster)}", pilot)
        self.assertIn(f"completed == total == {pilot_total}", pilot)
        expected = [
            (len(roster), False),  # Gateway check
            (pilot_total, False),  # Pilot including the gateway check
            (total, False),        # Full matrix preview
            (total - extension, True),
            (extension, True),
            (total, True),         # Full matrix execution
        ]
        self.assertEqual(len(commands), len(expected))
        with tempfile.TemporaryDirectory() as folder:
            env = {"PYTHONPATH": str(ROOT), "OPENAI_BASE_URL": "https://gateway.invalid/v1"}
            work = Path(folder) / "work"
            work.mkdir()
            fingerprints = {True: set(), False: set()}
            selections = []
            for command, (count, is_exec) in zip(commands, expected, strict=True):
                args = shlex.split(command)[1:]
                is_pilot = command in pilot_commands
                self.assertEqual("--formal" in args, not is_pilot)
                self.assertEqual(args[args.index("--out") + 1],
                                 "../swarmorg-pilot-50" if is_pilot else "../swarmorg-v5")
                if is_exec:
                    self.assertIn("--execute", args)
                    self.assertIn("--allow-paid", args)
                    preview_args = [a for a in args if a not in ("--execute", "--allow-paid")]
                else:
                    self.assertNotIn("--execute", args)
                    self.assertNotIn("--allow-paid", args)
                    preview_args = args
                result = subprocess.check_output([sys.executable, "-B", *preview_args], cwd=work, env=env)
                plan = json.loads(result)
                fingerprints[is_pilot].add(plan["matrix_sha256"])
                selections.append({r["cohort_id"] for r in plan["rows"]})
                self.assertEqual(len(selections[-1]), count)
                self.assertEqual([(m["alias"], m["model_id"]) for m in plan["models"]], roster)
                for model in plan["models"]:
                    catalog_id = config["models"][model["alias"]]["model_id"]
                    self.assertEqual(model["catalog_id"], catalog_id)
                    self.assertEqual(model["expected_response_ids"], [catalog_id, catalog_id.split("/")[1]])
                self.assertEqual(plan["total_cohorts"], count)
                self.assertEqual(plan["pending_cohorts"], count)
                self.assertTrue(plan["requires_allow_paid"])
                self.assertEqual(plan["max_identical_tool_turns"], 10)
                self.assertEqual(plan["clock"], "swarmorg-monotonic-v1")
                self.assertEqual((plan["max_turns_per_agent"], plan["cohort_seconds"]), (50, 3600))
                if is_pilot:
                    self.assertEqual(plan["pilot_stage"], "check" if count == len(roster) else "complete")
                    tasks = {"open-circle-packing"} if count == len(roster) else pilot_tasks
                    self.assertEqual({r["population"] for r in plan["rows"]}, {16})
                    self.assertEqual({r["task"] for r in plan["rows"]}, tasks)
                    self.assertEqual(Counter(r["alias"] for r in plan["rows"]),
                                     {alias: count // len(roster) for alias, _ in roster})
                    self.assertEqual(plan["repeats"], 1 if count == len(roster) else config["repeats"])
                    self.assertEqual(plan["max_agent_turns"], count * 16 * config["max_turns_per_agent"])
                else:
                    self.assertIsNone(plan["pilot_stage"])
                if count == total and not is_exec:
                    self.assertIn(f"{count:,} rollouts", text)
                    self.assertIn(f"{cells} task–size combinations", text)
                    self.assertIn(f"up to {plan['max_turns_per_agent']} turns", text)
                    self.assertIn(f"`max_turns_per_agent={plan['max_turns_per_agent']}`", text)
                    self.assertIn(f"`max_agent_turns` is `{plan['max_agent_turns']}`", text)
                    self.assertIn(f"{plan['max_agent_turns']:,} agent-turns", text)
                    stress_turns = extension * suite["stress_population"] * plan["max_turns_per_agent"]
                    self.assertIn(f"{stress_turns:,} of the full {plan['max_agent_turns']:,}", text)
                    for n, runs in Counter(r["population"] for r in plan["rows"]).items():
                        self.assertRegex(text, rf"(?m)^\| {n} \| [^|]+ \| {runs} \|$")
            self.assertEqual([len(v) for v in fingerprints.values()], [1, 1])
            self.assertTrue(fingerprints[True].isdisjoint(fingerprints[False]))
            smoke, calibration, full, main, stress, launch = selections
            self.assertEqual(full, launch)
            self.assertTrue(smoke < calibration)
            self.assertTrue(calibration.isdisjoint(full))
            self.assertIn(f"{len(smoke)} `skipped_archived` and {len(calibration - smoke)} pending", pilot)
            for stage in (smoke, calibration - smoke):
                self.assertIn(f"max_agent_turns = {len(stage) * 16 * config['max_turns_per_agent']}", pilot)
            self.assertTrue(main.isdisjoint(stress))
            self.assertEqual(main | stress, full)
            self.assertEqual(list(Path(folder).iterdir()), [work])
