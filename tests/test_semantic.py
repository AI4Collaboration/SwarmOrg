"""Small constructed histories. No provider or solution code needed."""
from dataclasses import asdict
import unittest

from swarmorg import semantic as s, semantic_analysis as a
from swarmorg.episodes import Work


def event(t, actor, primary, second=None, *, source="local", success=True, aux="-"):
    return dict(event=asdict(Work(actor, t, t, t, t, (), success=success)), source=source,
                A=(primary, aux), B=(second if second is not None else primary, "-"))


def four(patterns, *, length=3):
    return [event(i*3*length + who*length + rep + 1, str(who), key)
            for i, phase in enumerate(patterns) for who, key in enumerate(phase) for rep in range(length)]


class SemanticBindingTests(unittest.TestCase):
    def test_mask(self):
        raw = ("/workspace/f /var/tmp/exports/project/R083.cpp Research04 "
               "solo2 terra SOL opus sonnet astra neon claude-opus-5.6 gemini-4-neon "
               "deepseek-v4.1-flash ds-v4.1-flash glm-5.3-flash nemotron-3-ultra qwen/qwen4-35b-a3b score=34.6 https://private.invalid")
        masked = s.mask(raw)
        for token in ("Research", "R08", "exports", "solo", "terra", "SOL", "opus", "sonnet", "astra",
                      "neon", "claude", "gemini", "deepseek", "ds-v4", "glm", "nemotron", "qwen", "34.6", "https"):
            self.assertNotIn(token, masked)
        self.assertNotRegex(s.mask("Research03 0.12345", message=True), r"\d")
        self.assertRaises(ValueError, s.mask, "api_key=do-not-transmit")
        self.assertEqual(s.mask("a"*2500), "[masked]")
        self.assertIn(" […] ", s.mask("sample lines "*200))

    def test_receipt_schema(self):
        self.assertEqual(s.validate([["y", "D", "V"], ["x", "R", "-"]], ["x", "y"], "work")["y"], ("D", "V"))
        for invalid in ([["x", "R", "R"]], [["y", "B", "-"]], [["x", "M", "B"]],
                        [["x", "R", "U"]], [["x", "A", "-"]], [["x", "U"]], []):
            self.assertRaises(ValueError, s.validate, invalid, ["x"], "work")
        self.assertRaises(ValueError, s.validate, [["x", "R", "-"]]*2, ["x", "y"], "work")
        self.assertRaises(ValueError, s.validate, [["x", "V", "-"]], ["x"], "message")

    def test_binding_and_failure_modes(self):
        jobs = [dict(kind="work", items=[[k, "text"]], panel=k) for k in "AB"]
        key = dict(schema=s.SCHEMA, jobs_sha=s.digest(jobs),
                   ledger=[dict(source="local", text_hash=s.digest("text"), A="A", B="B")])
        results = [dict(panel=k, job=s.digest(job), model=k, labels=[[k, "B", "-"]])
                   for k, job in zip("AB", jobs)]
        self.assertEqual(a.link(key, jobs, results)[0]["A"], ("B", "-"))
        self.assertRaises(ValueError, a.link, key, jobs, results[:1])
        self.assertRaises(ValueError, a.link, key, jobs, results[::-1])
        self.assertRaises(ValueError, a.link, key, jobs, [results[0], dict(results[1], model="A")])
        self.assertRaises(ValueError, a.link, dict(key, roster_sha="changed", roster=[]), jobs, results)
        key["ledger"][0]["text_hash"] = s.digest("tampered")
        self.assertRaises(ValueError, a.link, key, jobs, results)

    def test_agreement_includes_unassigned(self):
        pairs = [(("B", "-"), ("B", "V")), (("U", "-"), ("U", "-")), (("B", "-"), ("U", "-"))]
        g = a.agreement(pairs, s.WORK)
        self.assertAlmostEqual(g["kappa"], .4)
        self.assertAlmostEqual(g["jaccard"], .5)
        self.assertEqual(g["classes"]["B"]["f1"], 2/3)
        self.assertIsNone(a.agreement(pairs[:1], s.WORK)["kappa"])
        self.assertIsNone(a.agreement([], s.WORK)["exact"])


class SemanticFunctionTests(unittest.TestCase):
    def test_exclude_nonwork_and_keep_panel_disagreement(self):
        rows = [event(1, "x", "V", "B", aux="D"), event(2, "x", "R", "U"),
                event(3, "x", "E", source="extra"), event(4, "x", "B", source="message"),
                event(5, "x", "B", success=False), event(6, "x", "M")]
        self.assertEqual(len(a.samples(rows)), 1)
        self.assertEqual(len(a.samples(rows, style="A")), 2)
        self.assertEqual(len(a.samples(rows, style="agreed")), 0)
        self.assertEqual(len(a.samples(rows, extras=True)), 2)
        self.assertEqual(len(a.samples(rows, extras=True, total=2)), 1)
        self.assertEqual(a.samples(rows, style="multi")[0][0].tags, ("V", "D"))

    def test_common_phase_and_constant_style_do_not_count_as_emergence(self):
        phases = a.samples(four(["OOO", "BBB", "RRR", "VVV"]))
        self.assertAlmostEqual(a.measure(phases, 36)["delta"], 0)
        steady = a.samples(four(["BVR"]*4))
        out = a.measure(steady, 36)
        self.assertAlmostEqual(out["delta"], 0)
        self.assertGreater(out["persistence"]["excess"], 0)
        self.assertEqual(a.stable(steady, 36)["distinct"], 3)

    def test_identity_and_reciprocal_prediction(self):
        rows = four(["OOO", "OOO", "BVR", "BVR"])
        self.assertGreater(a.measure(a.samples(rows), 36)["delta"], 0)
        for row in rows:
            if row["event"]["start"] > 18:
                row["B"] = ({"B": "R", "R": "V", "V": "B"}[row["A"][0]], "-")
        self.assertLess(a.measure(a.samples(rows), 36)["delta"], 0)
        self.assertGreater(a.measure(a.samples(rows, style="A"), 36)["delta"], 0)
        self.assertEqual(a.stable(a.samples(rows), 36)["roles"], {})

    def test_no_tie_breaking_or_imputation(self):
        events = a.samples(four(["BVR", "VRB", "BVR", "VRB"]))
        self.assertEqual(a.stable(events, 36)["roles"], {})
        missing = events[:9]
        self.assertIsNone(a.measure(missing, 36)["delta"])
        self.assertIsNone(a.stable(missing, 36)["distinct"])
        self.assertEqual(a.measure([], 0)["eligible"], 0)

    def test_whole_swarms(self):
        rows, roster = [], []
        for sha, phases in [("first", ["OOO", "OOO", "BVR", "BVR"]), ("next", ["OOO"]*4)]:
            rows.extend(dict(r, sha=sha) for r in four(phases))
            roster.append(dict(sha=sha, responses=36))
        runs = a.study(dict(roster=roster), rows)["runs"]
        self.assertGreater(runs[0]["main"]["delta"], 0)
        self.assertEqual(runs[1]["main"]["delta"], 0)
        self.assertEqual(a.study(dict(roster=roster[:1]), rows[:36])["runs"], runs[:1])
        self.assertRaises(ValueError, a.study, dict(roster=roster[:1]), rows)
