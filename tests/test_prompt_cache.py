"""Prompt and response caching are different protocols. No hosted requests."""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from swarmorg import prompt_cache
from swarmorg.client import ActorRequest, ChatClient, FatalProviderError, RequestRejected
from swarmorg.run import _matrix_digest, load_config, resolve_api_key
from swarmorg.tasks import build_cohort_inputs


ROUTER = "https://openrouter.ai/api/v1"
GENERIC = "https://gateway.invalid/v1"


class PromptCacheTests(unittest.IsolatedAsyncioTestCase):
    def test_shared_opening_starts_with_distinct_actor_identity(self):
        inputs = build_cohort_inputs("open-cap-set", 128)
        common = set()
        for actor, (text,) in inputs["prompts"].items():
            identity, instructions = text.split("\n", 1)
            self.assertEqual(identity, f"You are {actor}, one of 128 participants.")
            self.assertIn("/workspace/task.md", instructions)
            self.assertIn("/workspace/candidate.json", instructions)
            common.add(instructions)
        self.assertEqual(len(common), 1)

    def test_hints_depend_on_catalog_and_gateway_not_credentials(self):
        cfg = load_config()
        for alias, model in cfg["models"].items():
            mid = model["model_id"]
            expected = ("session_id", "cache_control") if alias == "opus" else ("session_id",)
            self.assertEqual(prompt_cache.hint_fields("auto", ROUTER, mid), expected)
            self.assertEqual(prompt_cache.hint_fields("openrouter", GENERIC, mid), expected)
            self.assertEqual(prompt_cache.hint_fields("auto", GENERIC, mid), ("prompt_cache_key",))
            self.assertEqual(prompt_cache.hint_fields("axonhub", GENERIC, mid),
                             ("prompt_cache_key", "AH-Thread-Id", "AH-Trace-Id"))
            self.assertEqual(prompt_cache.hint_fields("off", ROUTER, mid), ())
        self.assertNotEqual(_matrix_digest(cfg), _matrix_digest({**cfg, "prompt_cache": "off"}))
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "router", "OPENAI_API_KEY": "generic"}, clear=True):
            self.assertEqual(resolve_api_key(api_base=ROUTER), "router")
            for base in (GENERIC, "https://openrouter.ai.other.invalid/v1", "http://openrouter.ai/api/v1"):
                self.assertEqual(resolve_api_key(api_base=base), "generic")

    def test_openrouter_secret_alias_is_scoped_to_https_router(self):
        with patch.dict(os.environ, {"OPENROUTER": "vault-fixture", "OPENAI_API_KEY": "generic"}, clear=True):
            self.assertEqual(resolve_api_key(api_base=ROUTER), "vault-fixture")
            for base in (GENERIC, "https://openrouter.ai.other.invalid/v1", "http://openrouter.ai/api/v1"):
                self.assertEqual(resolve_api_key(api_base=base), "generic")
            os.environ["OPENROUTER_API_KEY"] = "explicit"
            self.assertEqual(resolve_api_key(api_base=ROUTER), "explicit")

    def client(self, base=GENERIC, **kwargs):
        c = ChatClient(api_base=base, model_id="test", api_key="fixture", **kwargs)
        self.addAsyncCleanup(c.close)
        return c

    def test_incremental_message_encoding_matches_full_wire_bytes_even_after_adaptation(self):
        msgs = [{"role": "user", "content": "π, 中文, and escaped \"messages\":[]\n"}]
        req = ActorRequest(model="test", tools=[{"example": {"messages": []}}], messages=msgs,
                           stream=True, max_tokens=100, prompt_cache_key="one-actor")
        for turn in range(load_config()["max_turns_per_agent"]):
            body = dict(req)
            if turn >= 2:
                body.pop("prompt_cache_key")
                body["max_completion_tokens"] = body.pop("max_tokens")
            expected = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
            self.assertEqual(req.encode(body), expected)
            self.assertEqual(req.encode(body), expected)
            msgs.extend([
                {"role": "assistant", "content": None, "tool_calls": [{"id": str(turn), "function": {
                    "name": "bash", "arguments": '{"command":"true"}'}}]},
                {"role": "tool", "tool_call_id": str(turn), "content": "{" + str(turn) + "}"},
            ])
        self.assertEqual(ActorRequest(messages=msgs).encode({"messages": msgs}),
                         json.dumps({"messages": msgs}, ensure_ascii=False, separators=(",", ":")).encode())
        reordered = dict(reversed(body.items()))
        self.assertEqual(req.encode(reordered),
                         json.dumps(reordered, ensure_ascii=False, separators=(",", ":")).encode())

    async def test_axonhub_affinity_is_per_actor_even_after_body_fallback(self):
        client = self.client(cache_mode="axonhub", max_retries=2)
        fields = prompt_cache.hint_fields("axonhub", GENERIC, "test")
        one, two = [ActorRequest(messages=[], stream=True, **prompt_cache.new_conversation(fields)) for _ in range(2)]
        requests = []

        async def send(request, **kwargs):
            requests.append(request)
            if "prompt_cache_key" in json.loads(request.content):
                return httpx.Response(400, json={"error": {"code": "unsupported_parameter", "param": "prompt_cache_key"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client._client.send = send
        result = await client.chat_completion(one)
        one["messages"].append({"role": "assistant", "content": "ok"})
        await client.chat_completion(one)
        await client.chat_completion(two)
        self.assertEqual(len(requests), 4)
        self.assertEqual(result["_timing"]["cache_hints"], list(prompt_cache.AXONHUB_HEADERS))
        for name in prompt_cache.AXONHUB_HEADERS:
            ids = [r.headers[name] for r in requests]
            self.assertEqual(len(set(ids[:3])), 1)
            self.assertNotEqual(ids[2], ids[3])
            self.assertTrue(all(name not in json.loads(r.content) for r in requests))
            self.assertNotIn(ids[0], json.dumps([result, client.stats]))

    async def test_auto_detects_axonhub_without_reusing_remote_ids_or_overriding_key_mode(self):
        for mode in ("auto", "key", "off"):
            client = self.client(cache_mode=mode)
            client._client.send = AsyncMock(return_value=httpx.Response(
                200, headers={"AH-Trace-Id": "from-server"}, json={"choices": [{"message": {"content": "ok"}}]}))
            fields = prompt_cache.hint_fields(mode, GENERIC, "test")
            req = {"messages": [], **prompt_cache.new_conversation(fields)}
            await client.chat_completion(req)
            await client.chat_completion(req)
            first, second = [call.args[0].headers for call in client._client.send.await_args_list]
            for name in prompt_cache.AXONHUB_HEADERS:
                self.assertNotIn(name, first)
                self.assertEqual(name in second, mode == "auto")
                self.assertNotEqual(second.get(name), "from-server")

    async def test_first_wave_shares_rejection_but_not_session_ids(self):
        client = self.client(cache_mode="openrouter", max_inflight=128, max_retries=2)
        sent = []

        async def send(request, **kwargs):
            body = json.loads(request.content)
            sent.append((body, request.headers.get("X-Session-Id")))
            await asyncio.sleep(0)
            if "session_id" in body:
                return httpx.Response(422, json={"detail": [
                    {"loc": ["body", "session_id"], "type": "extra_forbidden", "input": body}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client._client.send = send
        fields = prompt_cache.hint_fields("openrouter", GENERIC, "anthropic/test")
        batch = [{"messages": [], "stream": True, **prompt_cache.new_conversation(fields)} for _ in range(128)]
        await asyncio.gather(*(client.chat_completion(req) for req in batch))
        self.assertEqual(client.stats["disabled_cache_fields"], ["session_id"])
        self.assertEqual(len(sent), 129)
        self.assertEqual(client.stats["retries"], 1)
        self.assertCountEqual([sid for _, sid in sent[1:]], [r["session_id"] for r in batch])
        self.assertTrue(all("cache_control" in body for body, _ in sent))

    async def test_slow_first_response_does_not_serialize_a_cold_cohort(self):
        client = self.client(max_inflight=16)
        barrier = asyncio.Barrier(16)

        async def post(*args, **kwargs):
            await barrier.wait()
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client._client.post = post
        with patch("swarmorg.client._HINT_GRACE_SECONDS", 0.01):
            async with asyncio.timeout(2):
                await asyncio.gather(*(client.chat_completion({"prompt_cache_key": str(i)}) for i in range(16)))
        self.assertEqual(client.stats["requests"], 16)
        self.assertEqual(client.pacing.stats["peak_inflight"], 16)

    async def test_openrouter_does_not_accept_replayed_completions(self):
        client = self.client(ROUTER)
        self.assertEqual(client._client.headers["X-OpenRouter-Cache"], "false")
        client._client.send = AsyncMock(return_value=httpx.Response(
            200, headers={"X-OpenRouter-Cache-Status": "HIT"},
            json={"choices": [{"message": {"content": "must not reach an actor"}}]}))
        with self.assertRaisesRegex(FatalProviderError, "cached response"):
            await client.chat_completion({"stream": True})
        self.assertTrue(client.budget.stopped)
        client._client.send.assert_awaited_once()

    async def test_concurrent_fallback_only_drops_the_rejected_field(self):
        client = self.client(ROUTER, max_retries=2, max_inflight=1)
        bodies = []

        async def respond(url, content):
            body = json.loads(content)
            bodies.append(body)
            await asyncio.sleep(0)
            if "cache_control" in body:
                return httpx.Response(422, json={"detail": [
                    {"loc": ["body", "cache_control"], "type": "extra_forbidden"}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

        client._client.post = respond
        fields = prompt_cache.hint_fields("auto", ROUTER, "anthropic/fixture")
        requests = [{"messages": [{"role": "user", "content": "test"}],
                     **prompt_cache.new_conversation(fields)} for _ in range(8)]
        await asyncio.gather(*(client.chat_completion(req) for req in requests))
        self.assertEqual(len(bodies), 9)
        self.assertEqual(bodies[0]["cache_control"], {"type": "ephemeral"})
        self.assertTrue(all("cache_control" not in body for body in bodies[1:]))
        self.assertTrue(all("cache_control" in req for req in requests))
        self.assertCountEqual([body["session_id"] for body in bodies[1:]], [r["session_id"] for r in requests])
        self.assertEqual(client.stats["disabled_cache_fields"], ["cache_control"])

    async def test_strict_gateway_fallback_does_not_retry_unrelated_errors(self):
        client = self.client(max_retries=2)
        self.assertNotIn("X-OpenRouter-Cache", client._client.headers)
        client._client.post = AsyncMock(side_effect=[
            httpx.Response(400, text="Unsupported parameter: prompt_cache_key"),
            httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}),
            httpx.Response(400, text="unsupported model"),
        ])
        req = {"model": "test", "prompt_cache_key": "only-this-session"}
        await client.chat_completion(req)
        with self.assertRaises(RequestRejected):
            await client.chat_completion(req)
        self.assertEqual([json.loads(c.kwargs["content"]) for c in client._client.post.await_args_list],
                         [req, {"model": "test"}, {"model": "test"}])
        self.assertEqual(self.client().stats["disabled_cache_fields"], [])
