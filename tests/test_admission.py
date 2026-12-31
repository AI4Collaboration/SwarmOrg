"""Concurrent admission regressions. No hosted traffic or elapsed-time assertions."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from swarmorg.client import ChatClient, FatalProviderError, RequestWindow, RunBudget
from swarmorg.pilot_timing import AdmissionWatch, PilotTiming


def success():
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 10}})


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_probe_does_not_serialize_peers_behind_a_long_stream(self):
        shared = RequestWindow(max_inflight=4)
        client = self.client(RunBudget(gateway=shared), max_inflight=4)
        entered, release = asyncio.Queue(), asyncio.Event()

        class SlowBody(httpx.AsyncByteStream):
            async def __aiter__(self):
                entered.put_nowait(True)
                await release.wait()
                yield b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'

        def send(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=SlowBody())

        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(send))
        for _ in range(3):
            shared.transport_failure(0, 0)
        shared.cooldown = 0
        async with asyncio.TaskGroup() as tasks:
            for _ in range(4):
                tasks.create_task(client.chat_completion({"stream": True}))
            try:
                async with asyncio.timeout(3):
                    await entered.get()
                    await entered.get()
                self.assertEqual((shared.limit, shared.stats["inflight"]), (2, 2))
                self.assertEqual(client.stats["usage_records"], 0)
            finally:
                release.set()
        self.assertEqual((shared.limit, shared.stats["inflight"], client.stats["usage_records"]), (4, 0, 4))

    async def test_stream_headers_respect_probe_generation_model_pause_and_explicit_throttle(self):
        shared = RequestWindow(max_inflight=4)
        client = self.client(RunBudget(gateway=shared), max_inflight=4)
        await client._client.aclose()
        status = 200
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(status)))

        async def check(generation):
            async with client.stream("https://gateway.invalid/", b"", {}, shared_generation=generation):
                self.assertEqual((shared.limit, client.pacing.limit), (1, 1))

        for _ in range(3):
            shared.transport_failure(0, 0)
            client.pacing.transport_failure(0, 0)
        shared.cooldown = client.pacing.cooldown = 0
        await check(0)
        status = 429
        await check(shared.generation)
        shared.overload(shared.generation, 0)
        status = 200
        await check(shared.generation)

    async def test_transport_probe_can_run_while_old_http_sends_drain(self):
        for shared in (False, True):
            gateway = RequestWindow(max_inflight=4)
            client = self.client(RunBudget(gateway=gateway), max_inflight=4)
            window = gateway if shared else client.pacing
            entered, release = asyncio.Queue(), asyncio.Event()

            async def send():
                async with client.admit(5, 1) as epochs:
                    entered.put_nowait(epochs)
                    await release.wait()

            # Two slow sends survive a wave of failed connections.
            async with asyncio.TaskGroup() as group, client.admit(5, 1) as stale, client.admit(5, 1):
                for _ in range(3):
                    window.transport_failure(0, 0)
                window.cooldown = 0
                for _ in range(3):
                    group.create_task(send())
                try:
                    await asyncio.sleep(0)
                    self.assertEqual(entered.qsize(), 1)
                    await client.accept(stale, {})
                    self.assertEqual(window.limit, 1)
                    await client.accept(entered.get_nowait(), {})
                    await asyncio.sleep(0)
                    self.assertEqual(entered.qsize(), 1)
                    self.assertEqual(window.stats["inflight"], 4)
                finally:
                    release.set()
            self.assertEqual((window.stats["inflight"], window._leased, window.inflight_estimate), (0, 0, 0))
            self.assertEqual(window.stats["peak_inflight"], 4)
            self.assertEqual(window._capacity(), window.limit)

    async def test_explicit_overload_counts_old_sends_against_reduced_limit(self):
        client = self.client(RunBudget(gateway=RequestWindow(max_inflight=4)), max_inflight=4)
        route = client.pacing
        entered = asyncio.Event()

        async def send():
            async with client.admit(5, 1):
                entered.set()

        async with client.admit(5, 1), client.admit(5, 1):
            route.overload(route.generation, 0)
            task = asyncio.create_task(send())
            await asyncio.sleep(0)
            self.assertFalse(entered.is_set())
        await task
        self.assertTrue(entered.is_set())

    async def test_transport_pause_reopens_with_one_probe_and_clean_doubling(self):
        model = RequestWindow(max_inflight=256)
        for _ in range(3):
            model.transport_failure(0, 0)
        self.assertEqual(model.limit, 1)
        self.assertGreater(model.delay(0), 0)
        model.cooldown = 0
        for size in (1, 2, 4, 8, 16, 32, 64, 128):
            for _ in range(size):
                await model.success(model.generation)
            self.assertEqual(model.limit, 2 * size)
        model.overload(model.generation, 0)
        for _ in range(128):
            await model.success(model.generation)
        self.assertEqual(model.limit, 160)

    def client(self, budget, **options):
        client = ChatClient(api_base="https://gateway.invalid/v1", api_key="test", model_id="test",
                            budget=budget, **options)
        self.addAsyncCleanup(client.close)
        return client

    async def test_warmup_requires_real_demand_after_each_increase(self):
        gateway = RequestWindow(max_inflight=8, initial_inflight=2)
        client = self.client(RunBudget(gateway=gateway))
        client._client.post = AsyncMock(side_effect=lambda *a, **kw: success())
        for _ in range(16):
            await client.chat_completion({})
        self.assertEqual((gateway.stats["peak_inflight"], gateway.limit), (1, 2))

        async def post(*args, **kwargs):
            await asyncio.sleep(0)
            return success()

        client._client.post = post
        await asyncio.gather(client.chat_completion({}), client.chat_completion({}))
        self.assertEqual(gateway.limit, 4)
        for _ in range(12):
            await client.chat_completion({})
        self.assertEqual(gateway.limit, 4)

    async def test_cancel_before_and_after_grant_preserves_fifo_and_capacity(self):
        window = RequestWindow(max_inflight=1)
        order = []

        async def enter(name):
            async with window:
                order.append(name)

        async with asyncio.timeout(2):
            async with window:
                waiting = [asyncio.create_task(enter(i)) for i in range(4)]
                await asyncio.sleep(0)
                waiting[0].cancel()
            waiting[1].cancel()  # already granted, but not yet running
            await enter(4)
            await asyncio.gather(*waiting, return_exceptions=True)
        self.assertEqual(order, [2, 3, 4])
        self.assertEqual((window.stats["queued"], window._leased), (0, 0))

    async def test_token_reservation_and_individual_retry_hold_only_the_waiting_cohort(self):
        for gate in ("tpm_ms", "retry_ms"):
            clock = PilotTiming({})
            watch, other = AdmissionWatch(), AdmissionWatch()
            budget = RunBudget(gateway=RequestWindow(max_inflight=16))
            client = self.client(budget, tpm_limit=3200)
            blocked = asyncio.Event()

            async def pause(*args):
                blocked.set()
                await asyncio.Event().wait()

            if gate == "tpm_ms":
                client.pacing.start(2000)
                client.pacing.wait_for_reservation = pause
            else:
                client._client.post = AsyncMock(return_value=httpx.Response(502))
                budget._wait = pause

            async def request():
                with watch.track(), clock.step("A", 1):
                    await client.chat_completion({})

            task = asyncio.create_task(request())
            try:
                await asyncio.wait_for(blocked.wait(), timeout=2)
                self.assertEqual((watch.waiters, other.waiters), (1, 0))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(watch.waiters, 0)
            self.assertGreater(clock.steps[0][gate], 0)

    async def test_reservation_release_immediately_rechecks_actual_tpm(self):
        for shared in (True, False):
            budget = RunBudget(gateway=RequestWindow(max_inflight=16, tpm_limit=3200 if shared else 0))
            client = self.client(budget, tpm_limit=0 if shared else 3200)
            budget._wait = AsyncMock(side_effect=AssertionError("in-flight reservations must not poll"))

            async def post(*args, **kwargs):
                await asyncio.sleep(0)
                return success()

            client._client.post = post
            async with asyncio.timeout(2):
                await asyncio.gather(*(client.chat_completion({}) for _ in range(8)))
            window = client.gateway if shared else client.pacing
            self.assertGreater(window.stats["reservation_waits"], 0)
            self.assertEqual(window.stats["peak_inflight"], 1)
            self.assertEqual((window.window_tokens, window.inflight_estimate), (80, 0))

    def test_rolling_usage_waits_until_enough_tokens_expire(self):
        window = RequestWindow(max_inflight=4, tpm_limit=1000)
        with patch("swarmorg.client.time") as clock:
            for stamp in (10, 20, 30):
                clock.monotonic.return_value = stamp
                window.record(300)
            self.assertEqual(window.delay(600), 50)  # 10 and 20 must both expire
            self.assertEqual(window.delay(1200), 60)  # oversized request runs alone
            clock.monotonic.return_value = 80
            self.assertEqual(window.delay(600), 0)
            self.assertEqual(window.window_tokens, 300)

    async def test_shared_stop_wakes_slot_and_reservation_queues_without_aborting_active_http(self):
        for blocked in ("gateway", "model", "tpm"):
            gateway = RequestWindow(max_inflight=1 if blocked == "gateway" else 16,
                                    tpm_limit=3200 if blocked == "tpm" else 0)
            budget = RunBudget(gateway=gateway)
            client = self.client(budget, max_inflight=1 if blocked == "model" else 16)
            started, release = asyncio.Event(), asyncio.Event()

            async def post(*args, **kwargs):
                started.set()
                await release.wait()
                return success()

            client._client.post = post
            async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
                active = tasks.create_task(client.chat_completion({}))
                await started.wait()
                pending = [asyncio.create_task(client.chat_completion({})) for _ in range(8)]
                await asyncio.sleep(0)
                budget.stop("shared stop")
                results = await asyncio.gather(*pending, return_exceptions=True)
                self.assertTrue(all(isinstance(x, FatalProviderError) for x in results))
                self.assertFalse(active.done())
                release.set()
            self.assertEqual((client.stats["requests"], budget.tokens), (1, 10))
            for window in (client.pacing, gateway):
                self.assertEqual((window.stats["queued"], window._leased, window.inflight_estimate), (0, 0, 0))
