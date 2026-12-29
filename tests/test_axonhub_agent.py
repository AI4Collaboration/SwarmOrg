"""Wire-level adapter tests. All HTTP responses are local fixtures."""
import json
import os
import unittest
from unittest.mock import Mock, patch

import httpx

from swarmorg import axonhub_agent as agent, environment, pilot_timing
from swarmorg.client import ActorRequest, RequestRejected
from swarmorg.identity import ModelIdentityError


def completion(*, tier=None, tool=False, model="openai/gpt-6.1-terra"):
    delta = {"content": "done"}
    if tool:
        delta = {"tool_calls": [{"index": 0, "id": "abc", "type": "function",
                                 "function": {"name": "read", "arguments": "{}"}}]}
    chunks = [
        {"model": model, "choices": [{"delta": delta, "finish_reason": "tool_calls" if tool else "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 16, "completion_tokens": 4}, "service_tier": tier},
    ]
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          content="".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n")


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
        await client._client.aclose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(respond))

    def make(self, member="A", prompt="test", tools=None):
        return agent.make_agent(member, prompt, tools or {}, model="terra", seed=7281, bundle=1)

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
