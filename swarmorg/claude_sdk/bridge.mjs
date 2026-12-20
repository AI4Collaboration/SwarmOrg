// One process multiplexes independent Claude Code sessions over a JSON-lines pipe.
import { createSdkMcpServer, query, tool } from "@anthropic-ai/claude-agent-sdk";
import { z } from "zod";
import { execFileSync } from "node:child_process";
import { setMaxListeners } from "node:events";
import { appendFileSync, mkdtempSync, readFileSync, rmdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { PassThrough } from "node:stream";
import { isDeepStrictEqual } from "node:util";
import { checkLogin, checkSubscription, consume, prefix, ToolResults } from "./protocol.mjs";

const send = event => process.stdout.write(JSON.stringify(event) + "\n");
const sessions = new Map();
const lines = createInterface({ input: process.stdin });
let config, started = false, stopping = false;
let stage = "SDK setup";

function close(s) {
  if (s.closed) return;
  s.closed = true;
  s.query?.close();
  try { rmdirSync(s.cwd); } catch { /* Leave unexpected files untouched. */ }
}

function stop(failed = false) {
  if (stopping) return;
  stopping = true;
  if (failed) send({ type: "error", reason: "Claude Code failed during " + stage });
  lines.close();
  process.stdin.pause();
  for (const s of sessions.values()) close(s);
  process.exitCode = failed ? 1 : 0;
  setTimeout(() => process.exit(process.exitCode), 1000).unref();
}

function schema({ properties, required = [] }) {
  const types = { boolean: z.boolean(), integer: z.number().int(), string: z.string() };
  return Object.fromEntries(Object.entries(properties).map(([key, { type }]) => {
    const field = types[type];
    if (!field) throw Error("Unsupported tool schema");
    return [key, required.includes(key) ? field : field.optional()];
  }));
}

async function prepare(actor) {
  const { model, tools, names, system, maxTurns, maxTokens, bin, logDir } = config;
  const file = join(logDir, actor + ".jsonl");
  writeFileSync(file, "", { flag: "wx", mode: 0o600 });
  const record = m => appendFileSync(file, JSON.stringify({ ts: Date.now(), m }) + "\n");
  const results = new ToolResults();
  const input = new PassThrough({ objectMode: true });
  const cwd = mkdtempSync(join(tmpdir(), "swarmorg-"));
  const session = { actor, cwd, record, results, input };
  sessions.set(actor, session);
  const server = createSdkMcpServer({
    name: "work",
    tools: tools.map(({ function: f }) => tool(f.name, f.description, schema(f.parameters),
      (args, extra) => results.handle(extra._meta?.["claudecode/toolUseId"], f.name, args),
      { alwaysLoad: true })),
  });
  const q = session.query = query({ prompt: input, options: {
    model, maxTurns, cwd, pathToClaudeCodeExecutable: bin, systemPrompt: system,
    tools: [], mcpServers: { work: server }, strictMcpConfig: true, allowedTools: names,
    permissionMode: "dontAsk", settingSources: [], plugins: [], autoMemoryEnabled: false,
    settingsDelivery: "initialize", settings: { fallbackModel: [], disableAllHooks: true },
    includePartialMessages: true, persistSession: false, promptSuggestions: false,
    extraArgs: { "disable-slash-commands": null },
    env: { ...process.env, CLAUDE_CODE_MAX_OUTPUT_TOKENS: String(maxTokens),
      CLAUDE_CODE_DISABLE_AUTO_MEMORY: "1", CLAUDE_CODE_DISABLE_CLAUDE_MDS: "1",
      CLAUDE_CODE_DISABLE_BACKGROUND_TASKS: "1", ENABLE_TOOL_SEARCH: "false",
      DISABLE_TELEMETRY: "1", DISABLE_ERROR_REPORTING: "1", DISABLE_AUTOUPDATER: "1" },
  } });
  await q.initializationResult();
  const [servers, account, catalog] = await Promise.all([q.mcpServerStatus(), q.accountInfo(), q.supportedModels()]);
  if (account.apiKeySource || account.apiProvider !== "firstParty" || !account.subscriptionType ||
      !catalog.some(m => m.resolvedModel === model)) throw Error("Unavailable model or account");
  if (servers.length !== 1 || servers[0].name !== "work" || servers[0].status !== "connected" ||
      !isDeepStrictEqual(servers[0].tools.map(t => prefix + t.name).sort(), names)) throw Error("Unexpected MCP tools");
  record({ type: "preflight", model, tools: names });
  return q;
}

async function initialize(c) {
  if (!Promise.withResolvers) throw Error("Install Node.js 22+");
  const sdk = JSON.parse(readFileSync(new URL("./package.json", import.meta.url))).dependencies["@anthropic-ai/claude-agent-sdk"];
  const installed = JSON.parse(readFileSync(new URL("package.json", import.meta.resolve("@anthropic-ai/claude-agent-sdk"))));
  if (installed.version !== sdk) throw Error("Unexpected SDK version");
  const cli = args => execFileSync(c.bin, args, { encoding: "utf8", timeout: 30000, stdio: ["ignore", "pipe", "ignore"] });
  stage = "subscription login";
  const version = cli(["--version"]).trim();
  const auth = JSON.parse(cli(["auth", "status"]));
  checkLogin(auth);
  const names = c.tools.map(t => prefix + t.function.name).sort();
  config = { ...c, names };
  setMaxListeners(4 * c.actors.length + 10, process);
  stage = "model and MCP checks";
  const first = await prepare(c.actors[0]);
  stage = "subscription usage and spending checks";
  const usage = await first.usage_EXPERIMENTAL_MAY_CHANGE_DO_NOT_RELY_ON_THIS_API_YET({ skipBehaviors: true });
  const plan = checkSubscription(auth, usage);
  stage = "actor initialization";
  for (let i = 1; i < c.actors.length; i += 8) {
    await Promise.all(c.actors.slice(i, i + 8).map(prepare));
  }
  send({ type: "ready", count: sessions.size, harness: { ...plan, sdk, cli: version } });
}

try {
  for await (const line of lines) {
    const c = JSON.parse(line);
    if (c.type === "shutdown") break;
    if (c.type === "init" && !config) {
      await initialize(c);
    } else if (c.type === "start" && config && !started) {
      if (config.actors.some(a => !c.prompts[a])) throw Error("Missing actor");
      stage = "native session execution";
      started = true;
      for (const s of sessions.values()) {
        consume(s, config, send).catch(() => { if (!s.closed) stop(true); });
      }
      for (const s of sessions.values()) {
        const item = { type: "user", session_id: "", parent_tool_use_id: null,
          message: { role: "user", content: c.prompts[s.actor] } };
        s.record({ type: "opening", item });
        s.input.write(item);
      }
    } else if (c.type === "reply" && started) {
      const s = sessions.get(c.actor);
      s.results.reply(s.calls, c.replies);
      s.calls = null;
    } else if (c.type === "retire" && started) {
      // At a turn/repetition cap, never feed results back for another inference.
      close(sessions.get(c.actor));
    } else {
      throw Error("Unexpected command");
    }
  }
} catch {
  stop(true);
} finally {
  stop();
}
