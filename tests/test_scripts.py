"""Offline checks for archive publication and failure-safe figure generation."""
import hashlib
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_sync_validates_seals_and_compares_content(self):
        plan = runpy.run_path(str(SCRIPTS / "sync-hf.py"))["plan_uploads"]
        source = self.root / "source"
        source.mkdir()
        (source / "sample.tar.gz").write_bytes(b"abc")
        (source / "sample.archive.json").write_text(json.dumps({
            "archive": "sample.tar.gz", "archive_bytes": 3,
            "archive_sha256": hashlib.sha256(b"abc").hexdigest(),
        }))
        (source / "index.json").write_text("[1]")
        (source / "run.log").write_text("operator log")
        (source / "unsealed.tar.gz").write_bytes(b"unsealed")
        remote = {}

        def uploads():
            # Use exact file bytes as a stand-in for Xet's local content hash.
            def hashes(paths):
                return [SimpleNamespace(hash=Path(p).read_bytes()) for p in paths]
            return plan(source, "test", remote, self.root / "snapshots", hashes)

        groups = uploads()
        self.assertEqual([[dest for _, dest in g] for g in groups],
                         [["test/sample.tar.gz"], ["test/sample.archive.json"], ["test/index.json"]])
        for group in groups:
            for path, dest in group:
                remote[dest] = SimpleNamespace(xet_hash=path.read_bytes())
        self.assertEqual(uploads(), [[], [], []])
        (source / "index.json").write_text("[2]")
        self.assertEqual(uploads()[2][0][0].read_bytes(), b"[2]")
        remote["test/sample.tar.gz"].xet_hash = b"xyz"
        with self.assertRaisesRegex(ValueError, "overwrite"):
            uploads()
        (source / "sample.tar.gz").write_bytes(b"xyz")
        with self.assertRaisesRegex(ValueError, "checksum"):
            uploads()
        (source / "sample.tar.gz").unlink()
        with self.assertRaisesRegex(ValueError, "Missing regular archive"):
            uploads()

    def test_renderer_failure_preserves_previous_set(self):
        main = runpy.run_path(str(SCRIPTS / "make-figures.py"))["main"]
        old = self.root / "fig1_framework.png"
        old.write_bytes(b"original")

        def render(html, png, pdf, *_):
            self.assertTrue((html.parent / "assets/finding-agents.svg").is_file())
            if "fig2" in html.name:
                raise RuntimeError("second render failed")
            png.write_bytes(b"new")
            pdf.write_bytes(b"new")

        with patch.dict(main.__globals__, _render_chrome=render), \
             patch("sys.argv", ["make-figures", "--out", str(self.root)]), \
             self.assertRaisesRegex(RuntimeError, "second render failed"):
            main()
        self.assertEqual(list(self.root.iterdir()), [old])
        self.assertEqual(old.read_bytes(), b"original")
