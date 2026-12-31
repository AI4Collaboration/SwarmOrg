"""Check the two-tool interface, per-message delivery and matched experimental inputs."""
import asyncio
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock

from swarmorg import portfolio, portfolio_coverage, portfolio_study, run, settings
from swarmorg.comms import MAX_BODY_CHARS, MessageBus, comms_tools, tool_evidence
from swarmorg.evaluation_queue import EvaluationQueue
from swarmorg.tasks import TASKS, build_cohort_inputs


ACTORS = [f"Research{i:02d}" for i in range(1, 5)]
A, B, C, D = ACTORS


class MinimalMessages(unittest.TestCase):
    def setUp(self):
        self.bus = MessageBus(ACTORS, minimal=True)

    def send(self, actor, to, body):
        return self.bus.minimal_call(actor, "send", {"to": to, "body": body})

    def read(self, actor):
        return self.bus.minimal_call(actor, "read", {})

    def test_large_swarm_three_digit_delivery_and_broadcast(self):
        actors = [f"Research{i:02d}" for i in range(1, 129)]
        self.bus = MessageBus(actors, minimal=True)
        self.assertTrue(self.send("Research128", "r01, r99, Research100", "x")["ok"])
        self.assertTrue(self.send("Research01", "all", "y")["ok"])
        for i, actor in enumerate(actors, 1):
            expected = (["x"] if i in (1, 99, 100) else []) + (["y"] if i != 1 else [])
            self.assertEqual([m["body"] for m in self.read(actor)["messages"]], expected)

    def test_concurrent_64_member_mailboxes_page_without_gaps_or_duplicates(self):
        actors = [f"Research{i:02d}" for i in range(1, 65)]
        self.bus = MessageBus(actors, minimal=True, max_read_chars=700)

        def publish(i):
            a = actors[i]
            public = self.send(a, "all", a + "🧪" * 18)
            direct = self.send(a, actors[(i + 1) % len(actors)], a + "密" * 750)
            self.assertTrue(public["ok"] and direct["ok"])

        def consume(a):
            remaining = len(actors)
            actual = []
            while remaining:
                page = self.read(a)
                self.assertTrue(page["messages"])
                actual.extend(zip(page["_message_ids"], page["messages"], strict=True))
                remaining -= len(page["messages"])
                self.assertEqual(page["remaining_unread"], remaining)
            self.assertFalse(self.bus.unread_badge(a))
            self.assertEqual(self.read(a)["messages"], [])
            return actual

        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(publish, range(len(actors))))
            posts = self.bus.export()["messages"]
            for actor, got in zip(actors, pool.map(consume, actors), strict=True):
                expected = [(m["id"], {k: m[k] for k in ("sender", "recipients", "body")})
                            for m in posts if m["sender"] != actor
                            and (m["scope"] == "public" or actor in m["recipients"])]
                self.assertEqual(got, expected)

    def test_addresses_belong_to_one_message_only(self):
        self.assertTrue(self.send(A, "R2, r02, Research03", "first")["ok"])
        self.assertEqual(self.bus.unread_badge(D), "")
        self.assertEqual(self.read(D)["messages"], [])
        self.assertEqual(self.read(A)["messages"], [])
        self.assertEqual(self.read(B)["messages"], [dict(sender=A, recipients=[B, C], body="first")])
        self.assertTrue(self.send(B, "r3,r4", "next")["ok"])
        self.assertTrue(self.send(C, A, "reply")["ok"])
        self.assertTrue(self.send(D, "all", "news")["ok"])
        self.assertEqual(self.bus.unread_badge(C), "[messages: 3 unread]")
        self.assertEqual(self.read(C)["messages"], [
            dict(sender=A, recipients=[B, C], body="first"),
            dict(sender=B, recipients=[C, D], body="next"),
            dict(sender=D, recipients=["all"], body="news"),
        ])
        self.assertEqual(self.read(C)["messages"], [])
        self.assertEqual([m["body"] for m in self.read(A)["messages"]], ["reply", "news"])
        self.assertEqual([m["body"] for m in self.read(D)["messages"]], ["next"])
        self.assertEqual([m["body"] for m in self.read(B)["messages"]], ["news"])
        self.assertEqual(self.bus.export()["channels"], [])
        self.assertEqual([m["seq"] for m in self.bus.export()["messages"]], [1, 2, 3, 4])

    def test_guessed_tools_filters_and_mixed_audiences_fail_without_side_effects(self):
        self.send(A, B, "unread")
        before = self.bus.export()
        for target in ["all,R2", "r2,ALL", "R2,#notes", "#notes", "r2,unknown", "r2,", "", None, [], 3]:
            self.assertFalse(self.send(A, target, "hidden")["ok"])
        for tool, args in [
            ("send_message", dict(to="all", body="bad")), ("read_messages", {}), ("list_channels", {}),
            ("invite", {}), ("create_channel", {}), ("read", {"scope": "all"}), ("read", {"limit": 1}),
            ("send", dict(to=A, body="bad", subject="extra")), ("send", dict(to="all", body="bad", audience=B)),
            ("send", dict(to=A, body="bad", sender=C)), ("send", {"to": A}), ("send", {"to": A, "body": " "}),
        ]:
            self.assertFalse(self.bus.minimal_call(B, tool, args)["ok"])
        self.assertEqual(before, self.bus.export())
        self.assertEqual(self.read(B)["messages"][0]["body"], "unread")

    def test_pages_and_exits_use_only_actual_deliveries(self):
        self.bus.max_read_chars = 1
        for i in range(3):
            self.send(A, C, "unrelated")
            self.send(A, B, str(i))
        for i in range(3):
            page = self.read(B)
            self.assertEqual((page["messages"][0]["body"], page["remaining_unread"]), (str(i), 2-i))
        self.bus.mark_exited(C)
        before = self.bus.unread_counts(C)
        self.assertFalse(self.send(C, "all", "late")["ok"])
        self.assertFalse(self.read(C)["ok"])
        self.assertEqual(self.send(B, "r3,r4", "late")["direct_exited"], [C])
        self.assertEqual(self.read(D)["messages"], [dict(sender=B, recipients=[D], body="late")])
        self.assertFalse(self.send(A, C, "late")["ok"])
        self.assertEqual(before, self.bus.unread_counts(C))
        self.assertEqual(self.bus.total_messages, 7)

    def test_success_requires_a_distinct_open_inbox(self):
        before = self.bus.export()
        for target in (A, "r1,R01", "research1"):
            self.assertFalse(self.send(A, target, "self")["ok"])
        self.assertEqual(self.bus.export(), before)
        self.bus.mark_exited(B)
        failed = self.send(A, "R1, R2", "unreachable")
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["direct_exited"], [B])
        self.assertNotIn("_message_ids", failed)
        sent = self.send(A, "R1, R2, R3, R03", "reachable")
        self.assertEqual(sent, dict(ok=True, direct_exited=[B], _message_ids=["m000001"]))
        self.assertEqual(self.read(C)["messages"], [dict(sender=A, recipients=[C], body="reachable")])
        self.assertEqual(self.read(A)["messages"], [])
        self.bus.mark_exited(C)
        self.assertTrue(self.send(A, "all", "one peer")["ok"])
        self.assertEqual(self.read(D)["messages"], [dict(sender=A, recipients=["all"], body="one peer")])
        self.bus.mark_exited(D)
        before = self.bus.export()
        self.assertFalse(self.send(A, "all", "nobody")["ok"])
        self.assertEqual(self.bus.export(), before)
        self.assertEqual(self.bus.total_messages, 2)
        self.assertEqual([r["op"] for r in before["receipts"] if r["op"].startswith("direct")],
                         ["direct_exited", "direct_exited"])

    def test_invalid_text_never_partially_publishes_or_consumes_a_sequence_number(self):
        self.bus.mark_exited(C)
        before = self.bus.export()
        for target in ("all", "r2,r3"):
            for body in (None, 1, "\ud83d", "one\udc00", " " * MAX_BODY_CHARS + "outside"):
                self.assertFalse(self.send(A, target, body)["ok"])
        self.assertEqual(self.bus.export(), before)
        self.assertFalse(any(self.bus.unread_badge(a) for a in ACTORS))
        text = "好" * (MAX_BODY_CHARS - 1) + "🧪"
        for target in ("all", "r2,r3"):
            failed = self.send(A, target, text + "!")
            self.assertFalse(failed["ok"])
            self.assertIn(str(MAX_BODY_CHARS), failed["error"])
        self.assertEqual(self.bus.export(), before)
        sent = self.send(A, B, text)
        self.assertEqual(sent, dict(ok=True, _message_ids=["m000001"]))
        self.assertEqual(self.bus.export()["receipts"][0]["bytes"], len(text.encode()))
        self.assertEqual(self.read(B)["messages"], [dict(sender=A, recipients=[B], body=text)])

    def test_hidden_traffic_does_not_change_page_boundaries(self):
        length = len(json.dumps(dict(sender=A, recipients=[B], body="sample")))
        self.bus.max_read_chars = 2 * length
        self.send(A, B, "sample")
        for i in range(99):
            self.send(C, D, str(i))
        self.send(A, B, "sample")
        page = self.read(B)
        self.assertEqual(page.pop("_message_ids"), ["m000001", "m000101"])
        self.assertEqual(page, dict(ok=True, messages=[dict(sender=A, recipients=[B], body="sample")] * 2,
                                    remaining_unread=0))
        with self.assertRaisesRegex(ValueError, "message IDs"):
            tool_evidence("read", {"content": json.dumps(page), "_message_ids": ["m000001"]})


