"""Hardened async cohort orchestrator: isolated single-actor fault tolerance, live status telemetry, O(1)-RAM export."""
import asyncio
import gzip
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from swarmorg.gateway import ContextLengthError, FatalProviderError, SharedGateway
from swarmorg.open_research import build_cohort_inputs
from swarmorg.pi_pool import PiSessionPool
from swarmorg.sandbox import SwarmOrgSandbox, sweep_dead_containers

BASH_TOOL = {
    "name": "bash",
    "description": "Execute a bash command inside your private /workspace (with access to /var/tmp/exports/project and /workspace/mail.py).",
    "parameters": {
        "type": "object",
        "properties": {"command": {"type": "string", "description": "Shell command to run in bash -lc"}},
        "required": ["command"],
    },
}

MAX_TOOL_OUTPUT_CHARS = 12_000


def _bound_text(text: str, limit: int = MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    marker = "\n[... truncated for provider context ...]\n"
    room = max(0, limit - len(marker))
    left = room // 2
    return text[:left] + marker + text[-(room - left):]


def _tool_fp(cmd: str | None, res: dict[str, Any]) -> str:
    raw = json.dumps([cmd, res.get("exit_code"), res.get("stdout"), res.get("stderr")], separators=(",", ":"))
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
) -> dict[str, Any]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=False)
    horizon_s = int(cohort_seconds if cohort_seconds is not None else env_cfg["cohort_seconds"])
    chosen_harness = harness or env_cfg.get("harness", "pi-sdk")
    cmd_timeout = float(env_cfg.get("command_timeout_seconds", 30))
    max_recoveries = int(env_cfg.get("max_actor_recoveries", 2))
    max_fail_frac = float(env_cfg.get("max_failed_actors_fraction", 0.0))

    await asyncio.to_thread(sweep_dead_containers)
    inputs = build_cohort_inputs(task_id, population)
    (out_dir / "inputs.json").write_text(json.dumps(inputs, indent=2) + "\n")

    sandbox = SwarmOrgSandbox(inputs, env_cfg)
    gw_cfg = env_cfg["gateway"]
    gateway = SharedGateway(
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
        log_dir=out_dir / "transport",
    )
    pi_pool: PiSessionPool | None = None
    traces: dict[str, ActorTrace] = {}
    usage: dict[str, dict[str, int]] = {a: {"responses": 0, "tools": 0, "tokens": 0} for a in inputs["actors"]}
    errors: dict[str, str] = {}
    finished: dict[str, str] = {}

    sb_info = await asyncio.to_thread(sandbox.start)
    registration = {
        "schema": "swarmorg-v1",
        "task": task_id,
        "domain": inputs["domain"],
        "family": inputs["family"],
        "population": population,
        "channel": "direct",
        "model_alias": model_cfg["alias"],
        "model": model_cfg["model_id"],
        "harness": chosen_harness,
        "thinking_level": env_cfg.get("thinking_level", "medium"),
        "cohort_seconds": horizon_s,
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
                "active_agents": population - len(finished) - len(errors),
                "responses": tot_resp,
                "tools": tot_tools,
                "tokens": tot_tok,
                "avg_tpm": round(tot_tok / (elapsed / 60.0)),
                "gateway": gateway.stats,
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
        for recovery in range(max_recoveries + 1):
            if not _active():
                return
            sess = pi_pool.spawn_session(
                actor=actor,
                folder=out_dir / "native" / (actor if recovery == 0 else f"{actor}-r{recovery}"),
                model=model_cfg["model_id"],
                api_base=gateway.actor_api_base(actor),
                api_key=gateway.token,
                thinking_level=env_cfg.get("thinking_level", "medium"),
                max_output_tokens=int(env_cfg.get("max_output_tokens", 16384)),
                context_window=int(env_cfg.get("context_window", 1_000_000)),
                request_timeout_ms=int(env_cfg.get("request_timeout_seconds", 300) * 1000),
                tools=[BASH_TOOL],
                loop=loop,
            )
            calls: dict[str, dict[str, Any]] = {}
            seen_fps: set[str] = set()
            idle_streak = 0
            turn_had_novel = False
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
                        for item in resp.get("output") or []:
                            if item.get("type") == "function_call":
                                calls[item["call_id"]] = item
                        u = resp.get("usage") or {}
                        tok = int(u.get("total_tokens") or (int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)))
                        usage[actor]["responses"] += 1
                        usage[actor]["tokens"] += tok
                        traces[actor].write({"s": s_now, "kind": "response", "tokens": tok})
                    elif kind == "tool_call":
                        usage[actor]["tools"] += 1
                        call_id = str(msg["call_id"]).split("|")[0]
                        call = calls.get(call_id) or {}
                        raw_args = call.get("arguments")
                        try:
                            parsed = raw_args if isinstance(raw_args, dict) else json.loads(raw_args or "{}")
                            cmd = parsed.get("command") if isinstance(parsed, dict) else None
                        except Exception:
                            cmd = None
                        if not isinstance(cmd, str):
                            res = {"exit_code": 2, "stdout": "", "stderr": "Expected bash command string"}
                        else:
                            traces[actor].write({"s": s_now, "kind": "tool_start", "call_id": call_id, "command": cmd})
                            res = await sandbox.exec_command(actor, cmd, timeout=cmd_timeout)
                        fp = _tool_fp(cmd, res)
                        if fp not in seen_fps:
                            seen_fps.add(fp)
                            turn_had_novel = True
                        traces[actor].write({
                            "s": round(time.monotonic() - start_mono, 3),
                            "kind": "tool_result",
                            "call_id": call_id,
                            "exit_code": res.get("exit_code"),
                            "elapsed_ms": res.get("elapsed_ms"),
                        })
                        sess.reply(msg["id"], output=json.dumps({
                            "exit_code": res.get("exit_code"),
                            "stdout": _bound_text(res.get("stdout", "")),
                            "stderr": _bound_text(res.get("stderr", "")),
                            "output_truncated": bool(res.get("output_truncated")),
                        }))
                    elif kind == "settled":
                        err_msg = msg.get("error_message")
                        if err_msg:
                            if "context limit" in str(err_msg).lower():
                                finished[actor] = "context_limit"
                                return
                            raise RuntimeError(str(err_msg))
                        idle_streak = 0 if turn_had_novel else idle_streak + 1
                        turn_had_novel = False
                        if idle_streak > 6:
                            finished[actor] = "quiescent"
                            traces[actor].write({"s": s_now, "kind": "parked", "idle_streak": idle_streak})
                            return
                        if idle_streak >= 2:
                            await asyncio.sleep(min(20.0, float(2 ** (idle_streak - 1))))
                        if _active():
                            sess.prompt("Continue your research work, verify findings, or coordinate with peers if helpful.")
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
                # When cohort is shutting down, pi_pool.close_all() tears down all shards in parallel in <1s.
                if not stop_ev.is_set():
                    await asyncio.to_thread(sess.close)

    async def _run_chat_actor(actor: str) -> None:
        messages: list[dict[str, Any]] = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        tools = [{"type": "function", "function": BASH_TOOL}]
        seen_fps: set[str] = set()
        idle_streak = 0
        try:
            while _active():
                req: dict[str, Any] = {
                    "model": model_cfg["model_id"],
                    "messages": messages,
                    "tools": tools,
                    "stream": False,
                    "max_tokens": int(env_cfg.get("max_output_tokens", 16384)),
                }
                effort = env_cfg.get("thinking_level")
                if effort:
                    req["reasoning_effort"] = effort
                    req["reasoning"] = {"effort": effort, "summary": "auto"}
                try:
                    data = await gateway.chat_completion(req, actor=actor)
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
                    idle_streak += 1
                    if idle_streak > 6:
                        finished[actor] = "quiescent"
                        return
                    await asyncio.sleep(min(15.0, float(2 ** idle_streak)))
                    messages.append({"role": "user", "content": "Continue your research work, verify findings, or coordinate with peers if helpful."})
                    continue
                turn_novel = False
                for tc in tool_calls:
                    usage[actor]["tools"] += 1
                    try:
                        args = json.loads(tc["function"].get("arguments") or "{}")
                        cmd = args.get("command")
                    except Exception:
                        cmd = None
                    if not isinstance(cmd, str):
                        res = {"exit_code": 2, "stdout": "", "stderr": "Expected bash command string"}
                    else:
                        traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "tool_start", "call_id": tc["id"], "command": cmd})
                        res = await sandbox.exec_command(actor, cmd, timeout=cmd_timeout)
                    fp = _tool_fp(cmd, res)
                    if fp not in seen_fps:
                        seen_fps.add(fp)
                        turn_novel = True
                    traces[actor].write({"s": round(time.monotonic() - start_mono, 3), "kind": "tool_result", "call_id": tc["id"], "exit_code": res.get("exit_code")})
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps({
                            "exit_code": res.get("exit_code"),
                            "stdout": _bound_text(res.get("stdout", "")),
                            "stderr": _bound_text(res.get("stderr", "")),
                        }),
                    })
                idle_streak = 0 if turn_novel else idle_streak + 1
                if idle_streak > 6:
                    finished[actor] = "quiescent"
                    return
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            _record_actor_error(actor, exc)

    telem = asyncio.create_task(_telemetry_loop())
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
        # Close local gateway FIRST so any inflight Pi HTTP requests abort in <1ms instead of waiting 5s!
        await gateway.close()
        if pi_pool is not None:
            await asyncio.to_thread(pi_pool.close_all)
        for tr in traces.values():
            tr.close()

    # O(1)-RAM final export (<0.5s!) + guaranteed container cleanup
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
        "schema": "swarmorg-summary-v1",
        "complete": complete,
        "reason": stop_reason,
        "research_seconds": research_seconds,
        "startup_seconds": sandbox.startup_seconds,
        "usage": usage,
        "finished": finished,
        "gateway_stats": gateway.stats,
        "errors": errors,
        "project_files_total": export_meta.get("project_count", 0),
        "messages_total": export_meta.get("message_count", 0),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary
