# SwarmOrg collection guide

[Assignments and mandatory requirements](../README.md) · [Single-problem setup and scoring](research.md) · Run commands from the repository root.

## Trace files

Keep each owner's entire output tree, sealed archives, manifests and reports outside Git. Preserve failed attempts under `<cell>-attempt-XX` and any `.partial` files in place. The per-turn export covers responses and excludes interrupted steps. Always keep the originals.

| File | Evidence to retain |
|---|---|
| `plan.json` and each `registration.json` | Schedule, seed, task order, hashes of prompts and tools, deployment, requested effort and concurrency limits |
| `transcripts/ResearchNN.json.gz` | Opening prompt, provider-returned reasoning and summaries, visible replies, tool calls, results as delivered, message IDs, timestamps and finish reasons |
| `comms.json.gz` and `timeline.jsonl` | Published messages, recipients, read receipts, order of tool calls, shared file activity and member exits |
| `progress.jsonl` | Turns, usage, API attempts, delays, changed candidate snapshots and their digests. Legacy portfolios also record grader queues and verdicts |
| `project.tar.gz` and `final_state.json.gz` | Shared files and Git repository, file hashes and an inventory of private workspace paths and sizes |
| `summary.json` | Stops, errors, usage, cost estimates, timing, reasoning coverage and each transcript's size and SHA-256 digest |

The AxonHub adapter retains the settings sent on each attempt, provider IDs, raw usage, retry timing, available partial output and provider-specific blocks under `_provider`. Chat fields that match the final assistant message are stored once on that message. Match original tool calls to the normalized calls by position and join each result by `tool_call_id`. A terminal `interrupted` record preserves an unfinished step without counting it as another assistant turn.

Transcripts are compressed incrementally. A hard process kill can leave an unfinished `.gz.partial` file. The runner checks file sizes before marking a run complete and verifies transcript hashes when sealing. The [handoff commands](../README.md#verify-and-retain-traces) also verify the archive and compare each actor's response count with its transcript.

### Reading the coverage report

The API may provide a summary, opaque blocks, token counts or no reasoning information. Only readable provider-returned reasoning counts toward `cot_turns`. Ordinary assistant text stays separate. The export labels each response `text`, `tokens_only` or `no_text`. It includes tool arguments, results and provider metadata. Keep the coverage denominator when comparing models.

Review `missing_cot_cells` for runs with reasoning enabled and zero readable reasoning turns. Review `partial_cot_cells` for runs with a mix of covered and uncovered turns. `--require-cot` optionally exits nonzero for missing cells. A missing text field alone does not warrant a paid retry.

## Legacy portfolio setup

The following hardware table, graders and benchmarks apply only to the archived three-project design. Use the [research image and preflight](research.md#setup) for single-problem runs.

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

For a smaller Docker host, exercise the largest team locally with a separate diagnostic design. The [Terra four-grader design](../examples/size-pilot-terra-4graders.json) caps program graders at four for N = 16 and N = 64. It preserves the per-grader memory limit and the separate exact queue. Use a separate output directory for this design. Grader count can affect feedback timing, so keep its results separate from the default schedule.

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

## Models and gateway settings

### Built-in gateway adapter (`swarmorg.axonhub_agent`)

`swarmorg.axonhub_agent` connects `swarmorg.research` and `swarmorg.portfolio_pilot` to AxonHub or an OpenAI-compatible gateway. The adapter requests `reasoning_effort=high` on Chat Completions and `output_config.effort=high` on Claude Messages by default. The adapter verifies model identity, routes prefix caching and records attempt timings and reported usage. A gateway can omit reasoning text, service tier or billing data.

### Model lineup and run owners

Each owner has 250 single-problem runs. The assignments and aliases live in [config.json](../config.json).

| Owner | Alias | Default model ID |
|---|---|---|
| Ayush | `opus` | `anthropic/claude-opus-5.6` |
| Ayush | `sonnet` | `anthropic/claude-sonnet-5.6` |
| Ayush | `astra` | `openai/gpt-6.3-astra` |
| Ayush | `sol` | `openai/gpt-6.2-sol` |
| Ayush | `terra` | `openai/gpt-6.1-terra` |
| Rishit | `neon` | `google/gemini-4-neon` |
| Rishit | `ds-v4.1-flash` | `deepseek/deepseek-v4.1-flash-1017` |
| Rishit | `kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` |
| Rishit | `ultra` | `nvidia/nemotron-3-ultra-550b-a55b` |
| Rishit | `lightning` | `nvidia/nemotron-3.5-lightning` |

### Environment variables

Store API keys and rollout trajectories strictly outside the Git repository:

| Variable | Default | Description |
|---|---|---|
| `OPENAI_BASE_URL` | *(required)* | OpenAI-compatible gateway `/v1` endpoint (e.g. `https://lmportal.iefbr14.xyz/v1`) |
| `OPENAI_API_KEY_FILE` | — | Path outside Git containing the gateway API key (recommended; `chmod 600`) |
| `OPENAI_API_KEY` | — | Direct gateway bearer token when `OPENAI_API_KEY_FILE` is unset (`OPENROUTER_API_KEY` on OpenRouter) |
| `SWARMORG_THINKING_LEVEL` | `high` | Requested reasoning effort (`high`, `medium`, `low`, or `none`) |
| `SWARMORG_PROMPT_CACHE` | `axonhub` | Prefix cache routing (`axonhub`, `openrouter`, `auto`, `key`, or `off`) |
| `SWARMORG_MODEL_MAP` | `{}` | JSON string or path to JSON file overriding `alias -> deployment_id` (e.g. `{"opus":"global.anthropic.claude-opus-5-6"}`) |
| `SWARMORG_MAX_OUTPUT_TOKENS` | `65536` | Per-turn output token ceiling |
| `SWARMORG_MAX_RETRIES` | `10` | Per-turn HTTP retry attempts on transient `429`/`5xx`/incomplete streams |
| `SWARMORG_REQUEST_TIMEOUT` | `600` | Per-request timeout in seconds |
| `SWARMORG_CLIENT_MAX_INFLIGHT` | auto for the pilot, otherwise `256` | Optional lower HTTP pool ceiling per model |
| `SWARMORG_SERVICE_TIER` | unset | Optional Chat Completions request tier, `priority` for fast mode or `default` for standard. Unset omits the field. |
| `SWARMORG_PRICE_TABLE` | — | Optional JSON string or path overriding per-1M-token USD reference rates in [`swarmorg/pricing.py`](../swarmorg/pricing.py) |
| `SWARMORG_DOCKER_IMAGE` | `swarmorg-sci:latest` | Docker image tag. Research defaults to `swarmorg-research:latest` |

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

## Maximize throughput on your host

Start with `--parallel auto` and automatic request limits. Check `capacity.fits` and `capacity.auto_max_inflight`. The Docker test measures host capacity. Measure gateway capacity during authorized collection. If you share a machine or gateway, split the available RAM (`--memory-gib`) and request quota (`--rpm`, `--max-inflight`) between processes. Each process enforces its own limits.

Track **completed member responses per wall-clock minute** across active teams. Count new rows containing `response_tokens` in each team's `progress.jsonl`. Compare similar workloads by model and N. Inspect the `timing` rows from `--check` after each stage. Raise one limit at a time until throughput stops improving, then keep the fastest stable setting.

| What you observe | What to adjust |
|---|---|
| Pending teams, idle CPU and enough RAM for another team and its graders | Raise a restrictive `--parallel` or `--max-active-members` cap. Keep all five assigned models in the same queue so ready work can fill gaps. |
| High `admission_p90_ms`, concurrency at its cap, few 429s and spare gateway quota | Raise the binding `--max-inflight`, `--model-limit` or `SWARMORG_CLIENT_MAX_INFLIGHT` ceiling. Check `peak_shared_inflight` and `peak_model_inflight` to identify which cap binds. |
| One model shows persistent `http_429` errors or rising attempts per step (`reported_attempts / steps`) | Lower `--model-limit MODEL=INFLIGHT[,RPM]` for that alias. Use `--rpm` for a shared quota. Leave other models free to progress. |
| CPU or RAM saturates, or `program_queue_p90_ms` repeatedly exceeds the 10-second target | Reduce simultaneous teams or move to a larger host. Preserve the registered grader count. |

If the full design exceeds host capacity, pass `capacity.largest_fitting_stage` as `--max-population` to `check-pilot`, collection and verification. If no stage fits, move to a larger host. For a multi-member stage, pass that N to `check-concurrency --population`. Resume on a larger host with the same output directory and verify all 250 research runs per owner without a population filter.

Keep Terra-only priority diagnostics separate. `SWARMORG_SERVICE_TIER` affects every Chat Completions model in one process.

## Scheduling, retries and resuming for all designs

- **Team admission** uses `--parallel auto` by default. It fills available CPU and memory slots with the earliest teams that fit, including their graders. A team waiting to retry releases its reservation. Use `--parallel 1` for strict serial order or `--max-active-members` to bound simultaneous participants.
- **Request capacity** defaults to the larger of 128 and the largest member count that fits across simultaneous teams. `scripts/check-pilot` reports this as `auto_max_inflight`. Connections open on demand. Use `--max-inflight`, `--rpm` or `--model-limit MODEL=INFLIGHT[,RPM]` to apply tighter limits.
- **AxonHub** counts each HTTP attempt against both rolling rate limits. Backoff holds no slots. A wave of 429 or 503 responses cuts concurrency once using the observed burst size. Clean responses increase it again. After repeated transport failures and a cooldown, one real request probes the route as older streams finish. A shared gateway probe with HTTP 200 headers can admit one more request while its body streams. Further growth and model recovery require complete replies. Explicit throttles and both configured ceilings still apply. The private attempt trace records the failure type and stage for transport exceptions and interrupted streams. Both Messages and Chat Completions use these windows. Custom adapters retain step-based admission.
- **Retries** allow up to 10 HTTP attempts per turn by default (`SWARMORG_MAX_RETRIES`, including the first send). `--max-attempts` limits cell attempts across restarts to 3 by default. Each transient retry preserves the old directory under `<cell>-attempt-XX`. Credentials, billing errors and the experiment deadline stop automatic replay.
- **Resume**. The built-in adapter stores the deployment, gateway digest, tier and inference settings in each cell registration. Use a separate output directory when changing conditions. Reusing a seal checks the archive, registration and summary.
- **Fast mode**. For a Chat Completions design, set `SWARMORG_SERVICE_TIER=priority`. The adapter keeps this request on retries and stops on an explicit downgrade. If the gateway omits the tier, the report records `unknown` and flags `service_tier_unconfirmed`. Check `requested_tiers` and `served_tiers` before attributing speed or cost to priority delivery. The bundled reference rates are standard estimates. Use an appropriate price table for a different tariff.

## Other schedules

The legacy portfolio commands below reproduce previous three-project studies. Use the [research commands](../README.md) for the main study.

### Default size pilot

**60 runs** cover 3 models (`opus`, `sonnet`, `astra`) × 4 [three-project bundles](../examples/portfolio-bundles.json) × 5 sizes (`1, 4, 8, 16, 64`). Every model sees all 12 projects at every size, in the same order within a bundle.

| [Schedule](../examples/size-pilot.json) | Settings |
|---|---|
| Default pilot models | `opus` (`anthropic/claude-opus-5.6`), `sonnet` (`anthropic/claude-sonnet-5.6`), `astra` (`openai/gpt-6.3-astra`) |
| Members (`populations`) | **N = 1, 4, 8, 16, 64** (N = 1 is the single-agent baseline) |
| Program graders per team | `2`, `3`, `4`, `5` and `8` respectively, with a separate exact-check queue |
| Seed | `7281`, with size order rotated across the 12 model–bundle blocks |
| Reasoning effort | **`high`** (`SWARMORG_THINKING_LEVEL=high`) |
| [Budget](../examples/portfolio-main.json) | 50 turns per member, 7,200 seconds per run, 25-second initial arrival stagger (`stagger_seconds`), scoring stays open |

Paid execution requires `--execute` and `--allow-paid`, with `--out` outside Git. The default schedule allows up to 55,800 responses across all 60 runs:

```sh
OPENAI_BASE_URL=https://lmportal.iefbr14.xyz/v1 \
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
SWARMORG_THINKING_LEVEL=high \
python3.12 -m swarmorg.portfolio_pilot \
  --selected 1 16 64 --seeds 101 202 303 \
  --agent swarmorg.axonhub_agent --out ../confirm-results \
  --parallel 4 --max-active-members 64 --max-inflight 24 \
  --model-limit astra=6,45 --execute --allow-paid
```

## Held-out scoring, costs and analysis

Rollouts and offline evaluation retain the following evidence when usage data is available. Missing usage can leave the total estimate unknown.
- **Live rollout (`summary.json` & `progress.jsonl`)**: per-response `estimated_cost_usd` (non-overlapping uncached input, cached read, cache write, and output/thinking tokens with per-turn `>272K` / `>100K` long-context tiering), cohort & per-actor `estimated_cost` (including `cache_net_savings_usd`), `cot_summary`, and upstream `adapter_models`; `portfolio_pilot --check` aggregates `cost_summary` by model and population.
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
