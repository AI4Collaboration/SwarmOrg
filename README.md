# SwarmOrg

One team works on three projects for one equally weighted score. Members decide how to organize. Each has a private workspace. Teams share files, Git, evaluation results and two messaging tools, `send(to, body)` and `read()`.

## Core research questions & contributions

SwarmOrg studies **unprompted multi-agent self-organization** across heterogeneous concurrent projects—with **zero prescribed roles, managers, task assignments, or forced memory-reset scaffolds**:

1. **How do agents self-organize?**
   - Facing three simultaneous, equally weighted projects with no central controller, frontier swarms spontaneously propose splits, resolve clashing plans via emergent tie-breakers (lowest-ID or first-mover precedence), and **dynamically reallocate** headcount from solved/saturated math constructions onto open-headroom systems and heuristic tasks ([`findings.md`](findings.md)).
   - Pairwise project separation in both delivered submissions and unsubmitted local work turns significantly exceeds label-shuffled chance expectations ([`docs/project-patterns.md`](docs/project-patterns.md)), while gentle staggered onboarding (`stagger_seconds = 25`) eliminates artificial $t = 0$ synchronous blindness without prompt coaching.
2. **When does self-organization improve or reduce performance?**
   - Across $N \in \{1, 4, 8, 16, 64\}$, scaling follows **two distinct regimes**: **`N = 1 → 4`** removes single-agent multitasking overload across the three projects, while **`N = 4 → 8 → 16 → 64`** separates models with high organizational capacity—which sustain gains on open-ended code tasks (`subscores.outcome.code_mean`, `--at-tokens`) with disciplined broadcast restraint—from models that stall or regress at large $N$ due to **opening stampedes** (`duplicate_versions`), **bystander over-deference** (late entrants exiting idle when omitted from an informal plan), or **premature satisficing** at the 50-point acceptance threshold (`post_notice_responses`).
3. **What is the driving mechanism behind these patterns?**
   - **Spontaneous artifact relay & constructive parallel branching**: without forced external context resets, strong swarms read, extend, and recombine teammates' code in `/var/tmp/exports/project` and `shared.git`. Kernel-verified `fanotify` revisions beat their source in the majority of cases, account for nearly half of final winning solutions, form multi-hop `A → B → A` improvement loops ([`docs/peer-revisions.md`](docs/peer-revisions.md)), and turn concurrent edits of the same base file into record-setting parallel branches ([`docs/parallel-revisions.md`](docs/parallel-revisions.md)).
   - **Joint Action + Chain-of-Thought (CoT) provenance**: chat logs alone misrepresent who did what and why ([`findings.md`](findings.md)). SwarmOrg preserves complete per-turn CoT (`reasoning_content` + `reasoning_tokens` across both Anthropic `/v1/messages` `display="summarized"` and OpenAI `reasoning`) alongside tamper-evident `timeline.jsonl` actions, kernel `fanotify` file digests, and `swarmorg.cot_monitor` CoT-to-action alignment audits.

## Size pilot (Big Run schedule)

**60 runs** = 3 models (`opus`, `sonnet`, `astra`) × 4 [three-project bundles](examples/portfolio-bundles.json) × 5 sizes (`1, 4, 8, 16, 64`). Every model sees all 12 projects at every size, in the same order within a bundle.

| [Schedule](examples/size-pilot.json) | Settings |
|---|---|
| Default pilot models | `opus` (`anthropic/claude-opus-5.6`), `sonnet` (`anthropic/claude-sonnet-5.6`), `astra` (`openai/gpt-6.3-astra`) |
| Members (`populations`) | `1` solo and teams of `4`, `8`, `16` and `64` |
| Program graders per team | `2`, `3`, `4`, `5` and `8` respectively, with a separate exact-check queue |
| Seed | `7281`, with size order rotated across the 12 model–bundle blocks |
| [Budget](examples/portfolio-main.json) | 50 turns per member, 7,200 seconds per run, 25-second initial arrival stagger (`stagger_seconds`), `high` reasoning, scoring stays open |

