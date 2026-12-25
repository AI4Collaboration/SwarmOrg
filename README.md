# SwarmOrg

One team works on three projects for one equally weighted score. Members decide how to organize. Each has a private workspace. Teams share files, Git, evaluation results and two messaging tools, `send(to, body)` and `read()`.

## Size pilot

**96 runs** = 4 models × 4 [three-project bundles](examples/portfolio-bundles.json) × 6 sizes. Every model sees all 12 projects at every size, in the same order within a bundle.

| [Schedule](examples/size-pilot.json) | Settings |
|---|---|
| Models | `opus`, `sonnet`, `astra`, `sol` |
| Members | 1 solo, then teams of 8, 16, 32, 64 and 128 |
| Seed | 7281, with size order rotated across the 16 model–bundle blocks |
| [Budget](examples/portfolio-main.json) | 50 turns per member, 7,200 seconds per run, scoring stays open |

## Set up and preview

From the checkout on Linux with Docker and Python 3.12, install the package and preview the schedule. Preview needs no credentials or running Docker daemon.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
python3.12 -m swarmorg.portfolio_pilot > ../plan.json
```

On a fresh machine, prepare the benchmark data and build the image once. The last command checks all 24 distinct environments without calling a model.

```sh
python3.12 scripts/prepare-benchmarks
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-pilot
```

## Connect your agent

Create `../my_adapter.py` alongside the checkout. Adapt the import and constructor to your agent. SwarmOrg calls the factory once per member and keeps its returned function for that member’s turns.

```python
from my_agent import Agent

def make_agent(member, prompt, tools, *, model, seed, bundle):
    agent = Agent(model=model, seed=seed, prompt=prompt, tools=tools)
    return agent.step
```

- `tools` maps names to descriptions and JSON parameter schemas. The adapter owns inference, state, credentials, rate limits and spending.
- `async step(results)` receives `[]` initially, then only that member’s previous tool results in call order.
- Return a list such as `[("project_status", {})]` for one turn, or a nonempty final answer string to finish. SwarmOrg executes the tools.

## Run and resume

Run from the directory containing your trusted adapter. Keep outputs outside Git. The first command starts paid work only with both execution flags. The second checks progress offline.

```sh
cd ..
python3.12 -m swarmorg.portfolio_pilot --agent my_adapter --out results --execute --allow-paid
python3.12 -m swarmorg.portfolio_pilot --check results
```

The runner starts one team at a time, with up to 128 concurrent members and 199,200 possible responses across the schedule. Rerun the same command to skip verified completions. A partial attempt stops collection for inspection. Keep its files intact. The audit exits successfully when all 96 cells are complete.

[Environment and tasks](docs/environment.md) · [Archive and analyze](docs/analysis.md) · [Optional experiments](docs/experiments.md)
