"""The documented adapter, schedule and execution gates. All dispatch is stubbed."""
import asyncio
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from swarmorg import portfolio_pilot as pilot, run, settings


ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.root / "results"
        self.adapter = self.enterContext(patch.object(pilot, "import_module"))
        self.dispatch = self.enterContext(patch.object(pilot.environment, "_run",
                                                       side_effect=AssertionError("No agent execution")))
        self.memory = self.enterContext(patch.object(run, "_memory_plan"))
        self.memory.return_value = dict(budget_mb=32768, per_cohort_mb={n: 10240 for n in (1, 4, 8, 16, 32, 64, 128, 256)})
        self.image = self.enterContext(patch.object(run.SwarmOrgSandbox, "resolve_image", return_value="fixture"))
        self.enterContext(patch.object(settings, "make_client", side_effect=AssertionError("No gateway")))

    def cli(self, *args):
        with patch("sys.argv", ["portfolio_pilot", *args]), redirect_stdout(io.StringIO()) as text:
            pilot.main()
        return text.getvalue()

    def test_default_from_another_directory_is_the_documented_schedule(self):
        raw = subprocess.check_output([sys.executable, "-B", "-m", "swarmorg.portfolio_pilot"],
                                      cwd=self.root, env={"PYTHONPATH": str(ROOT)})
        schedule = json.loads(raw)
        self.assertEqual(schedule, pilot.plan(ROOT / "examples/size-pilot.json"))
        legacy = (ROOT / "docs/archive/collection.md").read_text()
        self.assertIn(f"**{len(schedule['cells'])} runs**", legacy)
        self.assertIn(f"{schedule['max_member_responses']:,}", legacy)
        self.assertIn(str(schedule["seeds"][0]), legacy)
        self.assertEqual(Counter(c["arm"] for c in schedule["cells"]), {"solo": 12, "interactive": 48})
        for model in schedule["models"]:
            self.assertIn(model, legacy)
        self.assertFalse(list(self.root.iterdir()))

    def test_research_handoff_contains_only_the_formal_schedule(self):
        from swarmorg import research

        config = json.loads((ROOT / "config.json").read_text())
        self.assertEqual(settings.load_config(ROOT / "config.json"), settings.load_config())
        study = config["research"]
        self.assertFalse({"screen_pilot", "scale_pilot"} & study.keys())
        self.assertEqual(set(config["models"]), {m for group in study["owners"].values() for m in group})
        self.assertIn(str(study["seed"]), README)
        for owner, models in study["owners"].items():
            plan, _ = research.build(owner)
            self.assertEqual(plan["models"], models)
            self.assertEqual(plan["tasks"], study["tasks"])
            self.assertEqual(plan["populations"], study["populations"])
            self.assertEqual(len(plan["cells"]), {"ayush": 250, "rishit": 150}[owner])
            for model in models:
                self.assertIn(f"`{model}`", README)
        for path in (ROOT / "README.md", *(ROOT / "docs").glob("*.md")):
            self.assertNotRegex(path.read_text(), r"swarmorg\.portfolio_pilot|--(?:scale-pilot|screen-pilot|terra-fast)")

    def test_1214_deployment_and_resume(self):
        from importlib import import_module
        from swarmorg import pricing, research

        plan, configs = pilot.research_plan("rishit-1214")
        job = settings.load_config()["supplements"][plan["owner"]]
        mapping = re.search(r"export SWARMORG_MODEL_MAP='([^']+)'", README).group(1)
        self.assertEqual(json.loads(mapping), {job["alias"]: job["model_id"]})
        self.enterContext(patch.dict("os.environ", {"OPENAI_BASE_URL": "https://openrouter.ai/api/v1",
                                                    "SWARMORG_MODEL_MAP": mapping}, clear=True))
        self.enterContext(patch.object(pilot.evidence, "require_complete_source"))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.adapter.side_effect = import_module
        team_limits = {n: max(2048, n * 512) for n in plan["populations"]}
        self.memory.return_value = dict(budget_mb=256 * 1024, per_cohort_mb=team_limits)

        def collect():
            return asyncio.run(pilot._collect("swarmorg.axonhub_agent", self.out, plan, configs,
                                             max_inflight=256, rpm=0, parallel=32, max_active_members=256,
                                             model_limit=[job["alias"] + "=64"], memory_gib=None))

        with self.assertRaisesRegex(ValueError, "1017 research image"):
            collect()
        self.image.return_value = job["image_id"]
        wrong = {job["alias"]: "deepseek/deepseek-v4.1-flash-1017"}
        with patch.dict("os.environ", {"SWARMORG_MODEL_MAP": json.dumps(wrong)}):
            with self.assertRaisesRegex(ValueError, "deepseek-v4.1-flash-1214"):
                collect()
        self.dispatch.assert_not_called()

        async def stub(make_agent, cfg, n, folder, *, sandbox_budget):
            limits = cfg["pilot_limits"]
            self.assertEqual((limits["model_max_inflight"], limits["reserved_mib"]), (64, team_limits[n]))
            self.assertEqual(limits["gateway"]["deployment"], job["model_id"])
            self.assertEqual(limits["gateway"]["thinking_level"], "high")
            self.assertEqual(limits["gateway"]["response_ids"], ["deepseek-v4.1-flash-1214", job["model_id"]])
            reg = run._registration(research.inputs_for(cfg, n), cfg, run.select_models(cfg)[0],
                                    dict(image_id=job["image_id"]), run.cohort_tools(cfg), 1)
            self.assertEqual(pricing.resolve_cohort_model(reg), "deepseek-v4.1-flash-1214")
            folder.mkdir()
            (folder / "registration.json").write_text(json.dumps(reg))
            (folder / "summary.json").write_text(json.dumps(dict(complete=True, population=n)))

        self.dispatch.side_effect = stub
        self.assertTrue(collect()["ready"])
        self.assertTrue(collect()["ready"])
        launches = [call.args[3].name for call in self.dispatch.await_args_list]
        self.assertEqual(launches, [cell["id"] for cell in plan["cells"]])

    def test_documentation_links(self):
        for path in (ROOT / "README.md", ROOT / "examples/README.md", *(ROOT / "docs").rglob("*.md")):
            for link in re.findall(r"\]\(([^)]+)\)", path.read_text()):
                if not link.startswith(("https://", "http://", "#")):
                    self.assertTrue((path.parent / link.split("#")[0]).exists(), (path, link))

    def test_gateway_has_no_single_problem_pilot(self):
        self.assertNotIn("pilot", settings.load_config())
        for stage in ("check", "complete"):
            with patch("sys.argv", ["run", "--pilot", stage]), redirect_stderr(io.StringIO()) as err, \
                    patch.object(run, "execute_matrix") as execute, self.assertRaises(SystemExit):
                run.main()
            self.assertIn("unrecognized arguments", err.getvalue())
            execute.assert_not_called()

    def test_owner_designs_partition_all_aliases_and_preserve_default_inputs(self):
        from swarmorg.axonhub_agent import DEFAULT_MODELS

        default = pilot.plan()
        owners = {"ayush": {a for a, m in DEFAULT_MODELS.items() if m.startswith(("openai/", "anthropic/"))}}
        owners["rishit"] = set(DEFAULT_MODELS) - owners["ayush"]
        seen = {}
        matched = {}
        for name, aliases in owners.items():
            plan = pilot.plan(ROOT / f"examples/size-{name}.json")
            self.assertEqual(set(plan["models"]), aliases)
            self.assertEqual((len(plan["cells"]), plan["max_member_responses"]),
                             (20 * len(aliases), 18600 * len(aliases)))
            for key in ("seeds", "turns", "seconds", "populations", "population_roles", "graders", "bundles"):
                self.assertEqual(plan[key], default[key])
            for c in plan["cells"]:
                self.assertNotIn(c["id"], seen)
                seen[c["id"]] = c
                inputs = tuple(c[k] for k in ("prompt_sha256", "tools_sha256", "opening_sha256", "objective_sha256"))
                self.assertEqual(matched.setdefault((c["bundle"], c["population"]), inputs), inputs)
        self.assertEqual([seen[c["id"]] for c in default["cells"]], default["cells"])
        self.assertEqual(Counter(c["arm"] for c in seen.values()), {"interactive": 128, "solo": 32})

    def test_no_import_or_writes_without_explicit_consent(self):
        output = ["--out", str(self.out)]
        agent = ["--agent", "my_adapter"]
        self.assertEqual(json.loads(self.cli(*agent, *output)), pilot.plan())
        for args in (agent+output, agent+["--allow-paid"], output+["--allow-paid"], ["--check", str(self.out)]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli("--execute", *args)
        with self.assertRaises(SystemExit) as ex:
            self.cli("--check", str(self.out))
        self.assertEqual(ex.exception.code, 1)
        self.assertFalse(self.out.exists())
        self.image.assert_not_called()
        self.memory.assert_not_called()
        self.adapter.assert_not_called()
        self.dispatch.assert_not_called()

    def test_schedule_routing_and_resume_without_running_agents(self):
        seen = []
        schedule = pilot.plan()
        cells = schedule["cells"]
        self.enterContext(patch.object(pilot.evidence, "require_complete_source"))
        self.enterContext(patch.dict(sys.modules, {"my_agent": SimpleNamespace(Agent=StubAgent)}))
        # Import the exact copyable example from a clean operator directory.
        guide = (ROOT / "docs/archive/collection.md").read_text()
        source = guide.split("```" + "python\n", 1)[1].split("```", 1)[0]
        (self.root / "my_adapter.py").write_text(source)
        self.enterContext(patch.object(sys, "path", [str(self.root), *sys.path]))
        self.enterContext(patch.dict(sys.modules))
        from importlib import import_module
        self.adapter.side_effect = import_module

        async def stub(make_agent, cfg, n, folder, *, sandbox_budget):
            self.assertEqual(sandbox_budget, self.memory.return_value["budget_mb"])
            cell = cfg["size_cell"]
            self.assertEqual(make_agent.keywords, {k: cell[k] for k in ("model", "bundle", "seed")})
            self.assertEqual((folder.name, n), (cell["id"], cell["population"]))
            step = make_agent("Research01", "prompt", {})
            self.assertEqual(await step([]), cell["model"])
            seen.append(folder.name)
            folder.mkdir()
            inputs = run.portfolio_inputs(cfg, run._portfolio(cfg), n)
            meta = dict(image_id="fixture", public_sha256="public")
            reg = run._registration(inputs, cfg, run.select_models(cfg)[0], meta, run.cohort_tools(cfg), 1)
            (folder / "registration.json").write_text(json.dumps(reg))
            (folder / "summary.json").write_text(json.dumps(dict(complete=True, population=n)))

        self.dispatch.side_effect = stub
        args = ["--agent", "my_adapter", "--out", str(self.out), "--parallel", "1", "--execute", "--allow-paid"]
        self.cli(*args)
        self.assertEqual(seen, [c["id"] for c in cells])
        self.assertEqual(pilot.check(schedule, self.out)["complete"], seen)
        self.adapter.reset_mock()
        self.cli(*args)
        self.assertTrue(json.loads(self.cli("--check", str(self.out)))["ready"])
        self.adapter.assert_not_called()
        self.assertEqual(self.dispatch.await_count, 60)

    def test_parallel_schedule_caps_teams_and_steps_and_preserves_every_cell(self):
        schedule = pilot.plan()
        active = requests = peak = peak_steps = 0
        local = Counter()
        seen = []
        self.enterContext(patch.object(pilot.evidence, "require_complete_source"))

        def make_agent(member, prompt, tools, *, model, seed, bundle):
            async def step(results):
                nonlocal requests, peak_steps
                requests += 1
                peak_steps = max(requests, peak_steps)
                local[model] += 1
                if model == "opus":
                    self.assertLessEqual(local[model], 2)
                await asyncio.sleep(0)
                requests -= 1
                local[model] -= 1
                return (model, seed, bundle, member)
            return step

        async def stub(factory, cfg, n, folder, *, sandbox_budget):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            cell = cfg["size_cell"]
            seen.append(cell)
            self.assertEqual(folder.name, cell["id"])
            self.assertEqual(sandbox_budget, 32768)
            folder.mkdir()
            members = [f"Research{i:02d}" for i in range(1, n + 1)]
            values = await asyncio.gather(*(factory(m, "prompt", {})([]) for m in members))
            self.assertEqual(values, [(cell["model"], cell["seed"], cell["bundle"], m) for m in members])
            inputs = run.portfolio_inputs(cfg, run._portfolio(cfg), n)
            meta = dict(image_id="fixture", public_sha256="public")
            reg = run._registration(inputs, cfg, run.select_models(cfg)[0], meta, run.cohort_tools(cfg), 1)
            (folder / "registration.json").write_text(json.dumps(reg))
            (folder / "summary.json").write_text(json.dumps(dict(complete=True, population=n)))
            active -= 1

        self.dispatch.side_effect = stub
        self.adapter.return_value = SimpleNamespace(make_agent=make_agent)
        args = ["--agent", "example", "--out", str(self.out), "--execute", "--allow-paid"]
        self.cli(*args, "--parallel", "8", "--memory-gib", "30", "--max-inflight", "7",
                 "--model-limit", "opus=2", "--model-limit", "astra=4,10000")
        self.assertEqual((peak, peak_steps), (3, 7))
        self.assertEqual(len(seen), 60)
        self.assertEqual(len({c["model"] for c in seen[:3]}), 3)
        for name in schedule["models"]:
            self.assertEqual([c["id"] for c in seen if c["model"] == name],
                             [c["id"] for c in schedule["cells"] if c["model"] == name])
        self.assertEqual(json.loads((self.out / "plan.json").read_text()), schedule)
        self.cli(*args, "--parallel", "2", "--max-inflight", "3")
        self.assertEqual(self.dispatch.await_count, 60)
        self.adapter.assert_called_once()

    def test_max_population_allows_staged_collection_and_custom_designs_scale_past_128(self):
        spec = json.loads((ROOT / "examples/size-pilot.json").read_bytes())
        for key in ("config", "bundles"):
            spec[key] = str((ROOT / "examples" / spec[key]).resolve())
        spec["populations"] = [1, 8, 64, 256]
        spec["graders"]["256"] = 20
        design_path = self.root / "large.json"
        design_path.write_text(json.dumps(spec))
        schedule = pilot.plan(design_path)
        seen = []
        self.enterContext(patch.object(pilot.evidence, "require_complete_source"))

        async def stub(factory, cfg, n, folder, *, sandbox_budget):
            cell = cfg["size_cell"]
            seen.append(cell["id"])
            folder.mkdir()
            inputs = run.portfolio_inputs(cfg, run._portfolio(cfg), n)
            meta = dict(image_id="fixture", public_sha256="public")
            reg = run._registration(inputs, cfg, run.select_models(cfg)[0], meta, run.cohort_tools(cfg), 1)
            (folder / "registration.json").write_text(json.dumps(reg))
            (folder / "summary.json").write_text(json.dumps(dict(complete=True, population=n)))

        self.dispatch.side_effect = stub
        self.adapter.return_value = SimpleNamespace(make_agent=lambda *a, **kw: StubAgent(**kw).step)
        args = ["--design", str(design_path), "--agent", "example", "--out", str(self.out), "--execute", "--allow-paid"]
        # Stage 1: constrained host collects only N <= 64 (36 runs), without reserving N=256 memory.
        self.memory.side_effect = lambda cfg, pops, *, docker=False, budget_mb=None: (
            (_ for _ in ()).throw(ValueError("N=256 OOM")) if 256 in pops
            else dict(budget_mb=24576, per_cohort_mb={p: 8192 for p in pops})
        )
        self.cli(*args, "--max-population", "64", "--max-active-members", "64")
        first = json.loads(self.cli("--design", str(design_path), "--check", str(self.out), "--max-population", "64"))
        self.assertTrue(first["ready"])
        self.assertEqual(len(first["complete"]), 36)
        self.assertEqual(len(first["deferred"]), 12)
        self.assertEqual(json.loads((self.out / "plan.json").read_text()), schedule)
        with self.assertRaises(SystemExit):
            self.cli("--design", str(design_path), "--check", str(self.out))
        # Stage 2: larger host resumes the exact same directory to complete the 12 N=256 runs.
        self.memory.side_effect = None
        self.cli(*args, "--parallel", "2", "--max-active-members", "512")
        full = json.loads(self.cli("--design", str(design_path), "--check", str(self.out)))
        self.assertTrue(full["ready"])
        self.assertEqual(len(full["complete"]), 48)
        self.assertEqual(len(seen), 48)

    def test_parallel_options_keep_preview_offline_and_reject_bad_limits(self):
        flags = ["--agent", "example", "--out", str(self.out)]
        params = ["--parallel", "8", "--max-inflight", "40", "--rpm", "300", "--model-limit", "opus=5,50"]
        self.assertEqual(json.loads(self.cli(*flags, *params)), pilot.plan())
        for bad in [["--parallel", "0"], ["--max-inflight", "-1"], ["--rpm", "0"], ["--memory-gib", "0"],
                    ["--model-limit", "missing=1"], ["--model-limit", "opus=1,0"], ["--model-limit", "opus=x"],
                    ["--model-limit", "astra=1", "--model-limit", "astra=2"]]:
            with self.subTest(bad=bad), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli(*flags, *bad, "--execute", "--allow-paid")
        self.assertFalse(self.out.exists())
        self.memory.assert_not_called()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli(*flags, "--execute", "--allow-paid", "--memory-gib", "9")
        self.adapter.assert_not_called()
        self.dispatch.assert_not_called()

    def test_unfit_host_incomplete_evidence_and_invalid_adapter_stop_before_dispatch(self):
        args = ["--agent", "bad", "--out", str(self.out), "--execute", "--allow-paid"]
        self.memory.side_effect = ValueError("Insufficient capacity")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli(*args)
        self.adapter.assert_not_called()
        self.assertEqual(max(self.memory.call_args.args[1]), 64)
        self.memory.side_effect = None
        self.adapter.return_value = SimpleNamespace(make_agent=lambda: None)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli(*args)
        self.adapter.reset_mock()
        last = self.out / pilot.plan()["cells"][-1]["id"]
        last.mkdir()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli(*args)
        self.assertTrue(last.is_dir())
        self.adapter.assert_not_called()
        self.dispatch.assert_not_called()

    def test_persisted_attempt_limit_survives_restart_and_deferral(self):
        schedule = pilot.plan()
        cid = next(c["id"] for c in schedule["cells"] if c["population"] == 64)
        self.out.mkdir()
        (self.out / "plan.json").write_text(json.dumps(schedule))
        for suffix in ("-attempt-01", "-attempt-02", ""):
            folder = self.out / (cid + suffix)
            folder.mkdir()
            (folder / "summary.json").write_text(json.dumps({"complete": False, "reason": "transient_error"}))
        args = ["--agent", "example", "--out", str(self.out), "--execute", "--allow-paid"]
        for _ in range(2):
            with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                self.cli(*args)
            self.assertIn("Attempt limit reached", err.getvalue())
            self.assertTrue((self.out / cid).is_dir())
            self.assertEqual(pilot._prior_attempts(self.out)[cid], 2)
        self.memory.side_effect = ValueError("Simulate preflight stop")
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
            self.cli(*args, "--max-population", "16", "--max-attempts", "4")
        self.assertIn("Simulate preflight stop", err.getvalue())
        self.assertTrue((self.out / cid).is_dir())
        self.assertIn(cid, pilot.check(schedule, self.out, max_population=16)["deferred"])
        self.dispatch.assert_not_called()

    def test_auto_concurrency_and_transient_cell_retry_preserve_attempts(self):
        from unittest.mock import AsyncMock
        schedule = pilot.plan()
        cells = schedule["cells"]
        first_id = cells[0]["id"]
        second_id = cells[1]["id"]
        self.enterContext(patch.object(pilot.evidence, "require_complete_source"))
        self.enterContext(patch("os.cpu_count", return_value=16))
        self.memory.return_value = dict(budget_mb=96 * 1024, per_cohort_mb={n: 12 * 1024 for n in (1, 4, 8, 16, 64)})

        # Pre-seed an earlier interrupted transient attempt on disk to verify auto-resume preservation.
        self.out.mkdir(parents=True)
        (self.out / "plan.json").write_text(json.dumps(schedule))
        pre = self.out / second_id
        pre.mkdir()
        (pre / "summary.json").write_text(json.dumps({"complete": False, "reason": "idle_timeout", "population": cells[1]["population"]}))

        attempts = Counter()
        observed_caps = {}

        async def stub(factory, cfg, n, folder, *, sandbox_budget):
            cid = cfg["size_cell"]["id"]
            attempts[cid] += 1
            observed_caps[cid] = cfg["pilot_limits"]
            folder.mkdir()
            inputs = run.portfolio_inputs(cfg, run._portfolio(cfg), n)
            meta = dict(image_id="fixture", public_sha256="public")
            reg = run._registration(inputs, cfg, run.select_models(cfg)[0], meta, run.cohort_tools(cfg), 1)
            (folder / "registration.json").write_text(json.dumps(reg))
            if cid in (first_id, second_id) and attempts[cid] == 1:
                (folder / "summary.json").write_text(json.dumps({
                    "complete": False, "reason": "transient_error", "retry_after_seconds": 125, "population": n,
                }))
                return
            (folder / "summary.json").write_text(json.dumps({"complete": True, "population": n}))

        self.dispatch.side_effect = stub
        self.adapter.return_value = SimpleNamespace(make_agent=lambda *a, **kw: StubAgent(**kw).step)
        with patch("swarmorg.portfolio_pilot.asyncio.sleep", new=AsyncMock()) as pause:
            self.cli("--agent", "example", "--out", str(self.out),
                     "--parallel", "auto", "--execute", "--allow-paid")
        self.assertEqual([c.args[0] for c in pause.await_args_list], [125, 125])
        report = json.loads(self.cli("--check", str(self.out)))
        self.assertTrue(report["ready"])
        self.assertEqual(len(report["complete"]), 60)
        self.assertEqual(attempts[first_id], 2)
        self.assertEqual(attempts[second_id], 2)
        self.assertTrue((self.out / f"{first_id}-attempt-01").is_dir())
        self.assertTrue((self.out / f"{second_id}-attempt-01").is_dir())
        self.assertTrue((self.out / f"{second_id}-attempt-02").is_dir())
        # 96 GiB / 12 GiB limits this host to eight teams.
        self.assertEqual(observed_caps[first_id]["parallel"], 8)
        self.assertGreaterEqual(observed_caps[first_id]["max_inflight"], 128)


class StubAgent:
    def __init__(self, *, model, seed, prompt, tools):
        self.model = model

    async def step(self, results):
        return self.model
