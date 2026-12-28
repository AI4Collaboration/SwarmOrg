"""Evidence checks for dev/private separation, data drift and cached verdicts."""
import io
import json
import os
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
        self.prepare["_manifest"](self.priv, {"edition": "calibration", "public_manifest_sha256": self.public_sha})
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
        self.prepare["_manifest"](self.priv, {"edition": "calibration", "public_manifest_sha256": file_sha256(self.pub / "manifest.json")})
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

    def test_sealing_keeps_dev_fixed_and_excludes_old_cases_and_cached_verdicts(self):
        from swarmorg.eval_worker import _adrs_cases
        # Keep the generator independent of any private files or upstream download.
        source = self.priv / "adrs/cloudcast/test"
        source.mkdir(parents=True)
        (source / "inter_agz.json").write_text("{}")
        tx = self.priv / "adrs/txn_scheduling"
        tx.mkdir()
        (tx / "test_workloads.py").write_text("WORKLOAD_3 = 'legacy'")
        public = self.pub / "adrs/cloudcast/profiles"
        public.mkdir(parents=True)
        nodes = [f"{p}:zone{i}" for p in ("aws", "azure", "gcp") for i in range(16)]
        for name, header in [("cost", "src,dest,cost"), ("throughput", "src_region,dst_region,throughput_sent")]:
            (public / f"{name}.csv").write_text(header + "\n" + "".join(
                f"{a},{b},1\n" for a in nodes for b in nodes if a != b))
        self.prepare["_manifest"](self.pub, {"adrs_commit": self.prepare["ADRS_COMMIT"],
                                             "ale_sha256": self.prepare["ALE_SHA256"]})
        dev = file_sha256(self.pub / "manifest.json")
        self.prepare["_manifest"](self.priv, {"public_manifest_sha256": dev, "edition": "calibration"})
        (self.priv / ".eval-cache.json").write_text("{}")
        digest = file_sha256(self.priv / "manifest.json")
        seal = self.prepare["_seal"]
        sealed = self.priv.parent / "fresh"
        seal(self.pub, self.priv, sealed)
        first, data = verify_assets(sealed, private=True)
        self.assertEqual(data["edition"], "sealed")
        with patch("sys.argv", ["prepare-benchmarks", "--force", "--public-out", str(self.pub),
                               "--private-out", str(sealed)]), patch("sys.stderr", io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                self.prepare["main"]()
            self.assertIn("replace a sealed edition", err.getvalue())
        self.assertEqual(data["calibration_sha256"], digest)
        self.assertEqual(verify_assets(self.priv, private=True)[0], digest)
        self.assertEqual(verify_assets(self.pub)[0], dev)
        self.assertEqual(data["public_manifest_sha256"], dev)
        self.assertFalse((sealed / ".eval-cache.json").exists())
        self.assertEqual((sealed / "one.txt").read_text(), "fixture")
        self.assertEqual(tuple(sorted(p.name for p in (sealed / "adrs/cloudcast/test").glob("*.json"))),
                         _adrs_cases("adrs-cloudcast", "private", sealed=True))
        text = (sealed / "adrs/txn_scheduling/test_workloads.py").read_text()
        self.assertNotIn("WORKLOAD_3", text)
        self.assertEqual(text.count("WORKLOAD_TEST_"), 12)
        with self.assertRaises(BenchmarkError):
            seal(self.pub, self.priv, sealed)
        with self.assertRaises(BenchmarkError):
            seal(self.pub, self.priv, self.priv / "nested")
        with self.assertRaises(BenchmarkError):
            seal(self.pub, sealed, sealed.parent / "again")
        other = sealed.parent / "second"
        seal(self.pub, self.priv, other)
        second, alt = verify_assets(other, private=True)
        self.assertNotEqual(first, second)
        for k in ("adrs/cloudcast/test/extra_00.json", "adrs/txn_scheduling/test_workloads.py"):
            self.assertNotEqual(data["files"][k], alt["files"][k])

    def test_stale_schema_and_unknown_edition_are_rejected(self):
        for bad in ({"schema": "swarmorg-benchmarks-v1"}, {"edition": "unknown"}):
            self.prepare["_manifest"](self.priv, {"public_manifest_sha256": self.public_sha,
                                                   "edition": "calibration", **bad})
            with self.assertRaises(BenchmarkError):
                verify_assets(self.priv, private=True)


from tests._docker import docker_test


@docker_test
class SealedDockerIntegrationTests(unittest.TestCase):
    def test_disposable_seal_scores_only_new_scenarios(self):
        """Smoke-test a disposable edition, never the study owner's sealed split."""
        import subprocess

        repo = Path(__file__).resolve().parents[1]
        calibration = repo.parent / "swarmorg-benchmarks-private"
        # A temporary sibling uses the same Docker mount semantics as formal scoring.
        scratch_parent = repo.parent if os.access(repo.parent, os.W_OK) else None
        with tempfile.TemporaryDirectory(dir=scratch_parent) as td:
            root = Path(td) / "private"
            subprocess.run([sys.executable, "-B", str(repo / "scripts/prepare-benchmarks"),
                            "--seal-from", str(calibration), "--private-out", str(root)],
                           check=True, capture_output=True)
            with benchmarks.BenchmarkEvaluator(root) as ev:
                self.assertEqual(ev.edition, "sealed")
                self.assertNotEqual(ev.manifest_sha256, benchmarks.verify_private_benchmarks(calibration))
                for task, code, prefix in [
                    ("adrs-cloudcast", """from broadcast import BroadCastTopology
def search_algorithm(src, dsts, G, num_partitions):
    topo = BroadCastTopology(src, dsts, num_partitions)
    for dst in dsts:
        for i in range(num_partitions):
            topo.set_dst_partition_paths(dst, i, [[src, dst, G[src][dst]]])
    return topo
""", "extra_"),
                    ("adrs-txn-scheduling", "def schedule_transactions(w): return list(range(w.num_txns))",
                     "WORKLOAD_TEST_"),
                ]:
                    result = ev.evaluate(task, "private", code)
                    self.assertTrue(result["valid"], result)
                    details = result["details"]
                    self.assertEqual(len(details["case_values"]), 12)
                    self.assertEqual(len(set(details["case_ids"])), 12)
                    self.assertTrue(all(k.startswith(prefix) for k in details["case_ids"]))
