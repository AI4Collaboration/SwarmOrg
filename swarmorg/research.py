"""One mathematical problem per team. Preview by default."""
from itertools import product
import os
import random

from swarmorg import evidence, portfolio, run, settings
from swarmorg.comms import MINIMAL_INFO
from swarmorg.continuous import CATALOG as OBJECTIVES
from swarmorg.research_scoring import workspace_checker
from swarmorg.tasks import member_prompts

SCHEMA = "swarmorg-research-v1"
TASK_SETS = ("main", "additional")


def inputs_for(cfg, n):
    task = cfg["research_task"]
    spec = OBJECTIVES[task]
    cell = cfg["size_cell"]
    solo = n == 1
    mode = "solo" if solo else "native"
    if (cell["tasks"] != [task] or cell["population"] != n or "portfolio_tasks" in cfg
            or cfg["comms"]["mode"] != mode or cfg["interaction_arm"] != ("solo" if solo else "interactive")):
        raise ValueError("Expected one registered problem and the matching population")
    actors = [f"Research{i:02d}" for i in range(1, n + 1)]
    remote = None if solo else portfolio.REPOSITORY
    files = {"/workspace/task.md": spec.task, "/workspace/check.py": workspace_checker(task)}
    resources = "Your /workspace is private."
    if not solo:
        files["/workspace/.gitconfig"] = f"[safe]\n\tdirectory = {remote}\n[core]\n\thooksPath = /dev/null\n"
        resources += (f" Share files and tools in {portfolio.PROJECT}.\n"
                      f"Participants are {actors[0]} through {actors[-1]}. {MINIMAL_INFO}")
    timing = (f"You have up to {cfg['max_turns_per_agent']} turns. The deadline is "
              f"{cfg['cohort_seconds']} seconds from the start. A final answer ends your participation.")
    access = "Use bash to discover local tools or build and run your own. The workspace is offline."
    files["/workspace/environment.txt"] = (
        f"{resources}\n{access}\n"
        + (f"Shared Git remote {remote} supports git clone --no-local.\n" if remote else "")
        + f"{timing}\nEach shell is fresh. Files persist. Child processes end with the command.\n"
        f"Bash calls run in order, up to {cfg['command_timeout_seconds']}s per command "
        f"and {cfg['response_bash_seconds']}s combined per turn.\n"
        f"Redirect long output to files. Each output stream shows up to {cfg['max_tool_output_chars']} characters.\n"
        "Use python3 /workspace/check.py [path] for private feedback. The host checks candidate.json independently.\n"
    )
    subject = "Your" if solo else "Your team's"
    common = (f"{spec.title}. {spec.direction.capitalize()} the {spec.metric.replace('_', ' ')}.\n"
              f"Read /workspace/task.md. Save results in /workspace/candidate.json. "
              f"Run python3 /workspace/check.py to check your file privately. "
              f"{subject} best verified result by the deadline counts. Save an early valid construction and improve it.\n"
              f"{timing}\n{resources}\n{access} See /workspace/environment.txt.")
    objective = spec.metadata()
    opening = dict(startup=files, repository=remote, objective=objective, comms_mode=mode)
    return dict(task_id=task, domain=spec.domain, objective=objective, population=n,
                stagger_seconds=cfg["research"]["stagger_seconds"], actors=actors, comms_mode=mode,
                startup={a: files.copy() for a in actors}, prompts=member_prompts(actors, common),
                project_artifacts={}, initial_project_sha256={}, repository=remote,
                opening_sha256=evidence.json_digest(opening))


def _tag(model, seed, b, task, n, terra_fast, scale_pilot=False, screen=False):
    arm = "solo" if n == 1 else "interactive"
    prefix = "scale-oai" if scale_pilot else ("research-fast" if terra_fast else "research")
    if screen:
        prefix = "screen"
    return dict(id=f"{prefix}-s{seed}-{task}-{model}-n{n}-{arm}", phase="research", model=model,
                seed=seed, bundle=b, population=n, arm=arm, tasks=[task], graders=0)


def _design(study, owner, terra_fast, scale, screen, tie_break, astra_round, task_set):
    if task_set is not None and (task_set not in TASK_SETS or scale or screen is not None or terra_fast):
        raise ValueError("Task sets apply only to the ten-problem study")
    if astra_round is not None and (astra_round not in ("primary", "repeat") or not screen or tie_break):
        raise ValueError("Astra rounds require a screen without a Sol tie-break")
    if screen is not None:
        design = study["screen_pilot"]
        if (owner != "ayush" or scale or terra_fast or not screen or len(screen) != len(set(screen))
                or not set(screen) <= set(design["tasks"]) & OBJECTIVES.keys()):
            raise ValueError("Choose distinct registered screening tasks with --owner ayush")
        if astra_round:
            seed = study["seed"] if astra_round == "primary" else design["astra_repeat_seed"]
            return dict(design, tasks=list(screen), models=["astra"], seed=seed)
        return dict(design, tasks=list(screen), models=design["tie_break"] if tie_break else design["models"])
    if tie_break:
        raise ValueError("--tie-break requires --screen-pilot")
    if scale:
        if owner != "ayush" or terra_fast:
            raise ValueError("Use --scale-pilot only with --owner ayush and without --terra-fast")
        return study["scale_pilot"]
    if terra_fast and owner != "ayush":
        raise ValueError("Terra belongs to Ayush")
    tasks = study["tasks"]
    if task_set:
        main = set(study["main_tasks"])
        tasks = [t for t in tasks if (t in main) == (task_set == "main")]
    return dict(study, tasks=tasks, models=["terra"] if terra_fast else study["owners"][owner])


