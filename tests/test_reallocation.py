"""Clock and attribution checks independent of any particular task vocabulary."""
from hashlib import sha256
import unittest

from swarmorg import reallocation as audit


def message(actor, decision, **reads):
    return dict(sender=actor, decision=decision, sent=decision+1, turn=decision//5+1,
                scope="direct", reads=reads)


class Decisions(unittest.TestCase):
    def setUp(self):
        self.log = dict(start=message("u", 1), plan=message("v", 5, u=10),
                        rival=message("w", 6, u=10), change=message("u", 12),
                        back=message("u", 19), confirm=message("u", 24))
        self.labels = [dict(id="start", commit="a"), dict(id="plan", propose={"u": "b"}),
                       dict(id="rival", propose={"u": "c"}), dict(id="change", commit="b", accept="plan")]

    def classify(self):
        return audit.classify(self.log, self.labels[::-1], ["u", "v", "w"], ["a", "b", "c"], 15)

    def test_decisions_require_receipt_before_response(self):
        events, _ = self.classify()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "explicit")
        self.assertEqual(events[0]["competing"], ["rival"])
        for reads in ({"u": 12}, {"u": 13}, {"w": 10}, {}):
            self.log["plan"]["reads"] = reads
            with self.assertRaises(ValueError):
                self.classify()

    def test_unattributed_rebalancing_and_reversal(self):
        del self.labels[-1]["accept"]
        self.assertEqual(self.classify()[0][0]["kind"], "aligned_only")
        self.log["plan"]["reads"]["u"] = 13
        self.assertEqual(self.classify()[0][0]["kind"], "unattributed")
        self.labels[-1]["crowding"] = True
        self.labels.extend([dict(id="confirm", commit="a"), dict(id="back", commit="a")])
        events, _ = self.classify()
        self.assertEqual(events[0]["kind"], "self_rebalance")
        self.assertTrue(events[1]["return_to_prior"])
        self.assertEqual(len(events), 2)

    def test_late_request_cannot_cause_preexisting_choice(self):
        del self.labels[-1]["accept"]
        self.log["plan"]["reads"]["u"] = 17
        self.labels.append(dict(id="confirm", commit="b", accept="plan"))
        events, same = self.classify()
        self.assertEqual([e["kind"] for e in events], ["unattributed"])
        self.assertEqual(same[0]["committed_seq"], 12)
        fates = audit.proposal_fates(self.log, self.labels, {("u", 5): 24})
        self.assertEqual([r["outcome"] for r in fates], ["already_committed", "different_choice"])

    def test_no_assent_imputed_from_missing_responses(self):
        self.log["rival"]["reads"].clear()
        rows = audit.proposal_fates(self.log, self.labels[:3], {})
        self.assertEqual([r["outcome"] for r in rows], ["no_opportunity", "unread"])
        rows = audit.proposal_fates(self.log, self.labels[:3], {("u", 9): 32})
        self.assertEqual(rows[0]["outcome"], "no_later_declaration")

    def test_self_proposals_wrong_projects_duplicates_and_stale_exposure(self):
        self.log["start"]["decision"] = 11
        self.assertEqual(self.classify()[0][0]["kind"], "earlier_exposure")
        for mapping in ({"v": "a"}, {"u": "d"}, {"other": "b"}, {"u": "a"}):
            self.labels[1]["propose"] = mapping
            with self.assertRaises(ValueError):
                self.classify()
        self.labels[1]["propose"] = {"u": "b"}
        self.labels.append(self.labels[0])
        with self.assertRaises(ValueError):
            self.classify()

    def test_no_double_credit_when_assignment_replaced(self):
        self.labels.append(dict(id="back", commit="a"))
        events, _ = self.classify()
        jobs = [dict(actor="u", valid=True, project="b", turn=3, seq=12, queued_ms=5, job_id="j1", strict=True, selected=False),
                dict(actor="u", valid=True, project="b", turn=40, seq=44, queued_ms=9, job_id="j2", strict=True, selected=True)]
        panel = audit.trajectories(["u"], jobs, 50)
        self.assertEqual(panel["u"]["stable"], "b")
        rows = audit.follow(events, jobs, panel, [], [], 50)
        self.assertTrue(rows[0]["superseded"])
        self.assertFalse(any(row["submitted"] for row in rows))

    def test_complementarity_requires_peer_gain_on_another_project(self):
        jobs = [dict(actor=a, valid=True, project=p, turn=t, seq=t+15, queued_ms=t, strict=t>25, selected=t>25,
                     job_id=f"j{i}") for i, (a, t, p) in enumerate(
                         [("u", 25, "b"), ("u", 26, "b"), ("v", 22, "c"), ("v", 27, "c")])]
        changes, _ = self.classify()
        for expected, target in ((True, "c"), (False, "b")):
            jobs[2]["project"] = jobs[3]["project"] = target
            panel = audit.trajectories(["u", "v"], jobs, 50)
            row, = audit.follow(changes, jobs, panel, [], [], 50)
            self.assertEqual(row["complementary"], expected)
            self.assertTrue(row["late_gain"])
            self.assertFalse(row["improving_relay"])

    def test_switches_use_submission_order_including_returns(self):
        jobs = [dict(actor="u", turn=i, seq=i, queued_ms=i, job_id=f"j{i}", project=p, valid=True,
                     public_quality="1", strict=False) for i, p in [(4, "a"), (1, "a"), (3, "b")]]
        jobs.append(dict(actor="u", turn=2, seq=2, queued_ms=2, job_id="j2", project="a", valid=False))
        panel = audit.trajectories(["u", "v"], jobs, 50)
        self.assertEqual([r["target"] for r in panel["u"]["changes"]], ["b", "a"])
        self.assertIsNone(panel["v"]["first_two_switch"])
        self.assertEqual(audit.switch_counts(jobs)["first_two_switch_share"], 1)
        self.assertIsNone(audit.switch_counts(jobs[:1])["first_two_switch_share"])

    def test_groups_freeze_before_late_outcomes_and_exclude_ties(self):
        groups = dict(early=[("a", "b"), ("a", "c")], early_components=[["a", "b", "c"]])
        panel = dict(a=dict(late={"x": 1}), b=dict(late={"x": 2}), c=dict(late={"x": 1, "y": 1}),
                     d=dict(late={"y": 2}), e=dict(late={}))
        rates = audit.contact_alignment(groups, panel)
        self.assertEqual(rates["reciprocal"], dict(eligible=1, same=1, rate=1.0))
        self.assertEqual(rates["all_pairs"]["rate"], 1/3)
        panel["b"]["late"] = {}
        self.assertIsNone(audit.contact_alignment(groups, panel)["within_component"]["rate"])

    def test_ongoing_work_is_distinct_from_a_plan(self):
        changes, _ = self.classify()
        panel = audit.trajectories(["u"], [], 50)
        work = [dict(seq=i, turn=i, actor="u", project=p)
                for i, p in [(0, "a"), (3, "a"), (10, "a"), (11, "b"), (12, "b"), (13, "b")]]
        row, = audit.follow(changes, [], panel, work, [], 50)
        self.assertTrue(row["preexisting_work"])
        self.assertEqual(row["prior_origin_turns"], [3])
        self.assertEqual(row["work_turns"], [13])

    def test_late_cues_cannot_erase_prior_interest(self):
        panel = {"u": {"changes": [dict(after="j2", target="b", seq=23)]}}
        row = dict(after="j2", target="b", cue="plan", cue_type="method", initiative="change")
        def check(work=None):
            return audit.switch_evidence([row], panel, self.log, work or [])[0]["timing"]
        self.assertEqual(check(), "cue_first")
        self.assertEqual(check([dict(actor="u", project="b", seq=7)]), "existing_interest")
        self.log["plan"]["reads"]["u"] = 16
        self.assertEqual(check(), "existing_interest")
        self.log["plan"]["reads"]["u"] = 23
        with self.assertRaises(ValueError):
            check()
        del row["cue"], row["cue_type"]
        self.assertEqual(check(), "initiative_only")
        row["after"] = "j1"
        with self.assertRaises(ValueError):
            check()

    def test_no_broadcast_or_late_read_in_reciprocal_group(self):
        messages = dict(x=message("u", 1, v=4), y=message("v", 2, u=5), z=message("w", 3, u=6),
                        a=message("u", 20, v=27), b=message("v", 21, u=28))
        messages["c"] = dict(message("u", 3, w=4), scope="public")
        clock = {(a, t): 8*t-7 for a in "uvw" for t in range(1, 5)}
        graph = audit.reciprocal_contacts(messages, "uvw", clock, 4)
        self.assertEqual(graph["early_components"], [["u", "v"]])
        self.assertEqual(graph["repeated"], [("u", "v")])
        messages["x"]["reads"]["v"] = 33
        self.assertFalse(audit.reciprocal_contacts(messages, "uvw", clock, 4)["repeated"])


