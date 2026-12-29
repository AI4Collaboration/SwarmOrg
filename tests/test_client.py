"""Offline transport, pacing and shared budget regressions."""
import asyncio
import json
import math
import unittest
from unittest.mock import AsyncMock, patch

import anyio
import httpx

from swarmorg import traces
from swarmorg.client import (
    ActorRequest, ChatClient, FatalProviderError, RequestRejected, RequestWindow, RetryExhausted, RunBudget, usage_counts,
)


def answer(usage):
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": usage})


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_anyio_end_of_stream_retries_before_returning_actions(self):
        class BrokenStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
                raise anyio.EndOfStream()

        def transport(request):
            if len(sent) == 0:
                sent.append(request)
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=BrokenStream())
            sent.append(request)
            return answer({"prompt_tokens": 21, "completion_tokens": 3})

        attempts, sent = [], []
        client = self.client(max_retries=2)
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
        body = ActorRequest(messages=[], stream=True, service_tier="priority", attempts=attempts)
        with patch.object(client.budget, "_wait", new=AsyncMock()), traces.capture() as saved:
            data = await client.chat_completion(body)
        self.assertEqual((saved[0]["failure_kind"], saved[0]["failure_stage"]), ("EndOfStream", "stream"))
        self.assertNotIn("failure_kind", saved[1])
        self.assertEqual(data["choices"][0]["message"]["content"], "ok")
        self.assertEqual([a["status"] for a in attempts], [None, 200])
        self.assertGreater(attempts[0]["backoff_ms"], 0)
        self.assertEqual(client.stats["missing_usage_responses"], 1)
        self.assertEqual([json.loads(r.content) for r in sent], [dict(body), dict(body)])

    def client(self, *responses, **options):
        client = ChatClient(api_base="https://gateway.invalid/v1", api_key="mock", model_id="mock", **options)
        self.addAsyncCleanup(client.close)
        client._client.post = AsyncMock(side_effect=responses)
        return client

    async def test_queued_calls_use_the_learned_body_at_dispatch(self):
        client = self.client(max_inflight=2, max_retries=2)
        barrier = asyncio.Barrier(2)
        seen = []

        async def reply(url, content):
            body = json.loads(content)
            seen.append(body)
            if "reasoning_effort" in body:
                await barrier.wait()
                return httpx.Response(400, text="Unsupported parameter: reasoning_effort")
            return answer({"total_tokens": 10})

        client._client.post = reply
        expected = {"model": "mock", "max_tokens": 512, "reasoning": {"effort": "medium"}}
        req = {**expected, "reasoning_effort": "medium"}
        async with asyncio.timeout(2):
            await asyncio.gather(*(client.chat_completion(req) for _ in range(16)))
        self.assertEqual(seen, [req, req] + [expected] * 16)
        self.assertEqual(req["reasoning_effort"], "medium")
        self.assertEqual(client.stats["retries"], 2)

    async def test_permanent_failures_do_not_replay_or_change_unsent_fields(self):
        client = self.client(
            httpx.Response(400, text="unsupported reasoning_effort"),
            httpx.Response(400, text="rejected by the upstream model"),
            httpx.Response(200, json={"error": {"code": "invalid_request_error"}}),
            answer({"cost": 0, "prompt_tokens": 3, "completion_tokens": 2}),
            max_run_cost_usd=1,
        )
        for _ in range(3):
            with self.assertRaises(RequestRejected):
                await client.chat_completion({})
        req = {"reasoning_effort": "low"}
        await client.chat_completion(req)
        self.assertEqual(json.loads(client._client.post.await_args.kwargs["content"]), req)
        self.assertEqual(client.stats["retries"], 0)
        self.assertEqual(client.budget.tokens, 5)

    def test_invalid_limits_rejected_before_transport(self):
        for value in (math.nan, math.inf, -1, False):
            for key in ("max_tokens", "max_cost_usd"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    RunBudget(**{key: value})
            for key in ("tpm_limit", "request_timeout", "max_retries", "max_inflight"):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.client(**{key: value})

    def test_unknown_usage_fails_closed_only_for_the_enabled_cap(self):
        for invalid in (None, "", False, -1, "NaN", math.inf, [], {}):
            for key, cap in (("total_tokens", "max_tokens"), ("cost", "max_cost_usd")):
                with self.subTest(key=key, invalid=invalid):
                    usage = {"total_tokens": 3, "cost": 0.25, key: invalid, "prompt_tokens_details": "?"}
                    counts = usage_counts(usage)
                    budget = RunBudget(**{cap: 100})
                    with self.assertRaises(FatalProviderError):
                        budget.record(usage, counts)
                    self.assertEqual((budget.tokens, budget.cost_usd), (0, 0.25) if key == "total_tokens" else (3, 0))
                    json.dumps(counts, allow_nan=False)
        self.assertEqual(usage_counts({"prompt_tokens": 2, "completion_tokens": "?"})["tokens"], 0)

    async def test_unreadable_success_with_token_cap_is_not_replayed(self):
        client = self.client(httpx.Response(200, content=b'{"choices":'), budget=RunBudget(max_tokens=500))
        with self.assertRaisesRegex(FatalProviderError, "max-run-tokens"):
            await client.chat_completion({})
        client._client.post.assert_awaited_once()
        self.assertEqual(client.stats["tokens"], 0)

    async def test_billed_failure_stops_before_retry(self):
        client = self.client(httpx.Response(503, json={"usage": {"cost": 0.25}}), max_run_cost_usd=0.25)
        with self.assertRaisesRegex(FatalProviderError, "cost limit"):
            await client.chat_completion({})
        self.assertEqual(client.stats["cost_usd"], 0.25)
        self.assertEqual(client.stats["retries"], 0)
        client._client.post.assert_awaited_once()

    async def test_shared_stop_interrupts_long_retry_and_cooldown(self):
        for status in (429, 503):
            budget = RunBudget(max_tokens=10)
            first = self.client(httpx.Response(status, headers={"retry-after": "3600"}), budget=budget)
            other = self.client(answer({"total_tokens": 10}), budget=budget)
            pending = asyncio.create_task(first.chat_completion({}))
            await asyncio.sleep(0)
            await other.chat_completion({})
            with self.assertRaisesRegex(FatalProviderError, "token limit"):
                await asyncio.wait_for(pending, timeout=1)
            first._client.post.assert_awaited_once()
            self.assertEqual(first.stats["retries"], 0)

    async def test_terminal_rate_limit_and_unknown_usage_pace_next_calls(self):
        client = self.client(
            httpx.Response(429, headers={"retry-after": "1m2.5s"}),
            answer({"total_tokens": "?", "cost": "NaN"}), answer({"total_tokens": 5}),
            max_retries=1, tpm_limit=3000,
        )
        waits = []
        with patch("swarmorg.client.time") as clock, patch("swarmorg.client.random.uniform", return_value=0):
            clock.monotonic.return_value = 100

            async def advance(delay):
                waits.append(delay)
                clock.monotonic.return_value += delay

            client.budget._wait = advance
            with self.assertRaisesRegex(RuntimeError, "429"):
                await client.chat_completion({})
            await client.chat_completion({})
            await client.chat_completion({})
        self.assertEqual(waits, [62.5, 60])
        self.assertEqual((client.stats["tokens"], client.stats["cost_usd"]), (5, 0))
        self.assertEqual(client.pacing.window_tokens, 5)

    async def test_invalid_header_uses_bounded_backoff_and_reuses_bytes(self):
        client = self.client(httpx.Response(502, headers={"retry-after": "Infinity"}), answer({}), max_retries=2)
        client.budget._wait = AsyncMock()
        with patch("swarmorg.client.random.uniform", return_value=0):
            await client.chat_completion({"messages": [{"content": "π"}]})
        client.budget._wait.assert_awaited_once_with(1.5)
        first, retry = client._client.post.await_args_list
        self.assertIs(first.kwargs["content"], retry.kwargs["content"])
        self.assertEqual((client.stats["requests"], client.stats["retries"]), (2, 1))

    async def test_502_wave_pauses_only_one_route_and_uses_one_real_probe(self):
        gateway = RequestWindow(max_inflight=8)
        budget = RunBudget(gateway=gateway)
        client = self.client(max_inflight=8, max_retries=1, budget=budget)
        healthy = self.client(answer({"total_tokens": 1}), budget=budget)
        wave = asyncio.Barrier(8)

        async def broken(*args, **kwargs):
            await wave.wait()
            return httpx.Response(502, headers={"retry-after": "30"})

        client._client.post = broken
        async with asyncio.timeout(3):
            results = await asyncio.gather(*(client.chat_completion({}) for _ in range(8)), return_exceptions=True)
            self.assertTrue(all(isinstance(r, RetryExhausted) for r in results))
            route = client.pacing
            self.assertEqual((route.stats["transport_failures"], route.stats["transport_pauses"]), (8, 1))
            self.assertGreater(route.delay(1), 0)
            self.assertEqual(gateway.delay(1), 0)
            await healthy.chat_completion({})
            await route.success(0)  # Late success from the pre-pause wave.
            self.assertEqual(route.limit, 1)

            route.cooldown = 0
            client._client.post = AsyncMock(return_value=httpx.Response(502))
            with self.assertRaises(RetryExhausted):
                await client.chat_completion({})
            self.assertEqual(route.stats["transport_pauses"], 2)
            self.assertGreater(route.delay(1), 0)
            route.cooldown = 0
            probing, release = asyncio.Event(), asyncio.Event()

            async def recovered(*args, **kwargs):
                probing.set()
                await release.wait()
                return answer({"total_tokens": 3})

            client._client.post = AsyncMock(side_effect=recovered)
            async with asyncio.TaskGroup() as tasks:
                for _ in range(4):
                    tasks.create_task(client.chat_completion({}))
                await probing.wait()
                self.assertEqual(client._client.post.await_count, 1)
                release.set()
            self.assertGreater(route.limit, 1)
            self.assertEqual((client.stats["requests"], client.stats["retries"], budget.tokens), (13, 0, 13))

    async def test_transport_breaker_honors_global_scope_and_clears_on_success(self):
        for failure in (httpx.Response(502, headers={"x-ratelimit-scope": "global"}), httpx.ConnectError("offline")):
            gateway = RequestWindow(max_inflight=8)
            client = self.client(failure, failure, answer({"total_tokens": 1}), failure, failure, failure,
                                 budget=RunBudget(gateway=gateway), max_retries=1)
            for i in range(6):
                self.assertEqual(gateway.delay(1), 0)
                if i == 2:
                    await client.chat_completion({})
                else:
                    with self.assertRaises(RetryExhausted):
                        await client.chat_completion({})
            self.assertGreater(gateway.delay(1), 0)
            self.assertEqual((gateway.limit, gateway.stats["transport_pauses"]), (1, 1))
            self.assertEqual(client.pacing.stats["backoffs"], 0)

    async def test_stream_timeout_stages_and_callback_isolation(self):
        class TimeoutStream(httpx.AsyncByteStream):
            def __init__(self, stage):
                self.stage = stage

            async def __aiter__(self):
                yield b': ping\n\ndata: {"choices":[{"delta":{"role":"assistant"}}]}\n\n'
                if self.stage != "first_output":
                    yield b'data: {"choices":[{"delta":{"content":"unfinished"}}]}\n\n'
                    yield b'data: {"choices":[{"delta":{"content":""}}]}\n\n'
                    yield b'data: {"choices":[{"delta":{"tool_calls":[{"function":{"arguments":"{"}}]}}]}\n\n'
                if self.stage == "trailer":
                    yield b'data: {"choices":[{"finish_reason":"stop","delta":{}}]}\n\n'
                raise httpx.ReadTimeout("disconnected")

        client = self.client(max_retries=1)
        await client.close()
        output = []
        stages = ("first_output", "stream", "trailer")

        def handler(request):
            body = json.loads(request.content)
            self.assertEqual(set(body), {"messages", "stream"})
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=TimeoutStream(body["messages"][0]["content"]))

        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        requests = [ActorRequest(messages=[{"content": stage}], stream=True,
                                 on_stream_output=lambda s=stage: output.append(s)) for stage in stages]
        results = await asyncio.gather(*(client.chat_completion(req) for req in requests), return_exceptions=True)
        self.assertTrue(all(isinstance(r, RetryExhausted) for r in results))
        self.assertCountEqual(output, ["stream", "stream", "trailer", "trailer"])
        self.assertEqual(client.stats["timeout_stages"], dict.fromkeys(stages, 1))
        self.assertEqual(client.stats["missing_usage_causes"], {"ReadTimeout": 3})
        self.assertEqual(client.pacing.stats["transport_pauses"], 1)
        self.assertEqual(client.gateway.stats["backoffs"], 0)
        self.assertNotIn("unfinished", json.dumps(client.stats))
        self.assertEqual(client.stats["timed_responses"], 0)

    async def test_sse_stream_reassembles_tool_calls_extra_content_and_usage(self):
        events = [
            ": keep-alive",
            'data: {"id":"g1","model":"m","choices":[{"index":0,"delta":{"role":"assistant","reasoning":"think "}}]}',
            'data: {"id":"g1","choices":[{"index":0,"delta":{"reasoning":"more","tool_calls":[{"index":0,"id":"c1","type":"function","extra_content":{"google":{"thought_signature":"sig"}},"function":{"name":"bash","arguments":"{\\"command\\":"}}]}}]}',
            'data: {"id":"g1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"arguments":"\\"echo hi\\"}"}}]},"finish_reason":"tool_calls"}]}',
            'data: {"id":"g1","choices":[],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":20}}',
            "data: [DONE]",
        ]
        sse_bytes = ("\n\n".join(events) + "\n\n").encode()
        seen_bodies = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen_bodies.append(body)
            if "stream_options" in body:
                return httpx.Response(400, text="unknown parameter: stream_options")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_bytes)

        client = ChatClient(api_base="https://example.invalid/v1", api_key="mock", model_id="m", max_retries=2)
        await client.close()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.close)
        res = await client.chat_completion({"model": "m", "messages": [], "stream": True, "stream_options": {"include_usage": True}})
        self.assertEqual(len(seen_bodies), 2)
        self.assertNotIn("stream_options", seen_bodies[1])
        msg = res["choices"][0]["message"]
        self.assertEqual(msg["reasoning"], "think more")
        self.assertEqual(msg["tool_calls"][0]["id"], "c1")
        self.assertEqual(msg["tool_calls"][0]["function"], {"name": "bash", "arguments": '{"command":"echo hi"}'})
        self.assertEqual(msg["tool_calls"][0]["extra_content"], {"google": {"thought_signature": "sig"}})
        self.assertEqual(client.stats["tokens"], 20)

    async def test_streamed_calls_without_indexes_are_matched_by_id(self):
        chunks = []
        for cid, args in (("a", '{"value":'), ("b", '{"value":'), ("b", "2}"), ("a", "1}")):
            call = {"id": cid, "function": {"name": "test", "arguments": args}}
            chunks.append({"choices": [{"delta": {"tool_calls": [call]}}]})
        chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls"}], "usage": {"total_tokens": 14}})
        data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        client = self.client()
        client._client.send = AsyncMock(return_value=httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=data))
        response = await client.chat_completion({"stream": True})
        calls = response["choices"][0]["message"]["tool_calls"]
        self.assertEqual([(c["id"], c["function"]) for c in calls], [
            ("a", {"name": "test", "arguments": '{"value":1}'}),
            ("b", {"name": "test", "arguments": '{"value":2}'}),
        ])

    async def test_long_interleaved_tool_arguments_remain_exact_strings(self):
        texts = [json.dumps({"command": part * 3000}, ensure_ascii=False) for part in ("字\n", 'π"\\')]
        chunks = []
        for start in range(0, max(map(len, texts)), 16):
            calls = [
                {"index": i, "id": f"c{i}", "function": {"arguments": text[start:start + 16],
                                                         "name": "bash" if not start else None}}
                for i, text in reversed(list(enumerate(texts))) if start < len(text)
            ]
            chunks.append({"choices": [{"delta": {"tool_calls": calls}}]})
        chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls"}], "usage": {"total_tokens": 99}})
        stream = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        client = self.client()
        client._client.send = AsyncMock(return_value=httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream))
        result = await client.chat_completion({"stream": True})
        calls = result["choices"][0]["message"]["tool_calls"]
        self.assertEqual([c["function"]["arguments"] for c in calls], texts)

    async def test_gateway_eof_never_counts_as_a_final_answer_or_dispatchable_tool(self):
        for choice in (
            {"delta": {"content": "partial"}},
            {"delta": {"tool_calls": [{"id": "c", "function": {"name": "bash", "arguments": "{}"}}]}},
            {"delta": {"tool_calls": [{"index": 0, "function": {"name": "bash"}}]}, "finish_reason": "tool_calls"},
            {"delta": {}, "finish_reason": "tool_calls"},
        ):
            with self.subTest(choice=choice):
                client = self.client(max_retries=1)
                data = json.dumps({"choices": [choice], "usage": {"total_tokens": 7}})
                client._client.send = AsyncMock(return_value=httpx.Response(
                    200, headers={"content-type": "text/event-stream"}, content=f"data: {data}\n\n"))
                with self.assertRaises(RequestRejected):
                    await client.chat_completion({"stream": True})
                client._client.send.assert_awaited_once()
                self.assertEqual(client.budget.tokens, 7)

    async def test_retry_interrupted_sse_counts_both_responses_but_returns_only_the_complete_one(self):
        client = self.client(max_retries=2)
        client.budget._wait = AsyncMock()
        partial = {"choices": [{"delta": {"tool_calls": [
            {"id": "t1", "function": {"name": "bash", "arguments": "{}"}}
        ]}}], "usage": {"total_tokens": 12}}
        client._client.send = AsyncMock(side_effect=[
            httpx.Response(200, headers={"content-type": "text/event-stream"}, content=f"data: {json.dumps(partial)}\n\n"),
            answer({"total_tokens": 7}),
        ])
        result = await client.chat_completion({"stream": True})
        self.assertEqual(result["choices"][0]["message"], {"content": "ok"})
        self.assertEqual(client.stats["incomplete_streams"], 1)
        self.assertEqual(client.stats["retries"], 1)
        self.assertEqual(client.budget.tokens, 19)

    async def test_capacity_inside_success_and_retry_after_variants(self):
        client = self.client(
            httpx.Response(200, json={"error": {"type": "overloaded_error"}}, headers={"retry-after-ms": "1250"}),
            httpx.Response(200, json={"error": {"code": "rate_limit_exceeded"}},
                           headers={"retry-after": "Thu, 01 Jan 1970 00:02:00 GMT"}),
            answer({"total_tokens": 5}), max_retries=3,
        )
        waits = []
        with patch("swarmorg.client.time") as clock, patch("swarmorg.client.random.uniform", return_value=0):
            clock.monotonic.return_value = 0
            clock.time.return_value = 100

            async def advance(delay):
                waits.append(delay)
                clock.monotonic.return_value += delay
                clock.time.return_value += delay

            client.budget._wait = advance
            await client.chat_completion({})
        self.assertEqual(waits, [1.25, 18.75])
        self.assertEqual((client.stats["rate_limits"], client.stats["retries"]), (1, 2))

    async def test_retry_reset_deadlines_and_explicit_retry_after_precedence(self):
        cases = [
            ({"x-ratelimit-reset-requests": "12s", "x-ratelimit-remaining-requests": "0",
              "x-ratelimit-reset-tokens": "1m", "x-ratelimit-remaining-tokens": "9000"}, 12),
            ({"x-ratelimit-reset": "1700000005000"}, 5),
            ({"x-ratelimit-reset": "1700000002"}, 2),
            ({"ratelimit-reset": "500ms"}, 0.5),
            ({"x-ratelimit-reset-tokens": "2m", "retry-after-ms": "50"}, 0.05),
            ({"x-ratelimit-reset": "Infinity"}, 3),
        ]
        for headers, expected in cases:
            client = self.client(httpx.Response(429, headers=headers), max_retries=1)
            with self.subTest(headers=headers), patch("swarmorg.client.time") as clock, \
                    patch("swarmorg.client.random.uniform", return_value=0):
                clock.time.return_value = 1700000000
                clock.monotonic.return_value = 10
                with self.assertRaises(RequestRejected) as err:
                    await client.chat_completion({})
                self.assertAlmostEqual(err.exception.retry_after, expected)
                self.assertAlmostEqual(client.pacing.delay(1), expected)

    async def test_success_with_exhausted_global_rpm_defers_other_model(self):
        gateway = RequestWindow(max_inflight=4)
        budget = RunBudget(gateway=gateway)
        last = answer({"total_tokens": 5})
        last.headers.update({"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "3s",
                             "x-ratelimit-scope": "global"})
        a, b = self.client(last, budget=budget), self.client(answer({"total_tokens": 5}), budget=budget)
        waits = []
        with patch("swarmorg.client.time") as clock, patch("swarmorg.client.random.uniform", return_value=0):
            clock.monotonic.return_value = 100

            async def advance(delay):
                waits.append(delay)
                clock.monotonic.return_value += delay

            budget._wait = advance
            await a.chat_completion({})
            await b.chat_completion({})
        self.assertEqual(waits, [3])
        self.assertEqual(gateway.stats["backoffs"], 0)
        self.assertEqual(a.pacing.cooldown, 0)

    async def test_explicit_stream_options_rejection_uses_metered_json_under_cap(self):
        client = self.client(budget=RunBudget(max_tokens=1000), max_retries=2)
        rejection = {"detail": [{"type": "extra_forbidden", "loc": ["body", "stream_options"],
                                  "input": {"prompt_cache_key": "echo", "reasoning": {}}}]}
        replies = iter([
            httpx.Response(422, json=rejection), answer({"total_tokens": 15}), answer({}),
        ])
        bodies = []

        async def send(request, **kwargs):
            bodies.append(json.loads(request.content))
            return next(replies)

        client._client.send = send
        req = {"stream": True, "stream_options": {"include_usage": True}, "prompt_cache_key": "fixture"}
        await client.chat_completion(req)
        with self.assertRaisesRegex(FatalProviderError, "max-run-tokens"):
            await client.chat_completion(req)
        fallback = {"stream": False, "prompt_cache_key": "fixture"}
        self.assertEqual(bodies, [req, fallback, fallback])
        self.assertTrue(client.stats["json_fallback"])
        self.assertEqual(client.stats["missing_usage_causes"], {"response": 1})
        self.assertEqual(client.budget.tokens, 15)
        self.assertEqual(client.stats["retries"], 1)

    async def test_upstream_stream_interrupted_in_http_200_retries(self):
        client = self.client(
            httpx.Response(200, json={"error": {"code": "upstream_stream_interrupted", "message": "Upstream closed"}}),
            answer({"total_tokens": 7}), max_retries=2,
        )
        with patch("swarmorg.client.random.uniform", return_value=0):
            client.budget._wait = AsyncMock()
            data = await client.chat_completion({})
        self.assertEqual(data["choices"][0]["message"]["content"], "ok")
        self.assertEqual(client.stats["retries"], 1)
        self.assertEqual(client.stats["incomplete_streams"], 1)
        self.assertEqual(client.stats["missing_usage_responses"], 1)
        self.assertEqual(client.pacing.stats["backoffs"], 0)

    async def test_partial_stream_with_error_event_respects_spend_stop_and_never_returns_partial_tools(self):
        events = (
            'data: {"model":"mock","choices":[{"delta":{"tool_calls":[{"id":"c","index":0,'
            '"function":{"name":"bash","arguments":"{}"}}]}}]}\n\n'
            'data: {"error":{"code":"upstream_stream_interrupted","type":"server_error"}}\n\n'
        )
        for cap in (0, 1000):
            client = self.client(max_retries=2, budget=RunBudget(max_tokens=cap))
            client._client.send = AsyncMock(side_effect=[
                httpx.Response(200, headers={"content-type": "text/event-stream"}, content=events),
                answer({"total_tokens": 7}),
            ])
            client.budget._wait = AsyncMock()
            if cap:
                with self.assertRaises(FatalProviderError):
                    await client.chat_completion({"stream": True})
                client._client.send.assert_awaited_once()
            else:
                reply = await client.chat_completion({"stream": True})
                self.assertEqual(reply["choices"][0]["message"], {"content": "ok"})
                self.assertEqual(client.stats["retries"], 1)
            self.assertEqual(client.stats["missing_usage_responses"], 1)
            self.assertEqual(client.pacing.stats["backoffs"], 0)

    async def test_policy_filter_errors_raise_content_filter_error(self):
        from swarmorg.client import ContentFilterError
        for resp in (
            httpx.Response(200, json={"error": {"code": "invalid_prompt", "message": "Invalid prompt: flagged as potentially violating our usage policy."}}),
            httpx.Response(200, json={"error": {"code": "invalid_request_error", "message": "Request blocked."}}),
            httpx.Response(400, json={"error": {"code": "content_policy_violation", "message": "Blocked"}}),
        ):
            client = self.client(resp)
            with self.assertRaises(ContentFilterError):
                await client.chat_completion({})
        for msg in ("Bad JSON schema", "Unsupported property content_filter in JSON schema"):
            client = self.client(httpx.Response(400, json={"error": {"code": "invalid_request_error", "message": msg}}))
            with self.assertRaises(RequestRejected):
                await client.chat_completion({})
            client._client.post.assert_awaited_once()

    async def test_quota_denial_inside_rate_limit_does_not_retry(self):
        for body in ({"error": {"code": "insufficient_quota"}}, {"code": "insufficient_quota"}):
            client = self.client(httpx.Response(429, json=body))
            with self.assertRaises(FatalProviderError):
                await client.chat_completion({})
            self.assertTrue(client.budget.stopped)
            client._client.post.assert_awaited_once()

    async def test_503_capacity_sets_shared_cooldown_and_rpm_limit_paces(self):
        client = self.client(
            httpx.Response(503, text="at capacity"),
            answer({"total_tokens": 5}),
            answer({"total_tokens": 5}),
            max_retries=2, rpm_limit=2,
        )
        waits = []
        with patch("swarmorg.client.time") as clock, patch("swarmorg.client.random.uniform", return_value=0):
            clock.monotonic.return_value = 100.0

            async def advance(delay):
                waits.append(round(delay, 2))
                clock.monotonic.return_value += delay

            client.budget._wait = advance
            await client.chat_completion({})
            self.assertGreater(client.pacing.cooldown, 100.0)
            await client.chat_completion({})
        # First wait: 3.0s shared 503 cooldown; second wait: 57.0s for 2-RPM window after 2 requests.
        self.assertEqual(waits, [3.0, 57.0])

    async def test_shared_request_cap_saturates_and_releases_across_models(self):
        budget = RunBudget(gateway=RequestWindow(max_inflight=5))
        a = self.client(max_inflight=3, budget=budget)
        b = self.client(max_inflight=3, budget=budget)
        full, release = asyncio.Event(), asyncio.Event()
        busy = 0

        async def send(*args, **kwargs):
            nonlocal busy
            busy += 1
            self.assertLessEqual(busy, 5)
            if busy == 5:
                full.set()
            try:
                await release.wait()
                return answer({"total_tokens": 8})
            finally:
                busy -= 1

        a._client.post = b._client.post = send
        async with asyncio.timeout(3), asyncio.TaskGroup() as group:
            for client in [a, b] * 12:
                group.create_task(client.chat_completion({}))
            await full.wait()
            self.assertEqual(busy, 5)
            self.assertEqual(a.pacing.stats["peak_inflight"], 3)
            release.set()
        self.assertEqual(budget.gateway.stats["peak_inflight"], 5)
        self.assertLessEqual(b.pacing.stats["peak_inflight"], 3)
        self.assertEqual(budget.gateway.inflight_estimate, 0)
        self.assertEqual(budget.tokens, 24 * 8)

    async def test_limited_model_never_holds_the_last_shared_slot_during_backoff(self):
        budget = RunBudget(gateway=RequestWindow(max_inflight=1))
        a = self.client(httpx.Response(503, headers={"retry-after": "60"}), budget=budget)
        b = self.client(answer({"total_tokens": 10}), budget=budget)
        waiting = asyncio.Event()
        async def pause(delay):
            waiting.set()
            await asyncio.Future()
        budget._wait = pause
        async with asyncio.timeout(2), asyncio.TaskGroup() as group:
            sleeping = group.create_task(a.chat_completion({}))
            await waiting.wait()
            self.assertEqual((await b.chat_completion({}))["usage"]["total_tokens"], 10)
            sleeping.cancel()
        self.assertEqual(budget.gateway.inflight_estimate, 0)
        self.assertEqual(a.pacing.stats["backoffs"], 1)
        self.assertEqual(b.pacing.stats["backoffs"], 0)

    async def test_shared_rolling_rpm_and_tpm_and_global_retry_after(self):
        for settings in ({"rpm_limit": 1}, {"tpm_limit": 2100}):
            with self.subTest(settings=settings), patch("swarmorg.client.time") as clock:
                clock.monotonic.return_value = 100
                waits = []

                async def advance(delay):
                    waits.append(delay)
                    clock.monotonic.return_value += delay

                budget = RunBudget(gateway=RequestWindow(max_inflight=2, **settings))
                budget._wait = advance
                a = self.client(answer({"total_tokens": 500}), budget=budget)
                b = self.client(answer({"total_tokens": 500}), budget=budget)
                await a.chat_completion({})
                await b.chat_completion({})
                self.assertEqual(waits, [60])

        budget = RunBudget(gateway=RequestWindow(max_inflight=8))
        a = self.client(httpx.Response(429, headers={"retry-after": "3", "x-ratelimit-scope": "global"}),
                        budget=budget, max_retries=1)
        with self.assertRaisesRegex(RuntimeError, "429"):
            await a.chat_completion({})
        self.assertEqual(budget.gateway.limit, 4)
        self.assertGreater(budget.gateway.delay(1), 0)

    async def test_gateway_ramps_to_capacity_then_recovers_cautiously_after_overload(self):
        gateway = RequestWindow(max_inflight=8, initial_inflight=2)
        client = self.client(max_inflight=12, budget=RunBudget(gateway=gateway))
        # Hold each wave open until the window is saturated by real callers.
        full, release = asyncio.Event(), asyncio.Event()

        async def respond(*args, **kwargs):
            if gateway.stats["inflight"] == gateway.limit:
                full.set()
            await release.wait()
            return answer({"total_tokens": 1})

        client._client.post = respond
        async with asyncio.timeout(3), asyncio.TaskGroup() as tasks:
            for _ in range(14):
                tasks.create_task(client.chat_completion({}))
            for size in (2, 4, 8):
                await full.wait()
                self.assertEqual((gateway.limit, gateway.stats["inflight"]), (size, size))
                full.clear()
                release.set()
                release = asyncio.Event()
        self.assertEqual((gateway.stats["inflight"], gateway.stats["peak_inflight"]), (0, 8))
        gateway.overload(gateway.generation, 0)
        self.assertEqual(gateway.limit, 4)
        for _ in range(4):
            await gateway.success(gateway.generation)
        self.assertEqual(gateway.limit, 5)
        self.assertEqual(RequestWindow(max_inflight=1, initial_inflight=128).limit, 1)

    async def test_one_reduction_per_overload_wave_and_bounded_recovery(self):
        client = self.client(max_inflight=8, max_retries=1)
        wave = asyncio.Barrier(8)

        async def overloaded(*args, **kwargs):
            await wave.wait()
            return httpx.Response(503, headers={"retry-after": "0"})

        client._client.post = overloaded
        with patch("swarmorg.client.random.uniform", return_value=0):
            async with asyncio.timeout(3):
                failed = await asyncio.gather(*(client.chat_completion({}) for _ in range(8)), return_exceptions=True)
        self.assertTrue(all(isinstance(e, RuntimeError) for e in failed))
        self.assertEqual(client.pacing.limit, 4)
        self.assertEqual(client.pacing.stats["backoffs"], 1)
        client._client.post = AsyncMock(return_value=answer({"total_tokens": 1}))
        for _ in range(4):
            await client.chat_completion({})
        self.assertEqual(client.pacing.limit, 5)
        for _ in range(24):
            await client.chat_completion({})
        self.assertEqual(client.pacing.limit, 8)

    async def test_mid_stream_timeout_fail_closes_spend_caps_and_paces_tpm(self):
        class HangingStream(httpx.AsyncByteStream):
            def __init__(self, started: asyncio.Event | None = None):
                self.started = started

            async def __aiter__(self):
                yield b'data: {"choices":[{"delta":{"role":"assistant","content":"partial"}}]}\n\n'
                if self.started:
                    self.started.set()
                await asyncio.Event().wait()

        for cap in ({"max_tokens": 1000}, {"max_cost_usd": 0.25}):
            with self.subTest(cap=cap):
                budget = RunBudget(**cap)
                budget._wait = AsyncMock()
                client = ChatClient(api_base="https://gateway.invalid/v1", api_key="mock", model_id="mock",
                                    request_timeout=0.02, max_retries=2, tpm_limit=50000, budget=budget)
                await client.close()
                client._client = httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=HangingStream())
                ))
                self.addAsyncCleanup(client.close)
                with self.assertRaises(FatalProviderError):
                    await client.chat_completion({"stream": True})
                self.assertEqual((client.stats["requests"], client.stats["retries"]), (1, 0))
                self.assertEqual(client.stats["missing_usage_responses"], 1)
                self.assertGreater(client.pacing.window_tokens, 0)
                self.assertTrue(budget.stopped)

        # Without a hard spend cap, retries proceed while TPM and missing-usage telemetry record the timeout.
        budget = RunBudget()
        budget._wait = AsyncMock()
        client = ChatClient(api_base="https://gateway.invalid/v1", api_key="mock", model_id="mock",
                            request_timeout=0.02, max_retries=2, tpm_limit=50000, budget=budget)
        await client.close()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=HangingStream())
        ))
        self.addAsyncCleanup(client.close)
        with self.assertRaisesRegex(RuntimeError, "TimeoutError"):
            await client.chat_completion({"stream": True})
        self.assertEqual((client.stats["requests"], client.stats["retries"], client.stats["missing_usage_responses"]), (2, 1, 2))
        self.assertEqual(client.stats["timeout_stages"], {"stream": 2})
        self.assertEqual(client.stats["last_timeout"]["attempt"], 2)
        self.assertGreater(client.stats["last_timeout"]["silent_ms"], 0)
        self.assertGreater(client.pacing.window_tokens, 0)
        self.assertEqual(budget.stopped, "")

        # External task cancellation must not stop the shared budget.
        started = asyncio.Event()
        budget = RunBudget(max_tokens=1000)
        client = ChatClient(api_base="https://gateway.invalid/v1", api_key="mock", model_id="mock",
                            request_timeout=5.0, max_retries=2, budget=budget)
        await client.close()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=HangingStream(started))
        ))
        self.addAsyncCleanup(client.close)
        task = asyncio.create_task(client.chat_completion({"stream": True}))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(budget.stopped, "")
        self.assertEqual(client.pacing.inflight_estimate, 0)
        self.assertEqual(client.stats["cancelled_requests"], 1)
        self.assertEqual(client.stats["cancellation_stages"], {"stream": 1})
        self.assertIsNotNone(client.stats["last_cancellation"]["last_output_ms"])
        self.assertGreaterEqual(client.stats["last_cancellation"]["admission_ms"], 0)
        self.assertEqual(client.stats["usage_records"], 0)
        self.assertEqual(client.stats["timeout_stages"], {})

    async def test_concurrency_recovery_immediately_wakes_queued_waiter(self):
        window = RequestWindow(max_inflight=4)
        window.overload(0, 0.0)
        self.assertEqual(window.limit, 2)
        hold_a, hold_b = asyncio.Event(), asyncio.Event()
        entered = []

        async def worker(name, gate):
            async with window as gen:
                entered.append(name)
                await gate.wait()
            return gen

        t1 = asyncio.create_task(worker("a", hold_a))
        t2 = asyncio.create_task(worker("b", hold_b))
        while len(entered) < 2:
            await asyncio.sleep(0)
        t3 = asyncio.create_task(worker("c", hold_b))
        t4 = asyncio.create_task(worker("d", hold_b))
        await asyncio.sleep(0)
        self.assertEqual(entered, ["a", "b"])
        hold_a.set()
        gen = await t1
        # Waiter c enters the freed slot (2 active: b, c); waiter d is still blocked.
        while len(entered) < 3:
            await asyncio.sleep(0)
        self.assertEqual(entered, ["a", "b", "c"])
        await window.success(gen)
        await window.success(gen)
        # Expanding limit from 2 -> 3 must wake waiter d immediately even while b and c are held.
        self.assertEqual(window.limit, 3)
        async with asyncio.timeout(1):
            while len(entered) < 4:
                await asyncio.sleep(0)
        hold_b.set()
        await asyncio.gather(t2, t3, t4)

    async def test_dropped_stream_options_without_usage_is_tracked(self):
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if "stream_options" in body:
                return httpx.Response(400, text="unknown parameter: stream_options")
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                content=b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n',
            )

        client = ChatClient(api_base="https://gateway.invalid/v1", api_key="mock", model_id="m", max_retries=2)
        await client.close()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.close)
        await client.chat_completion({"stream": True, "stream_options": {"include_usage": True}})
        await client.chat_completion({"stream": True, "stream_options": {"include_usage": True}})
        self.assertEqual((client.stats["tokens"], client.stats["missing_usage_responses"]), (0, 2))
