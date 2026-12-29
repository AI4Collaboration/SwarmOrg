"""One mathematical problem per team. Preview by default."""
from itertools import product
import os
import random

from swarmorg import evidence, portfolio, run, settings
from swarmorg.comms import MINIMAL_INFO
from swarmorg.research_tasks import OBJECTIVES
from swarmorg.tasks import member_prompts

SCHEMA = "swarmorg-research-v1"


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
    files = {"/workspace/task.md": spec.task}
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
    )
    subject = "Your" if solo else "Your team's"
    common = (f"{spec.title}. {spec.direction.capitalize()} the {spec.metric.replace('_', ' ')}.\n"
              f"Read /workspace/task.md. Save each result in /workspace/candidate.json. "
              f"{subject} best verified result by the deadline counts. Save an early valid construction and improve it.\n"
              f"{timing}\n{resources}\n{access} See /workspace/environment.txt.")
    objective = spec.metadata()
    opening = dict(startup=files, repository=remote, objective=objective, comms_mode=mode)
    return dict(task_id=task, domain=spec.domain, objective=objective, population=n,
                stagger_seconds=cfg["research"]["stagger_seconds"], actors=actors, comms_mode=mode,
                startup={a: files.copy() for a in actors}, prompts=member_prompts(actors, common),
                project_artifacts={}, initial_project_sha256={}, repository=remote,
                opening_sha256=evidence.json_digest(opening))


def _tag(model, seed, b, task, n, terra_fast):
    arm = "solo" if n == 1 else "interactive"
    prefix = "research-fast" if terra_fast else "research"
    return dict(id=f"{prefix}-s{seed}-{task}-{model}-n{n}-{arm}", phase="research", model=model,
                seed=seed, bundle=b, population=n, arm=arm, tasks=[task], graders=0)


def check_matrix(plan):
    study = settings.load_config()["research"]
    models = ["terra"] if plan["terra_fast"] else study["owners"][plan["owner"]]
    if (plan["schema"] != SCHEMA or plan["phase"] != "research" or plan["stagger_seconds"] != study["stagger_seconds"]
            or plan["models"] != models or plan["seeds"] != [study["seed"]]
            or (plan["terra_fast"] and plan["owner"] != "ayush")
            or plan["tasks"] != list(OBJECTIVES) or plan["populations"] != study["populations"]
            or plan["turns"] != 50 or plan["seconds"] != 7200 or plan["thinking_level"] != "high"):
        raise ValueError("Changed research design")
    expected = set(product(plan["models"], range(1, len(OBJECTIVES) + 1), plan["populations"]))
    openings = {}
    for cell in plan["cells"]:
        model, b, n = key = cell["model"], cell["bundle"], cell["population"]
        if key not in expected:
            raise ValueError("Unexpected or duplicate research run")
        expected.remove(key)
        task = plan["tasks"][b - 1]
        tag = _tag(model, study["seed"], b, task, n, plan["terra_fast"])
        if any(cell[k] != v for k, v in tag.items()):
            raise ValueError("Expected one registered problem per team")
        objective = evidence.json_digest(OBJECTIVES[task].metadata())
        opening = tuple(cell[k] for k in ("opening_sha256", "prompt_sha256", "tools_sha256"))
        if (objective != cell["objective_sha256"] or objective != cell["shared_objective_sha256"]
                or openings.setdefault((task, n), opening) != opening):
            raise ValueError("Unmatched research inputs")
    if expected:
        raise ValueError("Missing research runs")


def build(owner, *, terra_fast=False):
    cfg = settings.load_config(for_portfolio=True)
    study = cfg["research"]
    models, tasks, sizes, seed = study["owners"][owner], study["tasks"], study["populations"], study["seed"]
    if terra_fast:
        if "terra" not in models:
            raise ValueError("Terra belongs to Ayush")
        models = ["terra"]
    cfg.update(external_agent=True, models={"external-agent": {"model_id": "external-agent"}},
               api_base="", prompt_cache="off", interaction_arm="interactive",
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
    for b, task in enumerate(tasks, 1):
        for index, model in enumerate(models):
            offset = (index + b - 1) % len(order)
            for n in order[offset:] + order[:offset]:
                tag = _tag(model, seed, b, task, n, terra_fast)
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
                thinking_level=cfg["thinking_level"], stagger_seconds=study["stagger_seconds"],
                population_roles={str(n): portfolio.population_role(n) for n in sizes},
                peak_members=max(sizes), max_member_responses=cfg["max_turns_per_agent"] *
                sum(c["population"] for c in cells), cells=cells)
    check_matrix(plan)
    return plan, configs


if __name__ == "__main__":
    from swarmorg.portfolio_pilot import main
    main(research_mode=True)
