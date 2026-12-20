// node --test tests/claude.test.mjs (no SDK, credentials or network needed)
import assert from "node:assert/strict";
import test from "node:test";
import { checkSubscription, consume, prefix, ToolResults } from "../swarmorg/claude_sdk/protocol.mjs";

const model = "claude-haiku-5-5";
const names = [prefix + "bash"];
const auth = { loggedIn: true, authMethod: "claude.ai", apiProvider: "firstParty", subscriptionType: "max" };
const limits = { spend: { enabled: false }, extra_usage: { is_enabled: false }, limits: [{ is_active: true, percent: 5 }] };
const usage = { subscription_type: "max", rate_limits_available: true, rate_limits: limits };
const call = { type: "tool_use", name: names[0], id: "a", input: { command: "true" } };

test("fail closed on API keys, incomplete plan data, overages or exhausted usage", () => {
  assert.equal(checkSubscription(auth, usage).extra_usage, false);
  for (const change of [{ apiKeySource: "user" }, { apiProvider: "other" }, { authMethod: "apiKey" }]) {
    assert.throws(() => checkSubscription({ ...auth, ...change }, usage));
  }
  for (const change of [{ spend: {} }, { extra_usage: { is_enabled: true } }, { spend: { enabled: true } },
    { limits: [] }, { limits: [{ is_active: true, percent: 100 }] }]) {
    assert.throws(() => checkSubscription(auth, { ...usage, rate_limits: { ...limits, ...change } }));
  }
  assert.throws(() => checkSubscription(auth, {}));
});

test("parallel handlers can arrive before or after their matching results", async () => {
  const results = new ToolResults();
  const b = results.handle("b", "bash", call.input);
  results.reply([call, { ...call, id: "b" }], [
    { tool_call_id: "a", content: "first" }, { tool_call_id: "b", content: "second" },
  ]);
  assert.equal((await b).content[0].text, "second");
  assert.equal((await results.handle("a", "bash", call.input)).content[0].text, "first");
  assert.equal(results.slots.size, 0);
});

test("reject mismatched IDs, arguments and duplicate handlers", async () => {
  const results = new ToolResults();
  assert.throws(() => results.reply([call], [{ tool_call_id: "b", content: "" }]));
  const pending = results.handle("a", "bash", {});
  await assert.rejects(results.handle("a", "bash", {}), /Duplicate/);
  results.reply([call], [{ tool_call_id: "a", content: "" }]);
  await assert.rejects(pending, /arguments/);
});

const init = { type: "system", subtype: "init", model, tools: names, apiKeySource: "none" };
const stream = (type, fields) => ({ type: "stream_event", event: { type, ...fields } });
const start = stream("message_start", { message: { id: "m", model, usage: { input_tokens: 4 } } });
const block = (content, extra) => ({ type: "assistant", message: { id: "m", model, content: [content], ...extra } });
const text = block({ type: "text", text: "Done" });
const end = stop_reason => [
  stream("message_delta", { delta: { stop_reason }, usage: { output_tokens: 5 } }), stream("message_stop"),
];
const success = { type: "result", subtype: "success", is_error: false };

function replay(query, turns, maxTurns = 2) {
  const s = { query, actor: "A", record() {}, results: new ToolResults() };
  return consume(s, { names, model, maxTurns }, e => {
    if (e.type === "turn") {
      turns.push(e.data);
      s.calls = null;
    }
  });
}

test("preserve native message boundaries, exact call IDs and per-turn usage", async () => {
  const turns = [];
  await replay([init, start, text, block(call), ...end("tool_use"), start, text, ...end("end_turn"), success], turns);
  assert.equal(turns.length, 2);
  assert.deepEqual(turns[0].usage, { input_tokens: 4, output_tokens: 5 });
  const first = turns[0].choices[0].message;
  assert.equal(first.content, "Done");
  assert.equal(first.tool_calls[0].id, call.id);
  assert.equal(first.tool_calls[0].function.name, "bash");
  assert.deepEqual(JSON.parse(first.tool_calls[0].function.arguments), call.input);
  assert.equal(turns[1].choices[0].finish_reason, "stop");
});

test("never dispatch on model, tool, account or limit errors", async () => {
  for (const events of [
    [{ ...init, tools: ["Bash"] }], [{ ...init, apiKeySource: "env" }],
    [init, start, block(call, { model: "different" })],
    [init, start, block({ ...call, name: "Bash" }), ...end("tool_use")],
    [init, start, block(call), block(call), ...end("tool_use")],
    [init, { type: "rate_limit_event", rate_limit_info: { isUsingOverage: true } }],
    [init, { type: "rate_limit_event", rate_limit_info: { status: "rejected" } }],
    [init, start, text, ...end("end_turn"), { type: "result", is_error: true }],
  ]) {
    const turns = [];
    await assert.rejects(replay(events, turns));
    assert.deepEqual(turns, []);
  }
});

test("close the SDK at the turn cap or a truncated response", async () => {
  for (const [stop, cap] of [["tool_use", 1], ["max_tokens", 2]]) {
    let closed = false;
    const turns = [];
    const query = [init, start, block(call), ...end(stop), start];
    query.close = () => { closed = true; };
    await replay(query, turns, cap);
    assert.ok(closed);
    assert.equal(turns.length, 1);
    assert.equal(turns[0].choices[0].finish_reason, stop === "max_tokens" ? "length" : "tool_calls");
  }
});
