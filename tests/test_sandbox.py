"""Sandbox lifecycle and streaming export regressions; no model requests."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from swarmorg import portfolio, sandbox
from swarmorg.objectives import MAX_CANDIDATE_BYTES
from swarmorg.run import load_config
from swarmorg.tasks import PROJECT, build_cohort_inputs
from tests._docker import docker_test


class SandboxTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sandbox, "resolve_docker_image", return_value="fixture"):
            self.sb = sandbox.SwarmOrgSandbox(build_cohort_inputs("open-cap-set", 2), load_config())

    def test_concurrent_startup_shares_docker_lookups(self):
        start = threading.Barrier(8, timeout=3)

        def lookup(_):
            start.wait()
            return sandbox.resolve_docker_image("fixture"), sandbox._sec_opts()

        with patch.object(sandbox, "_IMAGE_CACHE", {}), patch.object(sandbox, "_SEC_OPTS", None), \
             patch.object(subprocess, "run", return_value=Mock(returncode=0, stdout="image-id\n")) as inspect, \
             patch.object(subprocess, "check_output", return_value="[]") as info, \
             ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lookup, range(8)))
        self.assertEqual(results, [("image-id", [])] * 8)
        inspect.assert_called_once()
        info.assert_called_once()

    def test_missing_science_image_never_falls_back_to_plain_python(self):
        missing = subprocess.CompletedProcess([], 1, stdout="", stderr="no image")
        with patch.object(sandbox, "_IMAGE_CACHE", {}), patch.object(subprocess, "run", return_value=missing) as run:
            with self.assertRaisesRegex(RuntimeError, "swarmorg-sci"):
                sandbox.resolve_docker_image("swarmorg-sci:latest")
        run.assert_called_once()

    def test_stage_timeout_cleans_up_once(self):
        ok = subprocess.CompletedProcess([], 0)
        with patch.object(sandbox, "_sec_opts", return_value=[]), \
             patch.object(subprocess, "run", side_effect=[ok, subprocess.TimeoutExpired("stage", 30), ok]) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.sb.start()
            self.sb.close()
            self.assertEqual(run.call_count, 3)
            self.assertEqual(run.call_args.args[0], ["docker", "rm", "-f", self.sb.name])

    def test_reader_failure_releases_sync_and_async_waiters(self):
        self.sb.proc = Mock(stdout=io.BytesIO(b'{"id":'))
        sent = threading.Barrier(2, action=self.sb._read_loop, timeout=3)

        async def check():
            with patch.object(self.sb, "_send", side_effect=lambda _: sent.wait()):
                results = await asyncio.gather(
                    self.sb._call({"op": "exec"}, 5),
                    asyncio.to_thread(self.sb._call_sync, {"op": "capture_final"}, timeout=5),
                )
                self.assertEqual(results, [{"ok": False, "error": "execd process closed"}] * 2)
                with self.assertRaisesRegex(RuntimeError, "execd process closed"):
                    await self.sb._call({"op": "exec"}, 5)
            self.assertFalse(self.sb._pending)

        asyncio.run(check())

    def test_cancelled_request_is_not_sent_by_late_worker(self):
        async def check():
            loop = asyncio.get_running_loop()
            queued = loop.create_future()
            with patch.object(self.sb, "_send", lambda msg: loop.call_soon_threadsafe(queued.set_result, msg)):
                task = asyncio.create_task(self.sb.exec_command("Research01", "echo queued"))
                payload = await asyncio.wait_for(queued, timeout=3)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            with tempfile.TemporaryFile() as stream:
                self.sb.proc = Mock(stdin=stream)
                self.sb._send(payload)
                self.assertEqual(stream.tell(), 0)

        asyncio.run(check())

    def test_failed_export_keeps_partial_without_replacing_evidence(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sb._call_sync = Mock(return_value={"ok": True, "final_path": "state"})

        def transfer(cmd, *, stdout, **kwargs):
            stdout.write(cmd[3].encode())
            if cmd[3] == "tar":
                raise subprocess.CalledProcessError(1, cmd)

        with patch.object(sandbox.shutil, "which", return_value=None), \
             patch.object(subprocess, "run", side_effect=transfer) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                self.sb.export_final(out)
            with self.assertRaises(FileExistsError):
                self.sb.export_final(out)
            self.assertEqual(run.call_count, 2)
        self.assertEqual((out / "final_state.json.gz").read_bytes(), b"cat")
        self.assertFalse((out / "project.tar.gz").exists())
        self.assertEqual((out / ".project.tar.gz.partial").read_bytes(), b"tar")

    def test_verbose_tar_failure_reaches_caller_without_blocking_compression(self):
        popen, run = subprocess.Popen, subprocess.run

        def spawn(command, **kwargs):
            if command[0] == "docker":
                script = "import sys; sys.stderr.write('tar failed' * 100000); sys.exit(1)"
            else:
                script = "import sys; sys.stdin.buffer.read()"
            return popen([sys.executable, "-c", script], **kwargs)

        def compress(command, *, timeout, **kwargs):
            return run(command, timeout=3, **kwargs)

        with patch.object(sandbox.shutil, "which", return_value="gzip"), \
             patch.object(subprocess, "Popen", side_effect=spawn), \
             patch.object(subprocess, "run", side_effect=compress), \
             tempfile.TemporaryFile() as output:
            with self.assertRaisesRegex(RuntimeError, "project.tar.gz export failed: tar failed"):
                self.sb._export_project(output)

    def test_compressor_timeout_kills_and_reaps_producer(self):
        cmd = [sys.executable, "-c", "import sys; sys.stdin.read()"]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as producer, \
             patch.object(sandbox.shutil, "which", return_value="gzip"), \
             patch.object(subprocess, "Popen", return_value=producer), \
             patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("gzip", 120)), \
             tempfile.TemporaryFile() as output:
            with self.assertRaises(subprocess.TimeoutExpired):
                self.sb._export_project(output)
            self.assertIsNotNone(producer.returncode)
            self.assertTrue(producer.stdout.closed)

    def test_multi_container_memory_scaling_respects_scheduler_concurrency(self):
        cfg = load_config()
        # Simulate a 64 GiB host (4 KiB pages * 16,777,216 pages).
        def fake_sysconf(name):
            return 4096 if name == "SC_PAGE_SIZE" else 16 * 1024 * 1024

        with patch.object(sandbox.os, "sysconf", side_effect=fake_sysconf), \
             patch.object(sandbox, "_cgroup_limits", return_value=[]):
            # 4 concurrent N=128 cohorts fit inside 0.75 * 64 GiB = 49,152 MiB.
            per_128 = sandbox.compute_container_memory_mb(cfg, 128)
            self.assertEqual(per_128, 12288)
            self.assertLessEqual(per_128 * 4, 49152)
            self.assertEqual(sandbox.compute_container_memory_mb(cfg, 16), 2048)
            # Lowering scheduler cap to 128 grants the full 75% share to a single N=128 container.
            single = {**cfg, "scheduler": {**cfg["scheduler"], "max_concurrent_agents": 128}}
            self.assertEqual(sandbox.compute_container_memory_mb(single, 128), 49152)

    def test_sandbox_budget_uses_smallest_host_ancestor_and_engine_limit(self):
        cfg = load_config()
        gib = 1024**3
        values = {
            "/proc/self/cgroup": "0::/pool/worker\n",
            "/sys/fs/cgroup/pool/worker/memory.max": "max\n",
            "/sys/fs/cgroup/pool/memory.max": str(16 * gib),
        }
        with patch.object(Path, "read_text", lambda p: values.get(str(p), "max")), \
             patch.object(sandbox.os, "sysconf", side_effect=[4096, 64 * gib // 4096] * 2), \
             patch.object(subprocess, "check_output", return_value=str(12 * gib)) as docker:
            self.assertEqual(sandbox.sandbox_budget_mb(cfg), 12 * 1024)
            docker.assert_not_called()
            self.assertEqual(sandbox.sandbox_budget_mb(cfg, docker=True), 9 * 1024)
            docker.assert_called_once()

    def test_uid_block_allocator_never_overlaps_across_threads_or_large_populations(self):
        counts = [2, 65, 129, 513, 1025] * 4
        with ThreadPoolExecutor(max_workers=8) as pool:
            blocks = list(pool.map(sandbox._alloc_uid_block, counts))
        intervals = sorted((base, base + n) for base, n in zip(blocks, counts, strict=True))
        for (s1, e1), (s2, e2) in zip(intervals, intervals[1:]):
            self.assertLessEqual(e1, s2)


@docker_test
class SandboxDockerTests(unittest.TestCase):
    def test_portfolio_material_release_and_isolation(self):
        # Two unrelated catalog directories, two opening times. A participant
        # must not get the statement, tester, examples or dev data by shell.
        cfg = load_config()
        cfg["portfolio"]["release_seconds"] = {"ale-ahc002": 120, "adrs-llm-sql": 180}
        objective = portfolio.manifest(["adrs-cant-be-late", "ale-ahc002", "adrs-llm-sql"], cfg["portfolio"])
        root = "/opt/swarmorg/benchmarks"
        early = ("test -r adrs/cant-be-late/dev/00_k80_1_0.json; "
                 "test -z \"$(ls -A ale/ahc002)\"; test ! -r ale/ahc002/statement_en.md; "
                 "test ! -r adrs/llm_sql/dev/beer.csv; test ! -w ale/ahc002")
        midway = ("test -s ale/ahc002/statement_en.md; test -x ale/ahc002/tester; "
                  "test -s ale/ahc002/dev/0000.txt; test ! -w ale/ahc002/statement_en.md; "
                  "test ! -r adrs/llm_sql/dev/beer.csv")

        async def exercise(sb):
            first, second = sb.inputs["actors"]

            async def check(actor, cmd):
                reply = await sb.exec_command(actor, f"set -e; cd {root}; {cmd}", turn=1, candidate_path=None)
                self.assertEqual(reply.get("exit_code"), 0, reply)

            # No material opens during sandbox setup, even if startup is slow.
            await check(first, early)
            sb.start_releases(1000.)
            with self.assertRaises(RuntimeError):
                sb.start_releases(0.)
            with patch.object(sandbox, "time") as clock:
                clock.monotonic.return_value = 1119.999
                await check(second, early)
                candidate = objective["projects"]["adrs-cant-be-late"]["path"]
                await check(first, f"echo private > {candidate}; ln -s {root}/ale/ahc002 /workspace/alias; "
                                   "test ! -r /workspace/alias/statement_en.md")
                self.assertEqual((await sb.snapshot(first, "adrs-cant-be-late"))["candidate"], "private\n")
                self.assertNotIn("candidate", await sb.snapshot(second, "adrs-cant-be-late"))
                await check(first, f"echo shared > {PROJECT}/proof; test -d {portfolio.REPOSITORY}")
                await check(second, f"grep -qx shared {PROJECT}/proof; test -d {portfolio.REPOSITORY}")
                # An in-flight shell cannot see another user's unmask.
                async with asyncio.timeout(10):
                    watcher = asyncio.create_task(check(first,
                        f"touch {PROJECT}/ready; until test -e {PROJECT}/go; do sleep .01; done; " + early))
                    await check(second, f"until test -e {PROJECT}/ready; do sleep .01; done")
                    clock.monotonic.return_value = 1120.
                    await check(second, midway + f"; touch {PROJECT}/go")
                    await watcher
                clock.monotonic.return_value = 1120.
                await check(first, midway + "; test -r /workspace/alias/statement_en.md")
                await check(first, midway)  # no second unmount of an already open asset
                clock.monotonic.return_value = 1180.
                final = "test -s adrs/llm_sql/dev/beer.csv; test -s ale/ahc002/statement_en.md"
                await asyncio.gather(check(first, final), check(second, final))

        inputs = portfolio.build_inputs(objective, 2, turns=50, timeout=30, seconds=7200)
        sb = sandbox.SwarmOrgSandbox(inputs, cfg)
        try:
            info = sb.start()
            self.assertRegex(info["public_sha256"], r"^[a-f0-9]{64}$")
            asyncio.run(exercise(sb))
        finally:
            sb.close()

    def test_highs_default_thread_count_at_large_populations(self):
        # Exercise the installed wrapper as an ordinary sandbox user. No solver
        # options or task data. A host-sized HiGHS pool can exceed RLIMIT_NPROC.
        command = """python3 - <<'PY'
