"""Collect the registered best-of-K controls as K isolated native solo sessions."""
import argparse
import asyncio
from functools import cache
import json
import os
from pathlib import Path
import time

from swarmorg import axonhub_agent as gateway, cohort, environment, prompt_cache, research, run, settings
from swarmorg import portfolio_pilot as pilot
from swarmorg.identity import response_ids
from swarmorg.pilot_scheduler import TeamQueue


def build(batch, templates=None):
    """Copy the original solo inputs. Slot IDs are replicate labels, never model seeds."""
    base, originals = templates or research.build(settings.load_config()["independent_search"]["owner"])
    cfg = next(iter(originals.values()))
    spec = cfg["independent_search"]
    if base["owner"] != spec["owner"]:
        raise ValueError(f"Independent controls are assigned to {spec['owner']} only")
    job = spec["batches"][batch]
    model, task, width = job["model"], job["task"], job["width"]
    route, = [name for name, aliases in spec["routes"].items() if model in aliases]
    supplement = cfg["supplements"]["rishit-1214"]
    deployments = {**gateway.DEFAULT_MODELS, **spec["historical_models"],
                   supplement["alias"]: supplement["model_id"]}
    sample = next(c for c in base["cells"] if c["tasks"] == [task] and c["population"] == 1)
    template = originals[sample["id"]]
    cells, configs = [], {}
    hash_source = cache(run.file_sha256)
    for i in range(width):
        cid = f"ind-{batch}-r{i + 1:02d}"
        tag = dict(template["size_cell"], id=cid, phase="independent", model=model)
        configs[cid] = dict(template, size_cell=tag)
        cells.append({**sample, **tag, "matrix_sha256": run._matrix_digest(configs[cid], hash_source=hash_source),
                      "offset_seconds": base["stagger_seconds"] * i / (width - 1)})

    def reference(n):
        return research._tag(model, sample["seed"], sample["bundle"], task, n, False)["id"]

    return dict(base, owner=f"{spec['owner']}-independent", phase="independent", batch=batch, stage=job["stage"],
                reference_swarm=reference(width), reference_solo=reference(1), route=route,
                deployment=deployments[model], image_id=supplement["image_id"],
                panel=job["stage"] == 2 or batch == spec["panel_reuses"], models=[model], tasks=[task],
                populations=[1], population_roles={"1": "single-agent baseline"}, peak_members=width,
                max_member_responses=width * base["turns"], cells=cells), configs


def _check_gateway(plan, profile, image):
    if image != plan["image_id"]:
        raise ValueError("Restore Rishit's saved research image before collecting controls")
    expected = dict(deployment=plan["deployment"], thinking_level="high", requested_tier=None,
                    prompt_cache="openrouter", max_output_tokens=65536, http_attempts=10,
                    request_timeout_seconds=600, protocol="chat/completions")
    for field, value in expected.items():
        if profile.get(field) != value:
            raise ValueError(f"{plan['batch']} requires {field}={value}")


def _preflight(plan, pending, queue, mod, image):
    model, = plan["models"]
    if mod is not gateway or prompt_cache.is_openrouter(mod._gateway()) != (plan["route"] == "openrouter"):
        raise ValueError(f"Restore the {plan['route']} gateway for {model}")
    _check_gateway(plan, mod.pilot_profile(model), image)
    if queue.forecast()["peak_teams"] != len(pending):
        required = sum(queue.cost[c["id"]] for c in pending)
        raise ValueError(f"Need {required} MiB in the sandbox pool for {len(pending)} concurrent solos")
    if mod.client_limit(len(pending)) < len(pending):
        raise ValueError("Raise SWARMORG_CLIENT_MAX_INFLIGHT to the batch width")


class _Staggered(environment._Adapter):
    def __init__(self, make_agent, due):
        super().__init__(make_agent)
        self.due = due

    async def chat_completion(self, request):
        if self.due is not None:
            await asyncio.sleep(max(0, self.due - time.monotonic()))
            self.due = None
        return await super().chat_completion(request)


class Batch:
    """Prepare each private sandbox before starting the common clock. Never wait twice on retry."""
    def __init__(self, plan, pending, queue, mod, image):
        _preflight(plan, pending, queue, mod, image)
        self.offsets = {c["id"]: c["offset_seconds"] for c in pending}
        self.barrier = asyncio.Barrier(len(pending))
        self.start = None

    def guard(self, collect):
        async def guarded(cell):
            try:
                return await collect(cell)
            except BaseException:
                await self.barrier.abort()
                raise
        return guarded

    async def __call__(self, make_agent, cfg, n, folder, *, sandbox_budget):
        inputs, tools = research.inputs_for(cfg, n), run.cohort_tools(cfg)
        model, = settings.select_models(cfg)
        sb = await asyncio.to_thread(run.SwarmOrgSandbox, inputs, cfg, budget_mb=sandbox_budget)
        try:
            info = await run.finish_io(asyncio.to_thread(sb.start))
            reg = run._registration(inputs, cfg, model, info, tools, 1)
            sb.exec_command = run._limit_response_bash(sb.exec_command, reg["response_bash_seconds"])
            offset = self.offsets.pop(folder.name, None)
            if offset is None:
                # A new attempt cannot claim the original group's wall clock.
                start_ns, epoch, offset = time.monotonic_ns(), time.time(), 0
            else:
                await self.barrier.wait()
                if self.start is None:
                    self.start = time.monotonic_ns(), time.time()
                start_ns, epoch = self.start
            reg["started_unix"] = epoch
            reg["pilot_limits"]["offset_seconds"] = offset
            client = _Staggered(make_agent, start_ns / 1e9 + offset)
            folder.mkdir()
            with (folder / run.JOURNAL).open("xb") as journal, (folder / run.TIMELINE).open("xb") as stream:
                timeline = run.Timeline(stream)
                timeline.start_ns = start_ns
                await cohort.run_agents(inputs, reg, tools, sb, client, folder, journal, timeline)
        finally:
            await asyncio.to_thread(sb.close)


