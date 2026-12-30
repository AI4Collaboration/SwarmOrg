"""The research task list is frozen without comparing different team sizes."""
from fractions import Fraction as F
import unittest

from swarmorg.task_selection import KATO, assess, select


def run(values, ref, *, task="task", direction="maximize", **overrides):
    scores = {str(i): F(x) for i, (_, x) in enumerate(values)}
    row = dict(model="astra", seed=7281, population=16, responses=256, direction=direction,
               events=[[str(i), n] for i, (n, _) in enumerate(values)])
    return assess(task, dict(row, **overrides), scores.__getitem__, ref)


class TaskSelection(unittest.TestCase):
    def test_single_primary_only(self):
        values = [(32, 10), (128, 10000), (129, 10001)]
        for change in (dict(model="terra"), dict(population=4), dict(population=32),
                       dict(seed=7282), dict(responses=255)):
            with self.assertRaises(ValueError):
                run(values, 10400, **change)
        result = run(values, 10400)
        self.assertEqual(result["status"], "eligible")
        self.assertEqual(result["half_pct"], 0.01)
        self.assertFalse(result["quarter_pass"])
        self.assertEqual(run(values, 10400, gain_pct=-99, wins=0), result)

    def test_minimization_ties_and_exact_margins(self):
        evidence = [(10, 110), (90, 100), (128, 100), (145, 101), (205, "99.99")]
        result = run(evidence, 97, direction="minimize")
        self.assertEqual((result["status"], result["improvements"], result["quarter_pass"]),
                         ("eligible", 2, True))
        self.assertEqual(run(evidence, None, direction="minimize")["status"], "unconfirmed_headroom")
        self.assertEqual(run(evidence, F("99.989"), direction="minimize")["status"], "insufficient_headroom")
        below = evidence[:-1] + [(205, "99.99000000000000000000001")]
        self.assertEqual(run(below, 97, direction="minimize")["status"], "insufficient_progress")

    def test_exact_directional_headroom_includes_boundary_before_rounding(self):
        epsilon = F(1, 10**25)
        for direction, events, witness, weaker in (
            ("maximize", [(1, 10), (120, 50), (200, 100)], 103, 103 - epsilon),
            ("minimize", [(1, 150), (120, 120), (200, 103)], 100, 100 + epsilon),
        ):
            result = run(events, witness, direction=direction)
            self.assertEqual(result["status"], "eligible")
            self.assertEqual((result["headroom_ratio"], result["headroom_pct"]), (1.03, 3))
            self.assertEqual(run(events, weaker, direction=direction)["status"], "insufficient_headroom")
            for ref in (None, 0, -1):
                self.assertEqual(run(events, ref, direction=direction)["status"], "unconfirmed_headroom")
        squared = [(1, 1), (120, 4), (200, 100**2)]
        self.assertEqual(run(squared, 103**2, task=KATO)["status"], "eligible")
        self.assertEqual(run(squared, 10400, task=KATO)["status"], "insufficient_headroom")

    def test_missing_zero_early_plateau_and_kato(self):
        self.assertEqual(run([], None)["status"], "too_few_records")
        self.assertEqual(run([(1, 1), (21, 1), (233, 2)], 3)["status"], "too_few_records")
        for events in [[(2, -2), (4, 0), (245, 3)], [(145, 1), (180, 2), (245, 3)],
                       [(2, -5), (60, -2), (128, -1)]]:
            self.assertEqual(run(events, 4)["status"], "insufficient_progress")
        for end in (-3, 0):
            result = run([(2, -6), (4, -4), (245, end)], 1)
            self.assertEqual(result["status"], "unconfirmed_headroom")
            self.assertIsNone(result["headroom_ratio"])
        self.assertEqual(run([(1, 1), (99, "1.4"), (202, F(13689, 8000))], None,
                             task=KATO)["status"], "local_plateau")
        with self.assertRaises(ValueError):
            run([(50, 1), (40, 2)], 5)

    def test_order_over_magnitude(self):
        tasks = [str(i) for i in range(14)]
        decisions = {t: dict(status="eligible", half_pct=int(t)) for t in reversed(tasks)}
        decisions["2"]["status"] = "insufficient_progress"
        self.assertEqual(select(tasks, decisions), tasks[:2] + tasks[3:11])
        for order in (tasks[:-1], tasks + ["1"]):
            with self.assertRaises(ValueError):
                select(order, decisions)

    def test_replay_verifies_digests_references_and_rejects_symlinks_or_duplicates(self):
        from hashlib import sha256
        import json
        from pathlib import Path
        import tempfile
        from swarmorg.research_scoring import parse_candidate
        from swarmorg.task_selection import replay

        task = "open-erdos-autocorrelation"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "witnesses").mkdir()
            (root / "references").mkdir()
            events = []
            for count, weights in ((10, [100, 1]), (128, [20, 1]), (256, [10, 1])):
                raw = json.dumps({"weights": weights}).encode()
                digest = sha256(raw).hexdigest()
                (root / "witnesses" / f"{digest}.json").write_bytes(raw)
                events.append([digest, count])
            (root / "references" / f"{task}.json").write_text(json.dumps({"weights": [1, 1]}), encoding="utf-8")
            (root / "order.json").write_text(json.dumps([task]), encoding="utf-8")
            primary = dict(model="astra", seed=7281, population=16, responses=256, direction="minimize", events=events)
            (root / "primaries.json").write_text(json.dumps({task: primary}), encoding="utf-8")
            out = replay(root, {task: "minimize"}, parse_candidate)
            self.assertEqual(out["selected"], [task])
            self.assertEqual(out["decisions"][0]["status"], "eligible")

            (root / "primaries.json").write_text(
                f'{{"{task}":{json.dumps(primary)},"{task}":{json.dumps(primary)}}}', encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "Duplicate JSON field"):
                replay(root, {task: "minimize"}, parse_candidate)
            (root / "primaries.json").write_text(json.dumps({task: primary}), encoding="utf-8")
            ref_path = root / "references" / f"{task}.json"
            outside = root / "outside.json"
            outside.write_bytes(ref_path.read_bytes())
            ref_path.unlink()
            ref_path.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symlink"):
                replay(root, {task: "minimize"}, parse_candidate)
