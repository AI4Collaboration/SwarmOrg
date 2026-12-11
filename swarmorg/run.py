"""SwarmOrg cohort runner, multi-model matrix scheduler, lossless archiver, and CLI (`python3.12 -m swarmorg.run`)."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time
from typing import Any
from urllib.parse import urlparse

from swarmorg.analyze import analyze_cohort
from swarmorg.client import ChatClient, ContextLengthError, FatalProviderError
from swarmorg.comms import MessageBus, comms_tools
from swarmorg.sandbox import SwarmOrgSandbox
from swarmorg.tasks import ABLATION_TASKS, TASKS, build_cohort_inputs

REPO = Path(__file__).resolve().parents[1]
BASH_TOOL = {"name": "bash", "description": "Run a bash command inside your Linux workspace.", "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}
_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def _expand(obj: Any) -> Any:
    if isinstance(obj, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), obj)
    if isinstance(obj, list):
        return [_expand(x) for x in obj]
    return {k: _expand(v) for k, v in obj.items()} if isinstance(obj, dict) else obj


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    cfg = _expand(json.loads((Path(path) if path else REPO / "config.json").read_text()))
    if os.environ.get("OPENAI_BASE_URL"):
        cfg["api_base"] = os.environ["OPENAI_BASE_URL"].strip()
    if os.environ.get("SWARMORG_DOCKER_IMAGE"):
        cfg["sandbox"]["image"] = os.environ["SWARMORG_DOCKER_IMAGE"]
    return cfg


def resolve_api_key(key_file: Path | None = None, *, api_base: str = "") -> str:
    for cand in (key_file, os.environ.get("OPENAI_API_KEY_FILE"), os.environ.get("OPENROUTER_API_KEY_FILE")):
        if cand and (p := Path(cand).expanduser()).is_file() and (v := p.read_text().strip()):
            return v
    for env in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        if v := os.environ.get(env, "").strip():
            return v
    if api_base and (urlparse(api_base).hostname or "").lower() in _LOCAL_HOSTS:
        return "not-required"
    raise RuntimeError("Missing API key. Set OPENAI_API_KEY (or OPENROUTER_API_KEY) or --key-file (optional for localhost).")


def select_models(cfg: dict[str, Any], aliases: list[str] | None = None, *, oss_only: bool | None = None, custom_models: list[str] | None = None, model_map: dict[str, str] | None = None) -> list[dict[str, Any]]:
    if custom_models:
        out, seen = [], set()
        for mid in (m.strip() for m in custom_models if m.strip()):
            if mid in cfg["models"]:
                e = {"alias": mid, **cfg["models"][mid]}
                if model_map and mid in model_map: e["model_id"] = model_map[mid]
                out.append(e); seen.add(mid); continue
            base = re.sub(r"[^a-zA-Z0-9._-]+", "-", mid.rsplit("/", 1)[-1]).strip("-._").lower() or "model"
            al, i = base, 2
            while al in seen: al, i = f"{base}-{i}", i + 1
            seen.add(al)
            out.append({"alias": al, "model_id": mid, "free_oss": True, "tpm_limit": 0, "max_inflight": 128})
        return out
    enforce = cfg.get("oss_only", True) if oss_only is None else oss_only
    chosen = list(aliases) if aliases else list(cfg["default_models"])
    if bad := [n for n in chosen if n not in cfg["models"]]:
        raise ValueError(f"Unknown model alias(es): {bad}. Pass --model <served-id> for arbitrary models.")
    if enforce and (blocked := [n for n in chosen if not cfg["models"][n].get("free_oss")]):
        raise ValueError(f"Non-OSS models blocked under oss_only: {blocked}")
    return [{"alias": n, **cfg["models"][n], **({"model_id": model_map[n]} if model_map and n in model_map else {})} for n in chosen]


def build_suite_plan(*, suite: str, models: list[dict[str, Any]], tasks: list[str] | None, populations: list[int] | None, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    def _rows(tlist: list[str], plist: list[int], cmode: str, slbl: str) -> list[dict[str, Any]]:
        res = []
        for pop in plist:
            ec = "solo" if int(pop) == 1 else cmode
            tag = "" if ec in ("native", "solo") else f"|{ec}"
            for t in tlist:
                for m in models:
                    h = hashlib.sha256(f"{m['model_id']}|{t}|{pop}|{cfg['thinking_level']}|{cfg['max_turns_per_agent']}{tag}".encode()).hexdigest()[:12]
                    res.append({"suite": slbl, "comms_mode": ec, "alias": m["alias"], "model_cfg": m, "task": t, "population": int(pop), "cohort_id": f"{t}-n{pop}-{h}"})
        return res

    pops = list(populations) if populations is not None else list(cfg["populations"])
    tmain = list(tasks) if tasks else list(TASKS)
    tab = list(tasks) if tasks else list(ABLATION_TASKS)
    cm = cfg["comms"]["mode"]
    if suite == "main": return _rows(tmain, pops, cm, "main")
    if suite == "solo": return _rows(tmain, [1], "solo", "solo")
    ab_p = [p for p in pops if p >= 64] or [64, 128]
    if suite == "ablations": return _rows(tab, ab_p, "no_broadcast", "no_broadcast") + _rows(tab, ab_p, "blackboard_only", "blackboard_only")
    if suite == "all":
        return _rows(tmain, [1, *[p for p in pops if p != 1]], cm, "main") + _rows(tab, ab_p, "no_broadcast", "no_broadcast") + _rows(tab, ab_p, "blackboard_only", "blackboard_only")
    raise ValueError(f"Unknown suite: {suite}")


def _bound(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit//2]}\n...[truncated {len(text)-limit} chars]...\n{text[-(limit//2):]}"


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        while c := fh.read(1048576): h.update(c)
    return h.hexdigest()


def archive_cohort(src: Path, dest: Path, *, hash_workers: int = 16, remove_source: bool = True) -> dict[str, Any]:
    src, dest = src.resolve(), dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    arc, man = dest / f"{src.name}.tar.gz", dest / f"{src.name}.archive.json"
    if arc.exists() and man.exists():
        return json.loads(man.read_text())
    files = sorted(p for p in src.rglob("*") if p.is_file() and not p.is_symlink())
    with ThreadPoolExecutor(max_workers=max(1, min(hash_workers, len(files) or 1))) as pool:
        inv = {p.relative_to(src).as_posix(): d for p, d in zip(files, pool.map(_sha256, files))}
    tmp = dest / f".{src.name}.tar.gz.partial"
    if comp := (shutil.which("pigz") or shutil.which("gzip")):
        subprocess.run(["tar", "-C", str(src), "-I", f"{comp} -1", "-cf", str(tmp), "."], check=True)
    else:
        with tarfile.open(tmp, "w:gz", compresslevel=1) as tf:
            for p in files: tf.add(p, arcname=p.relative_to(src).as_posix())
    sha = _sha256(tmp)
    tmp.replace(arc)
    manifest = {"schema": "swarmorg-archive-v1", "archive": arc.name, "archive_bytes": arc.stat().st_size, "archive_sha256": sha, "files": inv}
    man.write_text(json.dumps(manifest, indent=2) + "\n")
    if remove_source:
        shutil.rmtree(src, ignore_errors=True)
    return manifest


async def run_cohort(*, task_id: str, population: int, model_cfg: dict[str, Any], cfg: dict[str, Any], api_key: str, out_dir: Path, client: ChatClient | None = None) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ccfg = cfg["comms"]
    mode = "solo" if population == 1 else str(ccfg.get("mode", "native"))
    inputs = build_cohort_inputs(task_id, population, comms_mode=mode)
    allow_bc = mode not in ("no_broadcast", "blackboard_only", "solo") and bool(ccfg.get("allow_broadcast", True))
    allow_ch = mode not in ("blackboard_only", "solo") and bool(ccfg.get("allow_channels", True))
    bus = MessageBus(inputs["actors"], allow_broadcast=allow_bc, allow_channels=allow_ch, max_read_chars=int(ccfg.get("max_read_chars", 24000))) if mode not in ("blackboard_only", "solo") else None
    tools = [{"type": "function", "function": t} for t in ([BASH_TOOL] + (comms_tools(allow_broadcast=allow_bc, allow_channels=allow_ch) if bus else []))]

    own_client = client is None
    if client is None:
        client = ChatClient(api_base=cfg["api_base"], api_key=api_key, model_id=model_cfg["model_id"], tpm_limit=int(model_cfg.get("tpm_limit", 0)), max_inflight=int(model_cfg.get("max_inflight", 128)), max_retries=int(cfg.get("max_retries", 20)), request_timeout=float(cfg.get("request_timeout_seconds", 300)), max_run_cost_usd=float(cfg.get("max_run_cost_usd", 0)))

    sandbox = SwarmOrgSandbox(inputs, cfg)
    sb_info = await asyncio.to_thread(sandbox.start)
    (out_dir / "registration.json").write_text(json.dumps({"schema": "swarmorg-v2", "task": task_id, "domain": inputs["domain"], "population": population, "comms": {"mode": mode, "allow_broadcast": allow_bc, "allow_channels": allow_ch}, "model_alias": model_cfg["alias"], "model": model_cfg["model_id"], "thinking_level": cfg.get("thinking_level", "medium"), "cohort_seconds": cfg["cohort_seconds"], "max_turns_per_agent": cfg["max_turns_per_agent"], "sandbox": sb_info, "opening_sha256": inputs["opening_sha256"], "initial_project_sha256": inputs["initial_project_sha256"], "started_unix": time.time()}, indent=2) + "\n")

    t0, horizon = time.monotonic(), float(cfg["cohort_seconds"])
    max_turns, cmd_to, max_chars = int(cfg["max_turns_per_agent"]), float(cfg["command_timeout_seconds"]), int(cfg["max_tool_output_chars"])
    stop_ev, stop_reason = asyncio.Event(), "all_finished"
    usage = {a: {"responses": 0, "tools": 0, "tokens": 0} for a in inputs["actors"]}
    finished, errors = {}, {}
    tr_dir = out_dir / "transcripts"
    tr_dir.mkdir(exist_ok=True)
    effort = None if str(cfg.get("thinking_level") or "").lower() in ("", "none", "off") else cfg["thinking_level"]

    def _active() -> bool:
        if time.monotonic() - t0 >= horizon:
            stop_ev.set(); return False
        return not stop_ev.is_set()

    async def _dispatch(actor: str, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        if name == "bash":
            cmd = args.get("command")
            res = await sandbox.exec_command(actor, cmd, timeout=cmd_to) if isinstance(cmd, str) else {"ok": True, "exit_code": 2, "stdout": "", "stderr": "Expected bash `command` string"}
            pay = {"exit_code": res.get("exit_code", -1), "stdout": _bound(res.get("stdout", ""), max_chars), "stderr": _bound(res.get("stderr", "") or str(res.get("error") or ""), max_chars), "output_truncated": bool(res.get("output_truncated"))}
            if bus and ccfg.get("unread_badge", True) and (b := bus.unread_badge(actor)):
                pay["notifications"] = b
            return res, json.dumps(pay, ensure_ascii=False)
        if bus and name == "send_message":
            res = bus.send_message(actor, args.get("to"), args.get("body"), args.get("subject"))
            return res, json.dumps(res, ensure_ascii=False)
        if bus and name == "read_messages":
            res = bus.read_messages(actor, unread_only=bool(args.get("unread_only", True)), scope=str(args.get("scope", "all")), limit=int(args.get("limit") or 30), after_seq=args.get("after_seq"))
            return res, json.dumps(res, ensure_ascii=False)
        if bus and name == "list_channels":
            res = bus.list_channels(actor)
            return res, json.dumps(res, ensure_ascii=False)
        err = {"ok": False, "error": f"Unknown tool: {name}"}
        return err, json.dumps(err)

    async def _run_actor(actor: str) -> None:
        nonlocal stop_reason
        msgs: list[dict[str, Any]] = [{"role": "user", "content": p} for p in inputs["prompts"][actor]]
        seen, idle, recs = set(), 0, 0
        try:
            while _active():
                if max_turns and usage[actor]["responses"] >= max_turns:
                    finished[actor] = "turn_limit"; return
                try:
                    req: dict[str, Any] = {"model": model_cfg["model_id"], "messages": msgs, "tools": tools, "stream": False, "max_tokens": int(cfg["max_output_tokens"])}
                    if effort:
                        req["reasoning_effort"] = effort; req["reasoning"] = {"effort": effort, "summary": "auto"}
                    try:
                        data = await client.chat_completion(req)
                    except ContextLengthError:
                        finished[actor] = "context_limit"; return
                    if not _active(): break
                    amsg = data["choices"][0]["message"]
                    usage[actor]["responses"] += 1
                    usage[actor]["tokens"] += int((data.get("usage") or {}).get("total_tokens") or 0)
                    msgs.append(amsg)
                    tcs = amsg.get("tool_calls") or []
                    if not tcs:
                        if max_turns and usage[actor]["responses"] >= max_turns:
                            finished[actor] = "turn_limit"; return
                        idle += 1
                        if idle > 6:
                            finished[actor] = "quiescent"; return
                        await asyncio.sleep(min(15.0, float(2 ** idle)))
                        msgs.append({"role": "user", "content": "Continue your work on the task in /workspace/task.md."})
                        continue
                    async def _one(tc: dict[str, Any]):
                        usage[actor]["tools"] += 1
                        try: pa = json.loads(tc["function"].get("arguments") or "{}")
                        except Exception: pa = {}
                        r, s = await _dispatch(actor, tc["function"]["name"], pa if isinstance(pa, dict) else {})
                        return tc["id"], tc["function"]["name"], pa, r, s
                    results = await asyncio.gather(*[_one(tc) for tc in tcs]) if len(tcs) > 1 else [await _one(tcs[0])]
                    novel = False
                    for cid, tn, pa, r, s in results:
                        msgs.append({"role": "tool", "tool_call_id": cid, "content": s})
                        fp = hashlib.sha256(json.dumps([tn, pa, r.get("exit_code"), r.get("returned"), r.get("id")], sort_keys=True, default=str).encode()).hexdigest()
                        if fp not in seen: seen.add(fp); novel = True
                    idle = 0 if novel else idle + 1
                    if idle > 6:
                        finished[actor] = "quiescent"; return
                    if max_turns and usage[actor]["responses"] >= max_turns:
                        finished[actor] = "turn_limit"; return
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    if not isinstance(exc, FatalProviderError) and recs < int(cfg.get("max_actor_recoveries", 3)) and _active():
                        recs += 1; await asyncio.sleep(2.0 * recs); continue
                    errors[actor] = f"{type(exc).__name__}: {exc}"
                    if not stop_ev.is_set():
                        stop_reason = "provider_rejected" if isinstance(exc, FatalProviderError) else "participant_error"
                        stop_ev.set()
                    return
        finally:
            try:
                with gzip.open(tr_dir / f"{actor}.json.gz", "wt", compresslevel=1, encoding="utf-8") as gz:
                    json.dump(msgs, gz, ensure_ascii=False, separators=(",", ":"))
            except OSError: pass
            if not stop_ev.is_set():
                await sandbox.kill_actor(actor)

    try:
        tasks = [asyncio.create_task(_run_actor(a)) for a in inputs["actors"]]
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        stop_ev.set()
        final_meta = {}
        try:
            final_meta = await asyncio.to_thread(sandbox.export_final, out_dir)
        except Exception as exc:
            errors["export_final"] = str(exc)
        if bus:
            with gzip.open(out_dir / "comms.json.gz", "wt", compresslevel=1, encoding="utf-8") as gz:
                json.dump(bus.export(), gz, ensure_ascii=False, separators=(",", ":"))
        await asyncio.to_thread(sandbox.close)
        if own_client:
            await client.close()

    reason = "time_limit" if (time.monotonic() - t0 >= horizon and stop_reason == "all_finished") else stop_reason
    summary = {"complete": not errors and reason in ("all_finished", "time_limit"), "reason": reason, "elapsed_seconds": round(time.monotonic() - t0, 2), "population": population, "usage": usage, "finished": finished, "errors": errors, "messages": bus.total_messages if bus else 0, "final": final_meta}
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


async def execute_matrix(*, rows: list[dict[str, Any]], cfg: dict[str, Any], api_key: str, out_root: Path) -> dict[str, Any]:
    out_root = out_root.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    sched, arch = cfg["scheduler"], cfg["archiving"]
    scratch = Path(arch["scratch_dir"]).expanduser().resolve() if arch.get("scratch_dir") else None
    if scratch: scratch.mkdir(parents=True, exist_ok=True)

    clients: dict[str, ChatClient] = {}
    for r in rows:
        if r["alias"] not in clients:
            mc = r["model_cfg"]
            clients[r["alias"]] = ChatClient(api_base=cfg["api_base"], api_key=api_key, model_id=mc["model_id"], tpm_limit=int(mc.get("tpm_limit", 0)), max_inflight=int(mc.get("max_inflight", 128)), max_retries=int(cfg.get("max_retries", 20)), request_timeout=float(cfg.get("request_timeout_seconds", 300)), max_run_cost_usd=float(cfg.get("max_run_cost_usd", 0)))

    cond, active_all, active_m, cohorts_m, results = asyncio.Condition(), 0, {}, {}, []

    def _next_attempt(parent: Path, cid: str) -> tuple[int, Path]:
        n = 1
        while (cand := parent / (cid if n == 1 else f"{cid}-attempt-{n:02d}")).exists():
            n += 1
        return n, cand

    async def _run_row(r: dict[str, Any]) -> dict[str, Any]:
        nonlocal active_all
        al, pop, cid, sl = r["alias"], r["population"], r["cohort_id"], r["suite"]
        fdir = (out_root if sl in ("main", "solo") else out_root / "ablations" / sl) / al / f"n{pop}"
        fdir.mkdir(parents=True, exist_ok=True)
        if (fdir / f"{cid}.tar.gz").is_file() and (fdir / f"{cid}.archive.json").is_file():
            return {"cohort_id": cid, "status": "skipped_archived"}
        async with cond:
            while (active_all > 0 and active_all + pop > sched["max_concurrent_agents"]) or (active_m.get(al, 0) > 0 and active_m.get(al, 0) + pop > sched["max_agents_per_model"]) or cohorts_m.get(al, 0) >= sched["cohort_concurrency"]:
                await cond.wait()
            active_all += pop; active_m[al] = active_m.get(al, 0) + pop; cohorts_m[al] = cohorts_m.get(al, 0) + 1
        try:
            rcfg = {**cfg, "comms": {**cfg["comms"], "mode": r["comms_mode"]}}
            wpar = ((scratch / sl / al / f"n{pop}") if sl not in ("main", "solo") else (scratch / al / f"n{pop}")) if scratch else fdir
            wpar.mkdir(parents=True, exist_ok=True)
            last = {}
            for ti in range(1, int(cfg.get("max_attempts", 5)) + 1):
                an, rdir = _next_attempt(wpar, cid)
                print(f"[{time.strftime('%H:%M:%S')}] START {al} {r['task']} N={pop} (attempt {an})", flush=True)
                try:
                    last = await run_cohort(task_id=r["task"], population=pop, model_cfg=r["model_cfg"], cfg=rcfg, api_key=api_key, out_dir=rdir, client=clients[al])
                except Exception as exc:
                    last = {"complete": False, "reason": "runner_exception", "errors": {"runner": str(exc)}}
                if last.get("complete"):
                    if arch.get("enabled", True):
                        tdir = wpar / cid
                        if rdir != tdir and not tdir.exists(): rdir.rename(tdir)
                        else: tdir = rdir
                        man = await asyncio.to_thread(archive_cohort, tdir, fdir, hash_workers=int(arch.get("hash_workers", 16)), remove_source=bool(arch.get("remove_source", True)))
                        print(f"[{time.strftime('%H:%M:%S')}] DONE  {al} {r['task']} N={pop} ({man['archive_bytes']/1e6:.1f} MB)", flush=True)
                        return {"cohort_id": cid, "status": "archived", "archive_mb": round(man["archive_bytes"] / 1e6, 2)}
                    return {"cohort_id": cid, "status": "complete"}
                if last.get("reason") == "provider_rejected":
                    break
                if ti < int(cfg.get("max_attempts", 5)):
                    await asyncio.sleep(min(60.0, 15.0 * ti))
            return {"cohort_id": cid, "status": "incomplete", "summary": last}
        finally:
            async with cond:
                active_all -= pop; active_m[al] = max(0, active_m.get(al, 0) - pop); cohorts_m[al] = max(0, cohorts_m.get(al, 0) - 1); cond.notify_all()

    try:
        for fut in asyncio.as_completed([asyncio.create_task(_run_row(r)) for r in rows]):
            results.append(await fut)
            (out_root / "index.json").write_text(json.dumps({"total": len(rows), "completed": len(results), "runs": results}, indent=2) + "\n")
    finally:
        await asyncio.gather(*(c.close() for c in clients.values()), return_exceptions=True)
    return {"total": len(rows), "runs": results}


def main() -> int:
    ap = argparse.ArgumentParser(description="Run SwarmOrg agent swarm sweeps against any OpenAI-compatible API.")
    ap.add_argument("--config", type=Path, default=None, help="Config JSON path (default: config.json)")
    ap.add_argument("--base-url", default=None, help="Any OpenAI-compatible API base URL")
    ap.add_argument("--model", nargs="+", default=None, help="Arbitrary served model ID(s) (also reads OPENAI_MODEL)")
    ap.add_argument("--models", nargs="+", default=None, help="Catalog model aliases from config.json")
    ap.add_argument("--model-map", type=Path, default=None, help="JSON mapping catalog aliases to served model IDs")
    ap.add_argument("--suite", choices=("main", "solo", "ablations", "all"), default="main")
    ap.add_argument("--tasks", nargs="+", choices=TASKS, default=None)
    ap.add_argument("--populations", nargs="+", type=int, default=None)
    ap.add_argument("--max-turns", type=int, default=None)
    ap.add_argument("--cohort-seconds", type=int, default=None)
    ap.add_argument("--thinking-level", choices=("none", "low", "medium", "high"), default=None)
    ap.add_argument("--comms-mode", choices=("native", "no_broadcast", "blackboard_only"), default=None)
    ap.add_argument("--max-run-cost-usd", type=float, default=None)
    ap.add_argument("--allow-paid", action="store_true")
    ap.add_argument("--key-file", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=Path("../swarmorg-runs"))
    ap.add_argument("--no-analyze", action="store_true")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.base_url: cfg["api_base"] = args.base_url.strip()
    if args.max_turns is not None: cfg["max_turns_per_agent"] = args.max_turns
    if args.cohort_seconds is not None: cfg["cohort_seconds"] = args.cohort_seconds
    if args.thinking_level is not None: cfg["thinking_level"] = args.thinking_level
    if args.comms_mode is not None: cfg["comms"]["mode"] = args.comms_mode
    if args.max_run_cost_usd is not None: cfg["max_run_cost_usd"] = args.max_run_cost_usd

    mmap = json.loads(args.model_map.expanduser().read_text()) if args.model_map else None
    custom = args.model or ([x.strip() for x in os.environ.get("OPENAI_MODEL", "").split(",") if x.strip()] if not args.models else None)
    models = select_models(cfg, args.models, oss_only=False if (args.allow_paid or custom) else cfg.get("oss_only", True), custom_models=custom, model_map=mmap)
    rows = build_suite_plan(suite=args.suite, models=models, tasks=args.tasks, populations=args.populations, cfg=cfg)

    if not args.execute:
        print(json.dumps({"api_base": cfg["api_base"], "suite": args.suite, "total_cohorts": len(rows), "models": [{"alias": m["alias"], "model_id": m["model_id"]} for m in models], "rows": [{k: v for k, v in r.items() if k != "model_cfg"} for r in rows]}, indent=2))
        return 0

    out = args.out.expanduser().resolve()
    if out.is_relative_to(REPO):
        raise SystemExit("--out must be outside the repository")
    api_key = resolve_api_key(args.key_file, api_base=cfg["api_base"])
    res = asyncio.run(execute_matrix(rows=rows, cfg=cfg, api_key=api_key, out_root=out))
    bad = sum(1 for r in res["runs"] if r.get("status") not in ("archived", "complete", "skipped_archived"))
    print(f"Completed {len(res['runs'])}/{res['total']} cohorts ({bad} incomplete)", flush=True)
    if not args.no_analyze:
        arcs = sorted(p for p in out.rglob("*.tar.gz") if p.name != "project.tar.gz" and p.with_name(p.name[:-7] + ".archive.json").is_file())
        if arcs:
            (out / "analysis.json").write_text(json.dumps([analyze_cohort(p, include_scores=True) for p in arcs], indent=2) + "\n")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
