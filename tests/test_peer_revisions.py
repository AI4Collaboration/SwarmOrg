"""Offline fixtures for public handoffs and project selection."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from swarmorg import evidence, peer_revisions as audit, portfolio, run


def link(source, child, matching=30, windows=300):
    return dict(source=source, child=child, matching=matching, windows=windows,
                reuse=matching >= 30 and matching * 10 >= windows)


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.jobs = {"j3": dict(actor="B", seq=9), "j4": dict(actor="B", seq=8)}
        self.before = {"j3": dict(queued="j1", delivered="j2"),
                       "j4": dict(queued="j1", delivered="j1")}
        self.q = {"j1": 10, "j2": 20, "j3": 15, "j4": 12}

    def count(self, links, selected="j2", **kw):
        return audit.count_revisions(self.jobs, links, self.q, self.before, selected, **kw)

    def test_journal_order_even_with_equal_timestamps(self):
        events = [dict(job_id=jid, project=p, phase=phase, elapsed_ms=5)
                  for jid, p, phase in [
                      ("j1", "a", "queued"), ("j1", "a", "delivered"),
                      ("j2", "a", "queued"), ("j3", "a", "queued"),
                      ("j2", "a", "delivered"), ("j4", "b", "queued"),
                      ("j4", "b", "delivered"), ("j3", "a", "delivered")]]
        before, leaders = audit.incumbents(events, {"j1", "j2", "j4"})
        self.assertEqual(leaders, {"a": "j2", "b": "j4"})
        self.assertEqual((before["j3"]["queued"], before["j3"]["delivered"]), ("j1", "j2"))
        row = self.count([link("j1", "j3")])
        self.assertEqual((row["beat_source"], row["beat_at_queue"], row["beat_at_delivery"]), (1, 1, 0))

    def test_one_child_compared_to_strongest_matching_source(self):
        self.before["j3"]["queued"] = "j2"
        links = [link("j1", "j3"), link("j2", "j3"), link("j2", "j3")]
        row = self.count(links)
        self.assertEqual((row["revisions"], row["multiple_sources"], row["beat_source"]), (1, 1, 0))
        self.assertEqual(self.count(links[:1])["beat_at_queue"], 0)

    def test_selected_tie_is_not_a_new_record(self):
        self.q["j3"] = self.q["j2"]
        row = self.count([link("j1", "j3")], selected="j3")
        self.assertEqual((row["beat_at_delivery"], row["selected_revisions"], row["selected_ties"]), (0, 1, 1))

    def test_first_revision_uses_decision_order(self):
        row = self.count([link("j1", "j3"), link("j1", "j4")], first=True)
        self.assertEqual((row["revisions"], row["beat_at_delivery"]), (1, 1))

    def test_share_threshold_and_minimum_window_count(self):
        self.assertEqual(self.count([link("j1", "j3", 29, 35)], percent=5)["revisions"], 0)
        self.assertEqual(self.count([link("j1", "j3")])["revisions"], 1)
        self.assertEqual(self.count([link("j1", "j3")], percent=15)["revisions"], 0)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = self.root / "team"
        folder.mkdir()
        tasks = ["ale-ahc002", "open-cap-set"]
        obj = portfolio.manifest(tasks, run.load_config()["portfolio"])
        cell = dict(id="cell", tasks=tasks, population=2, arm="interactive")
        reg = dict(task="portfolio", schema="swarmorg-v5", size_cell=cell, objective=obj,
                   population=2, interaction_arm="interactive", catalog_id="mock")
        (folder / "registration.json").write_text(json.dumps(reg))
        events = [dict(schema=reg["schema"], task="portfolio", objective=obj)]
        source = " ".join(f"item_{i}" for i in range(80))
        for jid, actor, turn, text, score in [("j1", "A", 1, source, 50), ("j2", "B", 2, source + " more", 51)]:
            if actor == "B":
                events.append(dict(actor="B", turn=1, response_tokens=1))
            events.append(dict(actor=actor, turn=turn, response_tokens=1))
            common = dict(actor=actor, turn=turn, project=tasks[0], text=text,
                          candidate_sha256=sha256(text.encode()).hexdigest())
            details = dict(quality_metric="total_score", total_score=score, n_cases=20)
            verdict = dict(valid=True, score=score, details=details)
            for phase in ("queued", "started", "computed", "delivered"):
                fields = common if phase == "queued" else dict(verdict=verdict) if phase == "delivered" else {}
                events.append(dict(job_id=jid, phase=phase, **fields))
        times = [0, 1, 2, 3, 4, 5, 6, 12, 13, 14, 15, 16]
        journal = [dict(row, elapsed_ms=t) for t, row in zip(times, events, strict=True)]
        (folder / "progress.jsonl").write_text("".join(json.dumps(r) + "\n" for r in journal))
        timeline = []

        def stamp(actor, turn, event, **kw):
            seq = len(timeline) + 1
            timeline.append(dict(actor=actor, turn=turn, event=event, seq=seq,
                                 elapsed_ns=[1, 6, 7, 8, 9, 12, 17, 18][seq - 1] * 1_000_000, **kw))

        stamp("A", 1, "response")
        stamp("B", 1, "response")
        stamp("B", 1, "tool_start", tool="bash", call_id="read")
        stamp("B", 1, "project_open", path="file", snapshot="hashed", sha256=sha256(source.encode()).hexdigest(),
              inode=1, bytes=len(source), mtime_ns=1, ctime_ns=1, pid=1)
        stamp("B", 1, "tool_end", call_id="read", start_seq=3)
        stamp("B", 2, "response")
        stamp("A", 1, "exit")
        stamp("B", 2, "exit")
        (folder / "timeline.jsonl").write_text("".join(json.dumps(r) + "\n" for r in timeline))
        (self.root / "SHA256SUMS").write_text("".join(
            f"{evidence.file_sha256(p)}  team/{p.name}\n" for p in folder.iterdir()))

    def test_exact_open_to_final_version_in_release_and_seal(self):
        result = audit.replay(self.root, per_project=True)
        self.assertEqual(len(result["projects"]), 1)
        row = result["projects"][0]
        self.assertEqual((row["valid"], row["compared"], row["10"]["selected_revisions"]), (2, 1, 1))
        self.assertEqual(result["by_size"]["2"]["10"]["beat_at_delivery"], 1)
        summary = dict(complete=True, usage={"A": dict(responses=1), "B": dict(responses=2)},
                       served_models={"mock": 3})
        (self.root / "team/summary.json").write_text(json.dumps(summary))
        evidence.archive_cohort(self.root / "team", self.root / "archives", remove_source=False)
        self.assertEqual(audit.replay(self.root / "archives")["summary"], result["summary"])

    def test_reject_changed_progress(self):
        (self.root / "team/progress.jsonl").write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            audit.replay(self.root)

    def test_reject_unfinished_default_pilot(self):
        from swarmorg import portfolio_pilot
        path = self.root / "pilot"
        path.mkdir()
        (path / "plan.json").write_text(json.dumps(portfolio_pilot.plan()))
        with self.assertRaisesRegex(ValueError, "Incomplete default pilot"):
            audit.replay(path)
