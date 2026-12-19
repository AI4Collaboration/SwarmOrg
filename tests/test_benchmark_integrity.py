"""Evidence checks for dev/private separation, data drift and cached verdicts."""
import io
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from swarmorg import benchmarks
from swarmorg.eval_worker import BenchmarkError, verify_assets
from swarmorg.evidence import file_sha256, write_json


class BenchmarkIntegrityTests(unittest.TestCase):
    def setUp(self):
        repo = Path(__file__).resolve().parents[1]
        with patch.object(sys, "path", sys.path.copy()):
            self.prepare = runpy.run_path(str(repo / "scripts/prepare-benchmarks"))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pub, self.priv = root / "dev", root / "private"
        self.pub.mkdir()
        self.priv.mkdir()
        self.prepare["_write_dev_helpers"](self.pub)
        self.prepare["_manifest"](self.pub, {"adrs_commit": self.prepare["ADRS_COMMIT"],
                                               "ale_sha256": self.prepare["ALE_SHA256"]})
        (self.priv / "one.txt").write_text("fixture")
        self.public_sha = file_sha256(self.pub / "manifest.json")
        self.prepare["_manifest"](self.priv, {"public_manifest_sha256": self.public_sha})
        self.image = self.enterContext(patch.object(benchmarks, "resolve_docker_image", return_value="image-a"))
        self.start = self.enterContext(patch.object(benchmarks.subprocess, "Popen", side_effect=self._proc))

    def _proc(self, *args, **kwargs):
        proc = Mock(stdin=io.StringIO(), stdout=io.StringIO('{"valid":true,"score":0}\n'), stderr=io.StringIO())
        proc.poll.return_value = None
        return proc

    def test_no_stale_worker_or_cross_split_reuse(self):
        self.prepare["_verify_pair"](self.pub, self.priv)
        (self.pub / "eval_worker.py").write_text("outdated")
        with self.assertRaisesRegex(BenchmarkError, "checksum"):
            self.prepare["_verify_pair"](self.pub, self.priv)
        meta = self.prepare["_manifest"](self.pub, {"adrs_commit": self.prepare["ADRS_COMMIT"],
                                                     "ale_sha256": self.prepare["ALE_SHA256"]})
        self.assertTrue(meta["files"])
        with self.assertRaisesRegex(BenchmarkError, "match"):
            self.prepare["_verify_pair"](self.pub, self.priv)
        self.prepare["_manifest"](self.priv, {"public_manifest_sha256": file_sha256(self.pub / "manifest.json")})
        with self.assertRaisesRegex(BenchmarkError, "match"):
            self.prepare["_verify_pair"](self.pub, self.priv)

    def test_modified_missing_extra_and_linked_data_all_fail(self):
        src = self.priv / "one.txt"
        extra = self.priv / "new.txt"
        extra.write_text("additional case")
        with self.assertRaisesRegex(BenchmarkError, "checksum"):
            verify_assets(self.priv, private=True)
        extra.unlink()
        src.write_text("changed")
        with self.assertRaisesRegex(BenchmarkError, "checksum"):
            verify_assets(self.priv, private=True)
        src.unlink()
        with self.assertRaisesRegex(BenchmarkError, "Missing"):
            verify_assets(self.priv, private=True)
        src.symlink_to(self.pub / "manifest.json")
        with self.assertRaisesRegex(BenchmarkError, "symlink"):
            verify_assets(self.priv, private=True)

    def test_workers_use_pinned_image_and_only_private_has_a_holdout_mount(self):
        with benchmarks.BenchmarkEvaluator(self.priv) as ev:
            for split in ("dev", "private"):
                self.assertEqual(ev.evaluate("adrs-llm-sql", split, "fixture")["score"], 0)
                command = self.start.call_args.args[0]
                self.assertIn("image-a", command)
                self.assertEqual(command[command.index("--public-manifest") + 1], self.public_sha)
                self.assertIn(ev.worker_sha256, command)
                self.assertIn("--network=none", command)
                self.assertEqual("/opt/swarmorg/private" in " ".join(command), split == "private")
        self.assertEqual(self.start.call_count, 2)

    def test_cache_bound_to_image_worker_code_and_split(self):
        for i, image in enumerate(("image-a", "image-a", "image-b", "image-b")):
            self.image.return_value = image
            with benchmarks.BenchmarkEvaluator(self.priv) as ev:
                if i == 3:
                    ev.worker_sha256 = "f" * 64
                with self.assertRaisesRegex(ValueError, "digest"):
                    ev.evaluate("adrs-llm-sql", "dev", "fixture", digest="stale")
                ev.evaluate("adrs-llm-sql", "dev", "fixture")
                self.assertEqual(self.start.call_count, [1, 1, 2, 3][i])

    def test_worker_failure_and_bad_cache_are_not_candidate_results(self):
        task = "ale-ahc002"
        with benchmarks.BenchmarkEvaluator(self.priv) as ev:
            dead = self._proc()
            dead.stdout = io.StringIO("")
            dead.stderr = io.StringIO("Mismatched public benchmark")
            with patch.object(ev, "_ensure_worker", return_value=dead), patch.object(ev, "_terminate"):
                with self.assertRaisesRegex(RuntimeError, "Mismatched public"):
                    ev.evaluate(task, "private", "fixture")
            self.assertFalse(ev._cache)
            ev.evaluate(task, "private", "fixture")
        cached = json.loads(ev.cache_path.read_bytes())
        cached[next(iter(cached))]["score"] = "NaN"
        write_json(ev.cache_path, cached)
        with benchmarks.BenchmarkEvaluator(self.priv) as ev, self.assertRaisesRegex(ValueError, "finite"):
            ev.evaluate(task, "private", "fixture")