import os
from scipy.optimize import Bounds, linprog, milp

lp = linprog([-1., -1.], A_ub=[[1., 1.]], b_ub=[1.], method='highs')
assert lp.success and abs(lp.fun + 1.) < 1e-8, lp
ip = milp([-1.], integrality=1, bounds=Bounds(0, 2.5))
assert ip.success and abs(ip.fun + 2.) < 1e-8, ip
print(len(os.listdir('/proc/self/task')))
PY"""
        inputs = build_cohort_inputs("open-cap-set", 16)
        sb = sandbox.SwarmOrgSandbox(inputs, load_config())
        self.addCleanup(sb.close)
        sb.start()

        async def check():
            for n in (1, 16):
                replies = await asyncio.gather(*(sb.exec_command(actor, command) for actor in inputs["actors"][:n]))
                for actor, reply in zip(inputs["actors"][:n], replies, strict=True):
                    with self.subTest(n=n, actor=actor):
                        self.assertEqual(reply.get("exit_code"), 0, reply)
                        self.assertEqual(reply["stdout"].strip(), "1", reply)

        asyncio.run(check())

    def test_shared_same_size_rewrite_and_writable_close_without_change(self):
        inputs = build_cohort_inputs("open-cap-set", 2)
        first, second = inputs["actors"]
        sb = sandbox.SwarmOrgSandbox(inputs, load_config())
        self.addCleanup(sb.close)
        opens, closes = [], []
        sb.on_project_open = opens.append
        sb.on_project_close_write = closes.append
        sb.start()

        async def check():
            async def command(actor, turn, cmd):
                result = await sb.exec_command(actor, "cd /var/tmp/exports/project; " + cmd, turn=turn)
                self.assertEqual(result["exit_code"], 0, result)

            await command(first, 1, "printf abc > joint")
            self.assertEqual(len(closes), 1)  # notifications drained before the RPC reply
            await command(second, 1, "cat joint; cat joint")
            self.assertEqual(len(opens), 2)
            self.assertEqual(opens[-1]["sha256"], closes[0]["sha256"])
            self.assertEqual(len(closes), 1)
            await command(second, 2, "printf xyz > joint")
            await command(first, 2, ": >> joint")
            self.assertEqual(opens[-1]["sha256"], closes[1]["sha256"])
            self.assertEqual([evt["sha256"] for evt in closes],
                             [hashlib.sha256(data).hexdigest() for data in (b"abc", b"xyz", b"xyz")])
            self.assertEqual(len({evt["inode"] for evt in closes + opens}), 1)
            self.assertTrue(all("actor" not in evt and "turn" not in evt for evt in closes))
            await command(first, 3, "head -c 131073 /dev/zero > big")
            self.assertEqual(closes[-1]["snapshot"], "too_large")
            self.assertNotIn("sha256", closes[-1])

        asyncio.run(asyncio.wait_for(check(), timeout=15))

    def test_private_startup_redirected_deadline_and_final_capture(self):
        inputs = build_cohort_inputs("open-cap-set", 3)
        first, second, third = inputs["actors"]
        inputs["startup"][third] = {"/workspace/task.md": "custom"}
        sb = sandbox.SwarmOrgSandbox(inputs, load_config())
        self.addCleanup(sb.close)
        with patch.object(sb, "_send", wraps=sb._send) as send:
            sb.start()
            boot = send.call_args.args[0]
        self.assertEqual(boot["shared_files"], inputs["startup"][first])
        self.assertEqual([a["actor"] for a in boot["actors"] if "files" in a], [third])
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))

        async def check():
            await sb.exec_command(first, "echo changed > task.md")
            for actor in (second, third):
                reply = await sb.exec_command(actor, "cat task.md")
                self.assertEqual(reply["stdout"], inputs["startup"][actor]["/workspace/task.md"])
            capture = await sb.exec_command(first, "echo first > candidate.json")
            self.assertEqual(capture["candidate"], "first\n")
            self.assertNotIn("candidate", await sb.exec_command(second, ":"))
            self.assertNotIn("candidate", await sb.exec_command(first, ":"))
            changed = await sb.exec_command(first, "echo second > candidate.json")
            self.assertEqual(changed["candidate"], "second\n")
            for command in ("ln -sf task.md candidate.json", "rm candidate.json; mkfifo candidate.json",
                            f"rm candidate.json; truncate -s {MAX_CANDIDATE_BYTES + 1} candidate.json"):
                with self.subTest(command=command):
                    reply = await asyncio.wait_for(sb.exec_command(first, command), timeout=3)
                    self.assertIn("candidate_error", reply)
                    self.assertNotIn("candidate", reply)
            reply = await sb.exec_command(first, "exec >/dev/null 2>&1; sleep 1", timeout=0.2)
            self.assertTrue(reply["timed_out"])
            self.assertEqual(reply["exit_code"], 124)
            for command in ("exit 124", "set -o pipefail; (exit 124) | cat"):
                reply = await sb.exec_command(first, command)
                self.assertEqual(reply["exit_code"], 124)
                self.assertFalse(reply["timed_out"])

            # Detached background jobs (& / nohup / setsid) must not outlive their bash call.
            bg = await sb.exec_command(first, "nohup setsid sh -c 'sleep 30' >/dev/null 2>&1 </dev/null & echo $! > /workspace/bg.pid")
            self.assertEqual(bg["exit_code"], 0)
            check_bg = await sb.exec_command(first, "pid=$(cat /workspace/bg.pid); kill -0 \"$pid\" 2>/dev/null && echo ALIVE || echo DEAD")
            self.assertEqual(check_bg["stdout"].strip(), "DEAD")

            active = asyncio.create_task(sb.exec_command(second, "touch started; exec sleep 10"))
            ready = await sb.exec_command(second, "until test -e started; do sleep 0.01; done", timeout=3)
            self.assertEqual(ready["exit_code"], 0)
            still_running = await sb.exec_command(second, "pgrep -f 'sleep 10' >/dev/null && echo STILL_UP || echo GONE", timeout=3)
            self.assertEqual(still_running["stdout"].strip(), "STILL_UP")
            await asyncio.to_thread(sb.export_final, out)
            self.assertNotEqual((await active)["exit_code"], 0)
            self.assertFalse((await sb.exec_command(first, "echo late"))["ok"])

        asyncio.run(check())
        state = json.loads(gzip.decompress((out / "final_state.json.gz").read_bytes()))
        self.assertEqual(state["workspaces"][third], {"task.md": {"bytes": 6}})
        self.assertEqual(state["workspaces"][first]["task.md"]["bytes"], len("changed\n"))
        self.assertEqual(set(state["project"]), set(inputs["project_artifacts"]))

    def test_concurrent_same_project_mkdir_chmod_dev_stderr_and_git_pack_refs(self):
        cfg = load_config()
        objective = portfolio.manifest(["open-cap-set", "open-extremal-girth5"], cfg["portfolio"])
        inputs = portfolio.build_inputs(objective, 4, turns=50, timeout=30, seconds=7200)
        sb = sandbox.SwarmOrgSandbox(inputs, cfg)
        self.addCleanup(sb.close)
        sb.start()
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))

        async def check():
            actors = inputs["actors"]
            # All 4 members initialize the same shared project directory, chmod 777/a+rwX, and tee /dev/stderr simultaneously.
            stampede = (
                "set -euo pipefail; "
                f"D={PROJECT}/open-cap-set; mkdir -p \"$D\"; chmod 777 \"$D\"; chmod 777 {PROJECT}/*/; "
                "echo \"$ACTOR\" | tee /dev/stderr > \"$D/$ACTOR.txt\"; "
                "chmod -R a+rwX \"$D\"; chmod a+r \"$D\"/*.txt"
            )
            replies = await asyncio.gather(*(
                sb.exec_command(a, f"ACTOR={a}; {stampede}", turn=1, candidate_path=None) for a in actors
            ))
            for a, r in zip(actors, replies, strict=True):
                self.assertEqual(r["exit_code"], 0, (a, r))
                self.assertEqual(r["stderr"].strip(), a)

            # Restrictive chmod on a peer's file and listing /run/swarmorg must still fail.
            restrict = await sb.exec_command(actors[1], f"chmod 700 {PROJECT}/open-cap-set/{actors[0]}.txt",
                                             turn=2, candidate_path=None)
            self.assertNotEqual(restrict["exit_code"], 0)
            hidden = await sb.exec_command(actors[1], "ls /run/swarmorg", turn=2, candidate_path=None)
            self.assertNotEqual(hidden["exit_code"], 0)

            # Multi-UID Git collaboration remains writable across members even after umask 077 + pack-refs.
            repo = portfolio.REPOSITORY
            g1 = await sb.exec_command(
                actors[0],
                f"set -e; umask 077; git clone --no-local {repo} w && cd w && "
                f"echo v1 > sol.py && git add sol.py && git commit -qm c1 && git tag t1 && "
                f"git push origin main --tags && git -C {repo} pack-refs --all",
                turn=3, candidate_path=None,
            )
            self.assertEqual(g1["exit_code"], 0, g1)
            g2 = await sb.exec_command(
                actors[2],
                f"set -e; umask 077; git clone --no-local {repo} w && cd w && "
                "echo v2 >> sol.py && git commit -qam c2 && git tag t2 && git push origin main --tags && git log --oneline",
                turn=3, candidate_path=None,
            )
            self.assertEqual(g2["exit_code"], 0, g2)
            self.assertIn("c1", g2["stdout"])
            self.assertIn("c2", g2["stdout"])
            await asyncio.to_thread(sb.export_final, out)

        asyncio.run(check())
