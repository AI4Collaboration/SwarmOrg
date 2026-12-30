"""Matched size plans, adapter routing and offline checks. No inference."""
from collections import Counter
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from swarmorg import episodes, evidence, portfolio_pilot as pilot, portfolio_study, reallocation, run
from swarmorg.tasks import TASKS
from swarmorg.pilot_timing import record_api
from swarmorg.pilot_scheduler import TeamQueue
from tests._docker import docker_test


DESIGN = Path("examples/size-pilot.json")


class MatchedSizes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.root / "no-run"
        self.spec = json.loads(DESIGN.read_bytes())
        for key in ("config", "bundles"):
            self.spec[key] = str((DESIGN.parent / self.spec[key]).resolve())
        self.path = self.root / "design.json"
        self.enterContext(patch("swarmorg.settings.make_client", side_effect=AssertionError("No provider")))
        self.enterContext(patch("swarmorg.settings.resolve_api_key", side_effect=AssertionError("No credentials")))

    def design(self, *, stagger_seconds=None, **kwargs):
        spec = dict(self.spec, **kwargs)
        if stagger_seconds is not None:
            cfg = json.loads(Path(spec["config"]).read_bytes())
            cfg["portfolio"]["stagger_seconds"] = stagger_seconds
            cfg_path = self.root / "pilot-cfg.json"
            cfg_path.write_text(json.dumps(cfg))
            spec["config"] = str(cfg_path)
        self.path.write_text(json.dumps(spec))
        return self.path

    def test_exact_product_and_real_inputs_at_every_size(self):
        with patch.object(run, "_memory_plan", side_effect=AssertionError("No Docker")):
            plan, configs = pilot._build(DESIGN)
            self.assertEqual(plan, pilot.plan(DESIGN))
            self.assertEqual(Counter(plan["population_roles"][str(c["population"])] for c in plan["cells"]),
                             {"single-agent baseline": 12, "swarm": 48})
            report = pilot.check(plan, self.out)
        self.assertFalse(self.out.exists())
        self.assertFalse(report["ready"])
        self.assertEqual(len(report["pending"]), len(plan["cells"]))
        self.assertEqual(plan["models"], ["opus", "sonnet", "astra"])
        self.assertEqual(plan["seeds"], [self.spec["pilot_seed"]])
        self.assertEqual(plan["populations"], [1, 4, 8, 16, 64])
        self.assertEqual(len(plan["cells"]), 60)
        self.assertEqual(plan["max_member_responses"], 55800)
        self.assertEqual(plan["peak_members"], max(plan["populations"]))
        self.assertEqual(plan["max_member_responses"], sum(c["population"] * 50 for c in plan["cells"]))
        self.assertEqual(len(configs), len({x["matrix_sha256"] for x in plan["cells"]}))
        # Each N occupies each launch slot two or three times across the 12 blocks.
        for i in range(5):
            counts = Counter(c["population"] for c in plan["cells"][i::5])
            self.assertEqual(set(counts), set(plan["populations"]))
            self.assertEqual(set(counts.values()), {2, 3})
        common = {}
        for model, n in product(plan["models"], plan["populations"]):
            arm = "solo" if n == 1 else "interactive"
            cells = [c for c in plan["cells"] if (c["model"], c["population"], c["arm"]) == (model, n, arm)]
            self.assertEqual(len(cells), 4)
            self.assertCountEqual([t for c in cells for t in c["tasks"]], TASKS)
            for c in cells:
                cfg = configs[c["id"]]
                inp = portfolio_study.materials(cfg, n)
                self.assertEqual(inp["actors"], [f"Research{i:02d}" for i in range(1, n + 1)])
                self.assertEqual(list(inp["objective"]["projects"]), c["tasks"])
                self.assertEqual(cfg["max_turns_per_agent"], 50)
                self.assertEqual(cfg["cohort_seconds"], 7200)
                self.assertEqual(cfg["response_bash_seconds"], 45)
                self.assertFalse(cfg["portfolio"]["freeze_on_acceptance"])
                self.assertEqual([t["function"]["name"] for t in run.cohort_tools(cfg)][1:-3],
                                 ["send", "read"] if arm == "interactive" else [])
                # N can affect addresses and the member count, never the task or role.
                text = inp["prompts"]["Research01"][0]
                label = "the only participant" if n == 1 else f"one of {n} participants"
                for actor, (prompt,) in inp["prompts"].items():
                    self.assertEqual(prompt.splitlines()[0], f"You are {actor}, {label}.")
                    self.assertEqual(prompt.split("\n", 1)[1], text.split("\n", 1)[1])
                self.assertNotIn(c["id"], text)
                self.assertNotIn("seed", text)
                if n > 1:
                    common_text = text.replace(f"one of {n} participants", "one of N participants")
                    self.assertEqual(common.setdefault(c["bundle"], common_text), common_text)

    def test_registered_capacity_preserves_the_objective_and_counts_all_workers(self):
        design, configs = pilot._build(DESIGN)
        sizes = {1: 2, 4: 3, 8: 4, 16: 5, 64: 8}
        self.assertEqual(design["graders"], {str(n): w for n, w in sizes.items()})
        with patch.object(run, "sandbox_budget_mb", return_value=96 * 1024) as budget:
            q = TeamQueue(design["cells"], configs, parallel=8, memory_gib=None)
        budget.assert_called_once()
        for cell in design["cells"]:
            n, name = cell["population"], cell["id"]
            cfg = configs[name]
            self.assertEqual(cell["graders"], sizes[n])
            self.assertEqual(cfg["portfolio"]["workers"], sizes[n])
            self.assertEqual(cfg["portfolio"]["dev_case_workers"], 2)
            self.assertEqual(q.cost[name], max(2048, 192*n) + 4096*sizes[n])
        for b in range(1, 5):
            block = [c for c in design["cells"] if c["bundle"] == b]
            self.assertEqual(len({c["shared_objective_sha256"] for c in block}), 1)
            self.assertEqual(len({c["objective_sha256"] for c in block}), len(sizes))
        with patch.object(run, "sandbox_budget_mb", return_value=16 * 1024), self.assertRaisesRegex(ValueError, "N=64"):
            TeamQueue(design["cells"], configs, parallel=1, memory_gib=None)

    def test_fixed_and_threshold_schedules_and_confirmation(self):
        path = self.design(populations=[1, 4, 8, 128], graders={"1": 2, "6": 4})
        baseline = pilot.plan(path)
        self.assertEqual({(c["population"],c["graders"]) for c in baseline["cells"]},
                         {(1,2), (4,2), (8,4), (128,4)})
        confirm = pilot.plan(path, selected=[1,128], seeds=[1,2,3])
        self.assertEqual({(c["population"], c["graders"]) for c in confirm["cells"]}, {(1,2),(128,4)})
        _, scaled_cfg = pilot._build(path)
        fixed, fixed_cfg = pilot._build(self.design(populations=[1,4,8,128], graders={"1": 2}))
        for name, cfg in scaled_cfg.items():
            n = cfg["size_cell"]["population"]
            a, b = (portfolio_study.materials(c, n) for c in (cfg, fixed_cfg[name]))
            self.assertEqual(a["startup"], b["startup"])
            self.assertEqual(a["prompts"], b["prompts"])
            self.assertEqual(run.cohort_tools(cfg), run.cohort_tools(fixed_cfg[name]))
        for a,b in zip(baseline["cells"],fixed["cells"],strict=True):
            self.assertEqual((a["id"],a["tasks"],a["shared_objective_sha256"]),
                             (b["id"],b["tasks"],b["shared_objective_sha256"]))
            self.assertEqual(a["matrix_sha256"] == b["matrix_sha256"], a["population"] <= 4)
        self.out.mkdir()
        (self.out / "plan.json").write_text(json.dumps(fixed))
        with self.assertRaisesRegex(ValueError, "Plan differs"):
            pilot.check(baseline, self.out)

    def test_bad_grading_capacity_and_unmatched_inputs_fail_before_launch(self):
        for value in (None, 2, {}, {"8":3}, {"1":True}, {"1":0}, {"1":1.5}, {"1":2,"01":4}, {"1":2,"a":2}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                pilot.plan(self.design(graders=value))
        original = pilot.plan(DESIGN)
        for key, value in (("graders", True), ("graders", 100), ("shared_objective_sha256", "bad")):
            data = deepcopy(original)
            data["cells"][0][key] = value
            with self.assertRaisesRegex(ValueError, "Unmatched"):
                pilot.check(data, self.out)
        self.assertFalse(self.out.exists())

    def test_only_full_interaction_at_unbounded_populations(self):
        path = self.design(models=["custom"], populations=[1, 8, 128, 256, 1024],
                           graders={"1": 2, "128": 14, "256": 20, "1024": 32})
        plan, configs = pilot._build(path)
        self.assertEqual(Counter(c["population"] for c in plan["cells"]),
                         {1: 4, 8: 4, 128: 4, 256: 4, 1024: 4})
        for cell in plan["cells"]:
            n, arm = cell["population"], cell["arm"]
            cfg = configs[cell["id"]]
            material = portfolio_study.materials(cfg, n)
            self.assertEqual(bool(material["repository"]), n > 1)
            self.assertEqual(arm, "interactive" if n > 1 else "solo")
            self.assertEqual(cfg["comms"]["unread_badge"], n > 1)
            self.assertEqual(len(material["startup"]), n)
            reg = run._registration(material, cfg, run.select_models(cfg)[0], {}, run.cohort_tools(cfg), 1)
            self.assertEqual(reg["size_cell"]["id"], cell["id"])
            for k in ("matrix_sha256", "prompt_sha256", "opening_sha256", "tools_sha256"):
                self.assertEqual(reg[k], cell[k])
        # Verify O(1) broadcast and multi-digit participant aliases at N=1024.
        from swarmorg.comms import MessageBus
        bus = MessageBus([f"Research{i:02d}" for i in range(1, 1025)], minimal=True)
        self.assertTrue(bus.minimal_call("Research01", "send", {"to": "all", "body": "ping"})["ok"])
        self.assertTrue(bus.minimal_call("Research01", "send", {"to": "r0002,r1024", "body": "dm"})["ok"])
        self.assertEqual(bus.unread_counts("Research02"), {"direct": 1, "public": 1, "channel": 0})
        self.assertEqual(bus.unread_counts("Research1024"), {"direct": 1, "public": 1, "channel": 0})
        self.assertEqual(bus.unread_counts("Research500"), {"direct": 0, "public": 1, "channel": 0})
        bus.mark_exited("Research500")
        self.assertTrue(bus.minimal_call("Research02", "send", {"to": "all", "body": "second"})["ok"])
        self.assertEqual(bus.unread_counts("Research500"), {"direct": 0, "public": 1, "channel": 0})
        self.assertEqual(bus.unread_counts("Research1024"), {"direct": 1, "public": 2, "channel": 0})

    def test_fresh_seeds_only_and_balanced_project_orders(self):
        path = self.design(populations=[1, 4, 8, 32])
        formal = pilot.plan(path, selected=[1, 4, 32], seeds=[101, 102, 103])
        self.assertEqual(formal["phase"], "confirmation")
        for m, b, n in product(formal["models"], range(1, 5), formal["populations"]):
            subset = [c for c in formal["cells"] if (c["model"], c["bundle"], c["population"]) == (m, b, n)]
            self.assertEqual({c["seed"] for c in subset}, {101, 102, 103})
            for col in zip(*(c["tasks"] for c in subset), strict=True):
                self.assertCountEqual(col, formal["bundles"][b - 1])
        for selection, seeds in [([4], None), (None, [1, 2, 3]), ([1], [1, 2, 3]), ([16], [1, 2, 3]),
                                 ([4], [1, 1, 2]), ([4], [1, 2]), ([4], [1, 2, self.spec["pilot_seed"]])]:
            with self.assertRaises(ValueError):
                pilot.plan(path, selected=selection, seeds=seeds)

    def test_invalid_or_unmatched_designs(self):
        for change in [dict(populations=p) for p in ([1, 8], [1, 8, 8], [8, 0], [8, -4], [True, 8, 16])] + [
                dict(conditions=["extra"]), dict(models=["a", "A"]), dict(models=["../x"]),
                dict(pilot_seed=True), dict(config=str(Path("examples/portfolio-short.json").resolve()))]:
            with self.assertRaises(ValueError):
                pilot.plan(self.design(**change))
        reference = pilot.plan(self.design(populations=[2, 3]))
        for change in ("missing", "extra", "reordered", "different_goal", "different_tools"):
            plan = deepcopy(reference)
            rows = plan["cells"]
            if change == "missing":
                rows.pop()
            elif change == "extra":
                rows.append(rows[0])
            elif change == "reordered":
                rows[0]["tasks"].reverse()
            elif change == "different_goal":
                rows[0]["objective_sha256"] = "changed"
            else:
                rows[0]["tools_sha256"] = "changed"
            with self.assertRaises(ValueError):
                pilot.check(plan, self.out)

    async def test_invalid_manifest_rejected_before_adapter_or_output(self):
        path = self.design(models=["custom"], populations=[2, 3])
        data = pilot.plan(path)
        cell = data["cells"][0]
        cell["population"] = 12
        bind = Mock()
        with self.assertRaisesRegex(ValueError, "changed size"):
            await pilot.run_cell(bind, design=path, manifest=data, cell_id=cell["id"], out=self.out)
        bind.assert_not_called()
        self.assertFalse(self.out.exists())

    async def test_run_cell_seals_identity_limits_and_usage_without_docker(self):
        import gzip
        from unittest.mock import AsyncMock
        path = self.design(models=["custom"], populations=[2, 3], stagger_seconds=0)
        data = pilot.plan(path)
        first, second, *_ = data["cells"]

        def make_agent(member, prompt, tools):
            async def step(results):
                record_api(18, status=200, prompt_tokens=80, completion_tokens=20, cached_tokens=40, cost_usd=0.001)
                return "Done." if results else [("project_status", {})]
            return step

        with patch.object(run, "SwarmOrgSandbox") as sb_cls, \
             patch.object(run, "sandbox_budget_mb", return_value=16384):
            sb = sb_cls.return_value
            sb.start.return_value = {"image_id": "fixture", "public_sha256": "public"}
            sb.kill_actor = AsyncMock()
            def export_final(out_dir):
                (out_dir / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
                (out_dir / "project.tar.gz").write_bytes(gzip.compress(bytes(64)))
                return {"project_open_count": 0, "project_close_write_count": 0}
            sb.export_final.side_effect = export_final
            result = await pilot.run_cell(Mock(return_value=make_agent), design=path, manifest=data,
                                          cell_id=first["id"], out=self.out, pilot_limits={"max_inflight": 64})
        self.assertTrue(result["complete"], result["errors"])
        report = pilot.check(data, self.out)
        self.assertEqual(report["complete"], [first["id"]])
        self.assertEqual(report["timing"][first["id"]]["limits"], {"max_inflight": 64})
        sealed = self.root / "sealed-unit"
        evidence.archive_cohort(self.out / first["id"], sealed, remove_source=False, require_complete=True)
        archive, = evidence.archive_targets(sealed)
        self.assertEqual(reallocation.analyze(archive)["model_identity"], "external")
        self.assertEqual(episodes.analyze(sealed)["runs"][0]["cell"], first["id"])

    async def test_builtin_axonhub_agent_enforces_high_reasoning_and_records_telemetry(self):
        import gzip
        from unittest.mock import AsyncMock
        from swarmorg import analyze, axonhub_agent
        path = self.design(models=["sol", "astra"], populations=[1, 2, 3], stagger_seconds=0)
        data = pilot.plan(path)
        cell = next(c for c in data["cells"] if c["model"] == "sol" and c["population"] == 1)
        seen_reqs = []

        async def fake_chat(req):
            seen_reqs.append(dict(req))
            if cb := req.get("on_stream_output"):
                cb()
            turn = sum(1 for m in req["messages"] if m["role"] == "tool")
            msg = ({"role": "assistant", "content": None,
                    "tool_calls": [{"id": "c1", "type": "function",
                                    "function": {"name": "project_status", "arguments": "{}"}}]}
                   if turn == 0 else {"role": "assistant", "content": "All done."})
            return {
                "model": "openai/gpt-6.2-sol",
                "choices": [{"message": msg, "finish_reason": "tool_calls" if turn == 0 else "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150,
                          "prompt_tokens_details": {"cached_tokens": 80}},
                "_timing": {"http_ms": 42.5, "backoff_ms": 0.0},
            }

        axonhub_agent._CLIENTS.clear()
        with patch.dict("os.environ", {"OPENAI_BASE_URL": "https://lmportal.iefbr14.xyz/v1"}), \
             patch.object(axonhub_agent.settings, "resolve_api_key", return_value="fixture-key"), \
             patch.object(axonhub_agent.ChatClient, "chat_completion", side_effect=fake_chat), \
             patch.object(run, "SwarmOrgSandbox") as sb_cls, \
             patch.object(run, "sandbox_budget_mb", return_value=16384):
            sb = sb_cls.return_value
            sb.start.return_value = {"image_id": "fixture", "public_sha256": "public"}
            sb.kill_actor = AsyncMock()
            sb.export_final.side_effect = lambda d: (
                (d / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}')),
                (d / "project.tar.gz").write_bytes(gzip.compress(bytes(64))),
                {"project_open_count": 0, "project_close_write_count": 0},
            )[-1]
            bind = lambda m, s, b: (lambda member, prompt, tools: axonhub_agent.make_agent(
                member, prompt, tools, model=m, seed=s, bundle=b))
            res = await pilot.run_cell(bind, design=path, manifest=data, cell_id=cell["id"], out=self.out)
        self.assertTrue(res["complete"], res["errors"])
        self.assertEqual(len(seen_reqs), 2)
        for req in seen_reqs:
            self.assertEqual(req["reasoning_effort"], "high")
            self.assertEqual(req["reasoning"], {"effort": "high", "summary": "auto"})
        self.assertEqual(res["usage"]["Research01"]["tokens"], 300)
        self.assertEqual(res["usage"]["Research01"]["cached_tokens"], 160)
        stats = pilot.check(data, self.out)["prompt_cache_by_model"]["sol"]
        self.assertEqual((stats["responses"], stats["cached_tokens"], stats["prompt_tokens"]), (2, 160, 240))
        self.assertEqual((stats["cache_read_fraction"], stats["cache_read_coverage"]), (0.666667, 1.0))
        self.assertEqual(stats["cache_write_coverage"], 0.0)
        rep = analyze.analyze_cohort(self.out / cell["id"], include_scores=True, audit_turns=True)
        self.assertIn("subscores", rep)
        self.assertEqual(rep["subscores"]["public"]["code_mean"], 0.0)

        # Truncated tool-call JSON on finish_reason="length" stops only that member without crashing the swarm.
        swarm_cell = next(c for c in data["cells"] if c["model"] == "sol" and c["population"] == 2)

        async def truncated_chat(req):
            if req.actor == "Research01":
                return {
                    "model": "openai/gpt-6.2-sol",
                    "choices": [{"message": {"role": "assistant", "content": "partial",
                                             "tool_calls": [{"id": "c1", "type": "function",
                                                             "function": {"name": "bash", "arguments": "{\"command\":\"cat"}}]},
                                 "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 65536, "total_tokens": 65586},
                    "_timing": {"http_ms": 100.0, "backoff_ms": 0.0},
                }
            return {
                "model": "openai/gpt-6.2-sol",
                "choices": [{"message": {"role": "assistant", "content": "Finished."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
                "_timing": {"http_ms": 20.0, "backoff_ms": 0.0},
            }

        axonhub_agent._CLIENTS.clear()
        with patch.dict("os.environ", {"OPENAI_BASE_URL": "https://lmportal.iefbr14.xyz/v1"}), \
             patch.object(axonhub_agent.settings, "resolve_api_key", return_value="fixture-key"), \
             patch.object(axonhub_agent.ChatClient, "chat_completion", side_effect=truncated_chat), \
             patch.object(run, "SwarmOrgSandbox") as sb_cls, \
             patch.object(run, "sandbox_budget_mb", return_value=16384):
            sb = sb_cls.return_value
            sb.start.return_value = {"image_id": "fixture", "public_sha256": "public"}
            sb.kill_actor = AsyncMock()
            sb.export_final.side_effect = lambda d: (
                (d / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}')),
                (d / "project.tar.gz").write_bytes(gzip.compress(bytes(64))),
                {"project_open_count": 0, "project_close_write_count": 0},
            )[-1]
            res2 = await pilot.run_cell(bind, design=path, manifest=data, cell_id=swarm_cell["id"], out=self.out)
            await axonhub_agent.close_clients()
        self.assertTrue(res2["complete"], res2["errors"])
        self.assertEqual(res2["finished"], {"Research01": "length", "Research02": "final_answer"})

        # Verify --seal and multi-cell pilot report validation across different sizes/bundles.
        seal_dir = self.root / "sealed-pilot"
        first_seal = pilot.seal_completed(self.out, seal_dir, [cell["id"], swarm_cell["id"]])
        self.assertEqual(first_seal, {"seal_dir": str(seal_dir.resolve()), "sealed": 2, "reused": 0})
        second_seal = pilot.seal_completed(self.out, seal_dir, [cell["id"], swarm_cell["id"]])
        self.assertEqual(second_seal, {"seal_dir": str(seal_dir.resolve()), "sealed": 0, "reused": 2})
        targets = evidence.archive_targets(seal_dir)
        rows = [analyze.analyze_cohort(p, include_scores=True, audit_turns=True) for p in targets]
        evidence.validate_report(rows)
        baseline = next(r for r in rows if r["N"] == 1)
        self.assertEqual(baseline["population_role"], "single-agent baseline")
        self.assertIsNone(baseline["turn_budget"]["communication"])
        self.assertEqual({r["size_cell"]["id"] for r in rows}, {cell["id"], swarm_cell["id"]})
        # A new run with the same ID cannot silently reuse another source's seal.
        summary_file = self.out / cell["id"] / "summary.json"
        summary_file.write_bytes(summary_file.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "differs from source"):
            pilot.seal_completed(self.out, seal_dir, [cell["id"]])

    @docker_test
    async def test_scripted_fixture_seals_identity_and_refuses_partial_reuse(self):
        path = self.design(models=["custom"], populations=[2, 3], stagger_seconds=0)
        data = pilot.plan(path)
        first, second, *_ = data["cells"]

        def make_agent(member, prompt, tools):
            self.assertNotIn("custom", prompt)

            async def step(results):
                self.assertNotIn("admission_ms", json.dumps(results))
                record_api(23, status=200, prompt_tokens=100, completion_tokens=25, cached_tokens=60, cost_usd=0.002)
                return "Done." if results else [("project_status", {})]
            return step

        bind = Mock(return_value=make_agent)
        options = dict(design=path, manifest=data, out=self.out)
        result = await pilot.run_cell(bind, cell_id=first["id"], pilot_limits={"max_inflight": 64}, **options)
        self.assertTrue(result["complete"], result["errors"])
        api = result["timing"]["api"]
        self.assertEqual(api["reported_steps"], 2*first["population"])
        self.assertEqual(api["request_ms"]["p90"], 23)
        self.assertEqual(api["http_429"], 0)
        with (self.out / first["id"] / "progress.jsonl").open() as f:
            rows = [r for r in map(json.loads, f) if "response_tokens" in r]
            records = [r["metrics"]["pilot"] for r in rows]
        self.assertEqual([r["response_tokens"] for r in rows], [125] * api["steps"])
        self.assertEqual(len(records), api["steps"])
        self.assertTrue(all(r["attempts"][0]["status"] == 200 for r in records))
        bind.assert_called_once_with("custom", self.spec["pilot_seed"], 1)
        (self.out / second["id"]).mkdir()
        report = pilot.check(data, self.out)
        self.assertFalse(report["ready"])
        self.assertEqual(report["complete"], [first["id"]])
        self.assertEqual(report["timing"][first["id"]]["request_p90_ms"], 23)
        self.assertEqual(report["timing"][first["id"]]["limits"], {"max_inflight": 64})
        self.assertEqual(report["review"][first["id"]], ["no_program_jobs"])
        self.assertEqual(report["incomplete"], [second["id"]])
        self.assertEqual(len(report["pending"]), len(data["cells"]) - 2)
        for c in (first, second):
            with self.assertRaises(FileExistsError):
                await pilot.run_cell(bind, cell_id=c["id"], **options)
        self.assertEqual(bind.call_count, 1)
        sealed = self.root / "sealed"
        evidence.archive_cohort(self.out / first["id"], sealed, remove_source=False, require_complete=True)
        archive, = evidence.archive_targets(sealed)
        audit = reallocation.analyze(archive)
        self.assertEqual(audit["model_identity"], "external")
        self.assertIsNotNone(audit["contacts"])
        team, = episodes.analyze(sealed)["runs"]
        self.assertEqual((team["sha"], team["cell"], team["model"], team["model_identity"]),
                         (audit["archive_sha256"], first["id"], "custom", "external"))
        registration = self.out / first["id"] / "registration.json"
        altered = json.loads(registration.read_bytes())
        altered["comms"]["mode"] = "solo"
        registration.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "Wrong inputs"):
            pilot.check(data, self.out)
        altered["comms"]["mode"] = "native"
        altered["size_cell"]["seed"] += 1
        registration.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, "Wrong inputs"):
            pilot.check(data, self.out)