class MinimalSettings(unittest.TestCase):
    def test_every_portfolio_example_and_partial_config_default_to_two_message_tools(self):
        for path in Path("examples").glob("portfolio*.json"):
            if path.name == "portfolio-bundles.json":
                continue
            with self.subTest(example=path):
                self.assertTrue(settings.minimal_comms(settings.load_config(path)))
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "override.json"
        self.assertTrue(settings.minimal_comms(settings.load_config(for_portfolio=True)))
        for override, expected in [({}, True), ({"minimal": True}, True), ({"minimal": False}, False)]:
            path.write_text(json.dumps({"comms": override, "max_attempts": 1}))
            cfg = settings.load_config(path, for_portfolio=True)
            self.assertEqual(settings.minimal_comms(cfg), expected)
            cfg["portfolio_tasks"] = list(TASKS[:3])
            tools = run.cohort_tools(cfg)
            self.assertEqual([t["function"]["name"] for t in tools[1:-3]],
                             ["send", "read"] if expected else ["send_message", "read_messages", "list_channels"])

    def test_four_deployments_have_identical_minimal_inputs_for_each_bundle(self):
        cfg = settings.load_config("examples/portfolio-t50-coverage.json")
        original = deepcopy(cfg)
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_bytes())
        models = dict(opus="anthropic/claude-opus-5.6", sonnet="anthropic/claude-sonnet-5.6",
                      astra="openai/gpt-6.3-astra", sol="openai/gpt-6.2-sol")
        rotated, _ = portfolio_coverage.plan_coverage(cfg, list(models), bundles)
        self.assertEqual([b["deployment"] for b in rotated["blocks"]], list(models.values()))
        common = {}
        for alias, model_id in models.items():
            plan, jobs = portfolio_coverage.plan_coverage(cfg, [alias], bundles)
            self.assertTrue(plan["minimal_comms"])
            self.assertEqual((plan["population"], plan["turns"], plan["history_event"]), (8, 50, "off"))
            for c, row in jobs.values():
                material = portfolio_study.materials(c, 8)
                tools = run.cohort_tools(c)
                reg = run._registration(material, c, row["model_cfg"], {}, tools, 1)
                self.assertEqual((reg["catalog_id"], reg["model"], reg["service_tier"]),
                                 (model_id, model_id, "default"))
                self.assertEqual([t["function"]["name"] for t in tools],
                                 ["bash", "send", "read", "submit_evaluation", "project_status", "wait"])
                visible = material["prompts"], material["startup"], tools
                self.assertEqual(common.setdefault(tuple(c["portfolio_tasks"]), visible), visible)
                files = material["startup"][A]
                prompt, = material["prompts"][A]
                self.assertEqual(prompt.splitlines()[:2], [
                    f"You are {A}, one of 8 participants.",
                    "Work together to maximize one score across equally weighted projects.",
                ])
                for other in material["actors"]:
                    self.assertEqual(material["prompts"][other], [prompt.replace(A, other)])
                    self.assertEqual(material["startup"][other], files)
                # Check the shared instructions, leaving the actual task statements unconstrained.
                text = json.dumps([prompt, files["/workspace/task.md"], files["/workspace/environment.txt"], tools])
                self.assertNotRegex(text.lower(), r"\b(channels?|invite|roster|leaders?|roles?|subgroups?|"
                                                  r"assign(?:ment)?s?|speciali[sz]\w*|delegate|workflow|"
                                                  r"send_message|read_messages|list_channels|opus|sonnet|astra|sol)\b")
        self.assertEqual(len(common), 4)
        self.assertEqual(cfg, original)

    def test_optional_portfolio_models_do_not_expand_the_default_roster_or_alias_other_models(self):
        cfg = settings.load_config("examples/portfolio-main.json")
        _, defaults = settings.select_portfolio_models(cfg, None)
        self.assertEqual(defaults, settings.select_models(cfg))
        self.assertEqual(len(defaults), 5)
        for name in ("sonnet", "astra"):
            with self.assertRaises(ValueError):
                settings.select_models(cfg, [name])
            with self.assertRaisesRegex(ValueError, "distinct"):
                settings.select_portfolio_models(cfg, [name, cfg["portfolio_extra_models"][name]["model_id"]])
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "override.json"
        path.write_text('{"portfolio_extra_models":{"astra":{"model_id":"other"}}}')
        with self.assertRaisesRegex(ValueError, "portfolio_extra_models"):
            settings.load_config(path, for_portfolio=True)
        cfg["portfolio_extra_models"]["sol"] = {"model_id": "unrelated"}
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            settings.select_portfolio_models(cfg, ["sol"])

    def test_only_boolean_interface_flag_can_change(self):
        cfg = settings.load_config()
        self.assertFalse(settings.minimal_comms(cfg))
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "cfg.json"
        for override in [False, True]:
            path.write_text(json.dumps({"comms": {"minimal": override}}))
            self.assertEqual(settings.load_config(path)["comms"], dict(cfg["comms"], minimal=override))
        for value in [{"minimal": x} for x in ("true", None, 1, 0, {}, [])] + [
                {"unread_badge": False}, {"mode": "solo"}, {"max_read_chars": 42}, {"members": ACTORS}]:
            path.write_text(json.dumps({"comms": value}))
            with self.assertRaisesRegex(ValueError, "minimal"):
                settings.load_config(path)
        cfg["comms"].update(mode="solo", minimal=True, unread_badge=False)
        cfg["interaction_arm"] = "solo"
        with self.assertRaises(ValueError):
            run.cohort_tools(cfg)

    def test_matching_solo_and_swarm_all_projects_and_coverage(self):
        cfg = settings.load_config("examples/portfolio-main.json")
        bundles = json.loads(Path("examples/portfolio-bundles.json").read_bytes())
        args = dict(bundles=bundles, seed=127, repeats=1)
        on, candidates = portfolio_study.plan_main(cfg, ["sol"], **args)
        cfg["comms"]["minimal"] = False
        off, controls = portfolio_study.plan_main(cfg, ["sol"], **args)
        self.assertTrue(on["minimal_comms"])
        self.assertFalse(off["minimal_comms"])
        self.assertEqual(len(list(portfolio_study.cells(Path("dry"), on, candidates))), 8)
        self.assertEqual(off["max_member_responses"], on["max_member_responses"])
        for lhs, rhs in zip(off["blocks"], on["blocks"], strict=True):
            self.assertEqual(lhs["projects"], rhs["projects"])
            for arm, ident in rhs["ids"].items():
                enabled = arm == "interactive"
                new, row = candidates[ident]
                old, _ = controls[lhs["ids"][arm]]
                self.assertEqual(settings.minimal_comms(new), enabled)
                self.assertEqual(lhs["ids"][arm] != ident, enabled)
                self.assertEqual(lhs["inputs"][arm]["tools_sha256"] != rhs["inputs"][arm]["tools_sha256"], enabled)
                x, y = [portfolio_study.materials(c, row["population"]) for c in (old, new)]
                for key in ("objective", "prompts", "actors", "repository", "initial_project_sha256"):
                    self.assertEqual(x[key], y[key])
                self.assertEqual(y["opening_sha256"] != x["opening_sha256"], enabled)
                tools = [t["function"]["name"] for t in run.cohort_tools(new)]
                self.assertEqual(tools[1:-3], ["send", "read"] if enabled else [])
                for actor in y["actors"]:
                    env = y["startup"][actor]["/workspace/environment.txt"]
                    self.assertNotRegex(env, r"channel|invite|roster|send_message|read_messages")
                    self.assertEqual(x["startup"][actor]["/workspace/task.md"], y["startup"][actor]["/workspace/task.md"])
        with self.assertRaisesRegex(ValueError, "portfolio cell"):
            list(portfolio_study.cells(Path("dry"), dict(on, minimal_comms=False), candidates))
        cfg = settings.load_config("examples/portfolio-t50-async-shell.json")
        preview, jobs = portfolio_coverage.plan_coverage(cfg, ["sol"], bundles)
        self.assertTrue(preview["minimal_comms"] and preview["async_shell"])
        self.assertEqual(len(jobs), 4)
        for c, _ in jobs.values():
            self.assertEqual([t["function"]["name"] for t in run.cohort_tools(c)][1:-3], ["send", "read"])
            self.assertIn("shell_running", str(run.cohort_tools(c)))

    def test_single_problem_tool_schema(self):
        cfg = settings.load_config()
        cfg["comms"]["minimal"] = True
        send, read = comms_tools(minimal=True)
        self.assertEqual(send["parameters"]["required"], ["to", "body"])
        self.assertEqual(read["parameters"]["properties"], {})
        self.assertNotRegex(str([send, read]), r"Research[0-9]+|channel|invite|group|role")
        for task in TASKS:
            x, y = [build_cohort_inputs(task, 8, max_turns=50, command_timeout=30,
                                        minimal_comms=flag) for flag in (False, True)]
            self.assertEqual(x["objective"], y["objective"])
            self.assertEqual(x["prompts"], y["prompts"])
            self.assertNotEqual(x["opening_sha256"], y["opening_sha256"])
            for filename in ("environment.txt", "interfaces.txt"):
                text = y["startup"][A]["/workspace/" + filename]
                self.assertIn("send(to, body)", text)
                self.assertNotRegex(text, "channel|send_message|read_messages")
            self.assertEqual([t["function"]["name"] for t in run.cohort_tools(cfg)], ["bash", "send", "read"])


