import unittest
from itertools import permutations
from math import log2
from statistics import mean

from swarmorg.episodes import Work, divide, episodes, labels, measure, predictive_gain, score_variants


class EpisodeTests(unittest.TestCase):
    def test_common_interface(self):
        self.assertEqual(labels("cat /var/tmp/exports/project/x.py"), ())
        self.assertEqual(labels("cp /var/tmp/exports/project/x.py /workspace/b.py", changed=True), ())
        self.assertEqual(labels("cat task.md"), ("inspect",))
        self.assertEqual(labels("python3 -m unittest"), ("check",))
        self.assertEqual(labels("cat > foo.py <<'END'\nprint(1)\nEND\npython3 foo.py", True),
                         ("implement", "compute", "candidate"))
        self.assertEqual(labels("python3 /var/tmp/exports/project/x.py\nmake"), ("compute",))

    def test_boundaries_and_retries(self):
        actions = [Work("A", 1, 2, 1, 1, ("implement",)), Work("B", 2, 3, 1, 1, ("compute",)),
                   Work("A", 4, 5, 2, 2, ("compute",), False, 1, 1),
                   Work("A", 6, 7, 3, 3, ("check",)), Work("A", 8, 9, 4, 4, ("inspect",), False)]
        result = episodes(actions)
        self.assertEqual(len(result), 3)
        self.assertEqual((result[0].tags, result[0].commands, result[0].failures),
                         (("implement", "compute", "check"), 3, 1))
        windows = divide(result, 10, 2)
        self.assertNotIn("A", windows[0])  # crosses the boundary
        self.assertNotIn("A", windows[1])  # failed only
        self.assertEqual(divide(result, 10, 2, failed=True)[1]["A"], [("inspect",)])
        self.assertEqual(windows[0]["B"], [("compute",)])

    def test_closed_form_whole_identity_reference(self):
        actors = ["a", "b", "c"]
        w = {u: [(u,)] * 3 for u in actors}
        result = predictive_gain(w, w, actors, actors)
        sims = [mean(log2(((3 if i == j else 0) + 8/3) / 11 * 3)
                     for i, j in zip(actors, perm)) for perm in permutations(actors)]
        self.assertAlmostEqual(result["null"], mean(sims))
        self.assertAlmostEqual(result["bits"], sims[0])

    def test_detect_emergence_not_global_phase_or_constant_style(self):
        def sample(mode):
            data = []
            for i in range(48):
                q, a, t = i // 12, i % 3, 1 + i // 3
                label = ("inspect", "implement", "compute")[a]
                if mode == "phase" or (mode == "emerge" and q < 2):
                    label = ("inspect", "check")[q % 2]
                data.append(Work(str(a), i+1, i+1, t, t, (label,)))
            return data
        self.assertGreater(measure(sample("emerge"), 48)["delta"], 0)
        self.assertAlmostEqual(measure(sample("phase"), 48)["delta"], 0)
        stable = measure(sample("stable"), 48)
        self.assertAlmostEqual(stable["delta"], 0)
        self.assertGreater(stable["persistence"]["bits"], 0)
        self.assertIsNone(measure(sample("stable")[:25], 48)["delta"])
        _, variants = score_variants(sample("emerge"), 48)
        self.assertIsNone(variants["first12"]["delta"])  # short after merging preparation
        complete = [Work(str(i % 3), i + 1, i + 1, i // 3 + 1, i // 3 + 1,
                         ("compute",) if i < 18 else (("check",) if i % 3 else ("compute",)))
                    for i in range(36)]
        _, variants = score_variants(complete, 36)
        self.assertGreater(variants["first12"]["delta"], 0)

    def test_extract_does_not_merge_post_candidate_command_into_candidate_turn(self):
        import gzip
        import json
        from pathlib import Path
        import tempfile
        from swarmorg import episodes as ep, evidence
        from swarmorg.progress import JOURNAL, PROTOCOL
        from swarmorg.timeline import CLOCK, TIMELINE

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "cohort"
            (src / "transcripts").mkdir(parents=True)
            reg = {
                "schema": PROTOCOL, "clock": CLOCK, "task": "open-cap-set",
                "population": 1, "model_alias": "fixture", "catalog_id": "fixture", "model": "fixture",
                "max_turns_per_agent": 4,
            }
            (src / "registration.json").write_text(json.dumps(reg))
            timeline_rows = []
            tr = [{"role": "user", "content": "start"}]
            seq = 0
            for turn in (1, 2, 3):
                seq += 1
                r_stamp = {"seq": seq, "elapsed_ns": seq * 1000, "turn": turn}
                timeline_rows.append({**r_stamp, "actor": "Research01", "event": "response"})
                tr.append({"role": "assistant", "_clock": r_stamp, "tool_calls": [
                    {"id": f"c{turn}", "function": {"name": "bash", "arguments": json.dumps({"command": "python3 search.py"})}}
                ]})
                seq += 1
                s_seq = seq
                timeline_rows.append({"seq": seq, "elapsed_ns": seq * 1000, "turn": turn,
                                      "actor": "Research01", "event": "tool_start", "tool": "bash", "call_id": f"c{turn}"})
                seq += 1
                e_stamp = {"seq": seq, "elapsed_ns": seq * 1000, "turn": turn}
                timeline_rows.append({**e_stamp, "actor": "Research01", "event": "tool_end",
                                      "call_id": f"c{turn}", "start_seq": s_seq})
                tr.append({"role": "tool", "tool_call_id": f"c{turn}", "_clock": e_stamp,
                           "content": json.dumps({"exit_code": 0, "turn": f"{turn}/4"})})
            seq += 1
            exit_detail = {"reason": "turn_limit", "messages_at_exit": 0}
            exit_row = {"seq": seq, "elapsed_ns": seq * 1000, "turn": 3, "actor": "Research01", "event": "exit", **exit_detail}
            timeline_rows.append(exit_row)
            (src / TIMELINE).write_text("\n".join(json.dumps(r) for r in timeline_rows) + "\n")
            (src / "transcripts/Research01.json.gz").write_bytes(gzip.compress(json.dumps(tr).encode()))
            prog_rows = [
                {"schema": PROTOCOL, "task": "open-cap-set", "elapsed_ms": 0},
                {"actor": "Research01", "turn": 1, "response_tokens": 10, "elapsed_ms": 1},
                {"actor": "Research01", "turn": 1, "text": '{"vectors":[]}', "candidate_sha256": "x", "elapsed_ms": 2},
                {"actor": "Research01", "turn": 2, "response_tokens": 10, "elapsed_ms": 3},
                {"actor": "Research01", "turn": 3, "response_tokens": 10, "elapsed_ms": 4},
            ]
            (src / JOURNAL).write_text("\n".join(json.dumps(r) for r in prog_rows) + "\n")
            (src / "comms.json.gz").write_bytes(gzip.compress(b'{"messages":[],"receipts":[]}'))
            (src / "final_state.json.gz").write_bytes(gzip.compress(b'{"project":{}}'))
            (src / "project.tar.gz").write_bytes(gzip.compress(bytes(32)))
            (src / "summary.json").write_text(json.dumps({
                "complete": True, "reason": "all_finished", "population": 1,
                "served_models": {"fixture": 3}, "finished": {"Research01": "turn_limit"},
                "timeline_events": seq, "exit_details": {"Research01": {k: v for k, v in exit_row.items() if k not in ("actor", "event")}},
                "final": {"project_open_count": 0}, "usage": {"Research01": {"responses": 3, "tokens": 30}},
            }))
            sealed = root / "sealed"
            man = evidence.archive_cohort(src, sealed, remove_source=False)
            actions, total = ep.extract(sealed / man["archive"], reg)
            self.assertEqual(total, 3)
            self.assertEqual([(a.turn, a.last_turn, a.tags, a.commands) for a in actions], [
                (1, 1, ("compute", "candidate"), 1),
                (2, 3, ("compute",), 2),
            ])