## 1. Environment & Docker setup

Requirements: Linux (`x86_64` or `aarch64`), Python 3.12+, and Docker Engine.

### Host hardware sizing

Each program grader reserves **4 GiB** (`WORKER_MB = 4096`), and the scheduler budgets 75% of the smallest detected host, cgroup, and Docker memory ceiling across active sandboxes and graders:

| Population `N` | Program graders | Grader memory | Minimum sandbox memory | Total reserved per active team |
|---:|---:|---:|---:|---:|
| `1` | `2` | `8 GiB` | `2 GiB` | `10 GiB` |
| `4` | `3` | `12 GiB` | `2 GiB` | `14 GiB` |
| `8` | `4` | `16 GiB` | `2 GiB` | `18 GiB` |
| `16` | `5` | `20 GiB` | `3 GiB` | `23 GiB` |
| `64` | `8` | `32 GiB` | `12 GiB` | `44 GiB` (requires `>= 60 GiB` host RAM, `>= 16` vCPUs) |

- For `--parallel 4` mixed-size execution up to `N = 64`, recommend **`>= 128 GiB` RAM and `>= 32` vCPUs** (or `--parallel 2` on a `64–96 GiB` host; `TeamQueue` automatically admits large teams only when free memory fits).
- On smaller hosts, pass `--max-population` (for example `--max-population 16`) to collect smaller sizes first and resume `N = 64` later on a larger host against the exact same `--out` directory.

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

On the Big-Run collection host, prepare public benchmark assets, build `swarmorg-sci:latest` once, and probe every sandbox configuration before spending API budget:

```sh
python3.12 scripts/prepare-benchmarks
docker build -t swarmorg-sci:latest .

# Optional: run full containerized test suite (sandbox + benchmark evaluators)
python3.12 scripts/check-ci --docker

# Probe all 20 bundle×size sandboxes, multi-UID permissions, shared Git, and host RAM fit
python3.12 scripts/check-pilot --parallel 4
```

Verify `"fits": true` under `capacity` in `check-pilot` output. On a shared machine, pass the same `--memory-gib` cap to both `check-pilot` and `portfolio_pilot`.

## 2. Models, environment variables & adapters

### Built-in gateway adapter (`swarmorg.axonhub_agent`)

`swarmorg.axonhub_agent` connects `portfolio_pilot` directly to AxonHub or any OpenAI-compatible gateway. Out of the box it enforces `high` reasoning, streams Anthropic Claude models via `/v1/messages` with `thinking={"type": "adaptive", "display": "summarized"}` + interleaved thinking signatures (so full summarized CoT is preserved rather than omitted) and OpenAI models via `/v1/chat/completions` (`reasoning_content`), routes prefix caching, verifies served-model identity, and records per-step `record_api` token/reasoning/cache/latency telemetry.

All 14 supported model aliases are pre-mapped automatically in `swarmorg.axonhub_agent`, [`swarmorg/pricing.py`](swarmorg/pricing.py), and [`config.json`](config.json) (frontier proprietary families plus the three open-weights families **DeepSeek**, **Kimi**, and **Nemotron**):

