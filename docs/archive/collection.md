# Portfolio collection

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

## Legacy portfolio setup

The following hardware table, graders and benchmarks apply only to the archived three-project design. Use the [research image and preflight](../research.md#setup) for single-problem runs.

Requirements: Linux (`x86_64` or `aarch64`), Python 3.12+, and Docker Engine.

### Host hardware sizing

Each program grader reserves **4 GiB**. The pool defaults to 75% of the smallest host, cgroup and Docker memory ceiling. The table assumes a **96 GiB** ceiling and default settings. The sandbox has a 2 GiB floor. Its per-member share scales with the pool, so run `scripts/check-pilot` on the collection host to obtain the actual reservations.

| Population `N` | Program graders | Grader memory | Sandbox on 96 GiB host | Total reserved per active team |
|---:|---:|---:|---:|---:|
| `1` | `2` | `8 GiB` | `2 GiB` | `10 GiB` |
| `4` | `3` | `12 GiB` | `2 GiB` | `14 GiB` |
| `8` | `4` | `16 GiB` | `2 GiB` | `18 GiB` |
| `16` | `5` | `20 GiB` | `2.25 GiB` | `22.25 GiB` |
| `64` | `8` | `32 GiB` | `9 GiB` | `41 GiB` |

- At a 64 GiB ceiling, N64 reserves 38 GiB from a 48 GiB pool. Other teams can start only if they also fit. A machine with 64 GiB available to Docker and at least 16 vCPUs is a reasonable starting point for a single N64 probe. Benchmark grader delay on the actual host before increasing concurrency.
- On smaller hosts, pass `--max-population` (for example `--max-population 16`) to collect smaller sizes first and resume `N = 64` later on a larger host against the exact same `--out` directory.

### Full-team concurrency check

For a full screen, run `python3.12 scripts/check-concurrency --rounds 24` after setup on a host that fits the registered grader count. Use the same design for capacity checks, load tests and collection. Set per-model and shared limits in line with gateway quotas. An eight-slot limit serializes a 64-member burst into at least eight waves. Compare admission and queue times by size before attributing an effect to team organization.

For a smaller Docker host, exercise the largest team locally with a separate diagnostic design. The [Terra four-grader design](../../examples/size-pilot-terra-4graders.json) caps program graders at four for N = 16 and N = 64. It preserves the per-grader memory limit and the separate exact queue. Use a separate output directory for this design. Grader count can affect feedback timing, so keep its results separate from the default schedule.

```sh
DESIGN=examples/size-pilot-terra-4graders.json
python3.12 scripts/check-pilot --design "$DESIGN" --parallel auto
python3.12 scripts/check-concurrency --design "$DESIGN" --rounds 24
```

The second command uses scripted members, real shells and public graders, with no provider calls. Each burst synchronizes broadcasts, maximum-length direct messages and private file checks, then drains every inbox. The last burst submits repeated programs and distinct exact candidates concurrently. The report checks message bodies, recipients, page counts, subsequent responses, job reuse and delivery. Use `--rounds 1` for a quick check. These timings exclude model inference and use small grading fixtures. In live collection, the normal arrival stagger applies and members never wait for a test barrier.

### Install, build image, and preflight probe

Previewing and unit CI require no API credentials or running Docker daemon:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .

# Fast zero-Docker CI check (~5s)
python3.12 scripts/check-ci

# Preview the 60-run size-pilot plan offline
python3.12 -m swarmorg.portfolio_pilot > ../plan.json
```

On the collection host, prepare public benchmark assets, build `swarmorg-sci:latest` once, and probe every sandbox configuration before spending API budget:

```sh
python3.12 scripts/prepare-benchmarks
docker build -t swarmorg-sci:latest .

# Optional: run full containerized test suite (sandbox + benchmark evaluators)
python3.12 scripts/check-ci --docker

# Probe all 20 bundle×size sandboxes, multi-UID permissions, shared Git, and host RAM fit
python3.12 scripts/check-pilot --parallel auto
```

Check `capacity.fits` before collection. The `by_population` table separates sandbox memory from grading memory. If a large team does not fit, `largest_fitting_stage` gives the highest usable `--max-population` including every smaller size. A null value means even the smallest stage exceeds capacity. On a shared machine, give each process its own share of RAM and gateway quota. Apply the same limits during preflight and collection.

### Custom Python adapter (optional)

If connecting a non-OpenAI custom runtime instead of `swarmorg.axonhub_agent`, create `../my_adapter.py` alongside the checkout. SwarmOrg calls `make_agent` once per member and reuses its returned `step` coroutine across that member’s turns:

```python
from my_agent import Agent

def make_agent(member, prompt, tools, *, model, seed, bundle):
    agent = Agent(model=model, seed=seed, prompt=prompt, tools=tools)
    return agent.step
```

- `tools` maps names to descriptions and JSON parameter schemas. Keep state local to each factory call. Member IDs repeat across teams.
- `async step(results)` receives `[]` initially, then only that member’s previous tool results in call order.
- For provider measurements in custom adapters, call `swarmorg.pilot_timing.record_api(request_ms, status=code, throttle_ms=backoff_ms, prompt_tokens=..., completion_tokens=..., cached_tokens=..., cost_usd=...)` once per HTTP attempt inside `step`.
- Return a list such as `[("project_status", {})]` for one turn, or a nonempty final answer string to finish.

## Other schedules

The legacy portfolio commands below reproduce previous three-project studies. Use the [research commands](../../README.md) for the main study.

### Default size pilot

**60 runs** cover 3 models (`opus`, `sonnet`, `astra`) × 4 [three-project bundles](../../examples/portfolio-bundles.json) × 5 sizes (`1, 4, 8, 16, 64`). Every model sees all 12 projects at every size, in the same order within a bundle.

| [Schedule](../../examples/size-pilot.json) | Settings |
|---|---|
| Default pilot models | `opus` (`anthropic/claude-opus-5.6`), `sonnet` (`anthropic/claude-sonnet-5.6`), `astra` (`openai/gpt-6.3-astra`) |
| Members (`populations`) | **N = 1, 4, 8, 16, 64** (N = 1 is the single-agent baseline) |
| Program graders per team | `2`, `3`, `4`, `5` and `8` respectively, with a separate exact-check queue |
| Seed | `7281`, with size order rotated across the 12 model–bundle blocks |
| Reasoning effort | **`high`** (`SWARMORG_THINKING_LEVEL=high`) |
| [Budget](../../examples/portfolio-main.json) | 50 turns per member, 7,200 seconds per run, 25-second initial arrival stagger (`stagger_seconds`), scoring stays open |

Paid execution requires `--execute` and `--allow-paid`, with `--out` outside Git. The default schedule allows up to 55,800 responses across all 60 runs:

```sh
OPENAI_API_KEY_FILE=../axonhub.key \
SWARMORG_THINKING_LEVEL=high \
python3.12 -m swarmorg.portfolio_pilot \
  --agent swarmorg.axonhub_agent \
  --out ../pilot-results \
  --parallel auto \
  --execute --allow-paid

# Offline completeness & timing audit (exits 0 once all 60 runs are verified)
python3.12 -m swarmorg.portfolio_pilot --check ../pilot-results
```

### Custom `--design` (adding `sol`, catalog models, or `N > 64`) & confirmation runs

To run a different model subset (for example adding `sol` or `glm-flash`) or larger populations (`128`, `256`), create a design JSON outside Git and pass `--design ../custom-pilot.json` to preview, `check-pilot`, `--execute`, and `--check`:

```json
{
  "config": "/abs/path/to/SwarmOrg/examples/portfolio-main.json",
  "bundles": "/abs/path/to/SwarmOrg/examples/portfolio-bundles.json",
  "models": ["opus", "sonnet", "astra", "sol"],
  "populations": [1, 4, 8, 16, 64],
  "pilot_seed": 7281,
  "graders": {"1": 2, "4": 3, "8": 4, "16": 5, "64": 8}
}
```

For Phase-2 three-seed confirmation on a screened subset of sizes, pass `--selected` and three fresh `--seeds` to a fresh `--out` directory:

```sh
OPENAI_API_KEY_FILE=../axonhub.key \
SWARMORG_THINKING_LEVEL=high \
python3.12 -m swarmorg.portfolio_pilot \
  --selected 1 16 64 --seeds 101 202 303 \
  --agent swarmorg.axonhub_agent --out ../confirm-results \
  --parallel 4 --max-active-members 64 --max-inflight 24 \
  --model-limit astra=6,45 --execute --allow-paid
```

## Held-out scoring, costs and analysis

Rollouts and offline evaluation retain the following evidence when usage data is available. Missing usage can leave the total estimate unknown.
- **Live rollout (`summary.json` & `progress.jsonl`)**: per-response `estimated_cost_usd` (non-overlapping uncached input, cached read, cache write, and output/thinking tokens with per-turn `>272K` / `>200K` long-context tiering), cohort & per-actor `estimated_cost` (including `cache_net_savings_usd`), `cot_summary`, and upstream `adapter_models`; `portfolio_pilot --check` aggregates `cost_summary` by model and population.
- **Offline held-out evaluation (`swarmorg.analyze`)**: produces `progress.team_score`, `subscores` (`public` + held-out `outcome.code_mean` / `exact_mean`), per-milestone `progress.cost_curve` (cumulative tokens & USD at every record-setting submission), `eval_details` (winning job metadata, queue/compute latencies, held-out scores/Elo/RSS), `estimated_cost` efficiency (`team_points_per_usd`), optional `--at-cost-usd` iso-dollar scaling checkpoints, and `--export-winners DIR` source + verdict snapshots; `BenchmarkEvaluator` flushes `.eval-cache.json` incrementally after every container grade and recovers cleanly from per-candidate memory-limit kills.

```sh
# 1. Verify all 60 runs (including cost_summary by model & N) and seal immutable archives
python3.12 -m swarmorg.portfolio_pilot --check ../pilot-results --seal ../pilot-sealed

# 2. Check provider-returned reasoning coverage and export the joint monitor report
python3.12 -m swarmorg.cot_monitor ../pilot-sealed \
  --out ../pilot-cot-monitor.json \
  --export-turns ../pilot-cot-actions.jsonl

# 3. Score & audit all sealed cells against private held-out benchmarks + export winning code
python3.12 -m swarmorg.analyze ../pilot-sealed \
  --score --audit-turns \
  --benchmarks ../swarmorg-benchmarks-private \
  --at-tokens 500000 --at-tokens 2000000 \
  --at-cost-usd 1.0 --at-cost-usd 5.0 --at-cost-usd 20.0 \
  --export-winners ../pilot-winners \
  --json-out ../pilot-report.json

# 4. Reproduce division-of-labor, code-relay, parallel-branching & episode metrics
python3.12 -m swarmorg.episodes ../pilot-sealed --json-out ../pilot-episodes.json
python3.12 -m swarmorg.project_patterns ../pilot-sealed --per-team > ../pilot-patterns.json
python3.12 -m swarmorg.peer_revisions ../pilot-sealed --per-project > ../pilot-peer-revisions.json
python3.12 -m swarmorg.parallel_revisions ../pilot-sealed --details > ../pilot-parallel-revisions.json
```
