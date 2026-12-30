"""Offline message ordering, visibility, and pagination regressions."""
import json
import random
import unittest

from swarmorg.comms import MAX_BODY_CHARS, MessageBus, comms_tools
from swarmorg.tasks import TASKS, build_cohort_inputs


class MessageBusTests(unittest.TestCase):
    def test_max_size_broadcasts_are_paged_whole_to_all_31_peers(self):
        actors = [f"Research{i:02}" for i in range(1, 33)]
        bus = MessageBus(actors, minimal=True)
        bodies = {a: (a + '🧪字\n"\\' * MAX_BODY_CHARS)[:MAX_BODY_CHARS] for a in actors}
        for sender, body in bodies.items():
            self.assertFalse(bus.minimal_call(sender, "send", {"to": "all", "body": body + "!"})["ok"])
            self.assertTrue(bus.minimal_call(sender, "send", {"to": "all", "body": body})["ok"])
        self.assertEqual(bus.total_messages, 32)
        for reader in actors:
            received = []
            while len(received) < 31:
                page = bus.minimal_call(reader, "read", {})
                self.assertTrue(page["messages"])
                received.extend((msg["sender"], msg["body"]) for msg in page["messages"])
                self.assertEqual(page["remaining_unread"], 31 - len(received))
            self.assertEqual(received, [(a, bodies[a]) for a in actors if a != reader])
            self.assertFalse(bus.minimal_call(reader, "read", {})["messages"])

    def test_messaging_examples_do_not_single_out_a_peer(self):
        self.assertNotRegex(json.dumps(comms_tools()), r"Research[0-9]+")
        for task in TASKS:
            inputs = build_cohort_inputs(task, 64)
            iface = inputs["startup"]["Research01"]["/workspace/interfaces.txt"]
            self.assertIn("Research01 through Research64", iface)
            self.assertNotRegex(iface.partition("Targets:")[2], r"Research[0-9]+")

    def test_exit_closes_inbox_without_publishing_failed_sends(self):
        a, b, c = "Research01", "Research02", "Research03"
        bus = MessageBus([a, b, c])
        bus.send_message(a, b, "waiting")
        bus.mark_exited(b)
        before = bus.unread_counts(b)
        self.assertEqual(bus.list_channels(a)["exited"], [b])
        failed = bus.send_message(a, "r2", "too late")
        self.assertFalse(failed["ok"])
        self.assertEqual((failed["posted"], failed["ids"], failed["direct_exited"]), (0, [], [b]))
        self.assertEqual(bus.total_messages, 1)
        self.assertFalse(bus.read_messages(b)["ok"])
        self.assertFalse(bus.send_message(b, "all", "late")["ok"])
        sent = bus.send_message(a, "all,#lab,r2,r3", "update")
        self.assertEqual(sent["posted"], 3)
        self.assertNotIn("delivered", sent)
        self.assertEqual(sent["direct_enqueued"], [c])
        self.assertEqual(sent["direct_exited"], [b])
        self.assertEqual(bus.unread_counts(b), before)
        self.assertEqual(bus.unread_counts(c), {"public": 1, "channel": 1, "direct": 1})
        self.assertEqual(bus.read_messages(c, scope="direct")["messages"][0]["recipients"], [c])
        self.assertEqual([r["recipients"] for r in bus.export()["receipts"] if r["op"] == "direct_exited"],
                         [[b], [b]])

    def test_target_aliases_preserve_order_and_single_delivery(self):
        a, b, c = "Research01", "Research02", "Research03"
        bus = MessageBus([a, b, c])
        sent = bus.send_message(b, "r3,#Two,all,#one,R02,#two,r1,Research03,all", "multi")
        self.assertEqual(sent["direct_enqueued"], [a, c])
        self.assertEqual(sent["targets"], ["all", "#two", "#one", f"{a},{b},{c}"])
        self.assertEqual(bus.read_messages(b)["returned"], 0)
        for actor in (a, b, c):
            history = bus.read_messages(actor, scope="direct", unread_only=False)
            self.assertEqual([m["seq"] for m in history["messages"]], [4])
            self.assertEqual(history["messages"][0]["sender"], b)
            self.assertEqual(history["messages"][0]["recipients"], [a, b, c])

    def test_cursor_jump_does_not_consume_older_unread_or_future_messages(self):
        a, b, c = "Research01", "Research02", "Research03"
        bus = MessageBus([a, b, c], max_read_chars=1)  # Always return the first match.
        bus.send_message(a, "all,#Lab,r2,R02,r3", "multi")  # 1 public, 2 topic, 3 direct
        bus.send_message(b, "r2,r1", "own")                 # 4 visible in history once
        bus.send_message(c, "r1", "private")                # 5 invisible to b
        bus.send_message(c, "#lab", "newer")                # 6
        bus.send_message(a, "all", "latest")                # 7

        def page(seq, remaining, **kwargs):
            result = bus.read_messages(b, **kwargs)
            self.assertEqual([m["seq"] for m in result["messages"]], [seq])
            self.assertEqual(result["next_after_seq"], seq)
            self.assertEqual(result["remaining_unread"], remaining)

        page(6, 1, after_seq=3)
        page(4, 2, after_seq=3, unread_only=False)
        page(1, 3)
        page(2, 0, scope="CHANNELS")
        self.assertEqual(bus.list_channels(b)["channels"][0]["unread"], 0)
        self.assertEqual(bus.unread_badge(b), "[messages: 1 unread direct, 1 unread public (1 active #channels)]")
        page(3, 1)
        page(7, 0, after_seq=3)
        self.assertEqual(bus.unread_badge(b), "")
        self.assertEqual(bus.read_messages(b, after_seq=999)["next_after_seq"], 999)
        bus.send_message(c, "#LAB", "fresh")
        page(8, 0)
        self.assertEqual(bus.export()["receipts"][-1]["messages"], [
            {"id": "m000008", "seq": 8, "sender": c, "scope": "channel", "channel": "#lab"}
        ])

    def test_mixed_reads_match_full_history_scan(self):
        rng = random.Random(709)
        actors = [f"Research{i:02d}" for i in range(1, 5)]
        bus = MessageBus(actors, max_read_chars=520)
        seen = {a: set() for a in actors}
        cursor = {a: 0 for a in actors}
        history = []
        for step in range(400):
            if step % 3 == 0:
                target = rng.choice(("all", "#lab", "r2,r4", "all,#other,r1,r3", "r3,#lab"))
                bus.send_message(rng.choice(actors), target, "π" * rng.choice((1, 80, 600)), subject="note")
                history = bus.export()["messages"]
                continue

            reader = rng.choice(actors)
            scope = rng.choice(("all", "all", "direct", "public", "channel", "#lab", "#other", "#absent"))
            unread_only = rng.choice((True, True, False))
            after = rng.choice((0, -1, cursor[reader], rng.randrange(len(history) + 2)))
            limit = rng.choice((-1, 0, 1, 2, 105))
            matches = [
                m for m in history
                if m["seq"] > after
                and scope in ("all", m["scope"], m["channel"])
                and (m["scope"] != "direct" or reader == m["sender"] or reader in m["recipients"])
                and (not unread_only or (m["sender"] != reader and m["seq"] not in seen[reader]))
            ]
            expected, used = [], 0
            for m in matches[:max(1, min(100, limit or 30))]:
                entry = {k: v for k, v in m.items() if v is not None and k not in ("t_unix", "body_truncated")}
                used += len(json.dumps(entry, ensure_ascii=False))
                if expected and used > bus.max_read_chars:
                    break
                expected.append(entry)
                seen[reader].add(m["seq"])
            cursor[reader] = expected[-1]["seq"] if expected else after
            actual = bus.read_messages(reader, scope=scope, unread_only=unread_only, after_seq=after, limit=limit)
            self.assertEqual(actual, {
                "ok": True, "messages": expected, "returned": len(expected),
                "remaining_unread": len(matches) - len(expected), "next_after_seq": cursor[reader],
                "active_channels": sorted({m["channel"] for m in history if m["channel"]}),
            }, f"step {step}: {reader} {scope} {unread_only=} {after=} {limit=}")

    def test_small_pages_do_not_rescan_the_log(self):
        class CountingLog(list):
            visits = 0

            def __getitem__(self, index):
                self.visits += 1
                return super().__getitem__(index)

        bus = MessageBus(["sender", "poll", "cursor", "history"])
        bus._messages = log = CountingLog()
        for _ in range(200):
            bus.send_message("sender", "all", "note")
        for mode in ("poll", "cursor", "history"):
            log.visits = 0
            for seq in range(1, 201):
                after = None if mode == "poll" else seq - 1
                page = bus.read_messages(mode, limit=1, unread_only=mode != "history", after_seq=after)
                self.assertEqual((page["next_after_seq"], page["remaining_unread"]), (seq, 200 - seq))
            self.assertLessEqual(log.visits, 2 * len(log), mode)
        for limit, expected in ((-1, 1), (0, 30), (105, 100)):
            page = bus.read_messages("history", limit=limit, unread_only=False)
            self.assertEqual(page["returned"], expected)

    def test_private_and_dm_scope_aliases_map_to_direct(self):
        bus = MessageBus(["Research01", "Research02"])
        bus.send_message("Research01", "Research02", "hello")
        for alias in ("private", "dm", "dms"):
            page = bus.read_messages("Research02", scope=alias, unread_only=False)
            self.assertTrue(page["ok"])
            self.assertEqual(page["returned"], 1)
            self.assertEqual(page["messages"][0]["body"], "hello")
