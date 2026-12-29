"""Small synthetic decision and delivery histories for the offline replay."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from swarmorg import parallel_revisions as audit


def job(actor, decision, queued, delivered, record=False):
    return dict(actor=actor, seq=decision, decision_ns=decision * 1_000_000, strict=record,
                queue_order=queued, delivery_order=delivered, elapsed_ms=delivered)


def link(child, opened, decision, source="j1"):
    return dict(source=source, child=child, open_seq=opened, child_seq=decision, matching=30, windows=300)


class ParallelRevisions(unittest.TestCase):
    def setUp(self):
        self.jobs = {"j1": job("A", 1, 2, 3, True), "j2": job("B", 12, 13, 20, True),
                     "j3": job("C", 15, 16, 29, True)}
        self.links = [link("j3", 9, 15), link("j2", 7, 12)]

    def pairs(self, reads=None, threshold=10):
        return audit.overlaps(self.jobs, self.links, reads or {}, "j3", threshold)

    def test_overlap_and_pending_are_separate(self):
        pair, = self.pairs()
        self.assertEqual(pair["revisions"], ["j2", "j3"])
        self.assertTrue(pair["selected"])
        self.assertTrue(pair["both_pending"])
        self.assertEqual(pair["records"], 2)
        self.jobs["j3"]["queue_order"] = 21
        self.assertFalse(self.pairs()[0]["both_pending"])
        self.links[0]["open_seq"] = 13
        self.assertFalse(self.pairs())

    def test_same_reader_separate_sources_and_ineligible_jobs(self):
        self.jobs["j3"]["actor"] = "B"
        self.assertFalse(self.pairs())
        self.jobs["j3"]["actor"] = "C"
        self.links[0]["source"] = "j4"
        self.jobs["j4"] = dict(self.jobs["j1"])
        self.assertFalse(self.pairs())
        self.links[0]["source"] = "j1"
        del self.jobs["j1"]
        self.assertFalse(self.pairs())

    def test_thresholds_and_minimum_matching_windows(self):
        self.assertTrue(self.pairs())
        self.assertFalse(self.pairs(threshold=15))
        self.links[0]["matching"] = 29
        self.assertFalse(self.pairs(threshold=5))

    def test_later_record_must_follow_own_result_and_match_same_source(self):
        self.jobs["j2"]["strict"] = self.jobs["j3"]["strict"] = False
        for seq in (19, 20, 21, 29, 30):
            self.jobs["j4"] = job("B", seq, seq + 1, 42, True)
            self.links = self.links[:2] + [link("j4", 7, seq)]
            pair, = self.pairs()
            self.assertEqual(pair["records"], 0)
            self.assertEqual(pair["later_records"], ["j4"] if seq > 20 else [])
            self.assertEqual(pair["after_both"], ["j4"] if seq > 29 else [])
        self.links[-1]["source"] = "j5"
        self.jobs["j5"] = dict(self.jobs["j1"])
        self.assertFalse(self.pairs()[0]["later_records"])

    def test_shared_direct_message_requires_two_receipts_before_decisions(self):
        message = dict(id="m1", sender="A", recipients=["B", "C"], scope="direct", t_s=.006)
        receipts = [dict(op="read", actor=a, t_s=t, messages=[dict(id="m1", sender="A")])
                    for a, t in (("B", .008), ("C", .010), ("B", .025))]

        def shared():
            reads = audit.direct_reads(dict(messages=[message], receipts=receipts))
            return self.pairs(reads)[0]["shared_messages"]

        self.assertEqual(shared(), ["m1"])
        receipts[1]["t_s"] = .015
        self.assertFalse(shared())
        receipts[1]["t_s"] = .010
        message["t_s"] = .003
        self.assertFalse(shared())
        message.update(t_s=.006, scope="public")
        self.assertFalse(shared())
        message.update(scope="direct", recipients=["C"])
        with self.assertRaises(ValueError):
            shared()

    def test_first_pair_is_outcome_blind_and_teams_count_once(self):
        self.jobs["j2"]["strict"] = False
        self.jobs["j4"] = job("D", 18, 19, 31, True)
        self.links.insert(0, link("j4", 10, 18))
        rows = [dict(cell="team", valid=4, compared=3, pairs={"10": self.pairs()}) for _ in range(2)]
        self.assertEqual(audit.summarize(rows)["both_records"], dict(projects=2, teams=1))
        self.assertEqual(audit.summarize(rows, first=True)["both_records"], dict(projects=0, teams=0))
        self.assertEqual(audit.summarize(rows, first=True)["any_record"], dict(projects=2, teams=1))

    def test_manifest_rejects_tampering_and_path_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cell").mkdir()
            (root / "cell/registration.json").write_bytes(b"{}")
            for path in ("cell/registration.json", "../registration.json"):
                (root / "SHA256SUMS").write_text(f"{sha256(b'other').hexdigest()}  {path}\n")
                with self.assertRaisesRegex(ValueError, "Checksum mismatch|unsafe path"):
                    audit.replay(root)