def audit(plan, root, state):
    starts, missing_usage = set(), []
    offsets = {cell["id"]: cell["offset_seconds"] for cell in plan["cells"]}
    matched_offsets = True
    for cid in state["complete"]:
        reg = pilot._read(root / cid / "registration.json")
        _check_gateway(plan, reg["pilot_limits"]["gateway"], reg["sandbox"]["image_id"])
        summary = pilot._read(root / cid / "summary.json")
        usage = summary["usage"]["Research01"]
        served = summary.get("adapter_models", {})
        if (not set(served).issubset(response_ids(plan["deployment"]))
                or sum(served.values()) != usage["responses"]):
            raise ValueError(f"Unexpected or missing response model in {cid}")
        if any(usage.get(k) != usage["responses"] for k in ("prompt_reports", "completion_reports")):
            missing_usage.append(cid)
        matched_offsets &= reg["pilot_limits"]["offset_seconds"] == offsets[cid]
        starts.add(reg["started_unix"])
    synchronized = state["ready"] and matched_offsets and len(starts) == 1 and not pilot._prior_attempts(root)
    return dict(batch=plan["batch"], complete=len(state["complete"]), expected=len(plan["cells"]),
                ready=state["ready"], synchronized=synchronized, review=state["review"], missing_usage=missing_usage,
                pending=state["pending"], incomplete=state["incomplete"])


async def _collect(plan, configs, root):
    width = plan["peak_members"]
    return await pilot._collect(gateway.__name__, root, plan, configs, max_inflight=width, rpm=0,
                                model_limit=[], parallel=width, memory_gib=None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--stage", type=int, choices=(1, 2), required=True)
    parser.add_argument("--route", choices=("original", "openrouter"))
    parser.add_argument("--model", help="narrow the selected route to one registered alias")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--check", type=Path)
    parser.add_argument("--formal", action="store_true")
    parser.add_argument("--populations", type=int, choices=(1,), help="the only registered population is 1")
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--seal", type=Path)
    args = parser.parse_args(argv)
    if args.execute != args.allow_paid or args.execute != bool(args.out):
        parser.error("Paid collection requires --execute, --allow-paid and --out together")
    if args.execute and not (args.formal and args.populations == 1):
        parser.error("Explicitly select --formal --populations 1 for these solo runs")
    if (args.execute or args.preflight) and not args.route:
        parser.error("Select one --route and restore its original gateway")
    if args.seal and not args.check:
        parser.error("--seal requires --check")

    spec = settings.load_config()["independent_search"]
    templates = research.build(spec["owner"])
    batches = [build(key, templates) for key, job in spec["batches"].items()
               if job["stage"] == args.stage and (args.model is None or args.model == job["model"])
               and (not args.route or job["model"] in spec["routes"][args.route])]
    if not batches:
        parser.error("No registered batches match the selection")
    total = sum(len(p["cells"]) for p, _ in batches)
    print(f"{spec['owner']} | Stage {args.stage} | {len(batches)} batches | {total} new solos", flush=True)
    for plan, _ in batches:
        print(plan["batch"], plan["route"], plan["models"][0], plan["deployment"], plan["tasks"][0],
              f'{plan["peak_members"]} × N=1', flush=True)
    if args.execute or args.preflight:
        os.environ.setdefault("SWARMORG_MODEL_MAP", json.dumps({p["models"][0]: p["deployment"] for p, _ in batches}))
        os.environ.setdefault("SWARMORG_PROMPT_CACHE", "openrouter")
        image = run.SwarmOrgSandbox.resolve_image(next(iter(batches[0][1].values())))
        for plan, configs in batches:
            queue = TeamQueue(plan["cells"], configs, parallel=plan["peak_members"])
            _preflight(plan, plan["cells"], queue, gateway, image)
        if args.preflight:
            print("Host capacity and route settings checked. No model request sent.")
            return 0
        settings.resolve_api_key(api_base=gateway._gateway())
    if not (args.check or args.execute):
        return 0

    output = pilot._root(args.check or args.out)
    completed = synced = 0
    for plan, configs in batches:
        root = pilot._root(output / plan["batch"])
        state = (pilot.check(plan, root) if args.check else asyncio.run(_collect(plan, configs, root)))
        report = audit(plan, root, state)
        if args.seal and state["complete"]:
            pilot.seal_completed(root, args.seal, state["complete"])
        print(json.dumps(report), flush=True)
        completed += report["complete"]
        synced += int(report["synchronized"])
    print(json.dumps(dict(complete=completed, expected=total, ready=completed == total,
                          synchronized_batches=synced, batches=len(batches))))
    return int(completed != total)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