| Group | Alias | Default `model_id` | Usage |
|---|---|---|---|
| **Big-Run pilot (`size-pilot.json`)** | `opus` | `anthropic/claude-opus-5.6` | Default pilot schedule |
| **Big-Run pilot (`size-pilot.json`)** | `sonnet` | `anthropic/claude-sonnet-5.6` | Default pilot schedule |
| **Big-Run pilot (`size-pilot.json`)** | `astra` | `openai/gpt-6.3-astra` | Default pilot schedule |
| Extended portfolio / ablation | `sol` | `openai/gpt-6.2-sol` | Custom `--design` or [`swarmorg.run`](docs/experiments.md) |
| Extended portfolio / ablation | `terra` | `openai/gpt-6.1-terra` | Turn-ablation & gateway studies |
| Extended portfolio / ablation | `luna` | `openai/gpt-6-luna` | High-scale stress testing via custom `--design` |
| Focused catalog | `haiku` | `anthropic/claude-haiku-5.5` | [`config.json`](config.json) focused suite |
| Focused catalog | `hydrogen` | `google/gemini-4-hydrogen` | [`config.json`](config.json) focused suite |
| Focused catalog | `neon` | `google/gemini-4-neon` | [`config.json`](config.json) focused suite |
| Focused catalog | `ds-v4.1-flash` | `deepseek/deepseek-v4.1-flash-1017` | [`config.json`](config.json) focused suite |
| Focused catalog | `ds-v4-flash` | `deepseek/deepseek-v4-flash` | [`config.json`](config.json) focused suite |
| Focused catalog | `kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` | [`config.json`](config.json) focused suite |
| Focused catalog | `ultra` | `nvidia/nemotron-3-ultra-550b-a55b` | [`config.json`](config.json) focused suite |
| Focused catalog | `lightning` | `nvidia/nemotron-3.5-lightning` | [`config.json`](config.json) focused suite |

### Environment variables

Store API keys and rollout trajectories strictly outside the Git repository:

| Variable | Default | Description |
|---|---|---|
| `OPENAI_BASE_URL` | *(required)* | OpenAI-compatible gateway `/v1` endpoint (e.g. `https://lmportal.iefbr14.xyz/v1`) |
| `OPENAI_API_KEY_FILE` | — | Path outside Git containing the gateway API key (recommended; `chmod 600`) |
| `OPENAI_API_KEY` | — | Direct gateway bearer token when `OPENAI_API_KEY_FILE` is unset (`OPENROUTER_API_KEY` on OpenRouter) |
| `SWARMORG_THINKING_LEVEL` | `high` | Reasoning effort sent on every turn (`high`, `medium`, `low`, or `none`) |
| `SWARMORG_PROMPT_CACHE` | `axonhub` | Prefix cache routing (`axonhub`, `openrouter`, `auto`, `key`, or `off`) |
| `SWARMORG_MODEL_MAP` | `{}` | JSON string or path to JSON file overriding `alias -> deployment_id` (e.g. `{"opus":"global.anthropic.claude-opus-5-6"}`) |
| `SWARMORG_MAX_OUTPUT_TOKENS` | `65536` | Per-turn output token ceiling |
| `SWARMORG_MAX_RETRIES` | `10` | Per-turn HTTP retry attempts on transient `429`/`5xx`/incomplete streams |
| `SWARMORG_REQUEST_TIMEOUT` | `600` | Per-request timeout in seconds |
| `SWARMORG_CLIENT_MAX_INFLIGHT` | `auto` | Per-model HTTP client pool cap (auto-synced to `--max-inflight` when unset) |
| `SWARMORG_PRICE_TABLE` | — | Optional JSON string or path overriding per-1M-token USD reference rates in [`swarmorg/pricing.py`](swarmorg/pricing.py) |
| `SWARMORG_DOCKER_IMAGE` | `swarmorg-sci:latest` | Sandbox and public evaluator Docker image tag |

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

## 3. Launch the Big Run, resume & analyze

### Launch `opus` + `sonnet` + `astra` (`60` runs)

Paid execution requires `--execute` and `--allow-paid`, with `--out` outside Git. The default schedule allows up to 55,800 responses across all 60 runs:

```sh
OPENAI_BASE_URL=https://lmportal.iefbr14.xyz/v1 \
OPENAI_API_KEY_FILE=../axonhub.key \
SWARMORG_THINKING_LEVEL=high \
python3.12 -m swarmorg.portfolio_pilot \
  --agent swarmorg.axonhub_agent \
  --out ../pilot-results \
  --model-limit astra=8,60 \
  --execute --allow-paid

# Offline completeness & timing audit (exits 0 once all 60 runs are verified)
python3.12 -m swarmorg.portfolio_pilot --check ../pilot-results
```