class Files(unittest.TestCase):
    def test_open_and_visible_proposal_are_separate(self):
        body = "Please work on b.\n"
        digest = sha256(body.encode()).hexdigest()
        snapshot = dict(path="shared", inode=10, pid=9)
        log = [dict(snapshot, actor="v", event="project_open"),
               dict(snapshot, actor=None, event="project_close_write", sha256=digest)]
        note = dict(author="v", write_seq=2, text=body, propose={"u": "b"})
        opens = {6: [dict(actor="u", seq=4, sha256=digest)]}
        def inspect(stdout, seq):
            jobs = [dict(job_id="j1", seq=seq, actor="u", project="b", valid=True)]
            return audit.file_proposals([note], log, {6: stdout}, opens, jobs, "uv", ["a", "b"])[0]
        self.assertIsNone(inspect("truncated", 10)["receipt"])
        self.assertFalse(inspect(body, 5)["proposal_before_submission"])
        self.assertTrue(inspect(body, 7)["proposal_before_submission"])
        note["author"] = "u"
        with self.assertRaises(ValueError):
            inspect(body, 7)
        note.update(author="v", text="changed")
        with self.assertRaises(ValueError):
            inspect(body, 7)

    def test_exact_opens_and_distinctive_reuse_only(self):
        code = " ".join(f"variable{i}" for i in range(80))
        base = dict(job_id="j1", actor="v", seq=3, elapsed_ms=4, queued_ms=2, valid=True,
                    project="p", candidate_sha256="s", strict=False)
        child = dict(base, actor="u", seq=10, queued_ms=20, job_id="j2", strict=True, candidate_sha256="c")
        sources = {"j1": code, "j2": code + " addition", "j3": code}
        op = dict(actor="u", seq=6, elapsed_ns=10_000_000, sha256="s")
        links = audit.handoffs([base, child], [op, op], sources)
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0]["reuse"])
        previous = dict(base, job_id="j3", actor="w", candidate_sha256="b")
        self.assertFalse(audit.handoffs([base, previous, child], [op], sources)[0]["reuse"])
        for wrong in (dict(op, seq=10), dict(op, elapsed_ns=1), dict(op, actor="v"), dict(op, sha256="other")):
            self.assertFalse(audit.handoffs([base, child], [wrong], sources))

    def test_large_swarm_handoff_index_matches_pairwise_reference(self):
        import time
        jobs, opens, sources = [], [], {}
        for i in range(1, 161):
            actor = f"Research{(i % 32) + 1:02d}"
            jid = f"j{i}"
            proj = ("p1", "p2", "p3")[i % 3]
            if i > 36 and i % 4 == 0:
                prev = jobs[i - 37]
                proj = prev["project"]
                if prev["actor"] != actor:
                    opens.append(dict(actor=actor, seq=i * 10 - 5,
                                      elapsed_ns=(prev["elapsed_ms"] + 5) * 1_000_000,
                                      sha256=prev["candidate_sha256"]))
                body = sources[prev["job_id"]] + f" extra_tok_{i}"
            else:
                body = " ".join([f"common_{k}" for k in range(25)] + [f"u_{i}_{k}" for k in range(45)])
            sha = sha256(body.encode()).hexdigest()
            sources[jid] = body
            jobs.append(dict(job_id=jid, actor=actor, seq=i * 10, elapsed_ms=i * 100, queued_ms=i * 100 - 20,
                             valid=True, project=proj, candidate_sha256=sha, strict=bool(i % 2)))
        t0 = time.perf_counter()
        fast = audit.handoffs(jobs, opens, sources)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0)
        self.assertTrue(any(r["reuse"] for r in fast))
        # Verify exact match against direct set-difference definition.
        wins = {k: audit._windows(v) for k, v in sources.items()}
        for row in fast:
            src = next(j for j in jobs if j["job_id"] == row["source"])
            op = next(o for o in opens if o["seq"] == row["open_seq"] and o["actor"] == row["reader"])
            dist = wins[src["job_id"]].copy()
            for old in jobs:
                if old["actor"] != src["actor"] and old["queued_ms"] <= op["elapsed_ns"] / 1e6:
                    dist.difference_update(wins[old["job_id"]])
            expected = len(dist & wins[row["child"]])
            self.assertEqual(row["matching"], expected)
