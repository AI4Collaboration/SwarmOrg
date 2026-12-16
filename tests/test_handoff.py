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
        roster = re.findall(r"^\| [^|]+ \| `([^`]+)` \| `([^`]+)` \|$", text, re.M)
        self.assertEqual(roster, [(name, model["model_id"]) for name, model in config["models"].items()])
        self.assertIn("--json-out ../swarmorg-v5/matrix-summary.json", text)
        self.assertNotIn("--json-out ../swarmorg-v5/summary.json", text)
        commands = re.findall(r"^python3\.12 -m swarmorg\.run .+$", text, re.M)
        suite = config["focused"]
        cells = len(TASKS) * len(suite["populations"]) + len(suite["stress_tasks"])
        total = cells * len(roster) * config["repeats"]
        extension = len(suite["stress_tasks"]) * len(roster) * config["repeats"]
        expected = [
            (total, False),        # Full matrix preview
            (1, False),            # Single-cell preview
            (len(roster), True),   # N=16 smoke execution
            (total - extension, True),
            (extension, True),
            (total, True),         # Full matrix execution
        ]
        self.assertEqual(len(commands), len(expected))
        with tempfile.TemporaryDirectory() as folder:
            env = {"PYTHONPATH": str(ROOT), "OPENAI_BASE_URL": "https://gateway.invalid/v1"}
            work = Path(folder) / "work"
            work.mkdir()
            fingerprints = set()
            selections = []
            for command, (count, is_exec) in zip(commands, expected):
                args = shlex.split(command)[1:]
                if is_exec:
                    self.assertIn("--execute", args)
                    self.assertIn("--allow-paid", args)
                    preview_args = [a for a in args if a not in ("--execute", "--allow-paid")]
                else:
                    self.assertNotIn("--execute", args)
                    preview_args = args
                result = subprocess.check_output([sys.executable, "-B", *preview_args], cwd=work, env=env)
                plan = json.loads(result)
                fingerprints.add(plan["matrix_sha256"])
                selections.append({r["cohort_id"] for r in plan["rows"]})
                self.assertEqual(len(selections[-1]), count)
                for model in plan["models"]:
                    catalog_id = config["models"][model["alias"]]["model_id"]
                    self.assertEqual(model["catalog_id"], catalog_id)
                    self.assertEqual(model["expected_response_ids"], [catalog_id, catalog_id.split("/")[1]])
                self.assertEqual(plan["total_cohorts"], count)
                self.assertEqual(plan["pending_cohorts"], count)
                self.assertTrue(plan["requires_allow_paid"])
                if count == total and not is_exec:
                    self.assertEqual([(m["alias"], m["model_id"]) for m in plan["models"]], roster)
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
            self.assertEqual(len(fingerprints), 1)
            full, single, smoke, main, stress, launch = selections
            self.assertEqual(full, launch)
            self.assertTrue(single < smoke < main)
            self.assertTrue(main.isdisjoint(stress))
            self.assertEqual(main | stress, full)
            self.assertEqual(list(Path(folder).iterdir()), [work])
