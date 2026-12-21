import unittest
from itertools import permutations
from math import log2
from statistics import mean

from swarmorg.episodes import Work, divide, episodes, labels, measure, paired_test, predictive_gain, score_variants


class EpisodeTests(unittest.TestCase):
    def test_common_interface(self):
        self.assertEqual(labels("cat /var/tmp/exports/project/x.py"), ())
        self.assertEqual(labels("cp /var/tmp/exports/project/x.py /workspace/b.py", changed=True), ())
        self.assertEqual(labels("cat task.md"), ("inspect",))
        self.assertEqual(labels("python3 -m unittest"), ("check",))
        self.assertEqual(labels("cat > foo.py <<'END'\nprint(1)\nEND\npython3 foo.py", True),
                         ("implement", "compute", "candidate"))
        self.assertEqual(labels("python3 /var/tmp/exports/project/x.py\nmake"), ("compute",))

    def test_boundaries_and_retries(self):
        actions = [Work("A", 1, 2, 1, 1, ("implement",)), Work("B", 2, 3, 1, 1, ("compute",)),
                   Work("A", 4, 5, 2, 2, ("compute",), False, 1, 1),
                   Work("A", 6, 7, 3, 3, ("check",)), Work("A", 8, 9, 4, 4, ("inspect",), False)]
        result = episodes(actions)
        self.assertEqual(len(result), 3)
        self.assertEqual((result[0].tags, result[0].commands, result[0].failures),
                         (("implement", "compute", "check"), 3, 1))
        windows = divide(result, 10, 2)
        self.assertNotIn("A", windows[0])  # crosses the boundary
        self.assertNotIn("A", windows[1])  # failed only
        self.assertEqual(divide(result, 10, 2, failed=True)[1]["A"], [("inspect",)])
        self.assertEqual(windows[0]["B"], [("compute",)])

    def test_closed_form_whole_identity_reference(self):
        actors = ["a", "b", "c"]
        w = {u: [(u,)] * 3 for u in actors}
        result = predictive_gain(w, w, actors, actors)
        sims = [mean(log2(((3 if i == j else 0) + 8/3) / 11 * 3)
                     for i, j in zip(actors, perm)) for perm in permutations(actors)]
        self.assertAlmostEqual(result["null"], mean(sims))
        self.assertAlmostEqual(result["bits"], sims[0])

    def test_detect_emergence_not_global_phase_or_constant_style(self):
        def sample(mode):
            data = []
            for i in range(48):
                q, a, t = i // 12, i % 3, 1 + i // 3
                label = ("inspect", "implement", "compute")[a]
                if mode == "phase" or (mode == "emerge" and q < 2):
                    label = ("inspect", "check")[q % 2]
                data.append(Work(str(a), i+1, i+1, t, t, (label,)))
            return data
        self.assertGreater(measure(sample("emerge"), 48)["delta"], 0)
        self.assertAlmostEqual(measure(sample("phase"), 48)["delta"], 0)
        stable = measure(sample("stable"), 48)
        self.assertAlmostEqual(stable["delta"], 0)
        self.assertGreater(stable["persistence"]["bits"], 0)
        self.assertIsNone(measure(sample("stable")[:25], 48)["delta"])
        _, variants = score_variants(sample("emerge"), 48)
        self.assertIsNone(variants["first12"]["delta"])  # short after merging preparation
        complete = [Work(str(i % 3), i + 1, i + 1, i // 3 + 1, i // 3 + 1,
                         ("compute",) if i < 18 else (("check",) if i % 3 else ("compute",)))
                    for i in range(36)]
        _, variants = score_variants(complete, 36)
        self.assertGreater(variants["first12"]["delta"], 0)

    def test_units_are_pairs(self):
        r = paired_test([.1, .1, None, .1, .1])
        self.assertEqual((r["n"], r["missing_pairs"], r["p"]), (4, 1, .125))
        self.assertEqual(paired_test([1, -1])["p"], 1)
        self.assertIsNone(paired_test([None])["p"])
