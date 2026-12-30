"""Regression tests on synthetic observations only. No rollout, candidate execution or API call."""
from dataclasses import asdict, replace
from hashlib import sha256
from itertools import permutations
from statistics import mean
import unittest

from swarmorg import dynamics as dy, relay, semantic, semantic_analysis as sa, script_context as sc
from swarmorg.episodes import Work


def event(actor, t, tag, *, alt=None, source="local", **kw):
    return dict(source=source, sha="archive", event=asdict(Work(actor, t, t, t, t, (), **kw)),
                A=(tag, "-"), B=(alt or tag, "-"))


def make(phases, n=3):
    return [event(str(i), block*3*n+j*3+i+1, tag)
            for block, phase in enumerate(phases) for j in range(n) for i, tag in enumerate(phase)]


class ContextTests(unittest.TestCase):
    script = "cat > /workspace/a.py <<'PY'\nfor x in values:\n print(compare(x))\nPY"

    def test_isolation_and_no_future(self):
        def entry(t, cmd):
            return [(t, t, cmd, True)]
        calls = {("a", 4): entry(4, "python a.py"), ("a", 2): entry(2, self.script),
                 ("b", 3): entry(3, "python a.py"), ("a", 1): entry(1, "python a.py")}
        result = sc.histories(calls)
        self.assertIsNone(result["a", 1, 0][0][1])
        self.assertIsNone(result["b", 3, 0][0][1])
        self.assertIn("compare", sc.facts(result["a", 4, 0][0][1].text))

    def test_definition_order_and_append(self):
        state = {}
        before, after = sc.observe(state, "python a.py\n"+self.script+"\npython3 ./a.py", True)
        self.assertIsNone(before[1])
        self.assertFalse(after[1].ancestor)
        sc.observe(state, "cat <<'PY' >>a.py\nprint(test(x))\nPY", True)
        rec = sc.observe(state, "VAR=1 python a.py", True)[0][1]
        self.assertTrue(rec.ancestor)
        self.assertIn("test", rec.text)
        self.assertIn("compare", rec.text)

    def test_edits_are_ancestors_not_verified_bytes(self):
        state = {}
        sc.observe(state, self.script, True)
        sc.observe(state, "cp a.py b.py", True)
        cmd = ("python - <<'PY'\np='b.py'\ns=open(p).read()\ns=s[:5]+'new_text'\n"
               "open(p,'w').write(s)\nPY\npython b.py")
        self.assertTrue(sc.observe(state, cmd, True)[0][1].ancestor)
        self.assertFalse(state["/workspace/a.py"].ancestor)
        sc.observe(state, "cp /var/tmp/exports/project/x.py b.py", True)
        self.assertIsNone(sc.observe(state, "python b.py", True)[0][1])

    def test_no_execution_or_literal_leak(self):
        state = {}
        code = "raise Exception('hidden name')\nprint('Research02 score=3', test(z))"
        summary = sc.facts(code)
        self.assertIn("test", summary)
        self.assertNotIn("Research", summary)
        self.assertNotIn("hidden", summary)
        sc.observe(state, "cat > x.py <<'PY'\n"+code+"\nPY", False)
        self.assertTrue(state["/workspace/x.py"].ancestor)
        self.assertFalse(sc.observe(state, "echo 'python x.py'", True))
        sc.observe(state, "rm x.py", True)
        self.assertIsNone(sc.observe(state, "python x.py", True)[0][1])
        self.assertIsNone(sc.path_of("../../etc/example.py", "/workspace"))

    def test_control_does_not_enter_measurement(self):
        rows = make(["OBV"]*4)+[event("0", 1, "R", source="control")]
        self.assertEqual(len(sa.samples(rows, extras=True)), 36)
        self.assertEqual(sa.agreement_report(rows)["control"]["n"], 1)