class MinimalWakeup(unittest.IsolatedAsyncioTestCase):
    async def test_specific_wait_ignores_unrelated_notifications_without_losing_mail(self):
        cfg = settings.load_config("examples/portfolio-main.json")
        cfg["objective"] = portfolio.manifest(list(TASKS[:2]), cfg["portfolio"])
        bus = MessageBus(ACTORS, minimal=True)
        queue = EvaluationQueue(cfg, None, Mock(start=time.monotonic()), bus)
        queue.jobs["j1"] = {"state": "running"}
        async with asyncio.TaskGroup() as tg:
            waits = [tg.create_task(queue._wait(a, 2, "j1")) for a in (B, C)]
            await asyncio.sleep(0)
            bus.minimal_call(A, "send", {"to": "r2", "body": "update"})
            queue.notify_messages()
            queue._notify_result("j2", queue.active)
            self.assertFalse(any(queue.wake[a].is_set() for a in (B, C)))
            queue.jobs["j1"]["state"] = "delivered"
            queue._notify_result("j1", queue.active)
        self.assertEqual([w.result() for w in waits], ["result", "result"])
        self.assertEqual(await queue._wait(B, 2, None), "message")
        self.assertEqual(bus.minimal_call(B, "read", {})["messages"][0]["body"], "update")

    async def test_only_addressed_inboxes_wake_and_get_badges(self):
        cfg = settings.load_config("examples/portfolio-main.json")
        cfg["objective"] = portfolio.manifest(list(TASKS[:2]), cfg["portfolio"])
        bus = MessageBus(ACTORS, minimal=True)
        queue = EvaluationQueue(cfg, None, Mock(start=time.monotonic()), bus)
        async with asyncio.TaskGroup() as tg:
            waits = {a: tg.create_task(queue.dispatch(a, 1, "wait", {"seconds": 2})) for a in (B, C, D)}
            await asyncio.sleep(0)
            bus.minimal_call(A, "send", {"to": "r2,r3", "body": "personal"})
            queue.notify_messages()
            for a in (B, C):
                self.assertEqual((await waits[a])["wake_reason"], "message")
                self.assertEqual(queue.tool_updates(a, {})["notifications"], "[messages: 1 unread]")
                bus.minimal_call(a, "read", {})
                self.assertNotIn("notifications", queue.tool_updates(a, {}))
            self.assertFalse(waits[D].done())
            self.assertNotIn("notifications", queue.tool_updates(D, {}))
            bus.minimal_call(B, "send", {"to": "all", "body": "public"})
            queue.notify_messages()
            self.assertEqual((await waits[D])["wake_reason"], "message")
            self.assertEqual(bus.minimal_call(D, "read", {})["messages"],
                             [dict(sender=B, recipients=["all"], body="public")])
