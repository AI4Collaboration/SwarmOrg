"""Wire-level adapter tests. All HTTP responses are local fixtures."""
import asyncio
from collections import Counter
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from swarmorg import axonhub_agent as agent, environment, pilot_timing, traces
from swarmorg.client import ActorRequest, ContextLengthError, RequestRejected
from swarmorg.identity import ModelIdentityError
from swarmorg.pilot_scheduler import StepLimits


def completion(*, tier=None, tool=False, call_id="abc", model="openai/gpt-6.1-terra"):
    delta = {"content": "done"}
    if tool:
        delta = {"tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                 "function": {"name": "read", "arguments": "{}"}}]}
    chunks = [
        {"model": model, "choices": [{"delta": delta, "finish_reason": "tool_calls" if tool else "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 16, "completion_tokens": 4}, "service_tier": tier},
    ]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n")


def messages(*blocks, reason="end_turn", error=None):
    events = [{"type": "message_start", "message": {"model": "claude-opus-5-6", "usage": {"input_tokens": 12}}}]
    events.extend(blocks)
    if error:
        events.append({"type": "error", "error": {"type": error}})
    else:
        events.extend([{"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 3}},
                       {"type": "message_stop"}])
    return httpx.Response(200, headers={"content-type": "text/event-stream", "retry-after-ms": "0"},
                          content="".join(f"data: {json.dumps(e)}\n\n" for e in events))


class AxonHubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, {
            "OPENAI_BASE_URL": "https://gateway.invalid/v1", "OPENAI_API_KEY": "test-only",
            "SWARMORG_SERVICE_TIER": "priority",
        }, clear=True))
        self.addAsyncCleanup(agent.close_clients)
        self.clock = pilot_timing.PilotTiming({"projects": {}})
        self.sent = []
        self.replies = []

        def respond(request):
            self.sent.append(json.loads(request.content))
            return self.replies.pop(0)

        client = agent._client_for(os.environ["OPENAI_BASE_URL"], "test-only", agent.resolve_model_id("terra"),
                                   max_retries=10, request_timeout=600)
        self.client = client
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))

    def make(self, member="A", prompt="test", tools=None):
        return agent.make_agent(member, prompt, tools or {}, model="terra", seed=7281, bundle=1)

    def router(self, model="opus"):
        os.environ.update(OPENAI_BASE_URL="https://openrouter.ai/api/v1", OPENROUTER_API_KEY="router-only",
                          SWARMORG_SERVICE_TIER="")
        client = agent._client_for(os.environ["OPENAI_BASE_URL"], "router-only", agent.resolve_model_id(model),
                                   max_retries=3, request_timeout=60)
        client.budget._wait = AsyncMock()
        return client

    async def test_openrouter_full_tool_history_and_signature_after_fragmented_retry(self):
        client = self.router()
        body = ('字🧪"\\\n' * 1600)[:8000]
        raw = json.dumps({"to": "B", "body": body}, ensure_ascii=False)
        blocks = [{"type": "reasoning.text", "text": "part one", "index": 0},
                  {"type": "reasoning.text", "text": "part two", "signature": "signed", "index": 0}]
        extra = {"google": {"thought_signature": "token"}}

        def events(cut):
            calls = [{"index": 0, "id": "a", "function": {"name": "read", "arguments": "{}"}},
                     {"index": 1, "id": "b", "extra_content": extra,
                      "function": {"name": "send", "arguments": raw[:17]}}]
            parts = [{"reasoning_details": [blocks[0]], "tool_calls": calls},
                     {"reasoning_details": [blocks[1]], "reasoning": "mirror"}]
            if not cut:
                parts.extend({"tool_calls": [{"index": 1, "function": {"arguments": raw[i:i+101]}}]}
                             for i in range(17, len(raw), 101))
            rows = [{"model": agent.DEFAULT_MODELS["opus"], "provider": "host", "choices": [{"delta": part}]}
                    for part in parts]
            rows.append({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
            data = "".join(f"data: {json.dumps(row, ensure_ascii=False)}\n\n" for row in rows).encode()

            class Fragments(httpx.AsyncByteStream):
                async def __aiter__(self):
                    for k in range(0, len(data), 97):
                        yield data[k:k+97]

            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Fragments())

        client._client.send = AsyncMock(side_effect=[
            events(True), events(False), completion(model=agent.DEFAULT_MODELS["opus"])])
        step = agent.make_agent("A", "A only", {}, model="opus", seed=7281, bundle=1)
        with traces.capture() as attempts:
            response = await step([])
        self.assertEqual(response["actions"], [("read", {}), ("send", {"to": "B", "body": body})])
        self.assertEqual(attempts[0]["failure_kind"], "incomplete_stream")
        self.assertEqual(attempts[0]["message"]["tool_calls"][1]["function"]["arguments"], raw[:17])
        self.assertEqual(attempts[1]["provider"], "host")
        self.assertEqual(client.stats["incomplete_streams"], 1)
        reply = {"messages": [{"body": body}], "remaining_unread": 42}
        await step([reply, {"ok": True}])
        first, second, last = [call.kwargs["request"] for call in client._client.send.await_args_list]
        self.assertEqual(first.content, second.content)
        self.assertEqual(last.headers["X-OpenRouter-Cache"], "false")
        self.assertNotIn("AH-Thread-Id", last.headers)
        payload = json.loads(last.content)
        self.assertEqual(payload["session_id"], json.loads(first.content)["session_id"])
        self.assertEqual(payload["session_id"], attempts[1]["request"]["session_id"])
        self.assertEqual(payload["cache_control"], {"type": "ephemeral"})
        self.assertEqual(payload["provider"], {"require_parameters": True})
        self.assertEqual(payload["plugins"], [{"id": "context-compression", "enabled": False}])
        self.assertEqual(payload["reasoning"], {"effort": "high"})
        self.assertNotIn("reasoning_effort", payload)
        self.assertNotIn("prompt_cache_key", payload)
        opening, turn, read, send = payload["messages"]
        self.assertEqual(opening["content"], "A only")
        self.assertEqual(turn["reasoning_details"], blocks)
        self.assertNotIn("reasoning", turn)
        self.assertEqual(turn["tool_calls"][1]["extra_content"], extra)
        self.assertEqual(turn["tool_calls"][1]["function"]["arguments"], raw)
        self.assertEqual((read["tool_call_id"], send["tool_call_id"]), ("a", "b"))
        self.assertEqual(json.loads(read["content"]), reply)

    async def test_openrouter_excludes_bedrock_for_gpt_and_keeps_the_routing_evidence(self):
        for alias in ("astra", "sol", "terra"):
            with self.subTest(alias=alias):
                client = self.router(alias)
                client._client.send = AsyncMock(return_value=completion(model=agent.DEFAULT_MODELS[alias]))
                step = agent.make_agent("A", "test", {}, model=alias, seed=7281, bundle=1)
                with traces.capture() as attempts:
                    await step([])
                body = json.loads(client._client.send.await_args.kwargs["request"].content)
                self.assertEqual(body["provider"], {"require_parameters": True, "ignore": ["amazon-bedrock"]})
                self.assertEqual(body["provider"], attempts[0]["request"]["provider"])
                self.assertEqual(body["reasoning"], {"effort": "high"})

    async def test_openrouter_limits_stop_before_tools_and_never_shorten_the_prompt(self):
        client = self.router("neon")
        model = agent.DEFAULT_MODELS["neon"]
        choice = {"finish_reason": "tool_calls", "native_finish_reason": "MAX_TOKENS",
                  "delta": {"tool_calls": [{"index": 0, "id": "a",
                                           "function": {"name": "read", "arguments": "{}"}}]}}
        event = json.dumps({"model": model, "choices": [choice]})
        client._client.send = AsyncMock(side_effect=[
            httpx.Response(200, headers={"content-type": "text/event-stream"}, content=f"data: {event}\n\n"),
            httpx.Response(400, json={"error": {"message": "Exceeded context window"}}),
            httpx.Response(400, json={"error": {"message": "unsupported reasoning", "param": "reasoning"}})])
        prompt = "完整" * 50000
        def member():
            return agent.make_agent("A", prompt, {}, model="neon", seed=7281, bundle=1)
        limited = await member()([])
        self.assertEqual(limited["finish_reason"], "length")
        self.assertNotIn("actions", limited)
        with self.assertRaises(ContextLengthError):
            await member()([])
        with self.assertRaises(RequestRejected):
            await member()([])
        bodies = [json.loads(call.kwargs["request"].content) for call in client._client.send.await_args_list]
        self.assertEqual(len({b["session_id"] for b in bodies}), 3)
        self.assertTrue(all(b["messages"][0]["content"] == prompt for b in bodies))

    async def pilot(self, limits, respond, model="terra"):
        cell = dict(model=model, seed=7281, bundle=1)
        client = agent._client_for(os.environ["OPENAI_BASE_URL"], "test-only", agent.resolve_model_id(model),
                                   max_retries=10, request_timeout=600,
                                   budget=limits.budget, pacing=limits.local[model])
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        return agent.bind_chat(limits, cell), client

    async def test_messages_retry_releases_shared_slot_to_chat_and_preserves_tool_body(self):
        limits = StepLimits(["opus", "terra"], 1, 3, ["opus=1,2"])
        sleeping, resume = asyncio.Event(), asyncio.Event()
        body = "材料🧪" * 2500
        args = json.dumps(dict(to="B", body=body), ensure_ascii=False)

        async def pause(seconds):
            sleeping.set()
            await resume.wait()

        async def respond(request):
            self.sent.append(request.content)
            if request.url.path == "/v1/chat/completions":
                return completion(tier="priority")
            self.assertEqual(request.url.path, "/v1/messages")
            self.assertEqual(request.headers["x-api-key"], "test-only")
            if len(self.sent) == 1:
                # A stop marker alone cannot turn a missing tool block into a final answer.
                return messages(dict(type="content_block_start", index=0,
                                     content_block=dict(type="thinking", thinking="partial")), reason="tool_use")
            return messages(
                dict(type="content_block_start", index=0, content_block=dict(type="tool_use", name="send", id="a")),
                *(dict(type="content_block_delta", index=0,
                       delta=dict(type="input_json_delta", partial_json=args[i:i+51])) for i in range(0, len(args), 51)),
                reason="tool_use",
            )

        opus, native = await self.pilot(limits, respond, "opus")
        terra, _ = await self.pilot(limits, respond)
        limits.budget._wait = pause
        async with asyncio.timeout(3):
            with self.clock.step("A", 1), traces.capture() as attempts:
                first = asyncio.create_task(opus("A", "first", {})([]))
                await sleeping.wait()
                self.assertEqual(limits.shared.stats["inflight"], 0)
                with self.clock.step("B", 1), traces.capture() as other:
                    self.assertEqual((await terra("B", "second", {})([]))["final"], "done")
                resume.set()
                self.assertEqual((await first)["actions"], [("send", dict(to="B", body=body))])
        self.assertEqual(self.sent[0], self.sent[2])
        self.assertEqual([a["status"] for a in attempts], [None, 200])
        self.assertEqual(attempts[0]["partial"][0]["thinking"], "partial")
        self.assertEqual((attempts[0]["failure_kind"], attempts[0]["failure_stage"]), ("incomplete_stream", "body"))
        self.assertNotIn("failure_kind", attempts[1])
        self.assertEqual(attempts[1]["blocks"][0]["input"]["body"], body)
        self.assertEqual([a["protocol"] for a in other], ["chat/completions"])
        self.assertNotIn("test-only", json.dumps(attempts + other))
        self.assertEqual(native.stats["incomplete_streams"], 1)
        for window in (limits.shared, limits.local["opus"]):
            self.assertGreater(window.delay(0), 0)
            self.assertEqual((window.stats["inflight"], window._leased), (0, 0))
        api = self.clock.report({"A": 1, "B": 1})["api"]
        self.assertEqual((api["reported_attempts"], api["transport_errors"], api["peak_shared_inflight"]), (3, 1, 1))

    async def test_messages_preserve_history_and_cache_affinity_across_long_tool_turns(self):
        tools = {"read": {"description": "read", "parameters": {"type": "object"}}}
        marked = {"type": "ephemeral"}
        calls = [1, 10, 10, 1, 1]
        headers = []

        def respond(request):
            headers.append((request.headers["ah-thread-id"], request.headers["ah-trace-id"]))
            self.sent.append(json.loads(request.content))
            turn = len(self.sent)
            if turn > len(calls):
                return messages()
            return messages(
                dict(type="content_block_start", index=0,
                     content_block=dict(type="thinking", thinking="π", signature=f"signature{turn}")),
                *(dict(type="content_block_start", index=i+1,
                       content_block=dict(type="tool_use", name="read", id=f"{turn}-{i}", input={}))
                  for i in range(calls[turn-1])), reason="tool_use")

        make, _ = await self.pilot(StepLimits(["opus"], 2, 0, []), respond, "opus")
        step = make("A", "A only", tools)
        results, expected = [], {}
        for turn, markers in enumerate(([0], [0, 2], [0, 2, 4], [0, 4, 6], [0, 8], [0, 10]), 1):
            with self.clock.step("A", turn), traces.capture() as attempts:
                await step(results)
                self.assertEqual(attempts[0]["ah-thread-id"], headers[0][0])
                self.assertNotIn("cache_read_input_tokens", attempts[0]["usage"])
                self.assertNotIn("prompt_tokens_details", pilot_timing.current_usage())
            sent = self.sent[-1]
            self.assertNotIn("prompt_cache_key", sent)
            self.assertEqual(sent["tools"][-1]["cache_control"], marked)
            msgs = sent["messages"]
            self.assertEqual(len(msgs), 2 * turn - 1)
            self.assertEqual([i for i, m in enumerate(msgs) for b in m["content"]
                              if b.get("cache_control") == marked], markers)
            for i, msg in enumerate(msgs[1::2], 1):
                self.assertEqual(msg["content"][0]["signature"], f"signature{i}")
            self.assertEqual({b["tool_use_id"]: json.loads(b["content"]) for m in msgs[2::2]
                              for b in m["content"]}, expected)
            if turn <= len(calls):
                results = [{"text": "结果🧪" * 250 + f"{turn}-{i}"} for i in range(calls[turn-1])]
                expected.update({f"{turn}-{i}": r for i, r in enumerate(results)})
        self.assertEqual(len(set(headers)), 1)
        await make("B", "B only", tools)([])
        for old, new in zip(headers[0], headers[-1], strict=True):
            self.assertNotEqual(old, new)
        self.assertEqual(len(self.sent[-1]["messages"]), 1)
        self.assertNotIn("A only", json.dumps(self.sent[-1]))

    async def test_messages_cache_off_and_negotiated_thinking_persist_per_member(self):
        os.environ["SWARMORG_PROMPT_CACHE"] = "off"

        def respond(request):
            self.assertNotIn("ah-thread-id", request.headers)
            self.assertNotIn("ah-trace-id", request.headers)
            self.assertNotIn(b"cache_control", request.content)
            self.sent.append(json.loads(request.content))
            if len(self.sent) == 1:
                return httpx.Response(400, json={"error": {"message": "unsupported adaptive"}})
            return messages(dict(type="content_block_start", index=0,
                                 content_block=dict(type="tool_use", name="read", id="t")), reason="tool_use")

        make, _ = await self.pilot(StepLimits(["opus"], 2, 0, []), respond, "opus")
        step = make("A", "test", {"read": {"description": "read", "parameters": {}}})
        with traces.capture() as attempts:
            await step([])
            await step([{}])
        await make("B", "new", {})([])
        self.assertEqual([m["thinking"]["type"] for m in self.sent], ["adaptive", "enabled", "enabled", "adaptive"])
        self.assertEqual([len(m["messages"]) for m in self.sent], [1, 1, 3, 1])
        self.assertEqual(attempts[0]["request"]["output_config"]["effort"], "high")
        self.assertNotIn("output_config", attempts[1]["request"])

    def test_mixed_usage_on_retry_does_not_assume_cache_misses(self):
        with self.clock.step("A", 1):
            pilot_timing.record_api(2, status=500, prompt_tokens=10)
            pilot_timing.record_api(5, status=200, prompt_tokens=50, cached_tokens=20, cache_write_tokens=5)
            self.assertEqual(pilot_timing.current_usage(), {"prompt_tokens": 60})

    async def test_messages_rate_limits_apply_to_correct_window_and_recover(self):
        limits = StepLimits(["opus"], 8, 0, [])
        text = dict(type="content_block_start", index=0, content_block=dict(type="text", text="Done"))
        self.replies = [
            messages(error="rate_limit_error"),
            httpx.Response(503, headers={"retry-after-ms": "0", "x-ratelimit-scope": "global"}),
            *[messages(text) for _ in range(30)],
        ]
        make, client = await self.pilot(limits, lambda request: self.replies.pop(0), "opus")
        with self.clock.step("A", 1):
            self.assertEqual((await make("A", "brief", {})([]))["final"], "Done")
        self.assertEqual((client.pacing.limit, client.gateway.limit), (4, 4))
        self.assertEqual(self.clock.report({"A": 1})["api"]["http_429"], 1)
        await asyncio.gather(*(make(str(i), "brief", {})([]) for i in range(29)))
        self.assertEqual((client.pacing.limit, client.gateway.limit, client.stats["retries"]), (8, 8, 2))

    async def test_backoff_frees_only_slot_and_retries_count_against_both_rates(self):
        sleeping, resume = asyncio.Event(), asyncio.Event()
        limits = StepLimits(["terra"], 1, 3, ["terra=1,3"])

        async def pause(seconds):
            sleeping.set()
            await resume.wait()

        async def respond(request):
            self.sent.append(json.loads(request.content))
            if len(self.sent) == 1:
                # Even a parseable tool call cannot dispatch before the stream finishes.
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
                                              b'"id":"partial","function":{"name":"read","arguments":"{}"}}]}}]}\n\n')
            return completion(tier="priority", tool=len(self.sent) == 3)

        make, client = await self.pilot(limits, respond)
        client.budget._wait = pause
        async with asyncio.timeout(3):
            with self.clock.step("A", 1), traces.capture() as attempts:
                first = asyncio.create_task(make("A", "A", {})([]))
                await sleeping.wait()
                for window in (limits.shared, limits.local["terra"]):
                    self.assertEqual(window.stats["inflight"], 0)
                with self.clock.step("B", 1), traces.capture() as other:
                    self.assertEqual((await make("B", "B", {})([]))["final"], "done")
                resume.set()
                self.assertEqual((await first)["actions"], [("read", {})])
        self.assertEqual([r["messages"][0]["content"] for r in self.sent], ["A", "B", "A"])
        self.assertEqual([a["status"] for a in attempts], [None, 200])
        self.assertEqual(attempts[0]["message"]["tool_calls"][0]["id"], "partial")
        self.assertEqual(attempts[1]["message"]["tool_calls"][0]["id"], "abc")
        self.assertEqual(attempts[1]["request"]["reasoning_effort"], "high")
        self.assertEqual(len(other), 1)
        self.assertNotIn("partial", json.dumps(other))
        self.assertEqual(self.sent[0], self.sent[2])
        self.assertEqual([r["service_tier"] for r in self.sent], ["priority"] * 3)
        self.assertEqual(client.stats["retries"], 1)
        for window in (limits.shared, limits.local["terra"]):
            self.assertEqual(window.stats["peak_inflight"], 1)
            self.assertGreater(window.delay(0), 0)
        report = self.clock.report({"A": 1, "B": 1})["api"]
        self.assertEqual((report["steps"], report["reported_attempts"], report["transport_errors"]), (2, 3, 1))
        self.assertEqual((report["peak_model_inflight"], report["peak_shared_inflight"]), (1, 1))

    async def test_unsaturated_pool_halves_real_burst_once_then_refills(self):
        size = 64
        limits = StepLimits(["terra"], 256, 0, [])
        route = limits.local["terra"]
        barrier = asyncio.Barrier(size)
        attempts = Counter()
        peaks = Counter()
        active = 0

        async def respond(request):
            nonlocal active
            body = json.loads(request.content)
            self.assertEqual(body["service_tier"], "priority")
            label = body["messages"][0]["content"]
            attempts[label] += 1
            if label.startswith("0/") and attempts[label] == 1:
                await barrier.wait()
                return httpx.Response(429, headers={"retry-after": "0"})
            if not peaks:
                self.assertEqual(route.limit, size // 2)
            active += 1
            batch = label.split("/")[0]
            peaks[batch] = max(peaks[batch], active)
            await asyncio.sleep(0)
            active -= 1
            return completion(tier="priority")

        make, client = await self.pilot(limits, respond)
        client._hint_ready.set()

        async def run(i, batch):
            with self.clock.step(str(i), batch + 1):
                return await make(str(i), f"{batch}/{i}", {})([])

        with patch("swarmorg.client.random.uniform", return_value=0):
            async with asyncio.timeout(10):
                for batch in range(5):
                    results = await asyncio.gather(*(run(i, batch) for i in range(size)))
                    self.assertTrue(all(r["final"] == "done" for r in results))
        self.assertEqual((route.stats["backoffs"], limits.shared.stats["backoffs"]), (1, 0))
        self.assertEqual((client.stats["rate_limits"], client.stats["retries"]), (size, size))
        self.assertEqual(peaks["4"], size)
        api = self.clock.report({str(i): 5 for i in range(size)})["api"]
        self.assertEqual((api["peak_model_inflight"], api["min_model_limit"]), (64, 32))
        self.assertEqual((api["peak_shared_inflight"], api["min_shared_limit"]), (64, 256))
        for window in (route, limits.shared):
            self.assertEqual((window.stats["inflight"], window.stats["queued"], window._leased), (0, 0, 0))

    async def test_adapter_releases_delivered_messages_and_keeps_call_ids_and_wire_history(self):
        self.replies = [completion(tool=True, call_id=f"provider-{i}") for i in range(20)]
        runner = environment._Adapter(self.make)
        req = ActorRequest(messages=[{"role": "user", "content": "hello"}], tools=[])
        req.actor = "A"
        for i in range(20):
            reply = await runner.chat_completion(req)
            msg = reply["choices"][0]["message"]
            self.assertEqual(req["messages"], [])
            self.assertEqual(msg["tool_calls"][0]["id"], f"call-{2*i+1}-0")
            self.assertEqual(len(self.sent[i]["messages"]), 2*i+1)
            req["messages"].extend([msg, {"role": "tool", "content": json.dumps({"value": i})}])
        for i, result in enumerate(self.sent[-1]["messages"][2::2]):
            self.assertEqual(result["tool_call_id"], f"provider-{i}")
            self.assertEqual(result["content"], json.dumps({"value": i}))

    async def test_priority_retry_cache_and_heartbeat_are_private_to_member(self):
        self.replies = [httpx.Response(429, headers={"retry-after": "0"}, json={"error": "overloaded"}),
                        completion(tier="priority", tool=True), completion()]
        beat = Mock()
        runner = environment._Adapter(self.make)
        messages = [{"role": "user", "content": "test"}]
        req = ActorRequest(messages=messages, tools=[], on_stream_output=beat)
        req.actor = "A"
        with self.clock.step("A", 1):
            result = await runner.chat_completion(req)
        self.assertEqual(result["usage"]["total_tokens"], 20)
        self.assertEqual(result["_adapter_model"], "openai/gpt-6.1-terra")
        beat.assert_called_once()
        messages.extend([result["choices"][0]["message"], {"role": "tool", "content": "{}"}])
        with self.clock.step("A", 2):
            await runner.chat_completion(req)
        self.assertEqual([r["service_tier"] for r in self.sent], ["priority"] * 3)
        self.assertEqual(len({r["prompt_cache_key"] for r in self.sent}), 1)
        self.assertEqual([len(r["messages"]) for r in self.sent], [1, 1, 3])
        self.assertEqual(self.sent[-1]["messages"][-1]["tool_call_id"], "abc")
        self.assertNotIn("attempts", self.sent[-1])
        self.assertNotIn("on_stream_output", self.sent[-1])
        report = self.clock.report({"A": 2})
        api = report["api"]
        self.assertEqual((api["steps"], api["reported_attempts"], api["http_429"]), (2, 3, 1))
        self.assertEqual(api["requested_tiers"], {"priority": 2})
        self.assertEqual(api["served_tiers"], {"priority": 1, "unknown": 1})
        self.assertIn("service_tier_unconfirmed", report["review"])
        self.assertIn("provider_throttling", report["review"])

    async def test_no_silent_downgrade_or_wrong_model_actions(self):
        self.replies = [httpx.Response(400, json={"error": {"message": "unsupported service_tier"}}),
                        completion(tier="default", tool=True), completion(model="wrong", tool=True)]
        for n, exc in enumerate((RequestRejected, RequestRejected, ModelIdentityError), 1):
            with self.assertRaises(exc), self.clock.step("A", n):
                await self.make()([])
        self.assertEqual([r["service_tier"] for r in self.sent], ["priority"] * 3)
        self.assertIn("service_tier_mismatch", self.clock.report({"A": 3})["review"])

    async def test_default_omits_tier_and_invalid_value_fails_before_send(self):
        self.replies = [completion()]
        os.environ.pop("SWARMORG_SERVICE_TIER")
        await self.make()([])
        self.assertNotIn("service_tier", self.sent[0])
        os.environ["SWARMORG_SERVICE_TIER"] = "typo"
        with self.assertRaisesRegex(ValueError, "SWARMORG_SERVICE_TIER"):
            self.make()
        self.assertEqual(len(self.sent), 1)

    async def test_fragmented_send_through_read_and_next_http_request(self):
        from swarmorg.comms import MAX_BODY_CHARS, MessageBus

        body = ('字🧪\n"\\' * 1600)[:MAX_BODY_CHARS]
        self.assertEqual(len(body), MAX_BODY_CHARS)
        args = json.dumps({"to": "B", "body": body}, ensure_ascii=False)
        chunks = []
        for i in range(0, len(args), 73):
            fn = {"arguments": args[i:i + 73]}
            if not i:
                fn["name"] = "send"
            delta = {"tool_calls": [{"index": 0, "id": "sender", "function": fn}]}
            chunks.append({"model": "openai/gpt-6.1-terra", "choices": [{"delta": delta}]})
        chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
        stream = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks)
        self.replies = [httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=stream + "data: [DONE]\n\n"), completion(tool=True), completion()]
        bus = MessageBus(["A", "B"], minimal=True, max_read_chars=512)
        runner = environment._Adapter(self.make)
        for actor in ("A", "B"):
            transcript = [{"role": "user", "content": "test"}]
            req = ActorRequest(messages=transcript, tools=[])
            req.actor = actor
            response = await runner.chat_completion(req)
            msg = response["choices"][0]["message"]
            fn = msg["tool_calls"][0]["function"]
            result = bus.minimal_call(actor, fn["name"], json.loads(fn["arguments"]))
            self.assertTrue(result["ok"])
            result.pop("_message_ids")
        transcript.extend([msg, {"role": "tool", "content": json.dumps(result)}])
        await runner.chat_completion(req)
        tool_reply = self.sent[-1]["messages"][-1]
        self.assertEqual(json.loads(tool_reply["content"])["messages"],
                         [{"sender": "A", "recipients": ["B"], "body": body}])
        self.assertNotIn("_message_ids", tool_reply["content"])
        self.assertEqual(tool_reply["tool_call_id"], "abc")

    def test_broken_arguments_cannot_turn_into_an_empty_read(self):
        for malformed in ('{"to":', 'null', '[]', '{"body":"a","body":"b"}'):
            self.assertNotEqual(agent._tool_input(malformed), {})
        self.assertEqual(agent._tool_input('{}'), {})

    async def test_64_conversations_share_http_pool_without_crossing_replies(self):
        keys = {}
        active = peak = 0

        async def respond(request):
            nonlocal active, peak
            data = json.loads(request.content)
            msgs = data["messages"]
            member = msgs[0]["content"]
            self.assertEqual(data["service_tier"], "priority")
            self.assertEqual(keys.setdefault(member, data["prompt_cache_key"]), data["prompt_cache_key"])
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0)
            active -= 1
            if len(msgs) == 1:
                return completion(tool=True, call_id=member)
            self.assertEqual(len(msgs), 3)
            self.assertEqual(msgs[-1]["tool_call_id"], member)
            self.assertEqual(json.loads(msgs[-1]["content"]), {"for": member})
            return completion()

        await self.client._client.aclose()
        self.client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        limits = StepLimits(["terra"], 16, 0, ["terra=8"])
        factory = limits.bind(agent.make_agent, dict(model="terra", seed=7281, bundle=1))

        async def converse(member):
            step = factory(member, member, {})
            await step([])
            await step([{"for": member}])

        await asyncio.gather(*(converse(f"Research{i:02}") for i in range(1, 65)))
        self.assertEqual(len(set(keys.values())), 64)
        self.assertEqual((peak, active), (8, 0))
        for window in [limits.shared, limits.local["terra"], self.client.pacing]:
            self.assertEqual((window.stats["inflight"], window.stats["queued"]), (0, 0))

    async def test_model_map_supports_bedrock_anthropic_and_blocks_cross_family_wiring(self):
        for bad_map in (
            {"opus": "anthropic/claude-sonnet-5.6"},
            {"neon": "openai/gpt-6.3-astra"},
            {"ds-v4.1-flash": "deepseek/deepseek-v4-flash"},
        ):
            with patch.dict(os.environ, {"SWARMORG_MODEL_MAP": json.dumps(bad_map)}):
                with self.assertRaises(ValueError):
                    agent.resolve_model_id("opus")

        with patch.dict(os.environ, {
            "SWARMORG_MODEL_MAP": json.dumps({
                "opus": "global.anthropic.claude-opus-5-6:0",
                "terra": "gateway/terra-route",
            })
        }):
            opus_prof = agent.pilot_profile("opus")
            self.assertEqual(opus_prof["protocol"], "messages")
            self.assertIn("claude-opus-5-6", opus_prof["response_ids"])
            self.assertIn("anthropic/claude-opus-5.6", opus_prof["response_ids"])
            self.assertIn("global.anthropic.claude-opus-5-6:0", opus_prof["response_ids"])

            terra_prof = agent.pilot_profile("terra")
            self.assertEqual(terra_prof["protocol"], "chat/completions")
            self.assertEqual(terra_prof["response_ids"], ["gpt-6.1-terra", "openai/gpt-6.1-terra"])

            text_block = dict(type="content_block_start", index=0, content_block=dict(type="text", text="ok"))
            wrong_events = [
                {"type": "message_start", "message": {"model": "claude-haiku-5-5", "usage": {"input_tokens": 5}}},
                text_block,
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}},
                {"type": "message_stop"},
            ]
            replies = [
                messages(text_block),
                httpx.Response(200, headers={"content-type": "text/event-stream"},
                               content="".join(f"data: {json.dumps(e)}\n\n" for e in wrong_events)),
            ]
            limits = StepLimits(["opus"], 2, 0, [])
            opus_step, _ = await self.pilot(limits, lambda request: replies.pop(0), "opus")
            with self.clock.step("A", 1):
                res = await opus_step("A", "hello", {})([])
            self.assertEqual(res["final"], "ok")
            with self.clock.step("A", 2), self.assertRaises(ModelIdentityError):
                await opus_step("A", "hello", {})([])
            self.assertEqual(self.clock.report({"A": 2})["api"]["reported_attempts"], 2)
