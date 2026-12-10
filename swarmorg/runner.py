"""Hardened async cohort orchestrator: native Swarm comms (send_message/read_messages/list_channels), execd sandbox, fixed per-agent turn cap."""
import asyncio
import gzip
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from swarmorg.comms import MessageBus, native_comms_tools
from swarmorg.gateway import ContextLengthError, FatalProviderError, SharedGateway, _prune_messages_to_budget
from swarmorg.open_research import build_cohort_inputs
from swarmorg.pi_pool import PiSessionPool
from swarmorg.sandbox import SwarmOrgSandbox, sweep_dead_containers

BASH_TOOL = {
    "name": "bash",
    "description": "Execute a bash command inside your private /workspace (with access to shared /var/tmp/exports/project).",
    "parameters": {
        "type": "object",
        "properties": {"command": {"type": "string", "description": "Shell command to run in bash"}},
        "required": ["command"],
    },
}

DEFAULT_MAX_TOOL_OUTPUT_CHARS = 24_000


def _bound_text(text: str, limit: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    marker = "\n[... truncated for provider context ...]\n"
    room = max(0, limit - len(marker))
    left = room // 2
    return text[:left] + marker + text[-(room - left):]


def _tool_fp(tool_name: str, args_obj: Any, res: dict[str, Any]) -> str:
    out_s = res.get("stdout") or ""
    err_s = res.get("stderr") or ""
    out_sig = (len(out_s), out_s[:2048], out_s[-2048:]) if len(out_s) > 4096 else out_s
    err_sig = (len(err_s), err_s[:1024], err_s[-1024:]) if len(err_s) > 2048 else err_s
    raw = json.dumps([tool_name, args_obj, res.get("exit_code"), res.get("ok"), res.get("returned"), out_sig, err_sig], separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ActorTrace:
    def __init__(self, path: Path):
        self.fh = gzip.open(path, "wt", compresslevel=1, encoding="utf-8")

    def write(self, obj: dict[str, Any]) -> None:
        self.fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")

    def close(self) -> None:
        self.fh.close()


async def run_cohort(
    *,
    task_id: str,
    population: int,
    model_cfg: dict[str, Any],
    env_cfg: dict[str, Any],
    api_key: str,
    out_dir: Path,
    cohort_seconds: int | None = None,
    harness: str | None = None,
    shared_gateway: SharedGateway | None = None,
) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=False)
    horizon_s = int(cohort_seconds if cohort_seconds is not None else env_cfg["cohort_seconds"])
    max_turns = int(env_cfg.get("max_turns_per_agent", 0) or 0)
    chosen_harness = harness or env_cfg.get("harness", "pi-sdk")
    cmd_timeout = float(env_cfg.get("command_timeout_seconds", 30))
    max_tool_chars = int(env_cfg.get("max_tool_output_chars", DEFAULT_MAX_TOOL_OUTPUT_CHARS))
    max_ctx_toks = int(env_cfg.get("max_context_tokens", 0) or 0)
    max_recoveries = int(env_cfg.get("max_actor_recoveries", 2))
    max_fail_frac = float(env_cfg.get("max_failed_actors_fraction", 0.0))

    comms_cfg = env_cfg.get("comms") or {}
    comms_mode = "solo" if population == 1 else str(comms_cfg.get("mode", "native"))
    allow_broadcast = bool(comms_cfg.get("allow_broadcast", True)) and comms_mode != "no_broadcast"
    allow_channels = bool(comms_cfg.get("allow_channels", True))
    unread_badge = bool(comms_cfg.get("unread_badge", True)) and comms_mode in ("native", "no_broadcast")
    max_read_chars = int(comms_cfg.get("max_read_chars", 24_000))

    await asyncio.to_thread(sweep_dead_containers)
    inputs = build_cohort_inputs(task_id, population, comms_mode=comms_mode)
    (out_dir / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n")

    bus: MessageBus | None = None
    active_tools = [BASH_TOOL]
    if comms_mode in ("native", "no_broadcast"):
        bus = MessageBus(
            inputs["actors"],
            allow_broadcast=allow_broadcast,
            allow_channels=allow_channels,
            max_read_chars=max_read_chars,
        )
        active_tools = [BASH_TOOL, *native_comms_tools(allow_broadcast=allow_broadcast, allow_channels=allow_channels)]

    sandbox = SwarmOrgSandbox(inputs, env_cfg)
    gw_cfg = env_cfg["gateway"]
    cohort_tag = out_dir.name
    owns_gateway = shared_gateway is None
    gateway = shared_gateway or SharedGateway(
        api_base=env_cfg["api_base"],
        api_key=api_key,
        model_id=model_cfg["model_id"],
        tpm_limit=int(model_cfg.get("tpm_limit", 0)),
        max_inflight=int(model_cfg.get("max_inflight", 128)),
        max_retries=int(gw_cfg.get("max_retries", 15)),
        retry_backoff=float(gw_cfg.get("retry_backoff_seconds", 1.5)),
        request_timeout=float(env_cfg.get("request_timeout_seconds", 300)),
        keepalive_connections=int(gw_cfg.get("keepalive_connections", 256)),
        http2=bool(gw_cfg.get("http2", True)),
        adaptive_header_pacing=bool(gw_cfg.get("adaptive_header_pacing", True)),
        context_window=int(env_cfg.get("context_window", 1_000_000)),
        max_context_tokens=max_ctx_toks,
        max_run_cost_usd=float(env_cfg.get("max_run_cost_usd", 0.0) or 0.0),
        log_dir=out_dir / "transport",
    )
    gateway.register_cohort(cohort_tag, out_dir / "transport")
    pi_pool: PiSessionPool | None = None
    traces: dict[str, ActorTrace] = {}
    usage: dict[str, dict[str, int]] = {a: {"responses": 0, "tools": 0, "tokens": 0} for a in inputs["actors"]}
    errors: dict[str, str] = {}
    finished: dict[str, str] = {}

    sb_info = await asyncio.to_thread(sandbox.start)
    registration = {
        "schema": "swarmorg-v2",
        "task": task_id,
        "domain": inputs["domain"],
        "family": inputs["family"],
        "population": population,
        "comms": {
            "mode": comms_mode,
            "allow_broadcast": allow_broadcast,
            "allow_channels": allow_channels,
            "unread_badge": unread_badge,
            "tools": [t["name"] for t in active_tools],
        },
        "model_alias": model_cfg["alias"],
        "model": model_cfg["model_id"],
        "harness": chosen_harness,
        "thinking_level": env_cfg.get("thinking_level", "medium"),
        "cohort_seconds": horizon_s,
        "max_turns_per_agent": max_turns,
        "max_context_tokens": int(env_cfg.get("max_context_tokens", 0) or 0),
        "sandbox": sb_info,
        "opening_sha256": inputs["opening_sha256"],
        "initial_project_sha256": inputs["initial_project_sha256"],
        "started_unix": time.time(),
    }
    (out_dir / "registration.json").write_text(json.dumps(registration, indent=2) + "\n")

    start_mono = time.monotonic()
    deadline = start_mono + horizon_s
    stop_ev = asyncio.Event()
    stop_reason = "all_finished"

    def _active() -> bool:
        if time.monotonic() >= deadline:
            stop_ev.set()
            return False
        return not stop_ev.is_set()

    def _trigger_stop(reason: str) -> None:
        nonlocal stop_reason
        if not stop_ev.is_set():
            stop_reason = reason
            stop_ev.set()

    def _record_actor_error(actor: str, exc: Exception) -> None:
        errors[actor] = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, FatalProviderError) or "401" in str(exc) or "402" in str(exc):
            _trigger_stop("provider_rejected")
            return
        if len(errors) / max(1, population) > max_fail_frac:
            _trigger_stop("participant_error")

    async def _dispatch_tool(actor: str, tool_name: str, parsed_args: dict[str, Any], call_id: str) -> tuple[dict[str, Any], str]:
        """Dispatch bash or native comms tools cleanly and return (raw_result, provider_json_string)."""
        s_now = round(time.monotonic() - start_mono, 3)
        if tool_name == "bash":
            cmd = parsed_args.get("command") if isinstance(parsed_args, dict) else None
            if not isinstance(cmd, str):
                res = {"ok": True, "exit_code": 2, "stdout": "", "stderr": "Expected bash `command` string"}
            else:
                traces[actor].write({"s": s_now, "kind": "tool_start", "tool": "bash", "call_id": call_id, "command": cmd})
                res = await sandbox.exec_command(actor, cmd, timeout=cmd_timeout)
            ec = res.get("exit_code")
            err_out = res.get("stderr", "")
            if not res.get("ok", True) and ec is None:
                ec = -1
                err_out = str(res.get("error") or "Command execution failed")
            traces[actor].write({
                "s": round(time.monotonic() - start_mono, 3),
                "kind": "tool_result",
                "tool": "bash",
                "call_id": call_id,
                "exit_code": ec,
                "elapsed_ms": res.get("elapsed_ms"),
            })
            payload: dict[str, Any] = {
                "exit_code": ec,
                "stdout": _bound_text(res.get("stdout", ""), max_tool_chars),
                "stderr": _bound_text(err_out, max_tool_chars),
                "output_truncated": bool(res.get("output_truncated")),
            }
            if unread_badge and bus is not None:
                badge = bus.unread_badge(actor)
                if badge:
                    payload["notifications"] = badge
            return res, json.dumps(payload, ensure_ascii=False)

        if bus is not None and tool_name == "send_message":
            to = parsed_args.get("to") if isinstance(parsed_args, dict) else None
            body = parsed_args.get("body") if isinstance(parsed_args, dict) else None
            subject = parsed_args.get("subject") if isinstance(parsed_args, dict) else None
            traces[actor].write({"s": s_now, "kind": "tool_start", "tool": "send_message", "call_id": call_id, "to": to})
            res = bus.send_message(actor, to, body, subject)
            traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "tool_result", "tool": "send_message", "call_id": call_id, "ok": res.get("ok"), "id": res.get("id")})
            return res, json.dumps(res, ensure_ascii=False)

        if bus is not None and tool_name == "read_messages":
            unread_only = bool(parsed_args.get("unread_only", True)) if isinstance(parsed_args, dict) else True
            scope = str(parsed_args.get("scope", "all")) if isinstance(parsed_args, dict) else "all"
            limit = int(parsed_args.get("limit", 30)) if isinstance(parsed_args, dict) and parsed_args.get("limit") is not None else 30
            after_seq = parsed_args.get("after_seq") if isinstance(parsed_args, dict) else None
            traces[actor].write({"s": s_now, "kind": "tool_start", "tool": "read_messages", "call_id": call_id, "scope": scope, "unread_only": unread_only})
            res = bus.read_messages(actor, unread_only=unread_only, scope=scope, limit=limit, after_seq=after_seq)
            traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "tool_result", "tool": "read_messages", "call_id": call_id, "ok": res.get("ok"), "returned": res.get("returned")})
            return res, json.dumps(res, ensure_ascii=False)

        if bus is not None and tool_name == "list_channels":
            traces[actor].write({"s": s_now, "kind": "tool_start", "tool": "list_channels", "call_id": call_id})
            res = bus.list_channels(actor)
            traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "tool_result", "tool": "list_channels", "call_id": call_id, "ok": res.get("ok")})
            return res, json.dumps(res, ensure_ascii=False)

        err = {"ok": False, "error": f"Unknown tool: {tool_name}"}
        return err, json.dumps(err)

    for actor in inputs["actors"]:
        traces[actor] = ActorTrace(out_dir / f"{actor}.jsonl.gz")

    async def _telemetry_loop() -> None:
        status_path = out_dir / "status.json"
        while _active():
            elapsed = max(0.1, time.monotonic() - start_mono)
            tot_resp = sum(v["responses"] for v in usage.values())
            tot_tools = sum(v["tools"] for v in usage.values())
            tot_tok = sum(v["tokens"] for v in usage.values())
            tmp = status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({
                "elapsed_s": round(elapsed, 1),
                "horizon_s": horizon_s,
                "max_turns_per_agent": max_turns,
                "active_agents": population - len(finished) - len(errors),
                "responses": tot_resp,
                "tools": tot_tools,
                "tokens": tot_tok,
                "avg_tpm": round(tot_tok / (elapsed / 60.0)),
                "messages": bus.total_messages if bus else 0,
                "gateway": gateway.cohort_stats(cohort_tag),
                "errors": len(errors),
            }, indent=2) + "\n")
            tmp.replace(status_path)
            try:
                await asyncio.wait_for(stop_ev.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass

    async def _run_pi_actor(actor: str) -> None:
        assert pi_pool is not None
        loop = asyncio.get_running_loop()
        try:
            for recovery in range(max_recoveries + 1):
                if not _active() or (max_turns and usage[actor]["responses"] >= max_turns):
                    return
                sess = pi_pool.spawn_session(
                    actor=actor,
                    folder=out_dir / "native" / (actor if recovery == 0 else f"{actor}-r{recovery}"),
                    model=model_cfg["model_id"],
                    api_base=gateway.actor_api_base(actor, cohort_tag=cohort_tag),
                    api_key=gateway.token,
                    thinking_level=env_cfg.get("thinking_level", "medium"),
                    max_output_tokens=int(env_cfg.get("max_output_tokens", 16384)),
                    context_window=int(env_cfg.get("context_window", 1_000_000)),
                    request_timeout_ms=int(env_cfg.get("request_timeout_seconds", 300) * 1000),
                    tools=active_tools,
                    loop=loop,
                )
                calls: dict[str, dict[str, Any]] = {}
                seen_fps: set[str] = set()
                idle_streak = 0
                turn_had_novel = False
                pending_turn_calls = 0
                try:
                    while _active():
                        try:
                            msg = await asyncio.wait_for(sess.queue.get(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        if not _active():
                            return
                        s_now = round(time.monotonic() - start_mono, 3)
                        kind = msg.get("type")
                        if kind == "ready":
                            traces[actor].write({"s": s_now, "kind": "ready", "recovery": recovery})
                            sess.prompt(*inputs["prompts"][actor])
                        elif kind == "provider_response":
                            resp = (msg.get("event") or {}).get("response") or {}
                            if resp.get("status") == "failed":
                                raise RuntimeError(str(resp.get("error")))
                            pending_turn_calls = 0
                            for item in resp.get("output") or []:
                                if item.get("type") == "function_call":
                                    calls[item["call_id"]] = item
                                    pending_turn_calls += 1
                            u = resp.get("usage") or {}
                            tok = int(u.get("total_tokens") or (int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)))
                            usage[actor]["responses"] += 1
                            usage[actor]["tokens"] += tok
                            traces[actor].write({"s": s_now, "kind": "response", "tokens": tok})
                            if max_turns and usage[actor]["responses"] >= max_turns and pending_turn_calls == 0:
                                finished[actor] = "turn_limit"
                                traces[actor].write({"s": s_now, "kind": "turn_limit", "responses": usage[actor]["responses"]})
                                return
                        elif kind == "tool_call":
                            usage[actor]["tools"] += 1
                            pending_turn_calls = max(0, pending_turn_calls - 1)
                            call_id = str(msg["call_id"]).split("|")[0]
                            call = calls.get(call_id) or {}
                            tool_name = call.get("name") or msg.get("name") or "bash"
                            raw_args = call.get("arguments")
                            try:
                                parsed = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
                            except Exception:
                                parsed = {}
                            res, out_str = await _dispatch_tool(actor, tool_name, parsed, call_id)
                            fp = _tool_fp(tool_name, parsed, res)
                            if fp not in seen_fps:
                                seen_fps.add(fp)
                                turn_had_novel = True
                            # Never reply to the final tool call of the final turn — prevents Pi SDK from firing a wasted Turn N+1!
                            if max_turns and usage[actor]["responses"] >= max_turns and pending_turn_calls == 0:
                                finished[actor] = "turn_limit"
                                traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "turn_limit", "responses": usage[actor]["responses"]})
                                return
                            sess.reply(msg["id"], output=out_str)
                        elif kind == "settled":
                            err_msg = msg.get("error_message")
                            if err_msg:
                                if "context limit" in str(err_msg).lower():
                                    finished[actor] = "context_limit"
                                    return
                                raise RuntimeError(str(err_msg))
                            if max_turns and usage[actor]["responses"] >= max_turns:
                                finished[actor] = "turn_limit"
                                return
                            idle_streak = 0 if turn_had_novel else idle_streak + 1
                            turn_had_novel = False
                            if idle_streak > 6:
                                finished[actor] = "quiescent"
                                traces[actor].write({"s": s_now, "kind": "parked", "idle_streak": idle_streak})
                                return
                            if idle_streak >= 2:
                                await asyncio.sleep(min(20.0, float(2 ** (idle_streak - 1))))
                            if _active():
                                sess.prompt("Continue your work on the task in /workspace/task.md.")
                        elif kind in ("fatal", "exited"):
                            raise RuntimeError(f"Pi session error: {msg}")
                    return
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    if recovery < max_recoveries and _active() and "401" not in str(exc) and "402" not in str(exc):
                        traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "recovery", "error": str(exc)[:300]})
                        await asyncio.sleep(2.0 * (recovery + 1))
                        continue
                    _record_actor_error(actor, exc)
                    return
                finally:
                    if not stop_ev.is_set():
                        await asyncio.to_thread(sess.close)
        finally:
            # Guaranteed cleanup of any orphaned background jobs as soon as this actor finishes!
            if not stop_ev.is_set():
                await sandbox.kill_actor(actor)

    transcript_dir = out_dir / "transcripts"
    if chosen_harness != "pi-sdk":
        transcript_dir.mkdir(parents=True, exist_ok=True)

    async def _run_chat_actor(actor: str) -> None:
        messages: list[dict[str, Any]] = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        tools = [{"type": "function", "function": t} for t in active_tools]
        seen_fps: set[str] = set()
        idle_streak = 0
        effort = env_cfg.get("thinking_level")
        if str(effort or "").lower() in ("", "none", "off"):
            effort = None
        recoveries_used = 0
        try:
            while _active():
                if max_turns and usage[actor]["responses"] >= max_turns:
                    finished[actor] = "turn_limit"
                    return
                try:
                    send_msgs = _prune_messages_to_budget(messages, max_ctx_toks)[0] if max_ctx_toks > 0 else messages
                    req: dict[str, Any] = {
                        "model": model_cfg["model_id"],
                        "messages": send_msgs,
                        "tools": tools,
                        "stream": False,
                        "max_tokens": int(env_cfg.get("max_output_tokens", 32768)),
                    }
                    if effort:
                        req["reasoning_effort"] = effort
                        req["reasoning"] = {"effort": effort, "summary": "auto"}
                    try:
                        data = await gateway.chat_completion(req, actor=actor, cohort_tag=cohort_tag)
                    except ContextLengthError:
                        finished[actor] = "context_limit"
                        return
                    if not _active():
                        break
                    amsg = data["choices"][0]["message"]
                    tok = int((data.get("usage") or {}).get("total_tokens") or 0)
                    usage[actor]["responses"] += 1
                    usage[actor]["tokens"] += tok
                    traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "response", "tokens": tok})
                    messages.append(amsg)
                    tool_calls = amsg.get("tool_calls") or []
                    if not tool_calls:
                        if max_turns and usage[actor]["responses"] >= max_turns:
                            finished[actor] = "turn_limit"
                            return
                        idle_streak += 1
                        if idle_streak > 6:
                            finished[actor] = "quiescent"
                            return
                        await asyncio.sleep(min(15.0, float(2 ** idle_streak)))
                        messages.append({"role": "user", "content": "Continue your work on the task in /workspace/task.md."})
                        continue

                    async def _exec_tc(tc: dict[str, Any]):
                        usage[actor]["tools"] += 1
                        tname = tc["function"]["name"]
                        try:
                            parsed = json.loads(tc["function"].get("arguments") or "{}")
                        except Exception:
                            parsed = {}
                        res, out_str = await _dispatch_tool(actor, tname, parsed, tc["id"])
                        return tc["id"], tname, parsed, res, out_str

                    # Execute parallel tool calls emitted within one assistant turn concurrently!
                    if len(tool_calls) > 1:
                        tc_results = await asyncio.gather(*[_exec_tc(tc) for tc in tool_calls])
                    else:
                        tc_results = [await _exec_tc(tool_calls[0])]

                    turn_novel = False
                    for cid, tname, parsed, res, out_str in tc_results:
                        fp = _tool_fp(tname, parsed, res)
                        if fp not in seen_fps:
                            seen_fps.add(fp)
                            turn_novel = True
                        messages.append({"role": "tool", "tool_call_id": cid, "content": out_str})
                    if max_turns and usage[actor]["responses"] >= max_turns:
                        finished[actor] = "turn_limit"
                        traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "turn_limit", "responses": usage[actor]["responses"]})
                        return
                    idle_streak = 0 if turn_novel else idle_streak + 1
                    if idle_streak > 6:
                        finished[actor] = "quiescent"
                        return
                except asyncio.CancelledError:
                    raise
                except FatalProviderError as exc:
                    _record_actor_error(actor, exc)
                    return
                except Exception as exc:
                    if recoveries_used < max_recoveries and _active():
                        recoveries_used += 1
                        traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "recovery", "attempt": recoveries_used, "error": str(exc)[:300]})
                        await asyncio.sleep(2.0 * recoveries_used)
                        continue
                    _record_actor_error(actor, exc)
                    return
        except asyncio.CancelledError:
            pass
        finally:
            try:
                (transcript_dir / f"{actor}.json.gz").write_bytes(
                    gzip.compress(json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=1)
                )
            except Exception:
                pass
            if not stop_ev.is_set():
                await sandbox.kill_actor(actor)

    telem = asyncio.create_task(_telemetry_loop())
    cohort_gw_stats: dict[str, int] = {}
    try:
        if chosen_harness == "pi-sdk":
            await gateway.start_local_server()
            pool_cfg = env_cfg.get("pi_pool", {})
            pi_pool = PiSessionPool(
                max_shards=int(pool_cfg.get("shards", 4)),
                slots_per_shard=int(pool_cfg.get("slots_per_shard", 32)),
            )
            worker_fn = _run_pi_actor
        else:
            worker_fn = _run_chat_actor

        tasks = [asyncio.create_task(worker_fn(actor)) for actor in inputs["actors"]]
        group = asyncio.gather(*tasks, return_exceptions=True)
        watcher = asyncio.create_task(stop_ev.wait())
        done, _ = await asyncio.wait([group, watcher], timeout=max(0.0, deadline - time.monotonic()), return_when=asyncio.FIRST_COMPLETED)
        if not done or time.monotonic() >= deadline:
            _trigger_stop("cohort_deadline")
        watcher.cancel()
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        telem.cancel()
        await asyncio.gather(telem, return_exceptions=True)
        cohort_gw_stats = gateway.cohort_stats(cohort_tag)
        gateway.release_cohort(cohort_tag)
        if owns_gateway:
            await gateway.close()
        if pi_pool is not None:
            await asyncio.to_thread(pi_pool.close_all)
        for tr in traces.values():
            tr.close()

    # Export native MessageBus log if active
    comms_export = bus.export() if bus is not None else None
    if comms_export is not None:
        (out_dir / "comms.json.gz").write_bytes(
            gzip.compress(json.dumps(comms_export, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=1)
        )

    # O(1)-RAM container final export + guaranteed container removal
    export_meta: dict[str, Any] = {}
    try:
        export_meta = await asyncio.to_thread(sandbox.export_final, out_dir)
    except Exception as exc:
        errors["capture_final"] = f"{type(exc).__name__}: {exc}"
    finally:
        await asyncio.to_thread(sandbox.close)

    research_seconds = round(min(time.monotonic(), deadline) - start_mono, 2)
    complete = (stop_reason in ("cohort_deadline", "all_finished")) and (len(errors) / max(1, population) <= max_fail_frac) and ("capture_final" not in errors)
    summary = {
        "schema": "swarmorg-summary-v2",
        "complete": complete,
        "reason": stop_reason,
        "research_seconds": research_seconds,
        "startup_seconds": sandbox.startup_seconds,
        "usage": usage,
        "finished": finished,
        "gateway_stats": cohort_gw_stats,
        "errors": errors,
        "project_files_total": export_meta.get("project_count", 0),
        "messages_total": (comms_export["total_messages"] if comms_export is not None else export_meta.get("message_count", 0)),
        "channels_created": len(comms_export["channels"]) if comms_export is not None else 0,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary
