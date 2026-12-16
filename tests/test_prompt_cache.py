"""Prompt and response caching are different protocols. No hosted requests."""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from swarmorg import prompt_cache
from swarmorg.client import ChatClient, FatalProviderError, RequestRejected
from swarmorg.run import _matrix_digest, load_config, resolve_api_key
from swarmorg.tasks import build_cohort_inputs


ROUTER = "https://openrouter.ai/api/v1"
GENERIC = "https://gateway.invalid/v1"


class PromptCacheTests(unittest.IsolatedAsyncioTestCase):
    def test_shared_opening_ends_with_distinct_actor_identity(self):
        inputs = build_cohort_inputs("open-collatz", 128)
        common = set()
        for actor, (text,) in inputs["prompts"].items():
            prefix, identity = text.rsplit("You are ", 1)
            self.assertEqual(identity, f"{actor}, one of 128 participants.")
            self.assertIn("/workspace/task.md", prefix)
            self.assertIn("/workspace/candidate.json", prefix)
            common.add(prefix)
        self.assertEqual(len(common), 1)

    def test_hints_depend_on_catalog_and_gateway_not_credentials(self):
        cfg = load_config()
        for alias, model in cfg["models"].items():
            mid = model["model_id"]
            expected = ("session_id", "cache_control") if alias in ("opus", "haiku") else ("session_id",)
            self.assertEqual(prompt_cache.hint_fields("auto", ROUTER, mid), expected)
            self.assertEqual(prompt_cache.hint_fields("openrouter", GENERIC, mid), expected)
            self.assertEqual(prompt_cache.hint_fields("auto", GENERIC, mid), ("prompt_cache_key",))
            self.assertEqual(prompt_cache.hint_fields("off", ROUTER, mid), ())
        self.assertNotEqual(_matrix_digest(cfg), _matrix_digest({**cfg, "prompt_cache": "off"}))
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "router", "OPENAI_API_KEY": "generic"}, clear=True):
            self.assertEqual(resolve_api_key(api_base=ROUTER), "router")
            for base in (GENERIC, "https://openrouter.ai.other.invalid/v1", "http://openrouter.ai/api/v1"):
                self.assertEqual(resolve_api_key(api_base=base), "generic")

    def client(self, base=GENERIC, **kwargs):
        c = ChatClient(api_base=base, model_id="test", api_key="fixture", **kwargs)
        self.addAsyncCleanup(c.close)
        return c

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
