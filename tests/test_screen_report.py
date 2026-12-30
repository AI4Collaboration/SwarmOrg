from fractions import Fraction
import unittest

from swarmorg import screen_report as screen


def point(value, t=1):
    return dict(key=str(value), exact=str(value), responses=t*16, tokens=t*100)


def pair(model, gain, late=1):
    base = dict(task="problem", model=model, seed=7281, objective={}, image="im", gateway={}, direction="maximize")
    left, right = point(10000), point(10000+gain, 16)
    return [dict(base, population=4, best=left, best_so_far=[left], tokens=400, responses=64),
            dict(base, population=16, best=right, tokens=1600, responses=256,
                 best_so_far=[point(8000), point(10000+gain-late, 12), right])]


def decision(runs):
    return screen.decide("problem", runs)["decision"]


class ScreenTests(unittest.TestCase):
    def test_relative(self):
        self.assertEqual(screen.relative(point(-2), point(3), "maximize"), Fraction(5, 2))
        self.assertEqual(screen.relative(point(100), point(99), "minimize"), Fraction(1, 100))
        self.assertIsNone(screen.relative(point(0), point(1), "maximize"))
        self.assertIsNone(screen.relative(None, point(1), "maximize"))

    def test_gate(self):
        rows = pair("astra", 10, 2)+pair("terra", 10, 2)
        self.assertEqual(decision(rows), "pass")
        self.assertEqual(screen.pair(*rows[:2])["equal_pct"], -20)
        with self.assertRaises(ValueError):
            decision(rows + pair("sol", 12))
        self.assertEqual(decision(pair("astra", 10)+pair("terra", 10)), "insufficient_late_growth")
        self.assertEqual(decision(pair("astra", 9)+pair("terra", 9)), "insufficient_wins")
        rows[0]["responses"] -= 1
        self.assertEqual(decision(rows), "incomplete_budget")
        with self.assertRaises(ValueError):
            decision(rows[:-1])

    def test_split(self):
        rows = pair("astra", 12, 4)+pair("terra", -30, 16)
        self.assertEqual(decision(rows), "confirm")
        self.assertEqual(decision(rows+pair("sol", 5)), "insufficient_wins")
        self.assertEqual(decision(rows+pair("sol", 18)), "nonpositive_mean")
        self.assertEqual(decision(rows+pair("sol", 19)), "pass")
        rows[-1]["best"] = None
        self.assertEqual(decision(rows), "missing_score_or_zero_base")

    def test_record_requirement_and_missing_tokens(self):
        rows = pair("astra", 10, 3)+pair("terra", 10, 3)
        for row in rows[1::2]:
            row["best_so_far"].pop(0)
            row["tokens"] = None
        self.assertIsNone(screen.pair(*rows[:2])["equal_pct"])
        self.assertEqual(decision(rows), "insufficient_late_growth")
        rows[1]["image"] = "changed"
        with self.assertRaises(ValueError):
            decision(rows)