class ForecastTests(unittest.TestCase):
    def test_centered_probabilities(self):
        window = {"a": [("B", "V")], "b": [("B",)], "c": [("R",)]}
        out = dy.profiles(window, list(window))
        self.assertAlmostEqual(out["a"]["preference"]["V"], (0.5-1/6)/5)
        for v in out.values():
            self.assertAlmostEqual(sum(v["probability"].values()), 1)
            self.assertAlmostEqual(sum(v["preference"].values()), 0)
        self.assertRaises(ValueError, dy.counts, [("U",)])

    def test_matches_all_brier_permutations(self):
        left = {"a": [("B",)]*5, "b": [("E",)]*2, "c": [("R",)]}
        right = {"a": [("B",), ("V",)], "b": [("B",)]*10, "c": [("R",)]}
        ids = list(left)
        q = dy.directed(left, right, ids)
        p = dy.profiles(left, ids)
        def loss(i, j):
            return mean(50*sum((prob-(k == tags[0]))**2 for k, prob in p[i]["probability"].items())
                        for tags in right[j])
        values = [mean(loss(i, j) for i,j in zip(ids, perm)) for perm in permutations(ids)]
        self.assertAlmostEqual(q["gain"], mean(values)-values[0])

    def test_stable_rotation_and_synchronized_change(self):
        stable = dy.dynamics(sa.samples(make(["OBV"]*4)), 36)
        self.assertGreater(stable["remote"]["gain"], 0)
        self.assertAlmostEqual(stable["delta"], 0)
        rotation = dy.dynamics(sa.samples(make(["OBV", "OBV", "VOB", "VOB"])), 36)
        self.assertLess(rotation["remote"]["gain"], 0)
        self.assertGreater(rotation["delta"], 0)
        same = dy.dynamics(sa.samples(make(["OOO", "BBB", "VVV", "RRR"])), 36)
        self.assertAlmostEqual(same["recent"]["gain"], 0)
        self.assertAlmostEqual(same["remote"]["gain"], 0)

    def test_no_intersection_is_missing(self):
        rows = make(["OBV"]*4)
        rows = [r for r in rows if r["event"]["actor"] != "0" or r["event"]["start"] > 9]
        out = dy.dynamics(sa.samples(rows), 36)
        self.assertIsNone(out["delta"])
        self.assertIsNone(out["recent"])
        self.assertEqual(len(out["actors"]), 2)

    def test_forecast_panels_cross_and_q2_not_required(self):
        rows = make(["OBV"]*4)
        for r in rows:
            r["B"] = (dict(O="B", B="V", V="O")[r["A"][0]], "-")
        rows = [r for r in rows if not 10 <= r["event"]["start"] <= 18]
        out = dy.dynamics(sa.samples(rows), 36)
        self.assertLess(out["recent"]["gain"], 0)
        self.assertFalse(out["four"])
        self.assertIsNone(out["lags"]["q34"])
        self.assertRaises(ValueError, dy.forecast, [[], []], [], 2, 1)

    def test_cutoff_excludes_ongoing_and_future(self):
        hist = sa.samples(make(["OBV"]*4))
        before = dy.past(hist, 10)
        overlap = tuple(replace(v, start=8, end=10, tags=("R",)) for v in hist[0])
        self.assertEqual(before, dy.past(hist[:9]+[overlap], 10))
        self.assertEqual(before, dy.past(hist, 19, limit=3))
        self.assertFalse(relay.prefer_at(hist, 9, total=36, mode="previous"))
        self.assertEqual(relay.prefer_at(hist, 10, total=36, mode="previous"), before)

    def test_study_single_swarm_missing_and_duplicate_archives(self):
        key = dict(roster=[dict(sha="archive", responses=36)])
        rows = make(["OBV"]*4)
        self.assertEqual(len(dy.study(key, rows)["runs"]), 1)
        key["roster"].append(dict(key["roster"][0], sha="other"))
        self.assertRaises(ValueError, dy.study, key, rows)
        rows += [dict(r, sha="other") for r in rows]
        self.assertEqual(len(dy.study(key, rows)["runs"]), 2)
        key["roster"][1]["sha"] = "archive"
        self.assertRaises(ValueError, dy.study, key, rows)


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.body = " ".join(f"feature{i}" for i in range(100))
        h = sha256(self.body.encode()).hexdigest()
        other = sha256((self.body+"+").encode()).hexdigest()
        self.edge = relay.Transfer("0", "1", h, other, 4, 9, 13, "edited_code", True)
        self.a, self.b = event("0", 10, "O"), event("1", 17, "B")

    def check(self, e):
        return e.verify(self.a, self.b, source_text=self.body, target_text=self.body+"+", copied=True)

    def test_provenance_and_temporal_order(self):
        self.assertTrue(self.check(self.edge))
        self.assertFalse(self.check(replace(self.edge, success=False)))
        self.assertFalse(self.check(replace(self.edge, kind="unchanged")))
        for variant in [dict(open_seq=4), dict(reader="0"), dict(writer="x"), dict(version="wrong")]:
            self.assertRaises(ValueError, self.check, replace(self.edge, **variant))
        self.b["sha"] = "another"
        self.assertRaises(ValueError, self.check, self.edge)

    def test_endpoint_excludes_ambiguous_labels_and_future(self):
        hist = sa.samples(make(["OBV"]*4))
        def score(h):
            return relay.score(h, self.edge, self.a, self.b, total=36, supported=semantic.FUNCTIONS)
        self.assertEqual(score(hist), score(hist[:12]))
        self.assertEqual(score(hist)["both"], 1)
        self.b["B"] = ("R", "-")
        self.assertIsNone(score(hist))

    def test_no_counting_same_version_twice(self):
        self.assertRaises(ValueError, relay.unique_transfers, [("arc", self.edge)]*2)
        self.assertEqual(relay.unique_transfers([("arc", self.edge), ("arc2", self.edge)]), 2)

    def test_retest_requires_same_bytes_and_success(self):
        cmd = "python /opt/swarmorg/benchmarks/eval_worker.py --task name --solution a --split dev"
        copy = (4, 0, "cp x a", True, True)
        def check(rows):
            return relay.checked_copy(rows, "a", "name", origin="x")
        self.assertEqual(check([(4, 0, "cp x a; "+cmd, True, True)]), 4)
        self.assertEqual(check([copy,(7, 0, cmd, True, False)]), 7)
        self.assertIsNone(check([copy,(6, 0, "write", True, True),(7, 0, cmd, True, False)]))
        self.assertIsNone(check([copy,(7, 1, cmd, True, False)]))
        self.assertIsNone(check([copy,(7, 0, cmd+"; edit a", True, False)]))

    def test_enrich_handles_multiple_project_only_commands_in_one_turn(self):
        import gzip
        import json
        from pathlib import Path
        import tempfile
        from swarmorg import evidence
        from swarmorg.progress import JOURNAL, PROTOCOL
        from swarmorg.timeline import CLOCK, TIMELINE

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "cohort"
            (src / "transcripts").mkdir(parents=True)
            reg = {
                "schema": PROTOCOL, "clock": CLOCK, "task": "open-cap-set",
                "population": 1, "model_alias": "fixture", "catalog_id": "fixture", "model": "fixture",
                "max_turns_per_agent": 2,
            }
            (src / "registration.json").write_text(json.dumps(reg))
            timeline_rows = [
                {"seq": 1, "elapsed_ns": 1000, "turn": 1, "actor": "Research01", "event": "response"},
                {"seq": 2, "elapsed_ns": 2000, "turn": 1, "actor": "Research01", "event": "tool_start", "tool": "bash", "call_id": "c1"},
                {"seq": 3, "elapsed_ns": 3000, "turn": 1, "actor": "Research01", "event": "tool_end", "call_id": "c1", "start_seq": 2},
                {"seq": 4, "elapsed_ns": 4000, "turn": 1, "actor": "Research01", "event": "tool_start", "tool": "bash", "call_id": "c2"},
                {"seq": 5, "elapsed_ns": 5000, "turn": 1, "actor": "Research01", "event": "tool_end", "call_id": "c2", "start_seq": 4},
                {"seq": 6, "elapsed_ns": 6000, "turn": 1, "actor": "Research01", "event": "exit", "reason": "final_answer", "messages_at_exit": 0},
            ]
            tr = [
                {"role": "user", "content": "start"},
                {"role": "assistant", "_clock": {"seq": 1, "elapsed_ns": 1000, "turn": 1}, "tool_calls": [
                    {"id": "c1", "function": {"name": "bash", "arguments": json.dumps({"command": "ls /var/tmp/exports/project"})}},
                    {"id": "c2", "function": {"name": "bash", "arguments": json.dumps({"command": "cat /var/tmp/exports/project/readme.txt"})}},
                ]},
                {"role": "tool", "tool_call_id": "c1", "_clock": {"seq": 3, "elapsed_ns": 3000, "turn": 1},
                 "content": json.dumps({"exit_code": 0, "turn": "1/2"})},
                {"role": "tool", "tool_call_id": "c2", "_clock": {"seq": 5, "elapsed_ns": 5000, "turn": 1},
                 "content": json.dumps({"exit_code": 0, "turn": "1/2"})},
            ]
            (src / TIMELINE).write_text("\n".join(json.dumps(r) for r in timeline_rows) + "\n")
            (src / "transcripts/Research01.json.gz").write_bytes(gzip.compress(json.dumps(tr).encode()))
            (src / JOURNAL).write_text(
                json.dumps({"schema": PROTOCOL, "task": "open-cap-set", "elapsed_ms": 0}) + "\n"
                + json.dumps({"actor": "Research01", "turn": 1, "response_tokens": 10, "elapsed_ms": 1}) + "\n"
            )
            (src / "comms.json.gz").write_bytes(gzip.compress(b'{"messages":[],"receipts":[]}'))
            (src / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (src / "project.tar.gz").write_bytes(gzip.compress(bytes(32)))
            (src / "summary.json").write_text(json.dumps({
                "complete": True, "reason": "all_finished", "population": 1,
                "served_models": {"fixture": 1}, "finished": {"Research01": "final_answer"},
                "timeline_events": 6, "exit_details": {"Research01": {"seq": 6, "elapsed_ns": 6000, "turn": 1, "reason": "final_answer", "messages_at_exit": 0}},
                "final": {"project_open_count": 0}, "usage": {"Research01": {"responses": 1, "tokens": 10}},
            }))
            sealed = root / "sealed"
            man = evidence.archive_cohort(src, sealed, remove_source=False)
            items = list(sc.enrich(sealed / man["archive"], reg))
            self.assertEqual(len(items), 1)
            kind, ev, _, _, total, _ = items[0]
            self.assertEqual((kind, ev.commands, total), ("extra", 2, 1))
