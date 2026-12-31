"""End-to-end invariants for one team researching one problem."""
from collections import Counter
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from swarmorg import environment, portfolio_pilot, research, research_report, run
from swarmorg.axonhub_agent import DEFAULT_MODELS
from swarmorg.progress import PROTOCOL, score_progress
from swarmorg.research_scoring import Candidate
from swarmorg.continuous import CATALOG as OBJECTIVES


def replay(task, rows, **kwargs):
    events = [dict(schema=PROTOCOL, task=task, objective=OBJECTIVES[task].metadata())]
    for turn, (ms, tokens, data) in enumerate(rows, 1):
        events.append(dict(actor="Research01", turn=turn, elapsed_ms=ms, response_tokens=tokens))
        if data is not None:
            text = json.dumps(data)
            events.append(dict(actor="Research01", turn=turn, elapsed_ms=ms + 1, error=None,
                               candidate_sha256=sha256(text.encode()).hexdigest(), text=text))
    return score_progress(io.BytesIO(b"\n".join(json.dumps(e).encode() for e in events)), **kwargs)


class ResearchPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan, cls.configs = research.build("ayush")

    def test_1214_supplement_matches_all_1017_inputs(self):
        main, originals = research.build("rishit")
        plan, configs = portfolio_pilot.research_plan("rishit-1214")
        self.assertEqual(plan["models"], ["ds-v4.1-flash-1214"])
        self.assertEqual((plan["seeds"], plan["turns"], plan["thinking_level"]), ([7281], 20, "high"))
        self.assertEqual((len(configs), plan["max_member_responses"]), (50, 12200))
        self.assertEqual(Counter(c["arm"] for c in plan["cells"]), {"solo": 10, "interactive": 40})
        self.assertTrue(configs.keys().isdisjoint(originals))
        reference = [c for c in main["cells"] if c["model"] == "ds-v4.1-flash"]
        for old, new in zip(reference, plan["cells"], strict=True):
            n = old["population"]
            a, b = originals[old["id"]], configs[new["id"]]
            self.assertEqual(research.inputs_for(a, n), research.inputs_for(b, n))
            self.assertEqual(run.cohort_tools(a), run.cohort_tools(b))
            self.assertEqual(a["sandbox"], b["sandbox"])

    def test_source_digests_are_reused_only_within_one_plan(self):
        with patch.object(run, "file_sha256", wraps=run.file_sha256) as digest:
            current, _ = research.build("ayush")
            self.assertEqual(current, self.plan)
            paths = [call.args[0] for call in digest.call_args_list]
            self.assertTrue(paths)
            self.assertEqual(len(paths), len(set(paths)))
            digest.return_value = "0" * 64
            fresh, _ = research.build("ayush")
        self.assertNotEqual(current["cells"][0]["matrix_sha256"], fresh["cells"][0]["matrix_sha256"])

    def test_size_and_turn_study_is_separate_and_matched(self):
        pilot, configs = research.build("ayush", scale_pilot=True)
        self.assertEqual(pilot["models"], ["astra", "sol", "terra"])
        self.assertEqual(pilot["populations"], [16, 32])
        self.assertEqual((len(configs), pilot["max_member_responses"]), (12, 5760))
        self.assertFalse(set(configs).intersection(self.configs))
        self.assertEqual(Counter(c["population"] for c in pilot["cells"]), {16: 6, 32: 6})
        for c in pilot["cells"]:
            cfg = configs[c["id"]]
            opening = research.inputs_for(cfg, c["population"])
            self.assertEqual(cfg["command_timeout_seconds"], 90)
            self.assertIn("up to 20 turns", opening["prompts"]["Research01"][0])
            self.assertIn("/workspace/check.py", opening["startup"]["Research01"])
            self.assertEqual(c["opening_sha256"], opening["opening_sha256"])
        for k, v in (("turns", 8), ("command_timeout_seconds", 1), ("populations", [16, 64])):
            with self.assertRaises(ValueError):
                research.check_matrix(dict(pilot, **{k: v}))
        for kwargs in (dict(owner="ayush", terra_fast=True), dict(owner="rishit")):
            with self.assertRaises(ValueError):
                research.build(**kwargs, scale_pilot=True)

    def test_private_checker_matches_all_ten_host_verifiers_in_isolation(self):
        from tests.test_research_tasks import constructions
        from swarmorg.research_scoring import parse_candidate, workspace_checker
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for task, witness in constructions().items():
                source = workspace_checker(task)
                self.assertNotIn("from swarmorg", source)
                self.assertFalse(any(other in source for other in OBJECTIVES if other != task))
                (root / "check.py").write_text(source)
                text = json.dumps(witness)
                (root / "candidate.json").write_text(text)
                result = json.loads(subprocess.check_output([sys.executable, "-I", "-S", "check.py"], cwd=root))
                self.assertEqual(result["exact"], parse_candidate(task, text).score()["exact"])
                (root / "bad.json").write_text("{}")
                invalid = subprocess.run([sys.executable, "-I", "-S", "check.py", "bad.json"], cwd=root,
                                         capture_output=True, text=True)
                self.assertNotEqual(invalid.returncode, 0)
                self.assertIn("Invalid candidate", invalid.stderr)
                self.assertEqual((root / "candidate.json").read_text(), text)

    def test_one_problem_per_member_and_owner(self):
        other, other_configs = research.build("rishit")
        self.assertEqual(set(self.plan["models"]), {a for a, m in DEFAULT_MODELS.items()
                                                   if m.startswith(("anthropic/", "openai/"))})
        self.assertEqual(Counter(self.plan["models"] + other["models"]), Counter(DEFAULT_MODELS.keys()))
        self.assertEqual(other["models"], ["neon", "ds-v4.1-flash", "ultra"])
        openings = {}
        for plan, configs in ((self.plan, self.configs), (other, other_configs)):
            self.assertEqual(plan["tasks"], [
                "navier-stokes-enstrophy",
                "heilbronn-square-20",
                "star-discrepancy-100",
                "komlos-lower",
                "hardy-littlewood-squares",
                "dispersion-square-50",
                "covering-square-31",
                "unimodular-energy-128",
                "erasure-frame-4-12",
                "projection-design-4-16",
            ])
            self.assertEqual(plan["cells"][0]["tasks"], ["navier-stokes-enstrophy"])
            self.assertEqual(Counter(c["tasks"][0] for c in plan["cells"]),
                             {task: len(plan["models"]) * 5 for task in plan["tasks"]})
            self.assertEqual(plan["populations"], [1, 4, 8, 16, 32])
            self.assertEqual(plan["turns"], 20)
            self.assertEqual(plan["population_roles"]["1"], "single-agent baseline")
            self.assertEqual((len(plan["cells"]), plan["max_member_responses"]),
                             (250, 61000) if plan is self.plan else (150, 36600))
            for c in plan["cells"]:
                task, = c["tasks"]
                self.assertEqual(c["graders"], 0)
                n = c["population"]
                hashes = (c["opening_sha256"], c["prompt_sha256"], c["tools_sha256"])
                self.assertEqual(openings.setdefault((task, n), hashes), hashes)
                cfg = configs[c["id"]]
                for pool in (31530, 1160532):
                    self.assertEqual(run.cohort_memory_mb(cfg, n, pool), max(2048, 512 * n))
                data = research.inputs_for(cfg, n)
                self.assertEqual(data["stagger_seconds"], 25)
                self.assertEqual(data["objective"], OBJECTIVES[task].metadata())
                self.assertEqual(data["opening_sha256"], c["opening_sha256"])
                self.assertEqual(set(t["function"]["name"] for t in run.cohort_tools(cfg)),
                                 {"bash"} if n == 1 else {"bash", "send", "read"})
                self.assertEqual(bool(data["repository"]), n > 1)
                for a, opening in data["prompts"].items():
                    self.assertTrue(opening[0].startswith(f"You are {a},"))
                    self.assertIn("up to 20 turns", opening[0])
                    self.assertIn("build and run your own", opening[0])
                    self.assertNotIn("equally", opening[0])
                    self.assertEqual("send(" in opening[0], n > 1)
                    files = data["startup"][a]
                    self.assertEqual([k for k in files if k.endswith(".md")], ["/workspace/task.md"])
                    self.assertEqual(files["/workspace/task.md"], OBJECTIVES[task].task)
        self.assertEqual(len(openings), 50)

    def test_swarm_size_changes_only_identity_and_roster_in_the_opening(self):
        common = {}
        for cell in self.plan["cells"]:
            n = cell["population"]
            if n == 1:
                continue
            cfg = self.configs[cell["id"]]
            data = research.inputs_for(cfg, n)
            task = data["task_id"]
            tools = run.cohort_tools(cfg)
            for actor in data["actors"]:
                intro = f"You are {actor}, one of {n} participants.\n"
                prompt, = data["prompts"][actor]
                self.assertTrue(prompt.startswith(intro))
                roster = f"Participants are Research01 through Research{n:02d}."
                files = data["startup"][actor].copy()
                self.assertIn(roster, prompt)
                self.assertIn(roster, files["/workspace/environment.txt"])
                files["/workspace/environment.txt"] = files["/workspace/environment.txt"].replace(roster, "")
                opening = (prompt.removeprefix(intro).replace(roster, ""), files, tools, data["objective"])
                self.assertEqual(opening, common.setdefault(task, opening))

    def test_multi_problem_and_missing_cells_are_rejected(self):
        for change in ("multi", "missing", "mismatch"):
            plan = deepcopy(self.plan)
            if change == "multi":
                plan["cells"][0]["tasks"].append(plan["tasks"][-1])
            elif change == "missing":
                plan["cells"].pop()
            else:
                plan["cells"][0]["objective_sha256"] = "altered"
            with self.assertRaises(ValueError):
                portfolio_pilot._check_matrix(plan)
        cfg = next(iter(self.configs.values()))
        with self.assertRaises(ValueError):
            research.inputs_for(dict(cfg, portfolio_tasks=[]), cfg["size_cell"]["population"])

    def test_dry_run_does_not_require_provider_or_docker(self):
        result = subprocess.check_output([sys.executable, "-m", "swarmorg.research", "--owner", "ayush"])
        self.assertEqual(json.loads(result), self.plan)

    def test_full_study_rejects_a_reduced_task_list(self):
        plan = deepcopy(self.plan)
        removed = plan["tasks"].pop()
        plan["cells"] = [c for c in plan["cells"] if c["tasks"] != [removed]]
        with self.assertRaisesRegex(ValueError, "Changed research design"):
            research.check_matrix(plan)

    def test_combined_report_keeps_all_tasks_and_baseline_pairs(self):
        def unverified(cell_id, expected):
            plan, cell = expected.pop(cell_id)
            return dict(model=cell["model"], task=cell["tasks"][0], seed=cell["seed"],
                        population=cell["population"], best=None, best_so_far=[],
                        elapsed_ms=100, responses=1, tokens=None)

        with patch.object(research_report.evidence, "archive_targets", return_value=[next(iter(self.configs))]), \
                patch.object(research_report, "_score_archive", side_effect=unverified):
            report = research_report.report(None, "all")
        self.assertEqual(len(report["missing_runs"]), 399)
        self.assertEqual(len(report["pairs"]), 320)
        self.assertEqual(len(report["size_pairs"]), 480)
        self.assertEqual(set(report["by_size_pair"]), {"8/4", "16/4", "16/8", "32/4", "32/8", "32/16"})
        for modes in report["by_size_pair"].values():
            self.assertEqual(modes["full"]["outcomes"], {"missing_run": 80})
            self.assertEqual(modes["matched_elapsed_ms"]["ratio_pairs"], 0)
            self.assertIsNone(modes["matched_tokens"]["median_ratio"])
        self.assertCountEqual(report["task_diagnostics"], self.plan["tasks"])
        self.assertEqual({n: row["full"]["expected"] for n, row in report["by_size"].items()},
                         {4: 80, 8: 80, 16: 80, 32: 80})

    def test_swarm_ratios_use_pairwise_budgets_without_a_solo_run(self):
        task = "dispersion-square-50"
        def points(y):
            return {"points": [[i/51, y] for i in range(1, 51)]}

        def verified(cell_id, expected):
            plan, cell = expected.pop(cell_id)
            n = cell["population"]
            events = [(1, 5, points(0)), (10, 5, None)]
            if n == 32:
                events.append((20, 10, points(.5)))
            return dict(model=cell["model"], seed=cell["seed"], population=n, gateway="test",
                        image="test", **replay(task, events))

        ids = [c["id"] for c in self.plan["cells"] if c["tasks"] == [task]
               and c["model"] == "astra" and c["population"] in (16, 32)]
        with patch.object(research_report.evidence, "archive_targets", return_value=ids), \
                patch.object(research_report, "_score_archive", side_effect=verified):
            report = research_report.report(None, "ayush")
        summary = report["by_size_pair"]["32/16"]
        self.assertEqual(summary["full"]["outcomes"], {"win": 1, "missing_run": 49})
        self.assertEqual(summary["full"]["ratio_pairs"], 1)
        self.assertEqual(summary["full"]["median_ratio"], 2)
        self.assertEqual(summary["full"]["median_uplift_pct"], 50)
        for axis in ("matched_tokens", "matched_responses", "matched_elapsed_ms"):
            self.assertEqual(summary[axis]["median_ratio"], 1)
        self.assertEqual(report["by_size"][32]["full"]["ratio_pairs"], 0)

    def test_priority_diagnostic_is_separate_and_terra_only(self):
        fast, _ = research.build("ayush", terra_fast=True)
        self.assertEqual(fast["models"], ["terra"])
        self.assertEqual(len(fast["cells"]), 50)
        self.assertTrue(set(c["id"] for c in fast["cells"]).isdisjoint(self.configs))
        with self.assertRaises(ValueError):
            research.build("rishit", terra_fast=True)

    def test_flat_outcomes_are_reported_without_filtering(self):
        task = self.plan["tasks"][0]
        rows = {n: dict(task=task, model="terra", population=n, best=Candidate(Fraction(0), True).score(),
                        best_so_far=[{}]) for n in self.plan["populations"]}
        status = research_report.sensitivity([self.plan], rows, [dict(task=task, full=dict(outcome="tie"))])
        self.assertEqual(status[task]["flat_models"], ["terra"])
        self.assertEqual(status[task]["tied_models"], ["terra"])
        self.assertEqual(status[task]["full_outcomes"], {"tie": 1})
        rows[32]["best"] = Candidate(Fraction(1), True).score()
        self.assertFalse(research_report.sensitivity([self.plan], rows, [])[task]["flat_models"])

    @unittest.skipUnless(os.getenv("SWARMORG_DOCKER_TESTS"), "Docker required")
    def test_shared_tool_mail_and_best_intermediate_candidate(self):
        report = json.loads(subprocess.check_output([
            sys.executable, "scripts/check-concurrency", "--owner", "rishit", "--population", "4"],
            env=dict(os.environ, SWARMORG_DOCKER_IMAGE=run.load_config()["sandbox"]["image"])))
        self.assertEqual(report["delivery"]["truncated"], 0)
        self.assertEqual(report["inbox_copies"], 16)
        self.assertEqual(report["task"], "dispersion-square-50")
        self.assertEqual((report["shared_tool_users"], report["submitted"], report["best"]), (4, 12, "1/2"))


@unittest.skipUnless(os.getenv("SWARMORG_DOCKER_TESTS"), "Docker required")
class ResearchCapture(unittest.IsolatedAsyncioTestCase):
    async def test_unicode_and_long_shell_streams_remain_recoverable_in_private_files(self):
        plan, configs = research.build("ayush")
        cell = next(c for c in plan["cells"] if c["population"] == 1)
        cfg = configs[cell["id"]]
        cfg["sandbox"]["image"] = run.load_config()["sandbox"]["image"]
        limit = cfg["max_tool_output_chars"]
        self.assertGreater(limit * 4, 65536)
        seen = []

        def make_agent(member, prompt, tools):
            async def step(results):
                if not results:
                    return [("bash", {"command": f"""python3 -c 'print("🧪"*{limit},end="")'"""})]
                res, = results
                seen.append(res)
                if len(seen) == 1:
                    return [("bash", {"command": """python3 -c 'import sys; print("字"*50000); print("🧪"*50000,file=sys.stderr)'"""})]
                if len(seen) == 2:
                    files = res["output_files"]
                    cmd = ("from pathlib import Path\n"
                           f"assert Path({files['stdout']!r}).read_bytes() == ('字'*50000 + chr(10)).encode()\n"
                           f"assert Path({files['stderr']!r}).read_bytes() == ('🧪'*50000 + chr(10)).encode()\n"
                           "print('verified')")
                    return [("bash", {"command": f"python3 - <<'PY'\n{cmd}\nPY"})]
                return "done"
            return step

        with tempfile.TemporaryDirectory() as tmp:
            summary = await environment._run(make_agent, cfg, 1, Path(tmp) / "run")
        self.assertTrue(summary["complete"], summary["errors"])
        self.assertEqual(seen[0]["stdout"], "🧪" * limit)
        self.assertNotIn("output_truncated", seen[0])
        self.assertTrue(seen[1]["output_truncated"])
        self.assertEqual([len(seen[1][k]) for k in ("stdout", "stderr")], [limit, limit])
        self.assertEqual(seen[2]["stdout"], "verified\n")
        self.assertEqual(summary["usage"]["Research01"]["bash_output_previews"], 1)

    async def test_failed_capture_is_visible_and_full_precision_grid_survives(self):
        task = "open-erdos-autocorrelation"
        plan, cfgs = research.build("ayush", terra_fast=True)
        # Exercise the legacy 16 MiB grid limit in a private solo fixture.
        cell = next(c for c in plan["cells"] if c["population"] == 1)
        cfg = cfgs[cell["id"]]
        cfg["research_task"] = task
        cfg["size_cell"] = dict(cfg["size_cell"], phase="fixture", id="fixture-grid", tasks=[task])
        cfg["sandbox"]["image"] = run.load_config()["sandbox"]["image"]
        limit = OBJECTIVES[task].candidate_bytes
        seen = []

        def make_agent(member, prompt, tools):
            async def step(results):
                if not seen:
                    seen.append(None)
                    return [("bash", {"command": f"truncate -s {limit+1} candidate.json"})]
                seen.append(results[0])
                if len(seen) == 2:
                    return [("bash", {"command": "python3 -c 'import json; "
                                      "json.dump(dict(weights=[\"1.\"+\"7\"*49+\"e-12\"]*262144), "
                                      "open(\"candidate.json\",\"w\"))'"})]
                return "done"

            return step

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            summary = await environment._run(make_agent, cfg, 1, out)
            self.assertTrue(summary["complete"], summary)
            self.assertIn(str(limit), seen[1]["candidate_error"])
            self.assertNotIn("candidate_error", seen[2])
            self.assertNotIn("candidate", seen[2])
            self.assertNotIn("score", seen[2])
            with (out / "progress.jsonl").open("rb") as f:
                result = score_progress(f)
            self.assertEqual(result["counts"], {"invalid": 1, "computed": 1})
            self.assertEqual(result["best"]["value"], 2)