- **Auto-maximized concurrency**: `--parallel` defaults to `auto` (sized automatically from host CPU cores and the 75% Docker RAM pool, packing smaller teams concurrently whenever memory allows) and `--max-inflight` defaults to `auto` (`>= max(128, peak_members)`), eliminating local admission bottlenecks without manual tuning. Pass `--parallel N`, `--max-active-members N`, `--max-inflight N`, or `--rpm R` only when overriding.
- **Per-model channel protection**: `--model-limit MODEL=INFLIGHT[,RPM]` protects upstream channel quotas per model while letting higher-quota models run at full concurrency.
- **Automatic multi-layer retry & idempotent resume**: each turn automatically retries transient HTTP `429`/`5xx`/stream drops up to `SWARMORG_MAX_RETRIES` (`10`) times with adaptive AIMD pacing and `120s` keep-alive connection reuse; transient cell-level interruptions (`transient_error`, `idle_timeout`, `export_error`, `incomplete_response`) automatically archive the partial directory to `<cell>-attempt-XX` (never overwriting evidence) and retry up to `--max-attempts` (`3` by default), both live and when resuming the command.

### Custom `--design` (adding `sol`, catalog models, or `N > 64`) & confirmation runs

To run a different model subset (for example adding `sol` or `kimi-k3.1-pro`) or larger populations (`128`, `256`), create a design JSON outside Git and pass `--design ../custom-pilot.json` to preview, `check-pilot`, `--execute`, and `--check`:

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
OPENAI_BASE_URL=https://lmportal.iefbr14.xyz/v1 \
OPENAI_API_KEY_FILE=../axonhub.key \
python3.12 -m swarmorg.portfolio_pilot \
  --selected 1 16 64 --seeds 101 202 303 \
  --agent swarmorg.axonhub_agent --out ../confirm-results \
  --parallel 4 --max-active-members 64 --max-inflight 24 \
  --model-limit astra=6,45 --execute --allow-paid
```

### Held-out private scoring, estimated costs & organizational analysis

Every rollout and evaluation pass automatically persists complete provenance and cost telemetry even when a gateway omits billed dollar `cost` fields:
- **Live rollout (`summary.json` & `progress.jsonl`)**: per-response `estimated_cost_usd` (non-overlapping uncached input, cached read, cache write, and output/thinking tokens with per-turn `>272K` / `>100K` long-context tiering), cohort & per-actor `estimated_cost` (including `cache_net_savings_usd`), `cot_summary`, and upstream `adapter_models`; `portfolio_pilot --check` aggregates `cost_summary` by model and population.
- **Offline held-out evaluation (`swarmorg.analyze`)**: produces `progress.team_score`, `subscores` (`public` + held-out `outcome.code_mean` / `exact_mean`), per-milestone `progress.cost_curve` (cumulative tokens & USD at every record-setting submission), `eval_details` (winning job metadata, queue/compute latencies, held-out scores/Elo/RSS), `estimated_cost` efficiency (`team_points_per_usd`), optional `--at-cost-usd` iso-dollar scaling checkpoints, and `--export-winners DIR` source + verdict snapshots; `BenchmarkEvaluator` flushes `.eval-cache.json` incrementally after every container grade and recovers cleanly from per-candidate memory-limit kills.

```sh
# 1. Verify all 60 runs (including cost_summary by model & N) and seal immutable archives
python3.12 -m swarmorg.portfolio_pilot --check ../pilot-results --seal ../pilot-sealed

# 2. Verify lossless CoT capture & export joint (CoT + Chat + Action) monitor report
python3.12 -m swarmorg.cot_monitor ../pilot-sealed \
  --require-cot \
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

[Environment and tasks](docs/environment.md) · [Archive and analyze](docs/analysis.md) · [Empirical findings](findings.md) · [Optional gateway experiments](docs/experiments.md)
