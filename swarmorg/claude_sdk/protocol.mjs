// The SDK owns each conversation. SwarmOrg owns tool execution and the turn budget.
import { isDeepStrictEqual } from "node:util";

export const prefix = "mcp__work__";

export function checkLogin(auth) {
  if (!auth.loggedIn || auth.authMethod !== "claude.ai" || auth.apiProvider !== "firstParty" ||
      auth.apiKeySource || !["pro", "max"].includes(auth.subscriptionType)) {
    throw Error("Require a Claude.ai Pro or Max login");
  }
}

export function checkSubscription(auth, usage) {
  checkLogin(auth);
  const limits = usage.rate_limits;
  if (usage.subscription_type !== auth.subscriptionType || usage.rate_limits_available !== true ||
      limits?.extra_usage?.is_enabled !== false || limits?.spend?.enabled !== false ||
      !limits.limits?.some(w => w.is_active) ||
      limits.limits.some(w => w.is_active && !(Number.isFinite(w.percent) && w.percent < 100))) {
    throw Error("Require an available Claude.ai subscription with extra usage and spending disabled");
  }
  return { plan: auth.subscriptionType, provider: auth.apiProvider, extra_usage: false };
}

// The SDK can invoke a handler either side of message_stop, and may serialize
// handlers even when the assistant issued parallel calls. Match both sides by ID.
export class ToolResults {
  slots = new Map();

  slot(id) {
    if (!id) throw Error("Missing tool ID");
    if (!this.slots.has(id)) this.slots.set(id, Promise.withResolvers());
    return this.slots.get(id);
  }

  async handle(id, name, args) {
    const slot = this.slot(id);
    if (slot.claimed) throw Error("Duplicate MCP invocation");
    slot.claimed = true;
    const { call, content } = await slot.promise;
    if (call.name !== prefix + name || !isDeepStrictEqual(call.input, args)) {
      throw Error("MCP arguments differ from the native call");
    }
    this.slots.delete(id);
    return { content: [{ type: "text", text: content }] };
  }

  reply(calls, replies) {
    if (!calls?.length || replies.length !== calls.length ||
        replies.some((r, i) => r.tool_call_id !== calls[i].id || typeof r.content !== "string")) {
      throw Error("Mismatched tool results");
    }
    calls.forEach((call, i) => this.slot(call.id).resolve({ call, content: replies[i].content }));
  }
}

export function normalize(turn, names) {
  const { blocks, stop, id, model, usage } = turn;
  const calls = blocks.filter(b => b.type === "tool_use");
  if (!["end_turn", "tool_use", "stop_sequence", "max_tokens", "refusal"].includes(stop) ||
      (stop !== "max_tokens" && (stop === "tool_use") !== Boolean(calls.length)) ||
      calls.some(b => !b.id || !names.includes(b.name)) || new Set(calls.map(b => b.id)).size !== calls.length) {
    throw Error("Invalid assistant turn or unexpected tool");
  }
  const content = blocks.filter(b => b.type === "text").map(b => b.text).join("\n");
  const message = { role: "assistant", content, native_id: id };
  if (stop === "refusal") message.refusal = content || "refusal";
  if (calls.length) {
    message.tool_calls = calls.map(b => ({
      id: b.id, type: "function",
      function: { name: b.name.slice(prefix.length), arguments: JSON.stringify(b.input) },
    }));
  }
  const finish_reason = ({ max_tokens: "length", tool_use: "tool_calls" })[stop] || "stop";
  return { calls, data: { model, usage, choices: [{ message, finish_reason }] } };
}

export async function consume(session, config, send) {
  const { actor, query, record, results } = session;
  const { model, names, maxTurns } = config;
  let initialized = false, number = 0, lastTick = 0, turn, final;
  for await (const m of query) {
    if (session.closed) return;
    record(m);
    if (m.type === "system" && m.subtype === "init") {
      if (initialized || m.model !== model || m.apiKeySource !== "none" ||
          !isDeepStrictEqual([...m.tools].sort(), names)) throw Error("Unexpected Claude Code configuration");
      initialized = true;
    }
    if (m.type === "rate_limit_event" &&
        (m.rate_limit_info.isUsingOverage || m.rate_limit_info.status === "rejected")) {
      throw Error("Subscription limit reached");
    }
    if (m.type === "user" && Array.isArray(m.message.content) &&
        m.message.content.some(b => b.type === "tool_result" && b.is_error)) throw Error("MCP tool failure");
    if (m.type === "assistant") {
      if (m.error || !turn || m.message.model !== model || m.message.id !== turn.id || m.parent_tool_use_id) {
        throw Error("Unexpected assistant identity or SDK error");
      }
      turn.blocks.push(...m.message.content);
    }
    if (m.type === "stream_event") {
      const e = m.event;
      if (Date.now() - lastTick > 5000) {
        send({ type: "tick", actor });
        lastTick = Date.now();
      }
      if (e.type === "message_start") {
        if (!initialized || turn || final || session.calls || results.slots.size || m.parent_tool_use_id ||
            !e.message.id || e.message.model !== model || ++number > maxTurns) throw Error("Unexpected message start");
        turn = { id: e.message.id, model, usage: e.message.usage, blocks: [] };
      } else if (e.type === "message_delta") {
        turn.stop = e.delta.stop_reason;
        turn.usage = { ...turn.usage, ...e.usage };
      } else if (e.type === "message_stop") {
        const { calls, data } = normalize(turn, names);
        const event = { type: "turn", actor, number, data };
        if (turn.stop === "max_tokens" || (calls.length && number === maxTurns)) {
          // The host records truncation or dispatches the last tools locally.
          // Neither case permits the SDK to start another model turn.
          send(event);
          query.close();
          return;
        } else if (calls.length) {
          session.calls = calls;
          send(event);
        } else {
          // A final answer counts only after the SDK confirms success.
          final = event;
        }
        turn = null;
      }
    }
    if (m.type === "result") {
      if (!final || m.is_error || m.subtype !== "success") throw Error("Native session failed");
      send(final);
      return;
    }
  }
  if (!session.closed) throw Error("Claude Code exited early");
}
