from dataclasses import replace
from itertools import permutations
from statistics import mean
import unittest

from swarmorg import knowledge as kn, specialization as sp, technical


def work(u, i, a="A", b=None, *, team="t", turn=None, end=None):
    return sp.Work(team, i, u, i, end or i, turn or i, turn or i, (a, b or a))


def crew():
    return [work(u, i+3*j+1, u, turn=j+1) for j in range(4) for i, u in enumerate("ABC")]


class CodingTest(unittest.TestCase):
    book = dict(M=["first method", "second method"], O=["component", "bound", "state"])

    def test_dimensions_and_flags_are_distinct(self):
        self.assertEqual(technical.validate([["a", "B", "C", "K"]], ["a"], self.book, "message"),
                         {"a": ("B", "C", "K")})
        self.assertIn("state", technical.rubric(self.book, "work"))
        for row in [["a", "C", "B", "K"], ["a", "A", "B", "W"], ["a", "AB", "U", "K"],
                    ["b", "B", "A", "N"], ["a", "", "C", "K"], ["a", "A", "N"]]:
            with self.assertRaises(ValueError):
                technical.validate([row], ["a"], self.book, "message")
        for ids in [["x", "x"], ["x", "y"]]:
            with self.assertRaises(ValueError):
                technical.validate([["x", "X", "U", "W"]]*2, ids, self.book, "work")

    def test_book_boundaries(self):
        for v in [["one"], ["one", "ONE "], ["x", "y\nz"], [str(i) for i in range(21)]]:
            with self.assertRaises(ValueError):
                technical.vocabulary(dict(self.book, M=v))

    def test_unknowns_excluded_axis_by_axis(self):
        labels = {"A": "BCW", "B": "AXW"}
        self.assertEqual(sp.focus(labels, "M"), ("B", "A"))
        self.assertIsNone(sp.focus(labels, "O"))
        self.assertIsNone(sp.focus(labels, "MO"))
        self.assertEqual(sp.focus(labels, "MO", panel="A"), ("BC", "BC"))
        self.assertIsNone(sp.focus(dict(labels, A="UAW"), "M"))

    def test_agreement_retains_missingness_and_degenerate_margins(self):
        out = sp.reliability([("A", "A"), ("X", "U"), ("U", "U")])
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["classes"]["U"]["f1"], 2/3)
        self.assertAlmostEqual(out["kappa"], .5)
        self.assertIsNone(sp.reliability([("A", "A")])["kappa"])
        self.assertIsNone(sp.reliability([])["agreement"])


class SpecializationTest(unittest.TestCase):
    def test_reject_unresolved_and_mixed_axes(self):
        for c in ("X", "ABU", "UU", "", "x"):
            with self.assertRaises(ValueError):
                work("a", 1, c)
        with self.assertRaises(ValueError):
            sp.history([work("a", 1, "AB"), work("b", 2, "C")])

    def test_cut_and_disjoint_windows(self):
        groups = sp.windows([work("a", 2), work("b", 3, end=5), work("c", 4), work("d", 8)], 7, 2)
        self.assertEqual([list(w) for w in groups], [["a"], ["c"]])
        self.assertEqual(sp.measure(crew(), 12)["persistence"], None)
        for other in [work("B", 1), work("C", 14, team="v")]:
            with self.assertRaises(ValueError):
                sp.measure(crew()+[other], 12)

    def test_gain_matches_exhaustive_whole_person_null(self):
        a = [work("x", 1, "B", "A"), work("y", 2), work("z", 3, "C"), work("x", 4, "C")]
        b = [work("x", 5, "C", "B"), work("y", 6, "D", "B"), work("z", 7, "C"), work("z", 8, "D")]
        left, right = sp.windows(a+b, 8, 2)
        def loss(order):
            errors = []
            for p in (0, 1):
                for x, y in zip("xyz", order):
                    err = 0
                    for k in "ABCD":
                        base = mean(r.codes[p] == k for r in a)
                        prob = (sum(r.codes[p] == k for r in left[x])+4*base)/(len(left[x])+4)
                        err += mean((prob-int(r.codes[1-p] == k))**2 for r in right[y])
                    errors.append(50*err)
            return mean(errors)
        expected = mean(loss(v) for v in permutations("xyz"))-loss("xyz")
        self.assertAlmostEqual(sp.gain(left, right, list("xyz")), expected)

    def test_persistent_pair_specific_foci(self):
        result = sp.measure(crew(), 12, minimum=2)
        self.assertEqual(result["distinct"], 3)
        self.assertAlmostEqual(result["persistence"], 100*2/9)
        self.assertEqual(result["fixed"], list("ABC"))
        self.assertAlmostEqual(result["recency"], 0)
        same = [replace(x, codes=("C", "C")) for x in crew()]
        self.assertEqual(sp.measure(same, 12, minimum=2)["distinct"], 0)
        self.assertEqual(sp.measure(same, 12, minimum=2)["persistence"], 0)

    def test_never_use_future_and_require_unique_supported_modes(self):
        rows = crew()
        self.assertEqual(sp.prior(rows, 6), {})
        self.assertEqual(sp.prior(rows, 7), {u:u for u in "ABC"})
        rows[0] = replace(rows[0], codes=("A", "B"))
        self.assertNotIn("A", sp.prior(rows, 7))
        self.assertNotIn("A", sp.prior(rows+[work("A", 13, "D")], 7))


