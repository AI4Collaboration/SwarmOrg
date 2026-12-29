"""One portfolio, with a caller-provided agent for each participant."""
from copy import deepcopy
import json
from pathlib import Path

from swarmorg import pilot_timing, portfolio, run as runner, settings


def _config(tasks, config, population):
    cfg = settings.load_config(config, for_portfolio=True)
    if not settings.minimal_comms(cfg):
        raise ValueError("The external agent interface uses minimal messaging")
    # This label identifies the adapter only. The caller owns model selection,
    # inference, context, credentials and any provider-side spending limits.
    cfg.update(portfolio_tasks=list(tasks), interaction_arm="interactive", external_agent=True,
               models={"external-agent": {"model_id": "external-agent"}}, api_base="", prompt_cache="off")
    settings.validate_limits(cfg)
    if type(population) is not int or population < 1:
        raise ValueError("Invalid population for the configured limits")
    if population == 1:
        settings.set_solo(cfg)
    runner._portfolio(cfg)
    return cfg


def _tools(tools):
    # An adapter may mutate a schema when converting it to its own format.
    return {fn["name"]: {"description": fn["description"], "parameters": deepcopy(fn["parameters"])}
            for fn in (tool["function"] for tool in tools)}


def preview(*, tasks, config, population=8):
    """Return the first member's exact opening without Docker, a client or output files."""
    cfg = _config(tasks, config, population)
    inputs = runner.portfolio_inputs(cfg, runner._portfolio(cfg), population)
    member = inputs["actors"][0]
    return dict(member=member, prompt=inputs["prompts"][member][0], tools=_tools(runner.cohort_tools(cfg)))


def _attach_cot(message: dict, payload: dict) -> None:
    for key in ("reasoning", "reasoning_content"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            message[key] = val
    if isinstance(payload.get("reasoning_details"), list) and payload["reasoning_details"]:
        message["reasoning_details"] = payload["reasoning_details"]


class _Adapter:
    """Keep the runner's transcript format out of the public agent interface while preserving full CoT."""
    def __init__(self, make_agent):
        self.make_agent = make_agent
        self.steps = {}

    async def chat_completion(self, request):
        member = request.actor
        messages = request["messages"]
        if member not in self.steps:
            self.steps[member] = self.make_agent(member, messages[0]["content"], _tools(request["tools"]))
        replies = []
        for msg in reversed(messages):
            if msg["role"] != "tool":
                break
            replies.append(json.loads(msg["content"]))
        with pilot_timing.step_scope(getattr(request, "on_stream_output", None)):
            action = await self.steps[member](replies[::-1])
            usage = pilot_timing.current_usage()
        meta = action if isinstance(action, dict) else {}
        if isinstance(action, dict) and action.get("finish_reason") in ("length", "content_filter"):
            message = {"role": "assistant", "content": action.get("content")}
            _attach_cot(message, meta)
            finish = action["finish_reason"]
        elif isinstance(action, dict) and isinstance(action.get("final"), str) and action["final"].strip():
            message = {"role": "assistant", "content": action["final"]}
            _attach_cot(message, meta)
            finish = "stop"
        elif isinstance(action, str) and action.strip():
            message = {"role": "assistant", "content": action}
            finish = "stop"
        elif (isinstance(action, list) and action) or (
            isinstance(action, dict) and isinstance(action.get("actions"), list) and action["actions"]
        ):
            raw_actions = action["actions"] if isinstance(action, dict) else action
            text_content = action.get("content") if isinstance(action, dict) else None
            calls = []
            for i, (name, args) in enumerate(raw_actions):
                if not isinstance(name, str) or not name or not isinstance(args, dict):
                    raise ValueError("Expected (tool name, argument dict)")
                calls.append({"id": f"call-{len(messages)}-{i}", "type": "function", "function": {
                    "name": name, "arguments": json.dumps(args, allow_nan=False)}})
            message = {"role": "assistant", "content": text_content or None, "tool_calls": calls}
            _attach_cot(message, meta)
            finish = "tool_calls"
        else:
            raise ValueError("Return a nonempty list of tool calls or a final answer string")
        response = {"model": "external-agent", "choices": [{"message": message, "finish_reason": finish}]}
        if isinstance(meta.get("adapter_model"), str) and meta["adapter_model"]:
            response["_adapter_model"] = meta["adapter_model"]
        if usage:
            response["usage"] = usage
        return response


async def run(make_agent, *, tasks, config, out, population=8):
    """Call make_agent(member, prompt, tools) once per member to obtain async step(results).

    Results start empty. Each step returns a list of (tool, arguments) pairs for one
    turn, or a final answer string. The caller supplies trusted adapter code.
    """
    cfg = _config(tasks, config, population)
    return await _run(make_agent, cfg, population, out)


async def _run(make_agent, cfg, population, out, *, sandbox_budget=None):
    path = Path(out).expanduser().resolve()
    if path.is_relative_to(runner.REPO):
        raise ValueError("Use a fresh output directory outside the repository")
    if path.exists():
        raise FileExistsError(path)
    if sandbox_budget is None:
        sandbox_budget = runner._memory_plan(cfg, [population], docker=True)["budget_mb"]
    model, = settings.select_models(cfg)
    return await runner.run_cohort(task_id=portfolio.KEY, population=population, cfg=cfg, model_cfg=model,
                                   client=_Adapter(make_agent), api_key="", out_dir=path,
                                   sandbox_budget=sandbox_budget)
