"""Participant turns, local tool dispatch and final evidence for a single swarm."""
import asyncio
from collections import Counter
from contextlib import nullcontext
import gzip
from hashlib import sha256
import json
from pathlib import Path
import time
from typing import Any

from swarmorg import prompt_cache, traces
from swarmorg.client import (
    ActorRequest, ContentFilterError, ContextLengthError, FatalProviderError, RequestRejected, RetryExhausted,
)
from swarmorg.comms import MessageBus
from swarmorg.evidence import write_json
from swarmorg.identity import ModelIdentityError, response_ids
from swarmorg.objectives import CANDIDATE_PATH
from swarmorg.pilot_timing import AdmissionWatch, PilotTiming
from swarmorg.pricing import estimate_cohort_cost, lookup_rate, resolve_cohort_model, step_cost_breakdown
from swarmorg.progress import ProgressLog, checked_outcome
from swarmorg.run import finish_io
from swarmorg.scoring import unique_fields
from swarmorg.settings import minimal_comms
from swarmorg.telemetry import actor_counts, response_metrics, timing_counts, usage_counts
from swarmorg.timeline import Timeline


def _bound(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "\n...[truncated]...\n"
    if limit <= len(marker):
        return text[:limit]
    keep = limit - len(marker)
    return text[:keep // 2] + marker + text[-(keep - keep // 2):]


def _save_comms_gzip(path: Path, bus: MessageBus):
    with path.open("xb") as raw_fh, gzip.open(raw_fh, "wt", compresslevel=1, encoding="utf-8") as gz:
        json.dump(bus.export(), gz, ensure_ascii=False, separators=(",", ":"))


async def run_agents(inputs, registration, tools, sandbox, client, out_dir, journal, timeline: Timeline):
    """Use only the registered settings for this attempt."""
    ccfg = registration["comms"]
    population = registration["population"]
    research = inputs["objective"].get("suite") == "research-v1"
    solo = population == 1 and (inputs["task_id"] == "portfolio" or research)
    if ccfg["mode"] != ("solo" if solo else "native"):
        raise ValueError("Communication must match the cohort size")
    t0 = timeline.start_ns / 1e9
    bus = MessageBus(inputs["actors"], max_read_chars=ccfg["max_read_chars"], start=t0,
                     minimal=minimal_comms(registration))
    sandbox.on_project_open = timeline.project_open
    sandbox.on_project_close_write = timeline.project_close_write
    repeat_limit = registration["max_identical_tool_turns"]
    cache_fields = registration["cache_hints"]
    (out_dir / "registration.json").write_text(json.dumps(registration, indent=2) + "\n")

    horizon = float(registration["cohort_seconds"])
    idle_limit = float(registration.get("cohort_idle_seconds") or horizon)
    candidate_path = registration.get("objective", {}).get("candidate_path", CANDIDATE_PATH)
    last_activity = time.monotonic()
    idle_triggered = False
    joint = inputs["task_id"] == "portfolio"
    clock = PilotTiming(inputs["objective"]) if registration.get("size_cell") else None
    progress = ProgressLog(journal, inputs["task_id"], t0, objective=inputs["objective"] if joint or research else None,
                           timing=clock)
    if joint:
        from swarmorg.async_shell import AsyncShell
        from swarmorg.evaluation_queue import EvaluationQueue
        sandbox.start_releases(t0)
        service = EvaluationQueue(registration, sandbox, progress, bus)
        shell = AsyncShell(service, timeline) if service.cfg.get("async_shell") else None
    else:
        service = shell = None
    if service and service.history.shared:
        timeline.track_command_opens()
    max_turns = registration["max_turns_per_agent"]
    cmd_to = float(registration["command_timeout_seconds"])
    max_chars = registration["max_tool_output_chars"]
    reason = "all_finished"
    usage = {a: actor_counts() for a in inputs["actors"]}
    served_models: Counter[str] = Counter()
    adapter_models: Counter[str] = Counter()
    cot_turns_by_actor: Counter[str] = Counter()
    cot_chars_by_actor: Counter[str] = Counter()
    reasoning_status = Counter()
    _, _cohort_rate, _ = lookup_rate(resolve_cohort_model(registration))
    live_cost: dict[str, Any] = {
        "uncached_input_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0,
        "completion_tokens": 0, "reasoning_tokens": 0,
        "uncached_input_usd": 0.0, "cache_read_usd": 0.0, "cache_write_usd": 0.0,
        "output_usd": 0.0, "reasoning_subset_usd": 0.0, "visible_output_usd": 0.0,
        "total_usd": 0.0, "cache_net_savings_usd": 0.0, "long_context_responses": 0,
        "by_actor_usd": {a: 0.0 for a in inputs["actors"]},
    }
    expected_ids = response_ids(registration["catalog_id"])
    finished, errors, exits = {}, {}, {}
    retry_after = 0.0
    tr_dir = out_dir / "transcripts"
    tr_dir.mkdir(exist_ok=True)
    effort = registration["thinking_level"]
    if str(effort).lower() in ("none", "off"):
        effort = None

    def on_stream_output():
        nonlocal last_activity
        last_activity = time.monotonic()

    async def _dispatch(actor: str, name: str, args: dict[str, Any]) -> dict:
        if name == "bash":
            cmd = args.get("command")
            if not isinstance(cmd, str):
                return {"exit_code": 2, "stderr": "Expected bash `command` string"}
            res = await sandbox.exec_command(actor, cmd, timeout=cmd_to, turn=usage[actor]["responses"],
                                             candidate_path=None if service else candidate_path)
            if not res.get("ok", True):
                raise RuntimeError(res.get("error", "Sandbox execution failed"))
            # A program can itself exit 124. Count the daemon's actual timeout
            # flag and keep timing out of tool replies and repeated-tool checks.
            stats = usage[actor]
            stats["bash_calls"] += 1
            stats["bash_timeouts"] += int(bool(res.get("timed_out")))
            stats["bash_output_floods"] += int(bool(res.get("output_flood")))
            if "elapsed_ms" in res:
                stats["bash_ms_sum"] += res["elapsed_ms"]
                stats["bash_timed_calls"] += 1
            # The snapshot is private evidence, not part of the tool result or a shared board.
            if not service:
                progress.observe(actor, usage[actor]["responses"], res)
            pay = {"exit_code": res["exit_code"]}
            if research and res.get("candidate_error"):
                # Report a failed capture to its author without exposing a score.
                pay["candidate_error"] = res["candidate_error"]
            for flag in ("timed_out", "output_flood", "output_files", "output_save_error"):
                if res.get(flag):
                    pay[flag] = res[flag]
            for field in ("stdout", "stderr"):
                if text := res.get(field):
                    limit = max_chars
                    if research and field == "stderr" and (res.get("timed_out") or res.get("output_flood")) and not res.get("output_truncated"):
                        # Keep execd's short timeout/flood trailer without misclassifying an untruncated stream.
                        limit = max_chars + 96
                    pay[field] = _bound(text, limit)
                    if len(text) > limit:
                        pay["output_truncated"] = True
            if res.get("output_truncated"):
                pay["output_truncated"] = True
            if research and pay.get("output_truncated"):
                key = ("bash_output_previews" if pay.get("output_files") and not pay.get("output_save_error")
                       and not pay.get("output_flood") else "bash_output_incomplete")
                stats[key] = stats.get(key, 0) + 1
            if not shell and ccfg["mode"] == "native" and ccfg["unread_badge"] and (b := bus.unread_badge(actor)):
                pay["notifications"] = b
            return pay
        if service and name in ("submit_evaluation", "wait", "project_status"):
            return await service.dispatch(actor, usage[actor]["responses"], name, args)
        if solo:
            return {"ok": False, "error": "Messaging is unavailable"}
        if bus.minimal or name == "send_message":
            receipt = (bus.minimal_call(actor, name, args) if bus.minimal else
                       bus.send_message(actor, args.get("to"), args.get("body"), args.get("subject")))
            if service and name in ("send", "send_message") and receipt.get("ok"):
                service.notify_messages()
            return receipt
        if name == "read_messages":
            try:
                return bus.read_messages(
                    actor, unread_only=bool(args.get("unread_only", True)), scope=str(args.get("scope", "all")),
                    limit=int(args.get("limit") or 30), after_seq=args.get("after_seq"),
                )
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": "Expected integer limit and after_seq"}
        if name == "list_channels":
            return bus.list_channels(actor)
        return {"ok": False, "error": f"Unknown tool: {name}"}

    async def _one(actor, tc, turn_label: str, *, last=False):
        nonlocal last_activity
        usage[actor]["tools"] += 1
        fn = tc["function"]
        turn = usage[actor]["responses"]
        start = timeline.record("tool_start", actor, turn, tool=fn["name"], call_id=tc["id"])
        try:
            strict = bus.minimal and fn["name"] in ("send", "read")
            args = json.loads(fn.get("arguments") or "{}", object_pairs_hook=unique_fields if strict else None)
        except (ValueError, TypeError):
            args = None

        async def invoke():
            if not isinstance(args, dict) or args == {"_invalid_arguments": True}:
                return {"ok": False, "error": "Expected a JSON object"}
            return await _dispatch(actor, fn["name"], args)

        stamps = {}
        if shell:
            result, stamps = await shell.dispatch(
                actor, turn, start["seq"], fn["name"], invoke,
                may_yield=last and turn < max_turns - 1 and isinstance(args, dict))
        else:
            result = await invoke()
        end = timeline.record("tool_end", actor, turn, call_id=tc["id"], start_seq=start["seq"], **stamps)
        last_activity = time.monotonic()
        opens = timeline.command_opens.pop(end["seq"], ())
        updates = service.tool_updates(actor, result, opens=opens, reply_ns=end["elapsed_ns"]) if service else {}
        if clock:
            clock.tool(actor, turn, fn["name"], args, result, start["elapsed_ns"], end["elapsed_ns"])
        if service and turn == max_turns - 1:
            updates["next_turn_is_last"] = True
        visible = {**result, **updates, "turn": turn_label}
        visible.pop("_message_ids", None)
        output = json.dumps(visible, ensure_ascii=False, separators=(",", ":"))
        return result, {"role": "tool", "tool_call_id": tc["id"], "content": output}, end

    stagger = float(inputs.get("stagger_seconds", inputs["objective"].get("settings", {}).get("stagger_seconds", 0)) or 0)
    arrival_delays = {
        actor: (stagger * idx / (population - 1) if population > 1 and stagger > 0 else 0.0)
        for idx, actor in enumerate(inputs["actors"])
    }
    pending_arrivals = sum(1 for d in arrival_delays.values() if d > 0)
    saves = {}

    async def _run_actor(actor: str) -> None:
        nonlocal retry_after, last_activity, pending_arrivals, _cohort_rate
        msgs = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        # Only the private evidence copy carries timestamps. Never feed clock
        # metadata back into a model's messages or into the repeat detector.
        transcript = traces.Transcript(tr_dir / f"{actor}.json.gz", msgs)
        req = ActorRequest(model=registration["model"], tools=tools, messages=msgs, stream=True,
                           on_stream_output=on_stream_output,
                           stream_options={"include_usage": True}, max_tokens=int(registration["max_output_tokens"]),
                           **prompt_cache.new_conversation(cache_fields))
        # Host-side routing only. Never infer a member's identity from prompt text.
        req.actor = actor
        if registration.get("service_tier") == "default":
            req["service_tier"] = "default"
        if effort:
            req.update(reasoning_effort=effort, reasoning={"effort": effort, "summary": "auto"})
        previous, streak, finish = None, 0, None
        counts = usage[actor]
        arrival_delay = arrival_delays[actor]
        try:
            if arrival_delay > 0:
                try:
                    await asyncio.sleep(arrival_delay)
                    last_activity = time.monotonic()
                finally:
                    pending_arrivals -= 1
            while counts["responses"] < max_turns:
                turn = counts["responses"] + 1
                with traces.capture() as attempts:
                    try:
                        with clock.step(actor, turn) if clock else nullcontext() as sample:
                            data = await client.chat_completion(req)
                    except (asyncio.CancelledError, Exception) as exc:
                        # No response reached the agent. Preserve the failed step separately from its turns.
                        transcript.append(dict(role="interrupted", turn=turn, error=type(exc).__name__,
                                               _provider=attempts, _timing=sample))
                        raise
                choice = data["choices"][0]
                msg = choice["message"]
                msgs.append(msg)
                counts["responses"] += 1
                if service:
                    service.response(actor, counts["responses"])
                finish = choice.get("finish_reason")
                stamp = timeline.record("response", actor, counts["responses"], finish_reason=finish)
                last_activity = time.monotonic()
                saved = traces.assistant(msg, data, stamp, attempts)
                transcript.append(saved)
                cot = traces.reasoning_text(saved)
                reasoning_status[traces.reasoning_status(saved, cot)] += 1
                if cot:
                    cot_turns_by_actor[actor] += 1
                    cot_chars_by_actor[actor] += len(cot)
                if isinstance(data.get("_adapter_model"), str) and data["_adapter_model"]:
                    adapter_models[data["_adapter_model"]] += 1
                    if _cohort_rate is None and len(adapter_models) == 1:
                        _, _cohort_rate, _ = lookup_rate(data["_adapter_model"])
                delta = usage_counts(data.get("usage") or {})
                timing = data.get("_timing")
                if not delta["tokens"]:
                    counts["missing_usage_responses"] += 1
                metrics = response_metrics(delta, timing)
                if _cohort_rate is not None and delta["tokens"]:
                    _step_cost = step_cost_breakdown(delta, _cohort_rate, per_step_tier=True)
                    metrics["estimated_cost_usd"] = round(_step_cost["total_usd"], 8)
                    for _ck in (
                        "uncached_input_tokens", "cached_tokens", "cache_write_tokens",
                        "completion_tokens", "reasoning_tokens",
                        "uncached_input_usd", "cache_read_usd", "cache_write_usd",
                        "output_usd", "reasoning_subset_usd", "visible_output_usd",
                        "total_usd", "cache_net_savings_usd",
                    ):
                        live_cost[_ck] += _step_cost[_ck]
                    if _step_cost["long_context"]:
                        live_cost["long_context_responses"] += 1
                    live_cost["by_actor_usd"][actor] += _step_cost["total_usd"]
                if sample is not None:
                    metrics["pilot"] = sample
                progress.response(actor, counts["responses"], delta["tokens"], metrics=metrics)
                delta.update(timing_counts(timing))
                for key, value in delta.items():
                    counts[key] += value
                # Keep the reply and its usage as evidence, but never dispatch
                # tools from a missing, unexpected or changing model identity.
                reported = data.get("model")
                if isinstance(reported, str) and reported:
                    served_models[reported] += 1
                if reported not in expected_ids or len(served_models) != 1:
                    raise ModelIdentityError(
                        f"Expected a consistent {registration['catalog_id']} response; "
                        f"got {reported!r} for {registration['model']}"
                    )
                calls = msg.get("tool_calls") or []
                if finish in ("length", "content_filter"):
                    finished[actor] = finish
                    return
                if not calls:
                    if not msg.get("content") and not msg.get("refusal"):
                        raise RequestRejected("Empty assistant response")
                    finished[actor] = "refusal" if msg.get("refusal") else "final_answer"
                    return
                # Do not retry a partially executed turn: a sibling may already have
                # written a file or delivered a message. Keep replies in call order.
                turn_label = f"{counts['responses']}/{max_turns}"
                paired = []
                if len(calls) == 1 or service or research:
                    # The same response may write, submit, then overwrite a file.
                    # Different members and the evaluation service still run concurrently.
                    for i, call in enumerate(calls):
                        result = await _one(actor, call, turn_label, last=i == len(calls) - 1)
                        paired.append(result)
                        transcript.append(traces.tool(result))
                else:
                    pending = []
                    try:
                        async with asyncio.TaskGroup() as group:
                            pending = [group.create_task(_one(actor, call, turn_label)) for call in calls]
                    finally:
                        paired = [t.result() for t in pending if not t.cancelled() and t.exception() is None]
                        for result in paired:
                            transcript.append(traces.tool(result))
                msgs.extend(reply for _, reply, _ in paired)
                if service:
                    service.notice(actor, counts["responses"])
                if repeat_limit:
                    # A silent optimizer may produce a different candidate on every invocation.
                    # Retain only a 32-byte digest so tool outputs are freed before the next LLM call.
                    signature = sha256(json.dumps(
                        ([(c["function"], raw) for c, (raw, _, _) in zip(calls, paired)], progress.last.get(actor)),
                        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                    ).encode()).digest()
                    streak = streak + 1 if signature == previous else 1
                    previous = signature
                    if streak >= repeat_limit:
                        finished[actor] = "repeated_tools"
                        return
            finished[actor] = "turn_limit"
        except ContextLengthError:
            finished[actor] = "context_limit"
        except ContentFilterError:
            finished[actor] = "content_filter"
        except ModelIdentityError as exc:
            finished[actor] = "model_identity_error"
            errors[actor] = str(exc)
            if getattr(client, "budget", None) is not None:
                client.budget.stop(f"Model identity error for {registration['model_alias']}: {exc}")
            raise
        except asyncio.CancelledError:
            finished[actor] = "cancelled"
            raise
        except Exception as exc:
            if isinstance(exc, RetryExhausted):
                retry_after = max(retry_after, exc.retry_after)
            errors[actor] = repr(exc)
            raise
        finally:
            # Save each transcript as soon as its actor stops, even on cancellation.
            bus.mark_exited(actor)
            if service:
                service.member_exited(actor)
            # Message eligibility ends here, even if an earlier command is
            # still draining when another member posts a message.
            detail = {"reason": finished.get(actor, "error"), "last_finish_reason": finish,
                      "identical_tool_streak": streak, "unread_at_exit": bus.unread_counts(actor),
                      "messages_at_exit": bus.total_messages}
            try:
                if shell and not asyncio.current_task().cancelling():
                    await shell.drain(actor)
            finally:
                exits[actor] = {**timeline.record("exit", actor, counts["responses"], **detail), **detail}
                saves[actor] = transcript.finish()
            if actor in finished and finished[actor] != "cancelled":
                await sandbox.kill_actor(actor)

    admission = AdmissionWatch()

    async def _run_all() -> None:
        async with asyncio.TaskGroup() as group:
            if service:
                # A job survives its submitter's exit, but not the common deadline.
                service.group = group
            with admission.track():
                for actor in inputs["actors"]:
                    group.create_task(_run_actor(actor))

    async def _watchdog(target: asyncio.Task) -> None:
        nonlocal idle_triggered, last_activity
        while not target.done():
            # Waiting for a shared HTTP slot or a provider cooldown is not a
            # stalled member. Inference and retry limits and the hard deadline still apply.
            last_activity = max(last_activity, admission.last_exit)
            if pending_arrivals or (service and service.busy) or admission.waiters:
                last_activity = time.monotonic()
            elif service:
                last_activity = max(last_activity, service.last_activity)
            remaining = idle_limit - (time.monotonic() - last_activity)
            if remaining <= 0:
                idle_triggered = True
                target.cancel()
                return
            await asyncio.sleep(min(remaining, 1.0))

    last_activity = time.monotonic()
    actors_task = asyncio.create_task(_run_all())
    watchdog_task = asyncio.create_task(_watchdog(actors_task))
    try:
        # Adaptive progress watchdog plus a hard outer ceiling across the group.
        async with asyncio.timeout(horizon):
            await actors_task
    except TimeoutError:
        reason = "time_limit"
    except asyncio.CancelledError:
        if idle_triggered:
            reason = "idle_timeout"
        else:
            # Record the partial attempt before propagating the operator's cancellation.
            reason = "cancelled"
    except ExceptionGroup as exc:
        # A peer can observe the shared stop while the first actor is still
        # awaiting sandbox cleanup. TaskGroup then cancels that actor, masking
        # the originating exception but not its recorded stop reason.
        if "model_identity_error" in finished.values():
            reason = "model_identity_error"
        elif exc.subgroup(FatalProviderError):
            reason = "provider_rejected"
        elif exc.split((RetryExhausted, TimeoutError))[1] is None:
            # Only if every failure was transient. A command reaching its own
            # deadline returns exit 124, not an RPC TimeoutError.
            reason = "transient_error"
        elif exc.subgroup(RequestRejected):
            reason = "request_rejected"
        else:
            reason = "participant_error"
        if not errors:
            errors["runner"] = repr(exc)
    finally:
        watchdog_task.cancel()
        if not actors_task.done():
            actors_task.cancel()
        await asyncio.gather(watchdog_task, actors_task, return_exceptions=True)
        if service:
            service.finish()
        saves["progress"] = asyncio.to_thread(journal.flush)
        saves["comms"] = asyncio.to_thread(_save_comms_gzip, out_dir / "comms.json.gz", bus)
        final_meta, *saved = await finish_io(asyncio.gather(
            asyncio.to_thread(sandbox.export_final, out_dir), *saves.values(), return_exceptions=True))
        if isinstance(final_meta, Exception):
            errors["export_final"] = str(final_meta)
            final_meta = {}
        transcript_files = {}
        for name, result in zip(saves, saved):
            if isinstance(result, BaseException):
                errors[f"save_{name}"] = repr(result)
            elif name in usage:
                transcript_files[name] = result

    if reason == "transient_error" and any(k == "export_final" or k.startswith("save_") for k in errors):
        reason = "export_error"
    if reason == "all_finished":
        if errors:
            reason = "export_error"
        elif any(v == "cancelled" for v in finished.values()):
            reason = "incomplete_response"
    _tot_turns = sum(v["responses"] for v in usage.values())
    _tot_cot = sum(cot_turns_by_actor.values())
    cot_summary = {
        "total_turns": _tot_turns,
        "cot_turns": _tot_cot,
        "cot_turn_fraction": round(_tot_cot / _tot_turns, 4) if _tot_turns else 0.0,
        "total_cot_chars": sum(cot_chars_by_actor.values()),
        "reasoning_tokens": sum(v["reasoning_tokens"] for v in usage.values()),
        "actors_with_cot": sum(1 for v in cot_turns_by_actor.values() if v > 0),
        "tokens_only_turns": reasoning_status["tokens_only"],
        "turns_without_text": _tot_turns - _tot_cot,
    }
    base_summary = {
        "complete": not errors and reason == "all_finished" and len(finished) == population,
        "reason": reason, "elapsed_seconds": round(time.monotonic() - t0, 2),
        **({"retry_after_seconds": retry_after} if reason == "transient_error" else {}),
        "population": population, "usage": usage, "finished": finished, "errors": errors,
        "exit_details": exits, "timeline_events": timeline.seq,
        "served_models": dict(served_models),
        **({"adapter_models": dict(adapter_models)} if adapter_models else {}),
        "messages": bus.total_messages, "final": final_meta,
        "cot_summary": cot_summary, "transcript_files": transcript_files,
        **({"portfolio": service.summary()} if service else {}),
        **({"timing": clock.report({a: v["responses"] for a, v in usage.items()})} if clock else {}),
    }
    live_cost["by_actor_usd"] = {a: round(v, 6) for a, v in sorted(live_cost["by_actor_usd"].items())}
    base_summary["estimated_cost"] = estimate_cohort_cost(
        registration, base_summary, journal_totals=live_cost if _cohort_rate is not None else None
    )
    summary = checked_outcome(base_summary)
    write_json(out_dir / "summary.json", summary)
    if reason == "cancelled":
        raise asyncio.CancelledError
    return summary