class TransferTest(unittest.TestCase):
    def setUp(self):
        self.a, self.b = work("A", 13), work("B", 18, "B")
        self.edge = dict(passed=True, label="t", writer="A", reader="B", source_uid=13, consumer_uid=18,
                         kind="edited_code", close_seq=25, open_seq=29, first_contact=15,
                         version="v", received="w")
        self.m = kn.Message("t", 22, "A", 14, 60, "A", True)
        self.r = kn.Receipt(22, "t", "A", "B", 65, 16, 5)

    def test_edit_needs_precontact_support(self):
        def check(**changes):
            return kn.implementation(dict(self.edge, **changes), self.a, self.b, crew(), {"A", "B"})
        self.assertTrue(check()["complementary"])
        self.assertFalse(check(first_contact=4)["complementary"])
        self.assertFalse(check(kind="copied_input_changed_snapshot")["complementary"])
        self.assertFalse(check(kind="retest", received="v")["complementary"])
        for change in [dict(passed=False), dict(reader="C"), dict(received="v"), dict(label="u"),
                       dict(first_contact=19), dict(open_seq=25), dict(source_uid=11)]:
            with self.assertRaises(ValueError):
                check(**change)

    def test_agreement_and_class_support_required(self):
        for b, valid in [(self.b, {"A"}), (replace(self.b, codes=("B", "A")), {"A", "B"})]:
            self.assertFalse(kn.implementation(self.edge, self.a, b, crew(), valid)["supported"])

    def test_message_is_not_itself_work(self):
        for change in [dict(actionable=False), dict(sent=1), dict(focus="D"), dict(focus=None)]:
            self.assertFalse(kn.originated([replace(self.m, **change)], crew()))
        for r in [replace(self.r, seq=60), replace(self.r, read=14), replace(self.r, team="u"),
                  replace(self.r, reader="A"), replace(self.r, sender="C")]:
            with self.assertRaises(ValueError):
                kn.exposures([self.m], [r], crew())
        with self.assertRaises(ValueError):
            kn.exposures([self.m], [self.r]*2, crew())

    def test_first_read_only_no_prior_and_no_lookahead(self):
        m2 = replace(self.m, uid=23, seq=62)
        r2 = replace(self.r, uid=23, seq=67, read=17, turn=6)
        rows = kn.exposures([self.m, m2], [r2, self.r], crew()+[work("B", 18, turn=7)])
        hits = list(kn.uptake(rows))
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0]["message"], hits[0]["consumer"]), (22, 18))
        result = kn.permutation([rows], draws=10)
        self.assertEqual((result["movable"], result["hits"], result["upper_p"]), (0, 1, 1))
        for x in [work("B", 15, turn=5), work("B", 16, turn=6), work("B", 23, turn=11),
                  replace(work("B", 17, turn=10), last_turn=11)]:
            obs = kn.exposures([self.m], [self.r], crew()+[x])
            self.assertIsNone(next(kn.uptake(obs))["consumer"])

    def test_earlier_one_rater_cue_and_permutation(self):
        msgs = [self.m, replace(self.m, uid=23, actor="C", seq=63, focus="C")]
        receipts = [self.r, replace(self.r, uid=23, sender="C", reader="A", seq=68)]
        rows = kn.exposures(msgs, receipts, crew()+[work("B", 13, "A", "C", turn=5), work("B", 18, turn=6)])
        self.assertTrue(next(kn.uptake(rows))["consumer"])
        self.assertIsNone(next(kn.uptake(rows, strict=True))["consumer"])
        result = kn.permutation([rows], draws=100)
        self.assertEqual((result["hits"], result["movable"], result["changing"]), (1, 1, 1))
        self.assertLess(result["expected"], 1)
        with self.assertRaises(ValueError):
            kn.permutation([rows, rows], draws=1)



class PairedTest(unittest.TestCase):
    def setUp(self):
        self.books = {"d": {"M": ["m1", "m2", "m3"], "O": ["o1", "o2"]}}
        self.data = dict(roster={}, domain={"q": "d"}, items=[])
        for i, arm in enumerate(("interactive", "independent")):
            self.data["roster"][arm] = dict(sha=str(i), pair="p", arm=arm, model="m", task="q",
                                            repeat=1, N=3, responses=18)
            for j in range(18):
                actor = "ABC"[j % 3]
                code = (actor if i == 0 else "A")+"UW"
                self.data["items"].append(dict(uid=1+j+18*i, label=arm, actor=actor, start=j+1, end=j+1,
                                               turn=1+j//3, last_turn=1+j//3, success=True,
                                               source="local", A=code, B=code))

    def test_one_pair_and_missing_axis(self):
        from swarmorg.technical_study import study
        result = study(self.data, self.books)
        self.assertEqual(result["M"]["test"]["n"], 1)
        self.assertAlmostEqual(result["M"]["test"]["mean"], 200/7)
        self.assertEqual(result["M"]["test"]["holm"], 1)
        self.assertEqual(result["O"]["test"]["n"], 0)
        self.assertEqual(result["O"]["test"]["missing_pairs"], 1)
        self.assertIsNone(result["O"]["test"]["holm"])
        self.assertEqual(result["O"]["agreement"]["q"]["full"]["n"], 36)

    def test_reject_archive_reuse_mispairing_and_invalid_ratings(self):
        from swarmorg.technical_study import study
        row = self.data["items"][0]
        reg = self.data["roster"]["independent"]
        for target, key, value in [(reg, "sha", "0"), (reg, "repeat", 2), (reg, "arm", "interactive"),
                                   (row, "uid", 2), (row, "A", "DAW"), (row, "source", "message"),
                                   (row, "end", 19), (reg, "N", 2)]:
            original = target[key]
            target[key] = value
            with self.assertRaises(ValueError):
                study(self.data, self.books)
            target[key] = original
