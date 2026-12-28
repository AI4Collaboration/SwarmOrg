"""Planned mixed-size blocks and public portfolio ownership."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from fractions import Fraction
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from swarmorg import ownership, portfolio_study as study, run, settings
from swarmorg.objectives import OBJECTIVES
from swarmorg.tasks import TASKS


def config():
    return settings.load_config(Path("examples/portfolio-main.json"))


def bundles():
    return json.loads(Path("examples/portfolio-bundles.json").read_bytes())


class Design(unittest.TestCase):
    def test_async_shell_is_optional_and_preserves_the_matched_budget(self):
        base = config()
        plans = []
        for enable in (False, True):
            cfg = deepcopy(base)
            if enable:
                cfg["portfolio"]["async_shell"] = True
            plan, jobs = study.plan_main(cfg, ["sol"], bundles=bundles(), seed=3, repeats=1)
            plans.append(plan)
            for c, row in jobs.values():
                env = study.materials(c, row["population"])
                self.assertEqual(env["objective"]["settings"].get("async_shell", False), enable)
                self.assertEqual(c["sandbox"], base["sandbox"])
                self.assertEqual((c["command_timeout_seconds"], c["response_bash_seconds"]), (30, 45))
                self.assertEqual(c["portfolio"]["workers"], 2)
                bash = run.cohort_tools(c)[0]["function"]
                self.assertEqual("shell_running" in bash["description"], enable)
                for actor in env["actors"]:
                    self.assertEqual("shell_result" in env["startup"][actor]["/workspace/environment.txt"], enable)
        off, on = plans
        for key in ("max_member_responses", "turns", "bundles", "populations", "response_bash_seconds"):
            self.assertEqual(on[key], off[key])
        for x, y in zip(off["blocks"], on["blocks"], strict=True):
            self.assertEqual(x["projects"], y["projects"])
            for arm in x["ids"]:
                self.assertNotEqual(x["ids"][arm], y["ids"][arm])
                self.assertEqual(x["inputs"][arm]["prompt_sha256"], y["inputs"][arm]["prompt_sha256"])
                self.assertNotEqual(x["inputs"][arm]["tools_sha256"], y["inputs"][arm]["tools_sha256"])
        self.assertNotIn("shell_running", run.cohort_tools(dict(base, portfolio_tasks=bundles()[0]))[0]["function"]["description"])

    def test_balanced_solo_swarm_pairs(self):
        cfg = config()
        original = deepcopy(cfg)
        plan, jobs = study.plan_main(cfg, ["sol", "terra"], bundles=bundles(), seed=7281)
        self.assertEqual(cfg, original)
        self.assertEqual(plan, study.plan_main(cfg, ["sol", "terra"], bundles=bundles(), seed=7281)[0])
        self.assertEqual(len(jobs), 48)
        self.assertEqual(plan["max_member_responses"], 10800)
        self.assertEqual(plan["populations"], dict(solo=1, interactive=8))
        self.assertTrue(plan["minimal_comms"])
        self.assertEqual(plan["portfolio"]["dev_case_workers"], 2)
        self.assertEqual(plan["portfolio"]["stagger_seconds"], 25)
        self.assertTrue(plan["portfolio"]["separate_local_checks"])
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "dry"
        self.assertEqual(len(study.preflight(root, plan, jobs)[0]), 24)
        cells = list(study.cells(root, plan, jobs))
        self.assertEqual(len(set(folder for _, _, folder in cells)), 48)
        self.assertFalse(root.exists())
        for model in plan["models"]:
            blocks = [b for b in plan["blocks"] if b["model"] == model]
            for rep in (1, 2, 3):
                group = [b for b in blocks if b["repeat"] == rep]
                self.assertEqual(Counter(t for b in group for t in b["projects"]), Counter(TASKS))
                for col in zip(*(b["order"] for b in group)):
                    self.assertEqual(Counter(col), {"solo": 2, "interactive": 2})
            for i in range(1, 5):
                for col in zip(*(b["projects"] for b in blocks if b["bundle"] == i)):
                    self.assertEqual(set(col), set(bundles()[i-1]))
        for b in plan["blocks"]:
            self.assertEqual(set(b["inputs"]), {"solo", "interactive"})
            objective = None
            for a, ident in b["ids"].items():
                c, row = jobs[ident]
                n = row["population"]
                self.assertEqual(n, study.MAIN_SIZES[a])
                inp = study.materials(c, n)
                objective = objective or inp["objective"]
                self.assertEqual(objective, inp["objective"])
                self.assertEqual(list(objective["projects"]), b["projects"])
                self.assertFalse(objective["settings"]["freeze_on_acceptance"])
                self.assertEqual(len(inp["actors"]), n)
                prompt = inp["prompts"]["Research01"][0]
                self.assertIn("50 turns", prompt)
                self.assertIn("one score", prompt)
                self.assertIn("maximize one score", prompt.lower())
                self.assertIn("equally weighted", prompt)
                files = inp["startup"]["Research01"]
                rows = [line.split(" | ") for line in prompt.splitlines() if line.startswith(tuple(TASKS))]
                self.assertEqual([r[0] for r in rows], b["projects"])
                for task, title, metric, target, path in rows:
                    spec = OBJECTIVES[task]
                    project = objective["projects"][task]
                    name = spec.metric if project["metric"] in ("exact", "dev_score") else project["metric"]
                    unit = f" (scaled to {project['reference_cases']} cases)" if project["reference_cases"] else ""
                    self.assertEqual((title, metric, path), (spec.title, f"{spec.direction} {name}{unit}", project["path"]))
                    exact = project["target"]
                    self.assertEqual(target, f"≈{float(Fraction(exact)):.12g}" if "/" in exact else exact)
                    self.assertIn(exact, files["/workspace/task.md"])
                    self.assertNotIn(files[f"/workspace/{task}.md"], prompt)
                self.assertIn("project_status(task=ID)", prompt)
                self.assertIn("submit_evaluation(task=ID)", prompt)
                self.assertNotIn(files["/workspace/task.md"], prompt)
                self.assertNotIn(files["/workspace/environment.txt"], prompt)
                self.assertIn("two at a time", files["/workspace/environment.txt"])
                self.assertIn("run separately", files["/workspace/environment.txt"])
                self.assertIn("still improve after all projects are accepted", prompt)
                self.assertNotRegex(prompt.lower(), "speciali[sz]|roles?|leaders?|divide|workflow|assign")
                self.assertEqual("Work together" in prompt, n == 8)
                self.assertEqual("only participant" in prompt, n == 1)
                self.assertEqual(bool(inp["repository"]), a == "interactive")
                tools = [t["function"]["name"] for t in run.cohort_tools(c)]
                self.assertEqual(tools[1:-3], ["send", "read"] if a == "interactive" else [])
                self.assertNotRegex(files["/workspace/environment.txt"], r"#channel|list_channels|send_message")
                self.assertEqual("send(to, body)" in files["/workspace/environment.txt"], a == "interactive")
                self.assertEqual(tools[-3:], ["submit_evaluation", "project_status", "wait"])
                queue = run.cohort_tools(c)[-3:]
                for tool in queue[:2]:
                    self.assertEqual(tool["function"]["parameters"]["properties"]["task"]["enum"], b["projects"])
                self.assertEqual("message" in queue[-1]["function"]["description"], a == "interactive")

    def test_cli_preview_does_not_write_or_start_collection(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "study"
        args = ["portfolio-study", "--config", "examples/portfolio-main.json", "--models", "sol",
                "--seed", "1", "--repeats", "1", "--out", str(root), "--bundles",
                "examples/portfolio-bundles.json", "--max-blocks", "1", "--populations", "1", "8"]
        output = StringIO()
        with patch("swarmorg.portfolio_study.execute") as execute:
            with patch("sys.argv", args), redirect_stdout(output):
                study.main()
            preview = json.loads(output.getvalue())
            self.assertEqual((preview["pending"], preview["scheduled"]), (8, 2))
            for wrong in (args[:-1], args + ["--execute"], args + ["--execute", "--analyze"]):
                with patch("sys.argv", wrong), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    study.main()
            execute.assert_not_called()
        self.assertFalse(root.exists())

    def test_changed_design_and_solo_scope(self):
        args = dict(bundles=bundles(), seed=1, repeats=1)
        cfg = config()
        plan, jobs = study.plan_main(cfg, ["sol"], **args)
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "dry"
        for key, value in (("max_turns_per_agent", 60), ("response_bash_seconds", 46),
                           ("portfolio_main", dict(study.MAIN_SIZES, interactive=16)),
                           ("portfolio", dict(cfg["portfolio"], freeze_on_acceptance=True)),
                           ("portfolio", dict(cfg["portfolio"], dev_case_workers=1)),
                           ("portfolio", dict(cfg["portfolio"], separate_local_checks=False))):
            with self.assertRaises(ValueError):
                study.plan_main(dict(cfg, **{key: value}), ["sol"], **args)
        with self.assertRaises(ValueError):
            study.plan_main(cfg, ["sol"], bundles=[bundles()[0]] * 4, seed=1)
        with self.assertRaises(ValueError):
            study.plan_main(cfg, ["sol", "sol"], **args)
        with self.assertRaises(ValueError):
            study.preflight(root, dict(plan, blocks=plan["blocks"][1:]), jobs)
        changed = deepcopy(plan)
        changed["blocks"][0]["order"][1] = changed["blocks"][0]["order"][0]
        with self.assertRaises(ValueError):
            study.preflight(root, changed, jobs)
        b = plan["blocks"][0]
        solo, row = jobs[b["ids"]["solo"]]
        with self.assertRaises(ValueError):
            study.materials(solo, 8)
        with self.assertRaises(ValueError):
            study.materials(jobs[b["ids"]["interactive"]][0], 1)
        with self.assertRaises(ValueError):
            run._prepare([dict(row, task=b["projects"][0])], solo, root)
        with self.assertRaises(ValueError):
            run.build_suite_plan(cfg=settings.load_config(), models=[row["model_cfg"]], populations=[1])
        todo, _ = study.preflight(root, plan, jobs)
        self.assertEqual(len(list(study.pending_blocks(todo, root, 1))[0]), 2)
        root.mkdir()
        (root / "plan.json").write_text(json.dumps(plan))
        (root / "PAUSE").touch()
        self.assertEqual(list(study.pending_blocks(study.preflight(root, plan, jobs)[0], root)), [])


class Allocation(unittest.TestCase):
    def test_paired_deltas_never_impute_solo_specialization(self):
        rows = {a: dict(metrics=dict(public_score=i, work_excess=None if a == "solo" else i * .1))
                for i, a in enumerate(["solo", "interactive"])}
        diff = study.contrasts(rows)
        self.assertEqual(diff["interactive_minus_solo"]["public_score"], 1)
        self.assertIsNone(diff["interactive_minus_solo"]["work_excess"])
        self.assertEqual(set(diff), {"interactive_minus_solo"})
        with self.assertRaises(ValueError):
            study.contrasts(dict(rows, extra=rows["interactive"]))

    def test_unattributed_and_ambiguous_work(self):
        messages = []
        for cmd in ("cat alpha.md", "cat > work.py <<'PY'\nprint('alpha')\nPY", "python work.py",
                    "python bad.py beta", "echo alpha beta > out", "python x.py alphabeta"):
            messages.extend([dict(role="assistant", content="beta", tool_calls=[dict(id="c", function=dict(
                name="bash", arguments=json.dumps(dict(command=cmd))))]),
                dict(role="tool", tool_call_id="c", content=json.dumps(dict(exit_code=int("bad" in cmd))))])
        self.assertEqual(ownership.work_turns(messages, ["alpha", "beta"]),
                         {2: ["alpha"], 3: ["alpha"], 5: ["alpha", "beta"], 6: []})
        cat_msgs = []
        for cmd in ("g++ -O2 /workspace/r01_ahc004.cpp -o /tmp/sol",
                    "python3 /opt/swarmorg/benchmarks/adrs/txn_scheduling/txn_simulator.py",
                    "python3 /workspace/solve_capset.py"):
            cat_msgs.extend([dict(role="assistant", content="", tool_calls=[dict(id="c", function=dict(
                name="bash", arguments=json.dumps(dict(command=cmd))))]),
                dict(role="tool", tool_call_id="c", content=json.dumps(dict(exit_code=0)))])
        self.assertEqual(ownership.work_turns(cat_msgs, ["adrs-txn-scheduling", "ale-ahc004", "open-cap-set"]),
                         {1: ["ale-ahc004"], 2: ["adrs-txn-scheduling"], 3: ["open-cap-set"]})

    def test_no_forced_owner_and_no_tie_inflation(self):
        def job(i, actor, t, p, value, **kw):
            return dict(job_id=f"j{i}", actor=actor, turn=t, elapsed_ms=i, project=p, public_quality=value, **kw)
        changes = [job(1, "a", 25, "x", "1"), job(2, "b", 26, "x", "2"),
                   job(3, "c", 28, "x", "2", replaced_tie=True)]
        jobs = changes + [dict(actor="b", turn=24, project="x"), job(4, "a", 40, "x", "1")]
        result = ownership.measure(dict(objective=dict(projects=["x", "y"]), candidates=jobs,
                                        best_so_far=changes), ["a", "b", "c"], 50)
        x = result["projects"]["x"]
        self.assertIsNone(result["work"])
        self.assertEqual(x["initial"]["actor"], "a")
        self.assertEqual(x["repeat_submitters"], ["a"])
        self.assertEqual(x["members"]["b"]["strict_gains"], 1)
        self.assertEqual(x["members"]["b"]["valid"], 1)
        self.assertEqual(x["members"]["c"]["strict_gains"], 0)
        self.assertEqual(x["selected"]["actor"], "c")
        self.assertIsNone(result["projects"]["y"]["selected"])
        self.assertIsNone(result["submission_continuity"]["excess"])

    def test_persistence_and_null(self):
        actors = ["a", "b", "c"]
        work = {a: {t: [a] for t in (1, 2, 25, 26, 27, 28)} for a in actors}
        jobs = [dict(actor=a, project=a, turn=t, public_quality="1") for a in actors for t in (25, 26)]
        p = dict(objective=dict(projects=actors), candidates=jobs, best_so_far=[])
        result = ownership.measure(p, actors, 50, work)
        for key in ("work", "submission_continuity"):
            self.assertAlmostEqual(result[key]["excess"], 2/3)
        self.assertEqual(result["work"]["persistent_by_project"], {a: [a] for a in actors})
        for a in actors:
            work[a] = dict.fromkeys(work[a], ["a"])
        for j in jobs:
            j["project"] = "a"
        result = ownership.measure(p, actors, 50, work)
        self.assertEqual(result["work"]["excess"], 0)
        self.assertEqual(result["submission_continuity"]["excess"], 0)
        self.assertFalse(any(result["work"]["persistent_by_project"].values()))
        # Early-exiting cohorts (e.g. median 8 turns vs 50 cap) still yield realized specialization.
        early_work = {a: {t: [a] for t in (1, 2, 5, 6)} for a in actors}
        early_jobs = [dict(actor=a, project=a, turn=t, public_quality="1") for a in actors for t in (2, 6)]
        early_res = ownership.measure(dict(objective=dict(projects=actors), candidates=early_jobs, best_so_far=[]),
                                      actors, 50, early_work, turns={a: 8 for a in actors})
        self.assertIsNone(early_res["work"]["excess"])
        self.assertAlmostEqual(early_res["realized_work"]["excess"], 2/3)
        self.assertAlmostEqual(early_res["realized_submission_continuity"]["excess"], 2/3)


from tests._docker import docker_test


@docker_test
class SoloDocker(unittest.IsolatedAsyncioTestCase):
    async def test_archive_and_resume_with_mock_provider(self):
        cfg = config()
        cfg.update(models={"fixture": {"model_id": "fixture"}}, api_base="https://example.invalid/v1")
        plan, jobs = study.plan_main(cfg, ["fixture"], bundles=bundles(), seed=4, repeats=1)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "plan.json").write_text(json.dumps(plan))
        b, arm, dest = next((b, a, d) for b, a, d in study.cells(root, plan, jobs) if a == "solo" and b["bundle"] == 1)
        c, row = jobs[b["ids"][arm]]

        async def respond(req):
            self.assertEqual(req["service_tier"], "default")
            steps = [("bash", {"command": """echo '{"vectors":["00000000"]}' > /workspace/open-cap-set.json"""}),
                     ("submit_evaluation", {"task": "open-cap-set", "replace_if_tied_with": ""}),
                     ("wait", {"job_id": "j1", "seconds": 10})]
            n = sum(x["role"] == "assistant" for x in req["messages"])
            if n == 1:
                self.assertEqual(json.loads(req["messages"][-1]["content"])["exit_code"], 0)
            elif n > 1:
                self.assertTrue(json.loads(req["messages"][-1]["content"])["ok"])
            msg = {"role": "assistant", "content": "Done."}
            if n < len(steps):
                name, args = steps[n]
                msg["tool_calls"] = [{"id": f"t{n}", "function": {"name": name, "arguments": json.dumps(args)}}]
            return {"model": "fixture", "usage": {"total_tokens": 10},
                    "choices": [{"message": msg, "finish_reason": "tool_calls" if n < len(steps) else "stop"}]}

        path = root / row["cohort_id"]
        await run.run_cohort(task_id="portfolio", population=1, model_cfg=row["model_cfg"], cfg=c,
                             api_key="unused", client=Mock(chat_completion=respond), out_dir=path)
        summary = json.loads((path / "summary.json").read_bytes())
        self.assertTrue(summary["complete"], summary)
        run.archive_cohort(path, dest / "fixture" / "n1", require_complete=True)
        report = study.verify(dest, b, arm, c)
        self.assertEqual(report["interaction_arm"], "solo")
        self.assertIsNone(report["ownership"]["work"]["excess"])
        self.assertEqual(report["ownership"]["projects"]["open-cap-set"]["selected"]["job_id"], "j1")
        todo, used = study.preflight(root, plan, jobs)
        self.assertEqual(sum(map(len, todo.values())), 7)
        self.assertEqual(used, 40)
        reviewed = study.review(root, plan, jobs)
        self.assertTrue(all(r["contrasts"] is None for r in reviewed["blocks"]))
        current, = [r for r in reviewed["blocks"] if r["arms"]]
        self.assertEqual(current["arms"]["solo"]["metrics"]["covered"], 1)
        self.assertEqual(set(current["missing"]), {"interactive"})
