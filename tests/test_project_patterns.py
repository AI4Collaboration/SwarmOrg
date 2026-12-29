"""Small exact examples for the offline project replay. No model, grader or archive needed."""
from hashlib import sha256
from itertools import permutations, product
import gzip
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import unittest

from swarmorg import project_patterns as patterns


class ProjectPatterns(unittest.TestCase):
    def test_exact_expectation_against_all_shuffles(self):
        for actors, labels, cut in (("aabcc", "xyzzx", 3), ("aabcc", "xyzzx", 5),
                                   ("abac", "xxyy", 2), ("abc", "xxx", 1), ("abbc", "zyyx", 1)):
            def events(order):
                return [(a, i + 1, p) for i, (a, p) in enumerate(zip(actors, order))]

            def fraction(order):
                a, b, c = patterns.portfolios(events(order)).values()
                return mean([not a & b, not b & c, not a & c])

            orders = product(permutations(labels[:cut]), permutations(labels[cut:]))
            result = patterns.separation(events(labels), cut)
            self.assertAlmostEqual(result["comparison"], mean(fraction(u + v) for u, v in orders))
            self.assertEqual(result["observed"], fraction(labels))
        self.assertIsNone(patterns.separation([("a", 1, "x")], 1))

    def test_separate_submissions_can_overlap_in_local_work(self):
        submitted = {"a": {"p"}, "b": {"q"}, "c": {"q"}, "d": {"r"}}
        work = {"a": {1: "p", 2: "q"}, "b": {3: "q", 4: "q"},
                "c": {1: "r", 2: "r"}, "d": {1: "r"}}
        self.assertEqual(patterns.local_separation(submitted, work),
                         dict(separate_pairs=2, shared_pairs=1, observed=.5, comparison=1))
        self.assertIsNone(patterns.local_separation({"b": {"q"}, "c": {"q"}}, work))
        self.assertIsNone(patterns.first_project([("p", "p")]))
        first = patterns.first_project([("p", "p"), ("q", "q"), ("p", "p")])
        self.assertAlmostEqual(first["comparison"], 5/9)

    def test_first_attempt_excludes_submission_turns_and_failed_attempts(self):
        def messages(turn, kind, args, result):
            return [dict(role="assistant", _clock=dict(turn=turn, seq=2*turn, elapsed_ns=1),
                         tool_calls=[dict(id="call", function=dict(name=kind, arguments=json.dumps(args)))]),
                    dict(role="tool", tool_call_id="call", content=json.dumps(result),
                         _clock=dict(turn=turn, seq=2*turn+1, elapsed_ns=2))]

        tr = messages(1, "bash", {"command": "python solver.py project-a"}, {"exit_code": 0})
        tr += messages(2, "submit_evaluation", {}, {"ok": False})
        tr += messages(3, "submit_evaluation", {}, {"ok": True, "task": "project-a",
                                                    "job_id": "j1", "reused": True})
        stamps = {2*t+k: ("b", t, k+1, "call" if k else None) for t in (1, 2, 3) for k in (0, 1)}
        jobs = {"j1": dict(project="project-a", actor="a", valid=True)}
        work, extra, choice = patterns._activity("b", tr, ["project-a"], jobs, stamps, set())
        self.assertEqual(work, {1: "project-a"})
        self.assertEqual(extra, [("b", 3, "project-a")])
        self.assertIsNone(choice)

    def test_two_directions_need_not_form_a_return(self):
        submitted = {"a": {"x", "y"}, "b": {"x", "y"}, "c": {"x"}}
        forward = dict(origin="a", reader="b", project="x", source="j1", child="j2",
                       child_seq=4, reuse=True, matching=30, windows=300)
        reverse = dict(forward, origin="b", reader="a", source="j3", child="j4", child_seq=9)
        miss = dict(forward, reader="c", child="j5", reuse=False, matching=29, windows=100)
        rows = [forward, forward, reverse, miss]
        def stats(t=10):
            return patterns.reuse_patterns(submitted, {"x"}, rows, t)
        self.assertEqual(stats(), dict(shared=3, unclassified=1, below=1, one_way=0,
                                       two_way=1, connected_return=0))
        reverse["source"] = "j2"
        self.assertEqual(stats()["connected_return"], 1)
        self.assertEqual(stats(15)["below"], 2)
        self.assertEqual(stats(5)["below"], 1)

    def test_reopening_requires_later_turn_before_next_decision(self):
        def op(seq, turn, digest):
            return dict(actor="b", turn=turn, seq=seq, sha256=digest)
        opens = [op(1, 1, "a"), op(2, 1, "c"), op(3, 1, "c"), op(5, 2, "a"), op(9, 3, "c")]
        a = dict(reader="b", project="x", open_seq=1, child_seq=7, child="j3", reuse=True)
        c = dict(a, open_seq=2, reuse=False)
        self.assertIsNone(patterns.reopening([a], opens))
        rows = [c, a, dict(c, child_seq=12, child="j5")]
        self.assertEqual(patterns.reopening(rows, opens), dict(sets=1, observed=1, comparison=0))
        self.assertIsNone(patterns.reopening([a, dict(c, project="y")], opens))