def _bundles(study, design, task_set):
    # Preserve the full matrix's task indices, launch rotations and cell hashes across both subsets.
    tasks = study["tasks"] if task_set else design["tasks"]
    return {i: t for i, t in enumerate(tasks, 1) if t in design["tasks"]}


def check_matrix(plan):
    study = settings.load_config()["research"]
    scale = plan.get("scale_pilot", False)
    screen = plan.get("screen_pilot", False)
    task_set = plan.get("task_set")
    design = _design(study, plan["owner"], plan["terra_fast"], scale,
                     plan["tasks"] if screen else None, plan.get("tie_break", False),
                     plan.get("astra_round"), task_set)
    models = design["models"]
    if (plan["schema"] != SCHEMA or plan["phase"] != "research" or plan["stagger_seconds"] != study["stagger_seconds"]
            or plan["models"] != models or plan["seeds"] != [design.get("seed", study["seed"])]
            or (plan["terra_fast"] and plan["owner"] != "ayush")
            or plan["tasks"] != design["tasks"]
            or plan["populations"] != design["populations"]
            or any(plan.get(k) != study[k] for k in ("command_timeout_seconds", "response_bash_seconds"))
            or plan["turns"] != design.get("turns", 50) or plan["seconds"] != design.get("seconds", 7200)
            or plan["thinking_level"] != "high"):
        raise ValueError("Changed research design")
    bundles = _bundles(study, design, task_set)
    expected = set(product(plan["models"], bundles, plan["populations"]))
    openings = {}
    for cell in plan["cells"]:
        model, b, n = key = cell["model"], cell["bundle"], cell["population"]
        if key not in expected:
            raise ValueError("Unexpected or duplicate research run")
        expected.remove(key)
        task = bundles[b]
        tag = _tag(model, plan["seeds"][0], b, task, n, plan["terra_fast"], scale, screen)
        if any(cell[k] != v for k, v in tag.items()):
            raise ValueError("Expected one registered problem per team")
        objective = evidence.json_digest(OBJECTIVES[task].metadata())
        opening = tuple(cell[k] for k in ("opening_sha256", "prompt_sha256", "tools_sha256"))
        if (objective != cell["objective_sha256"] or objective != cell["shared_objective_sha256"]
                or openings.setdefault((task, n), opening) != opening):
            raise ValueError("Unmatched research inputs")
    if expected:
        raise ValueError("Missing research runs")


def build(owner, *, terra_fast=False, scale_pilot=False, screen_pilot=None, tie_break=False,
          astra_round=None, task_set=None):
    cfg = settings.load_config(for_portfolio=True)
    study = cfg["research"]
    design = _design(study, owner, terra_fast, scale_pilot, screen_pilot, tie_break, astra_round, task_set)
    models, tasks, sizes, seed = design["models"], design["tasks"], design["populations"], design.get("seed", study["seed"])
    if scale_pilot or screen_pilot:
        cfg.update(max_turns_per_agent=design["turns"], cohort_seconds=design["seconds"])
    cfg.update(external_agent=True, models={"external-agent": {"model_id": "external-agent"}},
               api_base="", prompt_cache="off", interaction_arm="interactive",
               command_timeout_seconds=study["command_timeout_seconds"],
               response_bash_seconds=study["response_bash_seconds"])
    # Simultaneous scientific Python workers can exhaust the legacy 64 MiB share.
    cfg["sandbox"].update(image=os.environ.get("SWARMORG_DOCKER_IMAGE") or study["image"],
                          account_memory_min_mb=study["account_memory_min_mb"])
    cap = settings.validate_limits(cfg)
    if max(sizes) > cap or not 0 <= study["stagger_seconds"] < cfg["cohort_seconds"]:
        raise ValueError("Incompatible research limits")
    order = sizes.copy()
    random.Random(seed).shuffle(order)
    cells, configs = [], {}
    for b, task in _bundles(study, design, task_set).items():
        for index, model in enumerate(models):
            offset = (index + b - 1) % len(order)
            for n in order[offset:] + order[:offset]:
                tag = _tag(model, seed, b, task, n, terra_fast, scale_pilot, bool(screen_pilot))
                c = dict(cfg, comms=cfg["comms"].copy(), size_cell=tag, research_task=task)
                if n == 1:
                    settings.set_solo(c)
                data = inputs_for(c, n)
                objective = evidence.json_digest(data["objective"])
                configs[tag["id"]] = c
                cells.append(dict(**tag, opening_sha256=data["opening_sha256"],
                                  prompt_sha256=evidence.json_digest(data["prompts"]),
                                  tools_sha256=evidence.json_digest(run.cohort_tools(c)),
                                  shared_objective_sha256=objective, objective_sha256=objective,
                                  matrix_sha256=run._matrix_digest(c)))
    plan = dict(schema=SCHEMA, phase="research", owner=owner, models=models, tasks=tasks, terra_fast=terra_fast,
                populations=sizes, seeds=[seed], turns=cfg["max_turns_per_agent"], seconds=cfg["cohort_seconds"],
                command_timeout_seconds=cfg["command_timeout_seconds"], response_bash_seconds=cfg["response_bash_seconds"],
                thinking_level=cfg["thinking_level"], stagger_seconds=study["stagger_seconds"],
                population_roles={str(n): portfolio.population_role(n) for n in sizes},
                peak_members=max(sizes), max_member_responses=cfg["max_turns_per_agent"] *
                sum(c["population"] for c in cells), cells=cells)
    if scale_pilot:
        plan["scale_pilot"] = True
    if screen_pilot:
        plan.update(screen_pilot=True, tie_break=tie_break)
    if astra_round:
        plan["astra_round"] = astra_round
    if task_set:
        plan["task_set"] = task_set
    check_matrix(plan)
    return plan, configs


if __name__ == "__main__":
    from swarmorg.portfolio_pilot import main
    main(research_mode=True)
