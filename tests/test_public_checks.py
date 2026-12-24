"""Diagnostic public scenarios must never change the public board or evaluate on private data."""
from copy import deepcopy
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from swarmorg import increments, public_checks as checks, public_scenarios as scenarios


class PublicChecks(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(scenarios.REGISTRY, {"example": (None, {"original": 2, "new": 2})}))
        self.valid = [["original", "a", 2], ["original", "b", 8], ["new", "a", -1], ["new", "b", 1]]

    def test_separate_feasibility_and_continuous_quality(self):
        scores = checks.summarize("example", self.valid, "5")["suites"]
        self.assertEqual(scores["original"]["quality"], 5)
        self.assertEqual(scores["new"]["quality"], 0)
        self.assertTrue(scores["new"]["feasible"])
        self.valid[-1][-1] = None
        group = checks.summarize("example", self.valid, 5)["suites"]["new"]
        self.assertFalse(group["feasible"])
        self.assertEqual(group["infeasible"], ["b"])
        self.assertIsNone(group["quality"])
        self.assertEqual(checks.summarize("example", self.valid, "51/10"), {"status": "not_reproduced"})

    def test_reject_incomplete_duplicate_or_nonfinite_input(self):
        for row in (["new", "a", 1], ["new", "x", True], ["unknown", "b", 1], ["new", "x", float("inf")]):
            with self.assertRaises(ValueError):
                checks.summarize("example", self.valid[:-1] + [row], 5)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            checks.summarize("example", self.valid[1:], 5)

    def test_generic_case_support_follows_direction_and_case_identity(self):
        a = dict(details={"case_values": [3, 5, 7], "case_ids": ["a", "b", "c"]})
        b = dict(details={"case_values": [2, 5, 10], "case_ids": ["a", "b", "c"]})
        support = increments.case_support(a, b, "maximize")
        self.assertEqual([support[k] for k in ("better", "equal", "worse")], [1, 1, 1])
        self.assertEqual(support["leave_one_out_positive"], 2)
        self.assertEqual(increments.case_support(a, b, "minimize")["leave_one_out_positive"], 1)
        b["details"]["case_ids"].reverse()
        self.assertIsNone(increments.case_support(a, b, "maximize"))
        self.assertIsNone(increments.case_support(a, {}, "maximize"))

    def test_throwaway_public_sandbox(self):
        code = "plain-text-fixture"
        digest = sha256(code.encode()).hexdigest()
        with patch.object(checks.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(self.valid))
            result = checks.check_program("image", "manifest", "example", code, digest, 5)
            self.assertEqual(result["status"], "checked")
            cmd = run.call_args.args[0]
            self.assertIn("--network=none", cmd)
            self.assertIn("--read-only", cmd)
            self.assertNotIn("-v", cmd)
            self.assertNotIn("--mount", cmd)
            self.assertNotIn(code, " ".join(cmd))
            self.assertEqual(json.loads(run.call_args.kwargs["input"])["public"], "manifest")
            run.side_effect = [subprocess.TimeoutExpired("worker", 60), None]
            failure = checks.check_program("image", "manifest", "example", code, digest, 5)
            self.assertEqual(failure["status"], "timeout")
            self.assertEqual(run.call_args.args[0][1:3], ["rm", "-f"])
            with self.assertRaisesRegex(ValueError, "digest"):
                checks.check_program("image", "manifest", "example", code, "stale", 5)

    def test_grid_crosses_only_supported_public_windows(self):
        # Use a non-executing mock in place of the candidate loader on the host.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "adrs/cant-be-late/dev"
            d.mkdir(parents=True)
            for i in range(20):
                (d / f"{i:02}.json").write_text(json.dumps(dict(metadata={"gap_seconds": 600}, data=[0] * 554)))
            def savings(policy, trace, deadline):
                if len(trace["data"]) == 506 and deadline == 54:
                    raise ValueError("Missed hard deadline of 54h")
                return deadline

            with patch.dict("sys.modules", numpy=object()), patch.object(
                    scenarios, "exec", side_effect=lambda _, ns: ns.update(SpotPolicy=object), create=True):
                grid = list(scenarios.spot_grid(root, {"_spot_savings": savings}, "pass"))
                self.assertEqual(len(grid), 180)
                r = checks.summarize("adrs-cant-be-late", grid, 68)["suites"]
                self.assertTrue(r["cross"]["feasible"])
                self.assertEqual(len(r["shift"]["infeasible"]), 20)
                (d / "01.json").write_text(json.dumps(dict(metadata={"gap_seconds": 600}, data=[0] * 551)))
                with self.assertRaisesRegex(ValueError, "window"):
                    list(scenarios.spot_grid(root, {"_spot_savings": savings}, "pass"))

    def test_selection_only_keeps_delivery_order_whole_ties_and_replacements(self):
        for direction, sign in (("maximize", 1), ("minimize", -1)):
            jobs = [dict(job_id=jid, public_quality=str(sign * Fraction(v)), score_eligible=eligible)
                    for jid, v, eligible in (("j2", 3, True), ("j1", 1, True), ("j3", 4, True),
                                            ("j5", 3, True), ("j4", 5, False), ("j6", 3, True))]
            copy = deepcopy(jobs)

            def check(j):
                jid = j["job_id"]
                return dict(job_id=jid, eligible=j["score_eligible"], status="checked", quality=j["public_quality"],
                            replace_if_tied_with="j2" if jid in ("j5", "j6") else None,
                            suites={"original": {"feasible": True}, "new": {"feasible": jid != "j3"}})
            full = list(map(check, jobs))
            quick = checks.selection_checks(jobs, check, direction)
            self.assertEqual(jobs, copy)
            self.assertEqual([j["job_id"] for j in quick], ["j2", "j3", "j5", "j6"])
            for suites, expected in ((["original"], "j3"), (["original", "new"], "j5")):
                a = checks.shadow_choice(full, suites, direction)
                self.assertEqual(a["job_id"], expected)
                self.assertEqual(a, checks.shadow_choice(quick, suites, direction))
            full[2]["status"] = "timeout"
            self.assertEqual(checks.shadow_choice(full, ["original"], direction), {"status": "unknown"})
