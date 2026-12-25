"""Keep the published run instructions in sync with the packaged defaults."""
from collections import Counter
from itertools import product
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
        self.assertIn("python3.12 scripts/prepare-benchmarks", pilot)
        pilot_root = "../swarmorg-pilot-n64-n128-t50"
        self.assertIn(f"swarmorg.analyze {pilot_root} --audit-turns --score --benchmarks ../swarmorg-benchmarks-private", pilot)
        self.assertIn(f"--json-out {pilot_root}/turn-audit.json", pilot)
        commands = pilot_commands[::2] + command_pattern.findall(formal)
        suite = config["focused"]
        cells = len(TASKS) * len(suite["populations"]) + len(suite["stress_tasks"])
        total = cells * len(roster) * config["repeats"]
        extension = len(suite["stress_tasks"]) * len(roster) * config["repeats"]
        sizes = [64, 128]
        pilot_tasks = ["open-heilbronn-triangle", "adrs-cant-be-late", "ale-ahc002"]
        self.assertEqual(config["pilot"], {"populations": sizes, "tasks": pilot_tasks})
        checks = len(roster) * len(sizes)
        pairs = len(roster) * len(pilot_tasks) * config["repeats"]
        pilot_total = pairs * len(sizes)
        turns_per_pair = sum(sizes) * config["max_turns_per_agent"]
        top = text.split("## Model lineup", 1)[0]
        self.assertIn("Historical protocol, pilot only", top)
        self.assertLess(top.index("main portfolio experiment"), top.index("Historical single-problem pilot"))
        self.assertIn("reallocation audit", top)
        for command in pilot_commands[::2]:
            self.assertIn(f"`{command}`", top)
        self.assertLess(top.index("before any paid call"), top.index("--execute --allow-paid"))
        self.assertLess(top.index("--pilot check"), top.index("--pilot complete"))
        self.assertLess(top.index("--pilot complete"), top.index("--audit-turns --score"))
        self.assertEqual({int(n) for n in re.findall(r"N=(\d+)", pilot)}, set(sizes))
        self.assertIn("N=64 and N=128", top)
        self.assertIn(f"up to {config['max_turns_per_agent']} turns", top)
        self.assertIn(f"{config['cohort_idle_seconds']}-second idle watchdog", top)
        self.assertIn(f"{config['cohort_seconds']:,}-second hard ceiling", top)
        self.assertIn(f"{config['max_identical_tool_turns']} consecutive identical tool turns", top)
        self.assertIn("Do not run `--formal`", top)
        self.assertIn(f"Run {checks} checks", top)
        self.assertIn(f"{pilot_total - checks} more rollouts", top)
        self.assertIn(f"{pilot_total} total", top)
        self.assertIn(f"{pairs} matched comparisons", top)
        self.assertIn("stop and wait for approval", top)
        self.assertIn(f"{pilot_total} pilot rollouts total, including the first {checks}", pilot)
        self.assertIn(f"completed == total == {pilot_total}", pilot)
        self.assertIn(f"{pairs * turns_per_pair:,} agent-turns", pilot)
        self.assertIn("explicitly approves N=128", formal)
        expected = [
            (checks, False),       # One check per model and size
            (pilot_total, False),  # Pilot including the gateway check
            (extension * len(suite["populations"]), False),  # Optional six-task preview
            (total, False),        # Full matrix preview
            (total - extension, True),
            (extension, True),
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
                short = "--tasks" in args
                target = "../swarmorg-six" if short else "../swarmorg-v5"
                self.assertEqual(args[args.index("--out") + 1], pilot_root if is_pilot else target)
                if is_exec:
                    self.assertIn("--populations", args)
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
                self.assertEqual((plan["max_turns_per_agent"], plan["cohort_seconds"], plan["cohort_idle_seconds"]),
                                 (50, 7200, 600))
                if is_pilot:
                    self.assertEqual(plan["pilot_stage"], "check" if count == checks else "complete")
                    tasks = pilot_tasks[:1] if count == checks else pilot_tasks
                    repeats = 1 if count == checks else config["repeats"]
                    self.assertEqual(plan["repeats"], repeats)
                    self.assertEqual({(r["alias"], r["population"], r["task"], r["repeat"]) for r in plan["rows"]},
                                     set(product(config["models"], sizes, tasks, range(1, repeats + 1))))
                    self.assertEqual(plan["pending_by_population"], {str(n): count // len(sizes) for n in sizes})
                    self.assertEqual(plan["max_agent_turns"], count // len(sizes) * turns_per_pair)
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
            smoke, calibration, six, full, main, stress = selections
            self.assertEqual(len(six), 396)
            self.assertTrue(six < main)
            self.assertTrue(all(any(cid.startswith(t + "-n") for t in suite["stress_tasks"]) for cid in six))
            self.assertTrue(smoke < calibration)
            self.assertTrue(calibration.isdisjoint(full))
            self.assertIn(f"{len(smoke)} `skipped_archived` and {len(calibration - smoke)} pending", pilot)
            for stage in (smoke, calibration - smoke):
                per_size = len(stage) // len(sizes)
                self.assertIn(f"max_agent_turns = {per_size * turns_per_pair}", pilot)
                self.assertIn(f"pending_by_population = {json.dumps({n: per_size for n in sizes})}", pilot)
            self.assertTrue(main.isdisjoint(stress))
            self.assertEqual(main | stress, full)
            self.assertEqual(list(Path(folder).iterdir()), [work])
