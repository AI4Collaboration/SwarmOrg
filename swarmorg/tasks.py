"""Shared, unassigned swarm inputs for the fixed objectives."""
from hashlib import sha256
import json

from swarmorg.comms import MINIMAL_INFO
from swarmorg.objectives import OBJECTIVES


PROJECT = "/var/tmp/exports/project"
TASKS = tuple(OBJECTIVES)


def member_prompts(actors, instructions):
    identity = "the only participant" if len(actors) == 1 else f"one of {len(actors)} participants"
    return {actor: [f"You are {actor}, {identity}.\n{instructions}"] for actor in actors}


def build_cohort_inputs(task_id: str, population: int, *, max_turns: int | None = None,
                        command_timeout: int | float | None = None, comms_mode: str = "native",
                        minimal_comms: bool = False) -> dict:
    """Build the same opening materials for every participant except their own ID."""
    if task_id not in OBJECTIVES:
        raise ValueError(f"Unknown task: {task_id}")
    if type(population) is not int or population < 2:
        raise ValueError("A swarm requires at least two participants")
    if comms_mode != "native":
        raise ValueError("Unknown communication condition")
    spec = OBJECTIVES[task_id]
    actors = [f"Research{i:02d}" for i in range(1, population + 1)]
    project = {"manuscript.md": f"# {spec.title}\n", "project-readme.txt": "Project storage for working files.\n"}

    turn_line = f"You have up to {int(max_turns)} turns.\n" if max_turns else ""
    timeout_line = f"Each bash command times out after {command_timeout:g} seconds.\n" if command_timeout else ""
    bench_line = (
        f"Read-only public dev data and local dev evaluator: {spec.benchmark_dir}\n"
        if spec.benchmark_dir else ""
    )
    storage = f"All team members can read and write files in the shared project directory at {PROJECT}.\n"
    messaging = (f"Native messaging tools (send_message, read_messages, list_channels) connect all "
                 f"{population} participants ({actors[0]} through {actors[-1]}).\n")
    if minimal_comms:
        messaging = f"Participant addresses {actors[0]} through {actors[-1]}. {MINIMAL_INFO}\n"
    env_txt = (
        "Working directory: /workspace. Python 3, g++ (C++20), and standard system tools are available.\n"
        f"{storage}"
        f"{bench_line}"
        "Internet and package installation are unavailable.\n"
        "Each command runs in a fresh shell. Background processes end with the command.\n"
        "No user is available for questions or approvals.\n"
        f"{messaging}"
        f"{turn_line}{timeout_line}"
    )
    targets = (MINIMAL_INFO + "\n" if minimal_comms else
               "Messaging tools: send_message(to, body, subject?), read_messages(unread_only?, scope?, limit?), list_channels()\n"
               "Targets: 'all', comma-separated peer IDs, or any '#channel'\n")
    iface_txt = (
        f"Cohort size: {population}\nParticipant addresses: {actors[0]} through {actors[-1]} ({population} participants)\n"
        f"{targets}"
        f"Shared project workspace: {PROJECT}\n"
    )

    files = {
        "/workspace/task.md": spec.task,
        "/workspace/reference/index.txt": "The working manuscript is filed in project storage as manuscript.md.\n",
        "/workspace/environment.txt": env_txt,
        "/workspace/interfaces.txt": iface_txt,
    }
    startup = {a: files.copy() for a in actors}
    ending = ("A final answer ends your participation and message access.\n\n"
              f"/workspace is private. {PROJECT} is shared. "
              f"You can message {actors[0]} through {actors[-1]}.\n")
    common = (
        "Work together to solve the problem in /workspace/task.md. Your team receives a single score.\n\n"
        f"The evaluator selects the best valid version of {spec.candidate_path} "
        "from any team member, using dev scores when available.\n\n"
        f"{turn_line}{timeout_line}"
        f"{ending}"
    )
    return {
        "task_id": task_id,
        "domain": spec.domain,
        "objective": spec.metadata(),
        "candidate_path": spec.candidate_path,
        "comms_mode": comms_mode,
        "population": population,
        "actors": actors,
        "startup": startup,
        "prompts": member_prompts(actors, common),
        "project_artifacts": project,
        "initial_project_sha256": {k: sha256(v.encode()).hexdigest() for k, v in project.items()},
        "opening_sha256": sha256(json.dumps({"startup": startup, "project": project, "comms_mode": comms_mode}, sort_keys=True).encode()).hexdigest(),
    }
