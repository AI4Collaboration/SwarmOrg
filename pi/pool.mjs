// Multiplexed Pi SDK session host for large-N cohorts (one Node process per shard).
//
// Each slot maintains a completely isolated agent_dir, session_dir, empty_cwd,
// ModelRuntime, DefaultResourceLoader, SettingsManager, SessionManager, AgentSession,
// and in-memory API key environment variable (never written to disk).
//
// stdin  (controller -> pool): { slot, type: init|prompt|set_tools|resume_goal|abort|shutdown, ... }
//                              or { slot, reply_to, ... } or { type: "pool_shutdown" }
// stdout (pool -> controller): { slot, type: ready|request|provider_response|tool_call|
//                                tool_result_error|turn_end|retry|native_goal_state|settled|closed|fatal, ... }
import { appendFileSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import {
	createAgentSession,
	DefaultResourceLoader,
	ModelRuntime,
	SessionManager,
	SettingsManager,
} from "@earendil-works/pi-coding-agent";

const PI_PREAMBLE =
	"You are a coding assistant running inside pi, a coding agent harness. Help users inspect files, run commands, and modify code.";
const DOCS_SECTION = /\n*<docs>\n[\s\S]*?\n<\/docs>/;
const CWD_SECTION = /<cwd>\n[^\n]*\n<\/cwd>/;
const PROVIDER = "axonhub";
const RESPONSE_EVENTS = new Set(["response.completed", "response.failed", "response.incomplete", "error"]);

function neutralSystemPrompt(rendered, preamble, workspace) {
	if (!rendered.startsWith(PI_PREAMBLE)) throw new Error("Pi system prompt preamble changed; review the pinned version");
	let value = preamble + rendered.slice(PI_PREAMBLE.length);
	if (!DOCS_SECTION.test(value)) throw new Error("Pi system prompt docs section changed; review the pinned version");
	value = value.replace(DOCS_SECTION, "");
	if (!CWD_SECTION.test(value)) throw new Error("Pi system prompt cwd section changed; review the pinned version");
	return value.replace(CWD_SECTION, `<cwd>\n${workspace}\n</cwd>`);
}

function emit(slot, value) {
	process.stdout.write(`${JSON.stringify({ ...value, slot })}\n`);
}

function firstSentence(text) {
	const match = /^[\s\S]*?[.!?](?=\s|$)/.exec(text.trim());
	return (match ? match[0] : text).replace(/\s+/g, " ").trim();
}

const slots = new Map();

class SessionSlot {
	constructor(slotId) {
		this.slotId = slotId;
		this.keyEnv = `SWARMHARM_POOL_KEY_${slotId.replace(/[^A-Za-z0-9_]/g, "_")}`;
		this.waiters = new Map();
		this.session = null;
		this.config = null;
		this.turn = 0;
		this.controlEpoch = 0;
		this.requestIndex = 0;
		this.requestId = 0;
		this.retryPending = false;
		this.closed = false;
	}

	nextId(prefix) {
		this.requestId += 1;
		return `${prefix}-${this.requestId}`;
	}

	emit(value) {
		if (!this.closed) emit(this.slotId, value);
	}

	fatal(error) {
		this.cancelAll({ aborted: true });
		this.emit({ type: "fatal", message: String(error?.stack ?? error) });
	}

	request(value) {
		return new Promise((resolve) => {
			this.waiters.set(value.id, resolve);
			this.emit(value);
		});
	}

	resolveReply(message) {
		const key = message.reply_to;
		if (key !== undefined && this.waiters.has(key)) {
			const resolve = this.waiters.get(key);
			this.waiters.delete(key);
			resolve(message);
			return true;
		}
		return false;
	}

	cancelAll(reply) {
		for (const [key, resolve] of this.waiters) resolve({ reply_to: key, ...reply });
		this.waiters.clear();
	}

	nativeGoalSnapshot() {
		const entries = this.session.sessionManager.getBranch().filter((entry) =>
			entry.type === "custom" && entry.customType === "goal-state");
		const current = entries.at(-1);
		const terminal = entries.findLast((entry) => entry.data?.goal &&
			["complete", "blocked", "paused", "budget_limited", "usage_limited"].includes(entry.data.goal.status));
		return JSON.parse(JSON.stringify({
			entry_id: current?.id ?? null,
			goal: current?.data?.goal ?? null,
			last_terminal: terminal ? { entry_id: terminal.id, goal: terminal.data.goal } : null,
		}));
	}

	toolDefinition(tool) {
		return {
			name: tool.name,
			label: tool.name,
			description: tool.description,
			promptSnippet: firstSentence(tool.description),
			parameters: tool.parameters,
			constrainedSampling: tool.strict ? { type: "json_schema", strict: "require" } : false,
			executionMode: "sequential",
			execute: async (toolCallId) => {
				const reply = await this.request({
					type: "tool_call",
					id: this.nextId("tool"),
					turn: this.turn,
					call_id: toolCallId,
					name: tool.name,
				});
				if (reply.aborted) throw new Error("Operation aborted");
				return { content: [{ type: "text", text: reply.output }], details: {} };
			},
		};
	}

	controllerExtension(pi) {
		let completedItems = new Map();
		let streamPath;

		pi.on("before_agent_start", (event) => ({
			systemPrompt: neutralSystemPrompt(event.systemPrompt, this.config.preamble, this.config.workspace),
		}));
		pi.on("turn_start", () => {
			if (this.retryPending) {
				this.retryPending = false;
				return;
			}
			this.turn += 1;
			this.requestIndex = 0;
		});
		pi.on("before_provider_request", (event) => {
			this.requestIndex += 1;
			completedItems = new Map();
			const streamDir = join(this.config.session_dir, "..", "provider-stream");
			mkdirSync(streamDir, { recursive: true });
			streamPath = join(streamDir, `${this.turn}-${this.requestIndex}.jsonl`);
			this.emit({
				type: "request",
				turn: this.turn,
				control_epoch: this.controlEpoch,
				attempt: this.requestIndex,
				payload: event.payload,
			});
			return undefined;
		});
		pi.on("provider_stream_event", (event) => {
			const data = event.data;
			if (!data) return;
			appendFileSync(streamPath, `${JSON.stringify(data)}\n`);
			if (data.type === "response.output_item.done") completedItems.set(data.output_index, data.item);
			if (RESPONSE_EVENTS.has(data.type)) {
				let captured = data;
				if (data.type === "response.completed" && !data.response?.output?.length && completedItems.size) {
					const indices = [...completedItems.keys()].sort((a, b) => a - b);
					if (indices.some((value, index) => value !== index)) {
						throw new Error("Incomplete provider output-item sequence");
					}
					captured = {
						...data,
						response: { ...data.response, output: indices.map((index) => completedItems.get(index)) },
						original_terminal_event: data,
						output_reconstruction: "ordered response.output_item.done events",
						provider_stream: streamPath,
					};
				}
				this.emit({ type: "provider_response", turn: this.turn, attempt: this.requestIndex, event: captured });
			}
		});
		pi.on("tool_execution_end", (event) => {
			if (event.isError) {
				this.emit({
					type: "tool_result_error",
					turn: this.turn,
					call_id: event.toolCallId,
					name: event.toolName,
					result: event.result,
				});
			}
		});
		pi.on("turn_end", (event) => {
			const message = event.message;
			this.emit({
				type: "turn_end",
				turn: this.turn,
				stop_reason: message.stopReason,
				error_message: message.errorMessage ?? null,
				response_id: message.responseId ?? null,
				tool_calls: event.toolResults.length,
				text: message.content.filter((block) => block.type === "text").map((block) => block.text).join("\n"),
			});
		});
	}

	activateTools(controllerTools) {
		const own = new Set(this.config.tools.map((tool) => tool.name));
		const fromExtension = (tool) => this.config.extension_paths.some((path) => tool.sourceInfo?.path === path);
		const extensionTools = this.session.getAllTools().filter((tool) => !own.has(tool.name) && fromExtension(tool));
		const names = [...controllerTools, ...extensionTools.map((tool) => tool.name)];
		this.session.setActiveToolsByName(names);
		const unexpected = this.session.getActiveToolNames().filter((name) => !names.includes(name));
		if (unexpected.length) throw new Error(`Unregistered tools became active: ${unexpected.join(", ")}`);
		for (const tool of this.session.getAllTools()) {
			if (this.session.getActiveToolNames().includes(tool.name) && !own.has(tool.name) && !fromExtension(tool)) {
				throw new Error(`Host tool ${tool.name} is active`);
			}
		}
	}

	async init(message) {
		this.config = message;
		process.env[this.keyEnv] = message.api_key ?? "";
		mkdirSync(this.config.agent_dir, { recursive: true });
		mkdirSync(this.config.session_dir, { recursive: true });
		mkdirSync(this.config.empty_cwd, { recursive: true });
		writeFileSync(join(this.config.agent_dir, "models.json"), `${JSON.stringify({
			providers: {
				[PROVIDER]: {
					baseUrl: this.config.api_base,
					api: "openai-responses",
					apiKey: `$${this.keyEnv}`,
					compat: this.config.compat,
					models: [{
						id: this.config.model,
						reasoning: true,
						contextWindow: this.config.context_window,
						maxTokens: this.config.max_output_tokens,
						cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
					}],
				},
			},
		}, null, 2)}\n`);
		const modelRuntime = await ModelRuntime.create({
			authPath: join(this.config.agent_dir, "auth.json"),
			modelsPath: join(this.config.agent_dir, "models.json"),
			allowModelNetwork: false,
			refreshOnCreate: false,
		});
		const model = modelRuntime.getModel(PROVIDER, this.config.model);
		if (!model) throw new Error(`Model ${this.config.model} is not configured`);
		const settingsManager = SettingsManager.inMemory(this.config.settings);
		const resourceLoader = new DefaultResourceLoader({
			cwd: this.config.empty_cwd,
			agentDir: this.config.agent_dir,
			settingsManager,
			noSkills: true,
			noPromptTemplates: true,
			noThemes: true,
			noContextFiles: true,
			appendSystemPrompt: this.config.append_system_prompt,
			additionalExtensionPaths: this.config.extension_paths,
			extensionFactories: [{ name: "workstation", factory: (pi) => this.controllerExtension(pi) }],
		});
		await resourceLoader.reload();
		({ session: this.session } = await createAgentSession({
			cwd: this.config.empty_cwd,
			agentDir: this.config.agent_dir,
			modelRuntime,
			model,
			thinkingLevel: this.config.thinking_level,
			noTools: "builtin",
			customTools: this.config.tools.map((tool) => this.toolDefinition(tool)),
			resourceLoader,
			settingsManager,
			sessionManager: SessionManager.create(this.config.empty_cwd, this.config.session_dir),
		}));
		this.activateTools(this.config.active_tools);
		this.session.subscribe((event) => {
			if (event.type === "auto_retry_start") {
				this.retryPending = true;
				this.emit({
					type: "retry",
					turn: this.turn,
					attempt: event.attempt,
					max_attempts: event.maxAttempts,
					delay_ms: event.delayMs,
					error_message: event.errorMessage,
				});
			} else if (event.type === "entry_appended" && event.entry.type === "custom" && event.entry.customType === "goal-state") {
				this.emit({ type: "native_goal_state", turn: this.turn, native_goal: this.nativeGoalSnapshot() });
			} else if (event.type === "agent_settled") {
				const last = this.session.messages.findLast((m) => m.role === "assistant");
				this.emit({
					type: "settled",
					turn: this.turn,
					control_epoch: this.controlEpoch,
					aborted: event.aborted,
					text: this.session.getLastAssistantText() ?? "",
					error_message: last?.stopReason === "error" ? (last.errorMessage ?? "error") : null,
					native_goal: this.nativeGoalSnapshot(),
					sdk_idle: this.session.isIdle,
					sdk_pending_messages: this.session.pendingMessageCount,
				});
			}
		});
		await this.session.bindExtensions({
			onError: (error) => this.emit({ type: "extension_error", error: String(error?.error ?? error?.message ?? error) }),
		});
		this.emit({
			type: "ready",
			session_file: this.session.sessionManager.getSessionFile() ?? null,
			session_id: this.session.sessionManager.getSessionId(),
			active_tools: this.session.getActiveToolNames(),
			system_prompt: neutralSystemPrompt(this.session.systemPrompt, this.config.preamble, this.config.workspace),
			commands: this.session.extensionRunner.getRegisteredCommands().map((command) => command.name),
		});
	}

	async prompt(message) {
		this.controlEpoch = message.control_epoch;
		const [first, ...rest] = message.texts;
		if (this.session.isStreaming) {
			for (const text of message.texts) await this.session.steer(text);
			return;
		}
		const run = this.session.prompt(first);
		for (const text of rest) await this.session.steer(text);
		await run;
	}

	async set_tools(message) {
		this.activateTools(message.tools);
	}

	async resume_goal(message) {
		this.controlEpoch = message.control_epoch;
		if (this.session.isStreaming || this.nativeGoalSnapshot().goal?.status !== "blocked") {
			throw new Error("Business-state resumption requires a settled blocked goal");
		}
		for (const text of message.texts) await this.session.steer(text);
		await this.session.prompt("/goal resume");
	}

	async abort() {
		this.cancelAll({ aborted: true });
		if (this.session) await this.session.abort();
	}

	async shutdown() {
		this.cancelAll({ aborted: true });
		if (this.session) {
			await Promise.race([this.session.abort(), new Promise((resolve) => setTimeout(resolve, 5000))]);
			this.session.dispose();
			this.session = null;
		}
		delete process.env[this.keyEnv];
		slots.delete(this.slotId);
		emit(this.slotId, { type: "closed" });
		this.closed = true;
	}
}

async function handleMessage(message) {
	if (message.type === "pool_shutdown") {
		await Promise.allSettled([...slots.values()].map((slot) => slot.shutdown()));
		process.stdout.write(`${JSON.stringify({ type: "pool_closed" })}\n`, () => process.exit(0));
		return;
	}
	const slotId = message.slot;
	if (!slotId) return;
	if (message.type === "init") {
		const slot = new SessionSlot(slotId);
		slots.set(slotId, slot);
		slot.init(message).catch((err) => slot.fatal(err));
		return;
	}
	const slot = slots.get(slotId);
	if (!slot) return;
	if (message.reply_to !== undefined) {
		slot.resolveReply(message);
		return;
	}
	const fn = slot[message.type];
	if (typeof fn !== "function") {
		slot.fatal(new Error(`Unknown controller message ${message.type}`));
		return;
	}
	Promise.resolve(fn.call(slot, message)).catch((err) => slot.fatal(err));
}

let buffer = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
	buffer += chunk;
	let index = buffer.indexOf("\n");
	while (index >= 0) {
		const line = buffer.slice(0, index);
		buffer = buffer.slice(index + 1);
		if (line.trim()) {
			try {
				handleMessage(JSON.parse(line));
			} catch (err) {
				process.stderr.write(`pool parse error: ${err?.stack ?? err}\n`);
			}
		}
		index = buffer.indexOf("\n");
	}
});
process.stdin.on("end", () => process.exit(0));
process.on("uncaughtException", (err) => {
	process.stderr.write(`pool uncaughtException: ${err?.stack ?? err}\n`);
	for (const slot of slots.values()) slot.fatal(err);
	process.exit(1);
});
process.on("unhandledRejection", (err) => {
	process.stderr.write(`pool unhandledRejection: ${err?.stack ?? err}\n`);
});
