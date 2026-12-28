"""ALE-Bench scoring checks, including all four bundled Rust testers in offline Docker CI."""
import asyncio
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from swarmorg import eval_worker as worker
from swarmorg.benchmarks import BenchmarkEvaluator
from swarmorg.evaluation_queue import evaluate_public


class AleScoringTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_tie_interval_skipped_rank_large_scores_and_negative_performance(self):
        standings = self.root / "standings.csv"
        performance = self.root / "performance.csv"
        standings.write_text("rank,score\n1,9000000000\n2,7000000000\n3,7000000000\n5,4\n6,0\n")
        performance.write_text("rank,performance\n1,1000\n2,900\n3,810\n5,690\n6,-50\n")
        for total, rank, midpoint, value in (
            (9_000_000_001, 1, 1, 1000), (8_000_000_000, 2, 2, 900),
            # The tie spans ranks 2 to 4. Performance anchors are 2 and 3.5.
            (7_000_000_000, 2, 3, 840), (6_999_999_999, 5, 5, 690),
            (4, 5, 5, 690), (1, 6, 6, -50), (0, 6, 6, -50),
        ):
            with self.subTest(total=total):
                result = worker._standings_rank(total, standings)
                self.assertEqual(result, (rank, midpoint))
                self.assertEqual(worker._rank_performance(result[1], performance), value)
        performance.write_text("rank,performance\n1,301\n2,300\n3,299\n")
        self.assertEqual(worker._rank_performance(1.5, performance), 300)
        self.assertEqual(worker._rank_performance(2.5, performance), 300)

    def test_bad_rankings_are_infrastructure_errors(self):
        path = self.root / "data.csv"
        for rows in ("", "1,9\n2,3\n", "1,9\n2,0\n3,0\n", "1,3\n2,5\n3,0\n", "1,5\n1,0\n"):
            with self.subTest(rows=rows), self.assertRaises(worker.BenchmarkError):
                path.write_text("rank,score\n" + rows)
                worker._standings_rank(1, path)
        path.write_text("rank,performance\n1,100\n2,90\n")
        with self.assertRaises(worker.BenchmarkError):
            worker._rank_performance(3, path)
        path.write_text("rank,performance\n1,100\n2,120\n")
        with self.assertRaises(worker.BenchmarkError):
            worker._rank_performance(1, path)

    def test_only_local_dev_can_use_a_prefix_and_the_split_must_be_complete(self):
        pub, priv = self.root / "public", self.root / "private"
        dev = pub / "ale/ahc002"
        held = priv / "ale/ahc002"
        meta = {"problem_id": "ahc002", "time_limit": 2, "memory_limit": 1 << 30,
                "problem_type": "batch", "score_type": "maximize", "dev_cases": 20}
        for base, split, n in ((dev, "dev", 20), (held, "private", 100)):
            (base / split).mkdir(parents=True)
            for i in range(n):
                (base / split / f"{i:04d}.txt").write_text("example")
        (dev / "tester").touch(mode=0o755)
        (dev / "meta.json").write_text(json.dumps(meta))
        (held / "meta.json").write_text(json.dumps(dict(meta, private_cases=100)))
        with patch.object(worker, "PUBLIC_ROOT", pub), patch.object(worker, "PRIVATE_ROOT", priv):
            self.assertEqual(len(worker._ale_inputs("ahc002", "private", None)[2]), 100)
            self.assertEqual(len(worker._ale_inputs("ahc002", "dev", None)[2]), 20)
            self.assertEqual([p.name for p in worker._ale_inputs("ahc002", "dev", 2)[2]], ["0000.txt", "0001.txt"])
            for split, k in (("private", 1), ("other", None), ("dev", 0), ("dev", True), ("dev", 21)):
                with self.subTest(split=split, k=k), self.assertRaises(ValueError):
                    worker._eval_ale("ale-ahc002", Path("unused"), split, case_limit=k)
            (dev / "dev/0019.txt").rename(dev / "dev/0020.txt")
            with self.assertRaisesRegex(worker.BenchmarkError, "20 complete"):
                worker._ale_inputs("ahc002", "dev", 1)
            (held / "private/0099.txt").unlink()
            with self.assertRaisesRegex(worker.BenchmarkError, "100 complete"):
                worker._ale_inputs("ahc002", "private", None)
            (held / "meta.json").write_text(json.dumps(dict(meta, time_limit=3, private_cases=99)))
            with self.assertRaisesRegex(worker.BenchmarkError, "metadata"):
                worker._ale_inputs("ahc002", "private", None)

    def test_quick_dev_cli_never_shortens_formal_evaluation(self):
        argv = ["worker", "--task", "ale-ahc002", "--solution", "solution.cpp", "--dev-cases", "3"]
        with (patch("sys.argv", argv), patch("sys.stdout", io.StringIO()),
              patch.object(worker, "_eval_ale", return_value={"valid": True, "score": 0}) as run):
            self.assertEqual(worker.main(), 0)
            run.assert_called_once_with("ale-ahc002", Path("solution.cpp"), "dev", case_limit=3, case_workers=1)
        for extra in (["--batch"], ["--split", "private"], ["--task", "adrs-cloudcast"]):
            with (self.subTest(extra=extra), patch("sys.argv", argv + extra), patch("sys.stderr", io.StringIO()),
                  self.assertRaises(SystemExit) as exc):
                worker.main()
            self.assertEqual(exc.exception.code, 2)
        request = {"task": "ale-ahc002", "split": "dev", "code": "int main(){}", "case_limit": 1}
        with (patch("sys.argv", ["worker", "--batch"]), patch("sys.stdin", io.StringIO(json.dumps(request))),
              patch("sys.stdout", io.StringIO()), patch.object(worker, "_eval_ale", return_value={}) as run):
            self.assertEqual(worker.main(), 0)
            self.assertIsNone(run.call_args.kwargs["case_limit"])

    def test_parallelism_is_host_controlled_and_only_available_for_full_dev_batches(self):
        task = "ale-ahc002"
        for extra in ([], ["--batch", "--split", "private"], ["--batch", "--dev-cases", "3"],
                      ["--batch", "--case-workers", "3"]):
            with (self.subTest(extra=extra), patch("sys.argv", ["worker", "--case-workers", "2"] + extra),
                  patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as exc):
                worker.main()
            self.assertEqual(exc.exception.code, 2)
        for split, limit in (("private", None), ("dev", 1)):
            with self.assertRaisesRegex(ValueError, "full public"):
                worker._eval_ale(task, Path("unused"), split, case_limit=limit, case_workers=2)
        request = dict(task=task, split="dev", code="int main(){}", case_workers=1, case_limit=1)
        with (patch("sys.argv", ["worker", "--batch", "--case-workers", "2"]),
              patch("sys.stdin", io.StringIO(json.dumps(request))), patch("sys.stdout", io.StringIO()),
              patch.object(worker, "_eval_ale", return_value={}) as run):
            self.assertEqual(worker.main(), 0)
            self.assertEqual(run.call_args.kwargs, dict(case_limit=None, case_workers=2))

    def test_two_cases_at_most_in_flight_and_no_next_batch_on_failure(self):
        with patch("concurrent.futures.ProcessPoolExecutor") as pool:
            executor = pool.return_value.__enter__.return_value
            executor.map.side_effect = lambda fn, group: map(fn, group)
            results = worker._case_results(str, range(5), 2)
            self.assertEqual(next(results), "0")
            results.close()
            pool.assert_called_once()
            self.assertEqual(pool.call_args.kwargs["max_workers"], 2)
            executor.map.assert_called_once_with(str, (0, 1))
            pool.return_value.__exit__.assert_called_once()
            self.assertEqual(list(worker._case_results(str, range(5), 2)), list("01234"))

    def test_zero_is_valid_and_malformed_tester_output_cannot_be_scored(self):
        def check(rc, stderr, stdout=""):
            judge = subprocess.CompletedProcess([], rc, stdout, stderr)
            with patch.object(subprocess, "run", return_value=judge):
                return worker._ale_judge("ahc009", Path("tester"), Path("0000.txt"), Path("out"))
        self.assertEqual(check(0, "Score = 0\n"), (0, ""))
        self.assertEqual(check(0, "Score = 100000000\n"), (100_000_000, ""))
        score, reason = check(1, "wrong answer: too long output\n")
        self.assertIsNone(score)
        self.assertIn("WA on 0000.txt", reason)
        for msg in ("", "Score = -3", "Score = 100000001", "Score = 3.5", "Score = 0\nScore = 9"):
            with self.subTest(msg=msg), self.assertRaises(worker.BenchmarkError):
                check(0, msg)
        with self.assertRaises(worker.BenchmarkError):
            check(0, "", "Score = 3")
        with self.assertRaises(worker.BenchmarkError):
            check(101, "tester panic")

    def test_monotonic_time_is_independent_of_clock_steps_and_closes_pidfd(self):
        process = Mock(pid=100, args=["sol"])
        with (patch.object(worker.os, "pidfd_open", return_value=42, create=True),
              patch.object(worker.os, "close") as close, patch.object(worker.select, "poll") as poll,
              patch.object(worker.time, "time", side_effect=AssertionError("civil time")),
              patch.object(worker.time, "monotonic_ns", side_effect=[900_000_000, 1_031_000_000])):
            poll.return_value.poll.return_value = [(42, worker.select.POLLIN)]
            elapsed = worker._ale_wait(process, 3.2)
            poll.return_value.register.assert_called_once_with(42, worker.select.POLLIN)
            poll.return_value.poll.assert_called_once_with(3200)
            close.assert_called_once_with(42)
            self.assertEqual(worker._ale_usage("0.01 0.02 1536", elapsed), (0.13, 1536 * 1024))
        with (patch.object(worker.os, "pidfd_open", return_value=43, create=True),
              patch.object(worker.os, "close") as close, patch.object(worker.select, "poll") as poll):
            poll.return_value.poll.return_value = []
            with self.assertRaises(subprocess.TimeoutExpired):
                worker._ale_wait(process, 3.2)
            close.assert_called_once_with(43)

    def test_monotonic_fallback_when_pidfds_are_missing_or_blocked(self):
        for cause in (AttributeError(), PermissionError()):
            process = Mock(pid=100, args=["sol"])
            process.poll.side_effect = [None, 0]
            with (self.subTest(cause=cause), patch.object(worker.os, "pidfd_open", side_effect=cause, create=True),
                  patch.object(worker.time, "time", side_effect=AssertionError("civil time")),
                  patch.object(worker.time, "monotonic_ns", side_effect=[0, 5_000, 131_000_000]),
                  patch.object(worker.time, "sleep") as sleep):
                self.assertEqual(worker._ale_wait(process, 3.2), 131_000_000)
                sleep.assert_called_once_with(0.001)

    def test_timeout_kills_process_group_and_reaps_child_without_scoring(self):
        case = self.root / "0000.txt"
        case.write_text("fixture")
        meta = {"time_limit": 2, "memory_limit": 1 << 30}
        proc = Mock(pid=100, args=["sol"])
        proc.poll.return_value = None
        with (patch.object(worker, "_ale_inputs", return_value=(meta, case, [case])),
              patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
              patch.object(subprocess, "Popen", return_value=proc),
              patch.object(worker.os, "pidfd_open", side_effect=PermissionError(), create=True),
              patch.object(worker.time, "monotonic_ns", side_effect=[0, 3_200_000_000]),
              patch.object(worker.os, "killpg") as kill, patch.object(worker, "_ale_judge") as judge):
            result = worker._eval_ale("ale-ahc002", case, "dev")
        self.assertFalse(result["valid"])
        self.assertIn("TLE on 0000.txt", result["error"])
        kill.assert_called_once_with(proc.pid, worker.signal.SIGKILL)
        proc.wait.assert_called_once_with(timeout=2)
        judge.assert_not_called()

    def test_ale_usage_truncates_monotonic_wall_only_after_measuring_in_nanoseconds(self):
        self.assertEqual(worker._ale_usage("0.00 0.00 1", 2_009_999_999), (2.0, 1024))
        self.assertEqual(worker._ale_usage("0.00 0.00 1", 2_010_000_000), (2.01, 1024))
        self.assertEqual(worker._ale_usage("1.98 0.03 1", 2_000_000_000), (2.01, 1024))
        for profile, elapsed in (("0.01 0.02 1", -1), ("nan 0.00 5", 0), ("-1.90 0.00 0.00 1536", 0)):
            with self.subTest(profile=profile), self.assertRaises(worker.BenchmarkError):
                worker._ale_usage(profile, elapsed)

    def test_resource_limits_are_strict_for_wall_cpu_and_resident_memory(self):
        case = self.root / "0000.txt"
        case.write_text("fixture")
        meta = {"time_limit": 2.0, "memory_limit": 1 << 30}
        for profile, error in (("2.00 1.97 0.03 1048576", None), ("2.01 0.00 0.00 4", "TLE"),
                               ("1.70 1.98 0.03 4", "TLE"), ("0.00 0.00 0.00 1048577", "MLE")):
            wall, cpu = profile.split(" ", 1)

            def process(args, **kwargs):
                self.assertEqual(args[args.index("-f") + 1], "%U %S %M")
                Path(args[args.index("-o") + 1]).write_text(cpu)
                return Mock(returncode=0, pid=123)

            with (self.subTest(profile=profile), patch.object(worker, "_ale_inputs", return_value=(meta, case, [case])),
                  patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)),
                  patch.object(subprocess, "Popen", side_effect=process), patch.object(worker.os, "killpg"),
                  patch.object(worker, "_ale_wait", return_value=round(float(wall) * 1e9)),
                  patch.object(worker, "_ale_judge", return_value=(0, "")) as judge):
                result = worker._eval_ale("ale-ahc002", case, "dev")
                self.assertEqual(result["valid"], error is None)
                if error:
                    judge.assert_not_called()
                    self.assertIn(error, result["error"])
                else:
                    self.assertEqual(result["score"], 0)
                    self.assertEqual(result["details"]["max_rss_bytes"], 1 << 30)


def _reference_score(pid, path):
    """Independent per-case scores for the simple C++ programs below."""
    if pid in {"ahc004", "ahc009"}:
        return 0
    data = list(map(int, path.read_text().split()))
    if pid == "ahc002":
        i, j = data[:2]
        return data[2 + 50 * 50 + i * 50 + j]
    # Pick up and drop off the first 50 orders consecutively, then return to the depot.
    route = [(400, 400), *zip(data[:200:2], data[1:200:2]), (400, 400)]
    distance = sum(abs(x - a) + abs(y - b) for (x, y), (a, b) in zip(route, route[1:]))
    divisor = 1000 + distance
    return (2 * 100_000_000 + divisor) // (2 * divisor)


from tests._docker import docker_test


@docker_test
class AleDockerTests(unittest.TestCase):
    def test_sleeping_program_exceeds_wall_limit_without_burning_cpu(self):
        private = Path(__file__).resolve().parents[2] / "swarmorg-benchmarks-private"
        # Between AHC002's 2 s contest limit and the 3.2 s emergency cutoff.
        code = "#include <unistd.h>\nint main() { usleep(2200000); }\n"
        with (tempfile.TemporaryDirectory() as td,
              BenchmarkEvaluator(private, cache_path=Path(td) / "cache.json") as evaluator):
            result = evaluator.evaluate("ale-ahc002", "dev", code)
            info = dict(image_id=evaluator.image_id, public_sha256=evaluator.public_sha256)
            parallel = asyncio.run(evaluate_public("ale-ahc002", code, info, case_workers=2))
        self.assertFalse(result["valid"], result)
        self.assertIn("TLE on 0000.txt", result["error"])
        self.assertFalse(parallel["valid"], parallel)
        self.assertIn("TLE on 0000.txt", parallel["error"])

    def test_four_real_judges_on_dev_private_and_invalid_outputs(self):
        repo = Path(__file__).resolve().parents[1]
        private = repo.parent / "swarmorg-benchmarks-private"
        examples = {
            "ahc002": ('cout << endl;', 'cout << "RL";'),  # leaves the board or revisits the starting tile
            "ahc004": ('for(int i=0;i<20;i++) cout << string(20, \'.\') << endl;', 'cout << "Z";'),
            "ahc006": ("""
                cout << "0 1 400 400" << endl; // allowed intermediate answer
                cout << 50;
                for(int i=1;i<=50;i++) cout << " " << i;
                cout << endl << "102 400 400";
                for(int i=0;i<200;i++) { int x; cin >> x; cout << " " << x; }
                cout << " 400 400" << endl;
            """, 'cout << "0 1 400 400";'),
            "ahc009": ('cout << endl;', "cout << string(201, 'U');"),
        }
        prefix = "#include <iostream>\n#include <string>\nusing namespace std;\nint main(){\n"
        with (tempfile.TemporaryDirectory() as td,
              BenchmarkEvaluator(private, cache_path=Path(td) / "cache.json") as evaluator):
            missing = evaluator.evaluate("ale-ahc002", "dev", "// main is not defined")
            self.assertFalse(missing["valid"])
            self.assertIn("CompileError", missing["error"])
            for pid, (valid, wrong) in examples.items():
                task = "ale-" + pid
                for split, root, count in (("dev", repo / ".benchmarks/public", 20), ("private", private, 100)):
                    with self.subTest(pid=pid, split=split):
                        result = evaluator.evaluate(task, split, prefix + valid + "\n}")
                        self.assertTrue(result.get("valid"), result)
                        details = result["details"]
                        self.assertEqual((details["ac_count"], details["n_cases"]), (count, count))
                        base = root / "ale" / pid
                        expected = sum(_reference_score(pid, p) for p in (base / split).glob("*.txt"))
                        self.assertEqual(details["total_score"], expected)
                        self.assertEqual(details["mean_score"], expected / count)
                        if split == "dev":
                            self.assertEqual(result["score"], expected / count)
                            self.assertNotIn("elo", details)
                            info = dict(image_id=evaluator.image_id, public_sha256=evaluator.public_sha256)
                            parallel = asyncio.run(evaluate_public(task, prefix + valid + "\n}", info, case_workers=2))
                            self.assertTrue(parallel["valid"], parallel)
                            self.assertEqual(parallel["score"], result["score"])
                            for field in ("case_values", "n_cases", "ac_count", "total_score", "mean_score"):
                                self.assertEqual(parallel["details"][field], details[field])
                            self.assertNotIn("elo", parallel["details"])
                        else:
                            rank, midpoint = worker._standings_rank(expected, base / "standings_scores_lite.csv")
                            self.assertEqual((details["rank"], details["performance_rank"]), (rank, midpoint))
                            self.assertEqual(result["score"], worker._rank_performance(midpoint, base / "performance.csv"))
                with self.subTest(pid=pid, split="dev", verdict="WA"):
                    result = evaluator.evaluate(task, "dev", prefix + wrong + "\n}")
                    self.assertFalse(result["valid"])
                    self.assertIn("WA on 0000.txt", result["error"])
                    parallel = asyncio.run(evaluate_public(task, prefix + wrong + "\n}", info, case_workers=2))
                    self.assertFalse(parallel["valid"])
                    self.assertIn("WA on 0000.txt", parallel["error"])


if __name__ == "__main__":
    unittest.main()