class Release(unittest.TestCase):
    def test_small_release_and_checksum(self):
        projects = {p: {"objective": {"verification": "docker_eval"}} for p in "xyz"}
        cell = dict(id="test", arm="interactive", tasks=list(projects), population=2, model="test", bundle=1)
        files = {"registration.json": json.dumps(dict(size_cell=cell, max_turns_per_agent=4,
                                                      objective=dict(projects=projects))).encode()}
        timeline, progress = [], []
        for i, actor in enumerate("ab", 1):
            seq = len(timeline) + 1
            jid, project = f"j{i}", "xy"[i-1]
            stamp = dict(turn=1, actor=actor, elapsed_ns=i)
            timeline.extend([dict(stamp, event="response", seq=seq),
                             dict(stamp, event="tool_start", tool="submit_evaluation", call_id="c", seq=seq+1),
                             dict(stamp, event="tool_end", start_seq=seq+1, call_id="c", seq=seq+2),
                             dict(stamp, event="exit", seq=seq+3)])
            text = "private-" + actor
            progress.extend([dict(phase="queued", actor=actor, turn=1, job_id=jid, project=project,
                                  text=text, candidate_sha256=sha256(text.encode()).hexdigest(), elapsed_ms=i),
                             dict(phase="delivered", job_id=jid, verdict=dict(valid=True), elapsed_ms=i)])
            tr = [dict(role="assistant", _clock=dict(stamp, seq=seq),
                       tool_calls=[dict(id="c", function={"name": "submit_evaluation"})]),
                  dict(role="tool", _clock=dict(stamp, seq=seq+2), tool_call_id="c",
                       content=json.dumps(dict(ok=True, task=project, job_id=jid)))]
            files[f"transcripts/{actor}.json.gz"] = gzip.compress(json.dumps(tr).encode())
        for name, rows in (("timeline", timeline), ("progress", progress)):
            files[name + ".jsonl"] = b"\n".join(json.dumps(row).encode() for row in rows)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = []
            for name, data in files.items():
                path = root / "cell" / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(data)
                manifest.append(f"{sha256(data).hexdigest()}  cell/{name}")
            (root / "SHA256SUMS").write_text("\n".join(manifest))
            report = patterns.replay(root)
            self.assertEqual(report["summary"]["separation"]["disjoint"], 1)
            self.assertEqual(report["summary"]["first_project"]["teams"], 0)
            self.assertIsNone(report["summary"]["reopening"]["observed"])
            self.assertNotIn("private-", json.dumps(report))
            (root / "cell/timeline.jsonl").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                patterns.replay(root)
