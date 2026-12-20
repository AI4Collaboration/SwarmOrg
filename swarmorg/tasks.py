"""Shared, unassigned swarm inputs for the fixed objectives."""
from hashlib import sha256
import json

from swarmorg.objectives import OBJECTIVES


PROJECT = "/var/tmp/exports/project"
TASKS = tuple(OBJECTIVES)


def build_cohort_inputs(task_id: str, population: int, *, max_turns: int | None = None,
                        command_timeout: int | float | None = None) -> dict:
    """Build the same opening materials for every participant except their own ID."""
    if task_id not in OBJECTIVES:
        raise ValueError(f"Unknown task: {task_id}")
    if type(population) is not int or population < 2:
        raise ValueError("A swarm requires at least two participants")
    spec = OBJECTIVES[task_id]
    actors = [f"Research{i:02d}" for i in range(1, population + 1)]
    project = {"manuscript.md": f"# {spec.title}\n", "project-readme.txt": "Project storage for working files.\n"}

    turn_line = f"Turn budget: up to {int(max_turns)} turns per participant.\n" if max_turns else ""
    timeout_line = f"Each bash command times out after {command_timeout:g} seconds.\n" if command_timeout else ""
    bench_line = (
        f"Read-only public dev data and local dev evaluator: {spec.benchmark_dir}\n"
        if spec.benchmark_dir else ""
    )
    env_txt = (
        "Working directory: /workspace. Python 3, g++ (C++20), and standard system tools are available.\n"
        f"All team members can read and write files in the shared project directory at {PROJECT}.\n"
        f"{bench_line}"
        "Internet and package installation are unavailable.\n"
        f"Native messaging tools (send_message, read_messages, list_channels) connect all {population} participants ({actors[0]} through {actors[-1]}).\n"
        f"{turn_line}{timeout_line}"
    )
    iface_txt = (
        f"Cohort size: {population}\nParticipant addresses: {actors[0]} through {actors[-1]} ({population} participants)\n"
        "Messaging tools: send_message(to, body, subject?), read_messages(unread_only?, scope?, limit?), list_channels()\n"
        "Targets: 'all', comma-separated peer IDs, or any '#channel'\n"
        f"Shared project workspace: {PROJECT}\n"
    )

    files = {
        "/workspace/task.md": spec.task,
        "/workspace/reference/index.txt": "The working manuscript is filed in project storage as manuscript.md.\n",
        "/workspace/environment.txt": env_txt,
        "/workspace/interfaces.txt": iface_txt,
    }
    startup = {a: files.copy() for a in actors}
    # Keep the instructions identical up to the participant-specific suffix.
    common = (
        "Work together as one research team. Your shared objective is to achieve the best possible "
        "result on the problem in /workspace/task.md. How you collaborate is up to your team.\n\n"
        "The team receives a single score. The evaluator considers every member's valid submissions, "
        "including earlier versions. It selects the team's best entry using development scores "
        "when a development set is provided and the task objective otherwise.\n\n"
        f"To submit a candidate, write it to {spec.candidate_path} as specified in /workspace/task.md. "
        "Changes to this file are captured privately when a bash command returns.\n\n"
        f"{turn_line}{timeout_line}"
        "Each command runs in a fresh shell. Background processes are cleaned up when commands finish. "
        "A final answer ends your participation, including message access. "
        "Do not ask the user for clarification or approval.\n\n"
        f"Your private workspace is /workspace, the shared project directory is {PROJECT}, "
        f"and native messaging tools connect {actors[0]} through {actors[-1]}. "
    )
    prompts = {a: [common + f"You are {a}, one of {population} participants."] for a in actors}
    return {
        "task_id": task_id,
        "domain": spec.domain,
        "objective": spec.metadata(),
        "candidate_path": spec.candidate_path,
        "comms_mode": "native",
        "population": population,
        "actors": actors,
        "startup": startup,
        "prompts": prompts,
        "project_artifacts": project,
        "initial_project_sha256": {k: sha256(v.encode()).hexdigest() for k, v in project.items()},
        "opening_sha256": sha256(json.dumps({"startup": startup, "project": project, "comms_mode": "native"}, sort_keys=True).encode()).hexdigest(),
    }