class ResearchMeasures(unittest.TestCase):
    def test_matched_budgets_exclude_late_progress(self):
        task = "open-erdos-autocorrelation"
        uniform, peak = {"weights": [1]*200}, {"weights": [1]*100 + [0]*100}

        def row(n, data):
            return dict(model="terra", seed=7281, population=n, gateway="test", image="test", **replay(task, data))

        base = row(1, [(5, 10, peak), (25, 10, None)])
        swarm = row(64, [(1, 10, peak), (8, 10, peak), (28, 10, uniform), (33, 10, peak)])
        self.assertEqual(swarm["counts"], {"computed": 2, "duplicate": 2})
        self.assertEqual([e["exact"] for e in swarm["best_so_far"]], ["4", "2"])
        compare = research_report.compare
        full = compare(base, swarm)
        self.assertEqual((full["gain"], full["uplift_pct"], full["outcome"]), (2, 50, "win"))
        for key in ("responses", "tokens", "elapsed_ms"):
            self.assertEqual(compare(base, swarm, key)["outcome"], "tie")
        self.assertEqual(compare(base, dict(swarm, tokens=None), "tokens")["outcome"], "missing_usage")
        self.assertEqual(compare(base, row(4, [(1, 2, {})]))["outcome"], "baseline_only")
        self.assertEqual(compare(None, swarm)["outcome"], "missing_run")
        with self.assertRaisesRegex(ValueError, "Unmatched"):
            compare(base, dict(swarm, seed=7282))

    def test_no_result_and_stopped_search_are_not_flat_search(self):
        task = "open-erdos-autocorrelation"
        label = research_report.trajectory
        first = {"weights": [1,0]}
        last = {"weights": [1,1]}
        row = replay(task, [(1,10,None), (2,10,first), (3,10,last), (4,10,first)])
        parts = label(row)["checkpoints"]
        self.assertEqual(parts[25]["status"], "no_result_yet")
        self.assertEqual(parts[50]["uplift_pct"], 50)
        self.assertEqual(parts[50]["later_verified"], 1)
        self.assertEqual(parts[75]["status"], "no_later_verified_attempt")
        self.assertEqual(label(dict(row, tokens=None))["status"], "missing_usage")
        self.assertEqual(label(replay(task, [(1,10,{})]))["status"], "no_verified_result")
        panel = {n: dict(row, model="terra", population=n) for n in (4,8,16,32)}
        plan = dict(tasks=[task], populations=[1,4,8,16,32], models=["terra"])
        stats = research_report.sensitivity([plan], panel, [])[task]
        self.assertEqual(stats["flat_swarm_models"], ["terra"])
        self.assertEqual(stats["tied_swarm_models"], ["terra"])
        self.assertEqual(stats["flat_models"], [])
        self.assertEqual(stats["tied_models"], [])
        panel[32]["best"] = Candidate(Fraction(19999, 10000)).score()
        stats = research_report.sensitivity([plan], panel, [])[task]
        self.assertEqual(stats["flat_swarm_models"], ["terra"])
        self.assertEqual(stats["tied_swarm_models"], [])
        self.assertAlmostEqual(stats["swarm_spread_by_model"]["terra"], 0.0001)

    def test_zero_baseline_and_irrational_distance_ratio(self):
        gain = research_report.gain
        zero = gain(Candidate(Fraction(0)).score(), Candidate(Fraction(1, 50)).score(), "maximize")
        self.assertEqual(zero["outcome"], "win")
        self.assertIsNone(zero["uplift_pct"])
        self.assertIsNone(zero["ratio"])
        self.assertIsNone(gain(Candidate(Fraction(-1)).score(), Candidate(Fraction(1)).score(), "maximize")["ratio"])
        small = Candidate(Fraction(1, 16), square_root=True).score()
        large = Candidate(Fraction(1, 4), square_root=True).score()
        self.assertEqual(gain(small, large, "maximize")["uplift_pct"], 100)
        self.assertEqual(gain(small, large, "maximize")["ratio"], 2)
        self.assertEqual(gain(large, small, "maximize")["ratio"], .5)
        self.assertEqual(gain(large, small, "maximize")["gain"], -.25)
        # Subnormal/underflowed sqrt keys keep exact outcome ordering without ZeroDivisionError.
        tiny_a = Candidate(Fraction(1, 10**800), square_root=True).score()
        tiny_b = Candidate(Fraction(4, 10**800), square_root=True).score()
        self.assertEqual(tiny_a["value"], 0.0)
        underflow = gain(tiny_a, tiny_b, "maximize")
        self.assertEqual(underflow["outcome"], "win")
        self.assertIsNone(underflow["gain"])
        self.assertIsNone(underflow["uplift_pct"])
        self.assertEqual(underflow["ratio"], 2.0)

    def test_nonzero_spread_reaching_zero_or_overflow_is_never_marked_flat(self):
        task = "navier-stokes-enstrophy"
        plan = dict(tasks=[task], populations=[1, 4, 8, 16, 32], models=["astra", "sol"])
        runs = {}
        for n, val in zip(plan["populations"], (Fraction(-1, 100), 0, 0, 0, 0)):
            runs[("astra", n)] = dict(task=task, model="astra", population=n,
                                      best=Candidate(Fraction(val)).score(), best_so_far=[{}])
        for n, val in zip(plan["populations"], (-10**950, 1, 1, 1, 1)):
            runs[("sol", n)] = dict(task=task, model="sol", population=n,
                                    best=Candidate(Fraction(val)).score(), best_so_far=[{}])
        diag = research_report.sensitivity([plan], runs, [])[task]
        self.assertEqual(diag["flat_models"], [])
        self.assertEqual(diag["tied_models"], [])
        self.assertIsNone(diag["spread_pct_by_model"]["astra"])
        self.assertAlmostEqual(diag["spread_by_model"]["astra"], 0.01)
        self.assertIsNone(diag["spread_pct_by_model"]["sol"])
        self.assertIsNone(diag["spread_by_model"]["sol"])

    def test_snapshot_tampering_is_rejected(self):
        header = dict(schema=PROTOCOL, task="navier-stokes-kato-3d", objective=OBJECTIVES["navier-stokes-kato-3d"].metadata())
        data = [header, dict(actor="A", turn=1, elapsed_ms=1, response_tokens=12),
                dict(actor="A", turn=1, elapsed_ms=2, candidate_sha256=sha256(b"{}").hexdigest(), text="[]")]
        with self.assertRaisesRegex(ValueError, "checksum"):
            score_progress(io.BytesIO(b"\n".join(json.dumps(r).encode() for r in data)))

    def test_analyze_cli_formats_research_solo_baseline_and_extreme_exact_score(self):
        import gzip
        from swarmorg import analyze, evidence
        from swarmorg.progress import JOURNAL
        from swarmorg.timeline import TIMELINE

        task = "lennard-jones-98"
        plan, configs = research.build("ayush", terra_fast=True)
        cell = next(c for c in plan["cells"] if c["population"] == 1)
        cfg = dict(configs[cell["id"]], research_task=task,
                   size_cell=dict(cell, tasks=[task], id="fixture-lj-solo"))
        data = research.inputs_for(cfg, 1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "solo"
            (src / "transcripts").mkdir(parents=True)
            reg = run._registration(data, cfg, run.select_models(cfg)[0], {"image_id": "img"}, run.cohort_tools(cfg), 1)
            (src / "registration.json").write_text(json.dumps(reg))
            extreme = json.dumps({"points": [[0, 0, 0], ["1e-80", 0, 0]] + [[i, 0, 0] for i in range(2, 98)]})
            journal_rows = [
                dict(schema=PROTOCOL, task=task, objective=OBJECTIVES[task].metadata(), elapsed_ms=0),
                dict(actor="Research01", turn=1, elapsed_ms=1, response_tokens=20),
                dict(actor="Research01", turn=1, elapsed_ms=2, error=None,
                     candidate_sha256=sha256(extreme.encode()).hexdigest(), text=extreme),
            ]
            (src / JOURNAL).write_text("\n".join(json.dumps(r) for r in journal_rows) + "\n")
            exit_detail = {"seq": 2, "elapsed_ns": 2000, "turn": 1, "reason": "final_answer", "messages_at_exit": 0}
            (src / TIMELINE).write_text(
                json.dumps({"seq": 1, "elapsed_ns": 1000, "turn": 1, "actor": "Research01", "event": "response"}) + "\n"
                + json.dumps({**exit_detail, "actor": "Research01", "event": "exit"}) + "\n"
            )
            tr = [{"role": "user", "content": data["prompts"]["Research01"][0]},
                  {"role": "assistant", "content": "Done.", "_clock": {"seq": 1, "elapsed_ns": 1000, "turn": 1}}]
            (src / "transcripts/Research01.json.gz").write_bytes(gzip.compress(json.dumps(tr).encode()))
            (src / "comms.json.gz").write_bytes(gzip.compress(b'{"messages":[],"receipts":[]}'))
            (src / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (src / "project.tar.gz").write_bytes(gzip.compress(bytes(32)))
            (src / "summary.json").write_text(json.dumps({
                "complete": True, "reason": "all_finished", "population": 1,
                "served_models": {"external-agent": 1}, "finished": {"Research01": "final_answer"},
                "timeline_events": 2, "exit_details": {"Research01": exit_detail},
                "final": {"project_open_count": 0}, "usage": {"Research01": {"responses": 1, "tokens": 20}},
            }))
            sealed = root / "sealed"
            evidence.archive_cohort(src, sealed, remove_source=False)
            out = io.StringIO()
            with patch.object(sys, "argv", ["swarmorg-analyze", str(sealed), "--score"]), \
                 patch("sys.stdout", out):
                analyze.main()
            rendered = out.getvalue()
            self.assertIn("single-agent baseline | — | — | — | —", rendered)
            self.assertNotIn("| — | $", rendered)

    def test_offline_and_plan_modules_do_not_eagerly_import_network_or_worker_stacks(self):
        probe = (
            "import sys, swarmorg.research, swarmorg.research_report, swarmorg.portfolio_pilot, "
            "swarmorg.analyze, swarmorg.cot_monitor, swarmorg.task_selection; "
            "loaded = [m for m in ('httpx', 'anyio', 'swarmorg.eval_worker', 'swarmorg.evaluation_queue') "
            "if m in sys.modules]; assert not loaded, loaded"
        )
        subprocess.run([sys.executable, "-c", probe], check=True)

    def test_timeout_trailer_on_untruncated_stderr_does_not_flag_incomplete_output(self):
        import asyncio
        import gzip
        from unittest.mock import AsyncMock, Mock

        plan, configs = research.build("ayush", terra_fast=True)
        cell = next(c for c in plan["cells"] if c["population"] == 1)
        cfg = configs[cell["id"]]
        limit = cfg["max_tool_output_chars"]
        sb = Mock()
        sb.start.return_value = {"image_id": "img"}
        sb.kill_actor = AsyncMock()
        sb.exec_command = AsyncMock(return_value={
            "ok": True, "exit_code": 124, "output_truncated": False, "timed_out": True,
            "output_flood": False, "stdout": "", "stderr": "x" * limit + "\n[command timed out after 90s]",
            "elapsed_ms": 90000.0,
        })
        sb.export_final.side_effect = lambda d: (
            (d / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}')),
            (d / "project.tar.gz").write_bytes(gzip.compress(bytes(32))),
            {"project_open_count": 0, "project_close_write_count": 0},
        )[-1]

        def make_agent(member, prompt, tools):
            calls = 0

            async def step(results):
                nonlocal calls
                calls += 1
                return [("bash", {"command": "sleep 95"})] if calls == 1 else "done"

            return step

        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(run, "SwarmOrgSandbox", return_value=sb), \
                patch.object(run, "sandbox_budget_mb", return_value=16384):
            summary = asyncio.run(environment._run(make_agent, cfg, 1, Path(tmp) / "run"))
        self.assertTrue(summary["complete"], summary["errors"])
        self.assertEqual(summary["usage"]["Research01"].get("bash_output_incomplete", 0), 0)
