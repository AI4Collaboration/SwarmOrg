"""Evidence replay and adjudication fixtures, not claims about mathematical results."""
import gzip
import io
import json
from pathlib import Path
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from swarmorg.analyze import analyze_cohort, main
from swarmorg.evidence import validate_report, write_json
from swarmorg.objectives import OBJECTIVES
from swarmorg.progress import JOURNAL, PROTOCOL, ProgressLog, ReviewPackets, at_tokens, score_progress
from swarmorg.run import archive_cohort
from swarmorg.tasks import TASKS, build_cohort_inputs
from tests.test_objectives import constructions


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def cohort(self, task, results):
        src = self.root / task
        src.mkdir()
        reg = {"schema": PROTOCOL, "model_alias": "fixture", "population": 2, "task": task,
               "catalog_id": "fixture", "model": "gateway/deployment", "objective": OBJECTIVES[task].metadata()}
        with (src / JOURNAL).open("xb") as f:
            log = ProgressLog(f, task, time.monotonic())
            for turn, obj in enumerate(results, 1):
                log.response("A", turn, 10)
                log.observe("A", turn, {"candidate": json.dumps(obj)})
            log.response("B", 1, 15)
        usage = {"A": {"responses": len(results), "tokens": 10 * len(results)}, "B": {"responses": 1, "tokens": 15}}
        (src / "registration.json").write_text(json.dumps(reg))
        (src / "summary.json").write_text(json.dumps({
            "complete": True, "usage": usage, "served_models": {"fixture": len(results) + 1},
        }))
        (src / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
        return src

    def seal(self, src):
        dest = self.root / "sealed"
        return dest / archive_cohort(src, dest)["archive"]

    def test_matrix_report_does_not_mask_archives_or_block_proof_export(self):
        proof = self.seal(self.cohort("open-collatz", [{"bound": .5, "proof": "fixture"}]))
        self.seal(self.cohort("open-circle-packing", [constructions()["open-circle-packing"]]))
        root = proof.parent

        def score(output, *extra):
            args = ["swarmorg-analyze", str(root), "--score", "--json-out", str(output), *map(str, extra)]
            with patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO):
                main()
            return output.read_bytes()

        legacy = root / "summary.json"
        report = root / "matrix-summary.json"
        original = score(legacy)
        self.assertEqual(len(json.loads(original)), 2)
        self.assertEqual(score(legacy), original)
        self.assertEqual(score(report), original)
        self.assertEqual(score(report), original)
        packets = self.root / "proofs"
        self.assertEqual(score(report, "--export-reviews", packets), original)
        packet, = packets.iterdir()
        review = json.loads(packet.read_bytes())
        review.update(decision="accepted", reviewer="ref", reason="test only")
        packet.write_text(json.dumps(review))
        rows = json.loads(score(report, "--reviews", packets))
        self.assertEqual(next(r for r in rows if r["task"] == "open-collatz")["progress"]["best"]["value"], .5)
        self.assertEqual(legacy.read_bytes(), original)

    def test_raw_attempt_summary_remains_evidence(self):
        src = self.cohort("open-collatz", [])
        summary = src / "summary.json"
        original = summary.read_bytes()
        report = self.root / "report.json"
        args = ["swarmorg-analyze", str(src), "--score"]
        with patch("sys.argv", [*args, "--json-out", str(report)]), patch("sys.stdout", new_callable=io.StringIO):
            main()
        self.assertEqual(json.loads(report.read_bytes())[0]["task"], "open-collatz")
        packets = self.root / "packets"
        for flag, path in (("--export-reviews", packets), ("--json-out", summary)):
            with self.subTest(flag=flag), patch("sys.argv", [*args, flag, str(path)]), \
                    patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
                main()
        self.assertFalse(packets.exists())
        self.assertEqual(summary.read_bytes(), original)

    def test_review_aliases_are_packet_local_and_old_decisions_still_bind_the_original(self):
        proof = "Research114 used R128 = 128. Research02 cited research114."
        archive = self.seal(self.cohort("open-collatz", [{"bound": 0.25, "proof": proof}]))
        original = archive.read_bytes()
        reviews = self.root / "reviews"
        analyze_cohort(archive, include_scores=True, reviews=ReviewPackets(reviews, export=True))
        path, = reviews.iterdir()
        packet = json.loads(path.read_bytes())
        self.assertEqual(packet["proof"], "[contributor 1] used R128 = 128. [contributor 2] cited [contributor 1].")
        packet.update(decision="accepted", reviewer="fixture", reason="fixture")

        def replay(data):
            path.write_text(json.dumps(data))
            return analyze_cohort(archive, include_scores=True, reviews=ReviewPackets(reviews))["progress"]

        self.assertEqual(replay(packet)["best"]["value"], 0.25)
        for change in ({"proof": proof}, {"proof_format": "unknown"}, {"proof": "different"}):
            with self.assertRaisesRegex(ValueError, "evidence mismatch"):
                replay({**packet, **change})
        del packet["proof_format"]
        with self.assertRaisesRegex(ValueError, "evidence mismatch"):
            replay(packet)
        self.assertEqual(replay({**packet, "proof": proof})["best"]["value"], 0.25)
        self.assertEqual(archive.read_bytes(), original)

    def test_cli_never_publishes_partial_proof_packets_on_late_archive_failure(self):
        first = self.seal(self.cohort("open-collatz", [{"bound": 0.25, "proof": "fixture"}]))
        last = self.seal(self.cohort("open-erdos-straus", [{"bound": 0.5, "proof": "fixture"}]))
        with last.open("ab") as f:
            f.write(b"corrupt")
        directory = self.root / "reviews"
        argv = ["swarmorg-analyze", str(first.parent), "--score", "--export-reviews", str(directory)]
        with patch("sys.argv", argv), patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
            main()
        self.assertFalse(directory.exists())
        self.assertFalse(list(self.root.glob(".reviews-*")))

    def test_reports_cannot_replace_ledger_seals_or_nested_attempts(self):
        archive = self.seal(self.cohort("open-collatz", []))
        raw = self.cohort("open-circle-packing", [])
        receipt = self.root / "invocations" / "saved.json"
        receipt.parent.mkdir()
        receipt.write_text("{}")
        index = self.root / "index.json"
        index.write_text("{}")
        alias = self.root / "alias.json"
        alias.symlink_to(index)
        seal = archive.with_name("open-collatz.archive.json")
        for target in (archive, seal, receipt, index, alias, raw / "registration.json", raw / "summary.json", raw / JOURNAL):
            original = target.read_bytes()
            argv = ["swarmorg-analyze", str(archive.parent), "--json-out", str(target)]
            with self.subTest(path=target), patch("sys.argv", argv), patch("sys.stderr", new_callable=io.StringIO), \
                 self.assertRaises(SystemExit):
                main()
            self.assertEqual(target.read_bytes(), original)

    def test_atomic_report_does_not_destroy_previous_output_or_other_temporary_files(self):
        out = self.root / "report.json"
        out.write_text("previous")
        partial = self.root / "report.tmp"
        partial.write_text("previous partial")
        with self.assertRaises(TypeError):
            write_json(out, [{"unserializable": object()}])
        self.assertEqual(out.read_text(), "previous")
        write_json(out, [{"valid": True}])
        self.assertEqual(json.loads(out.read_text()), [{"valid": True}])
        self.assertEqual(partial.read_text(), "previous partial")
        self.assertEqual(set(self.root.iterdir()), {out, partial})

    def test_same_cell_or_mixed_conditions_cannot_hide_behind_different_filenames(self):
        row = {"protocol": PROTOCOL, "matrix_sha256": "abc", "sandbox_image_id": "img",
               "complete": True, "model": "m", "task": "open-collatz", "N": 128, "repeat": 1}
        validate_report([row, {**row, "repeat": 2}])
        with self.assertRaisesRegex(ValueError, "Duplicate completed cell"):
            validate_report([row, {**row, "archive_sha256": "other"}])
        for change in ({"matrix_sha256": "other"}, {"sandbox_image_id": "other"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Mixed experiment"):
                validate_report([row, {**row, "repeat": 2, **change}])

    def test_same_problem_for_all_sizes_and_all_ten_have_an_evidence_path(self):
        fixtures = constructions()
        for task in TASKS:
            with self.subTest(task=task):
                spec = OBJECTIVES[task]
                for n in (16, 64, 128):
                    inputs = build_cohort_inputs(task, n)
                    self.assertEqual(inputs["objective"], spec.metadata())
                    self.assertEqual({x["/workspace/task.md"] for x in inputs["startup"].values()}, {spec.task})
                item = fixtures.get(task, {"bound": 1, "proof": "review fixture"})
                arc = self.seal(self.cohort(task, [item]))
                packets = self.root / "reviews" / task
                p = analyze_cohort(arc, include_scores=True, reviews=ReviewPackets(packets, export=True))["progress"]
                self.assertEqual(p["tokens"], 25)
                if task in fixtures:
                    self.assertEqual(p["counts"], {"computed": 1})
                    self.assertFalse(list(packets.iterdir()))
                else:
                    self.assertIsNone(p["best"])
                    self.assertEqual(p["counts"], {"pending": 1})
                    self.assertNotIn("value", p["candidates"][0])
                    packet, = packets.iterdir()
                    review = json.loads(packet.read_bytes())
                    for field in ("actor", "model", "population", "repeat"):
                        self.assertNotIn(field, review)
                    review.update(decision="accepted", reviewer="fixture", reason="test only")
                    packet.write_text(json.dumps(review))
                    p = analyze_cohort(arc, include_scores=True, reviews=ReviewPackets(packets))["progress"]
                    self.assertEqual(p["counts"], {"accepted": 1})
                self.assertEqual(len(p["best_so_far"]), 1)
                self.assertEqual(p["best"]["tokens"], 10)
                self.assertEqual(p["best"]["actor"], "A")

    def test_interleaved_collective_curve_includes_spend_by_non_submitters(self):
        s = io.BytesIO()
        with patch("swarmorg.progress.time.monotonic", side_effect=range(100, 120)):
            log = ProgressLog(s, "open-erdos-autocorrelation", 100)
            first = {"candidate": json.dumps({"weights": [1]*100 + [0]*100})}
            better = {"candidate": json.dumps({"weights": [1]*200})}
            log.response("A", 1, 50)
            log.response("B", 1, 100)
            log.observe("A", 1, first)
            log.observe("B", 1, first)
            log.response("A", 2, 20)
            log.observe("A", 2, better)
            log.response("B", 2, 30)
            log.observe("B", 2, {"candidate": "not json"})
            log.response("A", 3, 10)
            log.observe("A", 3, {"candidate": json.dumps({"weights": [1]*160+[0]*40})})
        s.seek(0)
        p = score_progress(s)
        self.assertEqual(p["counts"], {"computed": 3, "duplicate": 1, "invalid": 1})
        self.assertEqual([(e["value"], e["responses"], e["tokens"], e["elapsed_ms"]) for e in p["best_so_far"]],
                         [(4, 2, 150, 3000), (2, 3, 170, 6000)])
        self.assertEqual(p["best"]["value"], 2)
        self.assertEqual(at_tokens(p, 149)["status"], "no_result")
        self.assertEqual(at_tokens(p, 150)["best"]["value"], 4)
        self.assertEqual(at_tokens(p, 170)["best"]["value"], 2)
        self.assertEqual(at_tokens(p, 211)["status"], "not_reached")

    def test_missing_usage_never_imputed_as_free_progress(self):
        s = io.BytesIO()
        log = ProgressLog(s, "open-circle-packing", time.monotonic())
        log.response("A", 1, 0)
        log.observe("A", 1, {"candidate_error": "Oversized candidate"})
        log.response("B", 1, 22)
        log.observe("B", 1, {"candidate": json.dumps(constructions()["open-circle-packing"])})
        s.seek(0)
        p = score_progress(s)
        self.assertEqual(p["counts"], {"invalid": 1, "computed": 1})
        self.assertEqual((p["known_tokens"], p["missing_usage_responses"]), (0, 1))
        self.assertIsNone(p["best"]["tokens"])
        self.assertEqual(at_tokens(p, 10)["status"], "unknown_usage")

    def test_trailing_missing_usage_preserves_earlier_token_checkpoints(self):
        s = io.BytesIO()
        log = ProgressLog(s, "open-erdos-autocorrelation", time.monotonic())
        log.response("A", 1, 100)
        log.observe("A", 1, {"candidate": json.dumps({"weights": [1] * 200})})
        log.response("B", 1, 20)
        log.response("B", 2, 0)  # missing usage after 120 reported tokens
        p = score_progress(io.BytesIO(s.getvalue()))
        self.assertIsNone(p["tokens"])
        self.assertEqual((p["known_tokens"], p["missing_usage_responses"]), (120, 1))
        self.assertEqual(at_tokens(p, 99)["status"], "no_result")
        self.assertEqual(at_tokens(p, 110)["status"], "scored")
        self.assertEqual(at_tokens(p, 110)["best"]["value"], 2.0)
        self.assertEqual(at_tokens(p, 120)["status"], "scored")
        self.assertEqual(at_tokens(p, 121)["status"], "unknown_usage")
        # If a candidate arrives after the gap, budget == known_tokens is also unknown_usage.
        log.observe("B", 2, {"candidate": json.dumps({"weights": [1] * 100 + [0] * 100})})
        p2 = score_progress(io.BytesIO(s.getvalue()))
        self.assertEqual(at_tokens(p2, 119)["status"], "scored")
        self.assertEqual(at_tokens(p2, 120)["status"], "unknown_usage")

    def test_pending_review_checkpoint_never_exposes_provisional_best(self):
        task = "open-splay-optimality"
        src = self.cohort(task, [{"bound": 9, "proof": "first"}, {"bound": 4, "proof": "second"}])
        arc = self.seal(src)
        packets = self.root / "partial_reviews"
        analyze_cohort(arc, include_scores=True, reviews=ReviewPackets(packets, export=True))
        for path in sorted(packets.iterdir()):
            pkt = json.loads(path.read_bytes())
            if pkt["bound"] == "9":
                path.write_text(json.dumps({**pkt, "decision": "accepted", "reviewer": "ref", "reason": "ok"}))
        p = analyze_cohort(arc, include_scores=True, reviews=ReviewPackets(packets))["progress"]
        cp10 = at_tokens(p, 10)
        self.assertEqual(cp10["status"], "scored")
        self.assertEqual(cp10["best"]["value"], 9.0)
        cp25 = at_tokens(p, 25)
        self.assertEqual(cp25["status"], "pending_review")
        self.assertIsNone(cp25["best"])
        self.assertEqual(cp25["accepted_best"]["value"], 9.0)

    def test_review_binds_proof_task_value_and_archive_and_replays_in_submission_order(self):
        task = "open-splay-optimality"
        src = self.cohort(task, [{"bound": x, "proof": "fixture"} for x in (9, 4, 7, 2)])
        packets = self.root / "packets"
        with self.assertRaisesRegex(ValueError, "sealed"):
            analyze_cohort(src, include_scores=True, reviews=ReviewPackets(self.root))
        arc = self.seal(src)

        def cli(*extra):
            args = ["swarmorg-analyze", str(arc), "--score", "--at-tokens", "25", *map(str, extra)]
            with patch("sys.argv", args), patch("sys.stdout", new_callable=io.StringIO):
                main()

        cli("--export-reviews", packets)
        with self.assertRaises(FileExistsError):
            ReviewPackets(packets, export=True)
        for path in sorted(packets.iterdir(), reverse=True):
            original = json.loads(path.read_bytes())
            verdict = "rejected" if original["bound"] == "2" else "accepted"
            path.write_text(json.dumps({**original, "decision": verdict, "reviewer": "ref", "reason": "test"}))
        report = self.root / "summary.json"
        cli("--reviews", packets, "--json-out", report)
        progress = json.loads(report.read_bytes())[0]["progress"]
        self.assertEqual([c["value"] for c in progress["best_so_far"]], [9, 4])
        self.assertEqual(progress["at_tokens"]["best"]["value"], 4)
        self.assertEqual(progress["counts"], {"accepted": 3, "rejected": 1})
        self.assertIsNone(analyze_cohort(arc, include_scores=True)["progress"]["best"])
        good = json.loads(path.read_bytes())
        for field in ("task", "statement", "bound", "proof", "candidate_sha256", "archive_sha256", "reviewer", "reason"):
            path.write_text(json.dumps({**good, field: ""}))
            with self.subTest(field=field), self.assertRaises(ValueError):
                analyze_cohort(arc, include_scores=True, reviews=ReviewPackets(packets))

    def test_analyzer_corrects_old_all_limited_flag_without_mutating_evidence(self):
        src = self.cohort("open-collatz", [])
        path = src / "summary.json"
        summary = json.loads(path.read_bytes())
        summary.update(reason="all_finished", finished={"A": "context_limit", "B": "length"})
        path.write_text(json.dumps(summary))
        archive = self.seal(src)
        original = archive.read_bytes()
        row = analyze_cohort(archive, include_scores=True)
        self.assertFalse(row["complete"])
        self.assertEqual(row["reason"], "all_participants_limited")
        self.assertEqual(archive.read_bytes(), original)

    def test_shared_project_never_substitutes_for_registered_candidates(self):
        task = "open-circle-packing"
        src = self.cohort(task, [])
        data = json.dumps(constructions()[task]).encode()
        with tarfile.open(src / "project.tar.gz", "w:gz") as project:
            item = tarfile.TarInfo("project/candidate.json")
            item.size = len(data)
            project.addfile(item, io.BytesIO(data))
        row = analyze_cohort(src, include_scores=True)
        self.assertIsNone(row["progress"]["best"])
        self.assertNotIn("scores", row)
        (src / JOURNAL).unlink()
        with self.assertRaisesRegex(ValueError, "progress evidence"):
            analyze_cohort(src, include_scores=True)

        # An archive with a different protocol remains inspectable but cannot be scored here.
        reg = src / "registration.json"
        reg.write_text(json.dumps({"schema": "other", "task": task, "population": 2, "model_alias": "fixture"}))
        archive = self.seal(src)
        original = archive.read_bytes()
        self.assertNotIn("progress", analyze_cohort(archive))
        with self.assertRaisesRegex(ValueError, "original analyzer"):
            analyze_cohort(archive, include_scores=True)
        self.assertEqual(archive.read_bytes(), original)

    def test_unknown_progress_objective_is_rejected(self):
        header = {"schema": PROTOCOL, "task": "unknown", "objective": {}}
        with self.assertRaisesRegex(ValueError, "current objective"):
            score_progress(io.BytesIO(json.dumps(header).encode()))
