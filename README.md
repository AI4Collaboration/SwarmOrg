# SwarmOrg

One team works on three projects for one equally weighted score. Members decide how to organize. Each has a private workspace. Teams share files, Git, evaluation results and two messaging tools, `send(to, body)` and `read()`.

## Size pilot

**80 runs** = 4 models × 4 [three-project bundles](examples/portfolio-bundles.json) × 5 sizes. Every model sees all 12 projects at every size, in the same order within a bundle.

| [Schedule](examples/size-pilot.json) | Settings |
|---|---|
| Models | `opus`, `sonnet`, `astra`, `sol` |
| Members | 1 solo and teams of 4, 8, 16 and 64 |
| Program graders per team | 2, 3, 4, 5 and 8 respectively, with a separate exact-check queue |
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

On a fresh machine, prepare the benchmark data and build the image once. The last command probes all 20 environments without model calls. Set the team ceiling to suit your CPUs. The scheduler also checks memory for sandboxes and graders.

```sh
python3.12 scripts/prepare-benchmarks
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-pilot --parallel 8
```

Check `capacity.fits`. Each program grader reserves 4 GiB. N64 needs 32 GiB for graders plus its sandbox. An undersized host fails even at `--parallel 1`. On a shared host set the same `--memory-gib` ceiling for probe and launch. The capacity forecast assumes equal durations and no API delays.

The [design](examples/size-pilot.json) maps minimum team sizes to grader counts; custom `--design PATH` files can register arbitrarily larger team sizes (`128`, `256`, `512`, ...) without code changes. Use the same `--design PATH` for preview, probe, launch and audit. Changing the map requires a fresh output directory. See [capacity and timing](docs/environment.md#capacity-and-timing) for calibration and diagnostics.

## Connect your agent

For an OpenAI-compatible gateway such as AxonHub, pass `--agent swarmorg.axonhub_agent` with `OPENAI_BASE_URL` and `OPENAI_API_KEY` (or `OPENAI_API_KEY_FILE`); it enables `high` reasoning (`SWARMORG_THINKING_LEVEL`), prefix cache hints (`SWARMORG_PROMPT_CACHE=axonhub`) and `record_api` usage telemetry automatically.

To connect a custom runtime, create `../my_adapter.py` alongside the checkout. Adapt the import and constructor to your agent. SwarmOrg calls the factory once per member and keeps its returned function for that member’s turns.

```python
from my_agent import Agent

def make_agent(member, prompt, tools, *, model, seed, bundle):
    agent = Agent(model=model, seed=seed, prompt=prompt, tools=tools)
    return agent.step
```

- `tools` maps names to descriptions and JSON parameter schemas. Keep state local to each factory call. Member IDs repeat across teams.
- `async step(results)` receives `[]` initially, then only that member’s previous tool results in call order.
- For provider measurements, call `swarmorg.pilot_timing.record_api(request_ms, status=code, throttle_ms=backoff_ms, prompt_tokens=..., completion_tokens=..., cached_tokens=..., cost_usd=...)` once per HTTP attempt inside the step. Token and cost fields are optional; when reported, they populate `progress.jsonl`, `summary.json`, and `--at-tokens` checkpoints. Unreported provider throttling stays unknown.
- Return a list such as `[("project_status", {})]` for one turn, or a nonempty final answer string to finish. SwarmOrg executes the tools.

## Run in parallel and resume

Set the example limits to match your host and provider. Run from the directory containing your trusted adapter, outside Git. Paid work requires both execution flags.

```sh
cd ..
python3.12 -m swarmorg.portfolio_pilot --agent my_adapter --out results \
  --parallel 8 --max-active-members 128 --max-inflight 128 --rpm 600 --execute --allow-paid
python3.12 -m swarmorg.portfolio_pilot --check results
```

- `--parallel` caps active teams (default 1). `--max-active-members` optionally caps simultaneous active participants across teams so concurrent large or mixed teams do not queue behind `--max-inflight`. Free slots refill across models in each model’s registered order. Every team keeps its own clock, score and files.
- `--max-population` optionally bounds the largest team size probed, launched or required by `--check` while preserving the full registered `plan.json` so larger sizes can be resumed later in the same directory.
- `--max-inflight` caps concurrent steps across the process (default 128; raise to match active members on larger custom schedules). `--rpm` caps starts per rolling minute (default unlimited). Add e.g. `--model-limit opus=32,150` for a tighter limit on one model. Repeat for other models.
- Each `step` counts once. The adapter handles credentials, internal calls, retries, token limits and spending. Queue time counts toward the deadline. The schedule allows up to 74,400 responses.

Rerun with the same output directory to skip verified completions. A failure stops new launches while active teams finish. Preserve partial attempts for inspection. The offline check succeeds once all 80 runs are verified. Inspect `review` and `timing` before comparing sizes. Completion alone says nothing about congestion.

[Environment and tasks](docs/environment.md) · [Archive and analyze](docs/analysis.md) · [Optional experiments](docs/experiments.md)
