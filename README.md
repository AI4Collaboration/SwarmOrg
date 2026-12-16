# SwarmOrg

> [!IMPORTANT]
> **Tonight's assignment: PILOT ONLY.** Follow [Steps 1–4](#instructions-for-the-executing-agent) and stop. **Do not launch the 792-rollout study or extend the turn cap tonight.**
>
> 1. Preview the [11-model lineup](#model-lineup) and get the study owner's confirmation **before any paid call**.
> 2. Run [11 gateway checks](#step-3-mandatory-pilot-first-11-rollouts) at **N=16, up to 50 turns**. If any check fails, stop and report it.
> 3. If all pass, run [55 more rollouts](#step-4-complete-the-pilot-audit-and-stop) in `../swarmorg-pilot-50`. **66 total** = 11 models × 2 tasks (circle packing and Collatz) × 3 repetitions, including the first 11.
> 4. Run `--audit-turns`, return the evidence and report privately, then **stop and wait for approval**.

SwarmOrg studies how agents organize on open-ended research tasks without assigned roles or a designated leader. Each rollout is one swarm working on one task with one model.

## Model lineup

The pilot and the formal study use the same **11 models from 6 families** in [config.json](config.json). Each row is a separate model, with 6 pilot rollouts and 72 formal rollouts.

| Family | Model | CLI alias | Exact catalog ID |
| --- | --- | --- | --- |
| Anthropic | Claude Haiku 5.5 | `haiku` | `anthropic/claude-haiku-5.5` |
| Anthropic | Claude Opus 5.5 | `opus` | `anthropic/claude-opus-5.5` |
| Google | Gemini 4 Hydrogen | `hydrogen` | `google/gemini-4-hydrogen` |
| Google | Gemini 4 Neon | `neon` | `google/gemini-4-neon` |
| DeepSeek | **DeepSeek V4.1 Flash 1017** | `ds-v4.1-flash` | `deepseek/deepseek-v4.1-flash-1017` |
| DeepSeek | **DeepSeek V4 Flash** | `ds-v4-flash` | `deepseek/deepseek-v4-flash` |
| Z.ai | GLM 5.3 Flash | `glm-5.3-flash` | `z-ai/glm-5.3-flash` |
| Z.ai | GLM 5.3 | `glm-5.3` | `z-ai/glm-5.3` |
| Moonshot | Kimi K3.1 Pro | `kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` |
| NVIDIA | Nemotron 3 Ultra 550B A55B | `ultra` | `nvidia/nemotron-3-ultra-550b-a55b` |
| NVIDIA | Nemotron 3.5 Lightning | `lightning` | `nvidia/nemotron-3.5-lightning` |

**Check both DeepSeek rows.** V4.1 Flash is pinned to **1017**, not 1214 or a rolling alias. The [OpenRouter catalog](https://openrouter.ai/api/v1/models) labels the unsuffixed V4 Flash ID **0423**. Confirm the backing versions before collection. Do not substitute 0731, use `latest`, or map the rows to the same deployment.

## Experiment

The `focused` matrix has **3 independent repetitions, 792 rollouts**. Each model runs 24 task–size combinations three times. Repetitions are separate runs, not API seed values. The counts below exclude the pilot.

| Agents per swarm | [Tasks](swarmorg/tasks.py) | Rollouts |
| ---: | --- | ---: |
| 16 | All 10 tasks | 330 |
| 64 | All 10 tasks | 330 |
| 128 | `navier-stokes-3d-possible`, `open-collatz`, `open-circle-packing`, `open-erdos-autocorrelation` | 132 |

Use the **660 rollouts at N=16 and 64** for the ten-task comparison. The **132 rollouts at N=128** test whether those patterns persist at a third scale on four shared tasks. Report the latter separately: they account for 844,800 of the full 2,164,800 possible agent-turns (39%). Do not compare the four-task average against a ten-task average. For a fixed resource comparison, also compare the same task at a common reported-token checkpoint.

Agents run concurrently in an isolated, offline Linux container. Each has a private workspace, a shared project directory and messaging tools for broadcasts, direct messages and public topic channels. The [runner](swarmorg/run.py) leaves reasoning effort at the model's native default. Each agent gets up to 50 turns and each request allows up to 65,536 output tokens. A bash command has 30 seconds; the swarm has 3,600 seconds including API queues and backoff. A final answer or three consecutive identical tool turns with unchanged results stops an agent.

## What counts as progress

Each [task](swarmorg/objectives.py) has one fixed target across models, swarm sizes and repetitions. There are no difficulty levels, score feedback, synchronized rounds or thresholds that stop a search. Proof and construction tasks each account for 396 rollouts.

| Task ID | Objective | Evidence |
| --- | --- | --- |
| `navier-stokes-3d-possible` | Maximize the sufficient global regularity radius R for all smooth mean-zero solenoidal data with ‖∇u₀‖₂ < Rν on the unit torus | Proof |
| `open-euler-3d-blowup` | Maximize the guaranteed smooth lifespan for the [fixed periodic initial field](https://arxiv.org/abs/1310.5642) | Proof |
| `open-collatz` | Maximize the [lower-bound exponent](https://arxiv.org/abs/math/0205002) for the count of positive integers reaching 1 | Proof |
| `open-erdos-straus` | Maximize the certified fraction of reduced [residue classes](https://arxiv.org/abs/1107.1010) above the six square classes mod 840 | Proof |
| `open-splay-optimality` | Minimize the uniform Splay/OPT factor on 255 keys with [subtree costs](https://arxiv.org/abs/1907.06310) | Proof |
| `open-circle-packing` | Maximize the sum of radii of 40 disjoint disks in the unit square | Disk coordinates |
| `open-heilbronn-triangle` | Maximize the smallest triangle area among 18 points in the unit square | Point coordinates |
| `open-erdos-autocorrelation` | Minimize the [autoconvolution peak](https://arxiv.org/abs/0907.1379) on 200 equal bins | Masses |
| `open-erdos-minimum-overlap` | Minimize [maximum overlap](https://arxiv.org/abs/2201.05704) with the complement on 200 equal bins | Relative heights |
| `open-distance-ratio-3d` | Maximize the minimum/maximum pairwise distance ratio among 24 points in the unit cube | Point coordinates |

The task file specifies the JSON format. At bash completion the runner snapshots changes to each participant's private `/workspace/candidate.json` (128 KiB maximum) into the host's `progress.jsonl`. Only these snapshots count. Intermediate writes within one command, private drafts elsewhere and unsubmitted project files are not scored. The actor is the submitter, not necessarily the sole author. The [construction checks](swarmorg/scoring.py) use exact decimal input and rational comparisons, including squared distances. A proof submission is **pending**, not a result, until independently accepted. A stronger bound on a stated subproblem is not a percentage of a conjecture solved or a claim of novelty.

See the [circle-packing stress rollouts](rollouts/luna-circle-packing-e0dde4e/) for results and independently checkable disk coordinates at N=16, 64 and 128. These three runs are separate from the pilot and formal study.

## Instructions for the executing agent

**Default assignment: pilot only.** After the study owner confirms the [model lineup](#model-lineup), run all 11 models at N=16 with up to 50 turns per participant. The pilot checks whether the turn cap interrupts coordination.

1. Check the gateway with one circle-packing rollout per model (11 rollouts).
2. Complete three repetitions of both `open-circle-packing` (construction) and `open-collatz` (proof) per model. That is **66 pilot rollouts total, including the first 11**.
3. Audit the evidence and send the results privately. Do not start formal collection.

Use a Linux host with Python 3.12, Docker and one OpenAI-compatible gateway. Run from the repository root in `tmux` or `screen`. Without `--execute` the CLI only previews. Use `--execute --allow-paid` only for the authorized scope. The CLI does not enforce the pilot requirement: an unfiltered live command can launch all 792 rollouts.

Start the pilot in a fresh `../swarmorg-pilot-50`. Reserve `../swarmorg-v5` for formal collection. **Keep these directories separate.** Filters and `--out` do not change the matrix fingerprint. Sharing a root or copying pilot archives into the formal root would cause pilot cells to be reused.

### Hard rules (do not change)

- Do **not** edit `config.json`, `swarmorg/*.py`, task definitions, or study budgets (`thinking_level`, `max_turns_per_agent=50`, `max_output_tokens=65536`, `cohort_seconds=3600`, `command_timeout_seconds=30`, `repeats=3`).
- Do **not** pass `--thinking-level`, `--max-turns`, or `--cohort-seconds` for this pilot or formal collection. Only a separately approved longer pilot may override `--max-turns`.
- Do **not** rebuild `swarmorg-sci:latest` after collection begins; the runner checks the resolved Docker image digest on every resume.
- Keep all credentials, `--model-map` files, `--config` pacing overrides, logs, `scratch_dir`, and `--out` directories **outside** this repository.
- Never delete or edit `index.json`, `invocations/`, `.swarmorg-scratch.json`, incomplete attempt directories, or orphan archive files.

### Step 1: Install, build the sandbox image, and pass offline CI

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-ci
```

Do not submit any API request unless `scripts/check-ci` exits `0`. Ensure the filesystem holding `--out` (and optional `scratch_dir`) has tens of GB of free space.

### Step 2: Configure the gateway and check all 11 model IDs

The gateway must support `/chat/completions`, tool calls, SSE streaming, usage reporting and a response `model` ID across all 11 models.

1. Set `OPENAI_BASE_URL` to the gateway base URL including its version path (for example `https://<gateway>/v1`), and set `OPENAI_API_KEY` or `OPENAI_API_KEY_FILE` (or pass `--base-url` and `--key-file`). For `https://openrouter.ai/api/v1`, the runner prefers `OPENROUTER_API_KEY` over the generic environment variables. An explicit `--key-file` still takes precedence.
2. Check all 11 catalog IDs in the [model lineup](#model-lineup) against the gateway's served model list (`GET $OPENAI_BASE_URL/models` or provider documentation). Confirm the selected routes accept the registered 65,536 output-token limit; provider limits can differ even for the same model.
3. If a deployment name differs, create a JSON file outside the repository (for example `../model-map.json`: `{"neon":"gateway/neon-deployment"}`) and pass `--model-map ../model-map.json` on **every** preview, run and resume command. This changes only the outbound request address. Duplicate keys, conflicting deployments and known model substitutions are rejected.

**Response identity:** For the example above, the gateway must report `google/gemini-4-neon` or `gemini-4-neon`, consistently throughout a rollout. Echoing `gateway/neon-deployment` alone does not qualify. Each successful stream must identify its model in at least one chunk. A missing, different or changing ID stops new requests, leaves the affected attempt incomplete and prevents its offending reply from invoking tools. The check verifies what the gateway reports; confirm the actual backend with its operator before collection.

<details>
<summary>Reference: prompt caching, usage and throughput</summary>

### Prompt caching and independent sampling

The common opening instructions precede each participant's identity. Every actor gets a fresh opaque routing key per attempt, kept across its turns and HTTP retries. Tools and earlier messages stay in order. The runner never substitutes a previous model answer for a new sample.

- `--prompt-cache auto` (default) uses [OpenRouter session routing](https://openrouter.ai/docs/guides/best-practices/prompt-caching) on its official endpoint. All models get `session_id`; only Claude gets the top-level ephemeral `cache_control` breakpoint. OpenRouter [full response caching](https://openrouter.ai/docs/guides/best-practices/response-caching) is explicitly disabled. A reported response-cache `HIT` stops collection before tool dispatch.
- Other compatible endpoints start with `prompt_cache_key`. If an endpoint returns `AH-Trace-Id`, `auto` adds [AxonHub thread and trace headers](https://github.com/looplj/axonhub/blob/unstable/docs/en/guides/tracing.md) to subsequent requests. For AxonHub use `--prompt-cache axonhub` on every preview and launch to request affinity from the **first** call. Each participant's task and tool loop get distinct, stable IDs, including across HTTP retries. Whether the upstream channel stays the same depends on the gateway.
- Use `--prompt-cache openrouter` for an OpenRouter-compatible proxy, `key` for just the body key, or `off` to omit prompt hints. This does not control implicit caching at the provider. If a proxy explicitly rejects the `session_id` body field in OpenRouter mode, the client uses `X-Session-Id` instead.
- On a custom gateway the first real request per model has up to 200 ms to reveal unsupported hints before peers fan out. There are no extra inference probes. The client drops only rejected hints for that model within the normal retry limit; `index.json` records `disabled_cache_fields`. Slow or late rejections may still affect concurrent calls.
- Hints do not guarantee a hit, and some providers charge for cache writes. The requested mode and opening prompt are part of the matrix fingerprint, not the random keys. **Start a fresh `--out` for this revision or a different mode.** Earlier archives remain available for offline analysis.

### Reading cache and throughput measurements

`index.json` reports per-model usage across the invocation, including billed failures and retries. `summary.json` and `analysis.json` cover responses returned to the runner for that attempt. The operator-only `metrics` on each `progress.jsonl` response records the actual hint names (never the session key), HTTP attempts, token counts, reported cost and latency. These fields are not sent back to the model.

- In `index.json`, `requests` counts HTTP attempts started locally. A `cancelled_requests` entry can mean cancellation before or after the gateway received the request. `cost_coverage` uses all attempts as its denominator; cache coverage uses `usage_records`. A partial cost subtotal is not a final bill.
- [OpenRouter usage](https://openrouter.ai/docs/guides/guides/usage-accounting) and other normalized `prompt_tokens` totals already include cache reads. Neither reads nor writes get added again. The runner also understands `input_tokens_details`, [DeepSeek hit/miss counters](https://api-docs.deepseek.com/guides/kv_cache) and native Anthropic read/write counters. Checkpoint scoring still uses full reported tokens.
- `performance.cache_read_fraction` is cached input tokens divided by all prompt tokens, not the fraction of requests with hits. `cache_hit_fraction` is the latter among responses reporting reads. Check `cache_read_coverage` and `cache_write_coverage` before comparing providers. Additive counters sum known values only; incomplete reports yield `null` for the overall read fraction or `performance.cost_usd`, not an assumed miss or free run.
- `mean_ttft_ms` starts at the final HTTP send and ends at the first nonempty SSE content, reasoning, refusal or tool payload. Non-streaming replies have no TTFT. `mean_http_ms` measures the final request; `mean_turn_ms` includes queueing and retries. Per-rollout output throughput uses total completion tokens over elapsed wall time, not single-stream decode speed. `bash_timeouts` counts sandbox timeouts, not all programs returning 124.

</details>

### Step 3: Mandatory pilot, first 11 rollouts

Preview the exact first batch. Keep the same gateway, `--model-map` if needed, cache mode and image throughout the pilot.

```sh
python3.12 -m swarmorg.run --tasks open-circle-packing --populations 16 --repeats 1 --out ../swarmorg-pilot-50
```

On a fresh root expect `total_cohorts = pending_cohorts = 11`, `max_agent_turns = 8800`, `max_turns_per_agent = 50` and `cohort_seconds = 3600`. Record `matrix_sha256`.

**Stop for lineup confirmation before the first live request.** Show the study owner all 11 preview entries as `alias → catalog_id → model_id → expected_response_ids`, including any version suffixes. Do not send credentials or the full gateway configuration. If a model is missing or mapped to a different version, report it; do not substitute another model. Once the owner confirms the lineup and pilot scope, run:

```sh
python3.12 -m swarmorg.run --tasks open-circle-packing --populations 16 --repeats 1 --out ../swarmorg-pilot-50 --execute --allow-paid
```

**Check before expanding:**
- Require exit `0`. In `../swarmorg-pilot-50/index.json`, check `completed == total == 11`, empty `stop` and `in_progress`, and `missing_usage_responses == 0` for every model.
- In `../swarmorg-pilot-50/analysis.json`, require one row per model with `complete == true`, `model_identity == "matched"` and `served_models` covering every response. Check the matrix and sandbox image digests.

If any check fails, **stop and report the affected model and reason**. Preserve partial attempts. Missing usage, identity errors and deadlines are not turn-limit stops. Do not disable spend guards, substitute models or raise the cap to work around a failure. After resolving the issue, resume only the affected stage with the same command and root. A changed gateway or mapping needs a fresh pilot root.

### Step 4: Complete the pilot, audit and stop

Preview the two tasks in the **same pilot root**. `--repeats 3` selects repetitions 1–3, not three additional runs.

```sh
python3.12 -m swarmorg.run --tasks open-circle-packing open-collatz --populations 16 --repeats 3 --out ../swarmorg-pilot-50
```

Immediately after Step 3 expect the same `matrix_sha256`, `total_cohorts = 66`, **11 `skipped_archived` and 55 pending** (`max_agent_turns = 44000`). On resume there may be fewer pending. Run the remaining pilot cells:

```sh
python3.12 -m swarmorg.run --tasks open-circle-packing open-collatz --populations 16 --repeats 3 --out ../swarmorg-pilot-50 --execute --allow-paid
```

Require exit `0`, `completed == total == 66`, empty `stop` and `in_progress`, and six complete, identity-matched rows per model. Check for missing usage in both `index.json` and the earlier ledgers in `invocations/`. If any check fails, stop and report as in Step 3. Repeat the Step 4 preview and require `pending_cohorts == 0` and 66 `skipped_archived`. Then run the [offline turn audit](#did-the-turn-cap-interrupt-communication):

```sh
python3.12 -m swarmorg.analyze ../swarmorg-pilot-50 --audit-turns --score --at-tokens 1000000 --json-out ../swarmorg-pilot-50/turn-audit.json
```

**Return the pilot report privately and stop here.** Include the pilot directory, commit, matrix and image digests, plus one row per model, task and repetition. Exclude credentials and private gateway settings.

- Report elapsed time, tokens, `stop_counts`, median turns and `turn_budget.stopped_by_cap / N`. A final answer on turn 50 counts as `reached_cap`, not `stopped_by_cap`.
- Report `turn_budget.communication.capped_on_fresh_read` and `read_send_read_with_followup`. Check the last five personal turns (46–50) for actual handoffs, verification or corrections. Give evidence of follow-up, not just message counts.
- Report the best construction at the common token checkpoint and at completion. Retain `not_reached` and `unknown_usage` as such. Keep proof claims pending until independent review; do not score them as zero.

**Budget recommendation:** For each model/task, keep 50 unless multiple repetitions show forced stops interrupting ongoing work. Flag those cases for a separate 60-turn comparison. Consider 80 only if the same problem persists at 60. Never extend an active rollout based on messages or scores.

Only with separate approval, repeat the Step 4 preview, run and audit for the approved model/task. Use `--models`, `--tasks`, three repeats and a fresh sibling root per cap (`--max-turns 60 --out ../swarmorg-pilot-60`, then at most `--max-turns 80 --out ../swarmorg-pilot-80`). Apply the cap only to `swarmorg.run`; analyze each root separately. Compare the same task at equal reported tokens.

### Step 5: Formal collection only after explicit approval

Wait for the study owner to review the pilot and freeze the budget across sizes and repetitions. N=16 alone does not establish adequacy at N=64 or 128. The current runner uses one cap per matrix, not automatic per-model calibration. If a different budget is requested, stop for a revised collection plan. The following commands are for the approved **50-turn** study only.

```sh
python3.12 -m swarmorg.run --out ../swarmorg-v5
```

On a fresh formal root confirm `protocol` is `"swarmorg-v5"`, `total_cohorts` and `pending_cohorts` are both `792`, and `max_agent_turns` is `2164800` (**2,164,800 agent-turns**, not a token or price estimate). Verify `max_turns_per_agent = 50`, `cohort_seconds = 3600` and the approved model IDs and fingerprint. All 792 rows must be pending.

To stage collection, run the ten-task comparison first and the stress extension separately:

```sh
python3.12 -m swarmorg.run --populations 16 64 --out ../swarmorg-v5 --execute --allow-paid
python3.12 -m swarmorg.run --populations 128 --out ../swarmorg-v5 --execute --allow-paid
```

Alternatively, this single command selects the full 792-rollout matrix, including N=128:

```sh
python3.12 -m swarmorg.run --out ../swarmorg-v5 --execute --allow-paid
```

No concurrency flags are required. Keep `--model-map ../model-map.json` if used in Step 4. Optional pacing/host overrides do **not** change `matrix_sha256`:
- Gateway-wide caps across all models in this process: `--gateway-initial-inflight`, `--gateway-max-inflight`, `--gateway-rpm-limit`, `--gateway-tpm-limit` (defaults: start at 128, grow to 512 simultaneous requests, unlimited RPM/TPM).
- Per-model caps: `--max-inflight`, `--rpm-limit`, `--tpm-limit` (default: 128 in-flight per model), or per-model overrides inside `--config ../pacing.json`.
- Scheduler / host overrides via `--config ../pacing.json`, for example `{"scheduler":{"cohort_concurrency":10,"max_agents_per_model":128,"max_concurrent_agents":512},"archiving":{"concurrency":2,"scratch_dir":"/fast-ssd/swarmorg-scratch"}}`. Keep `max_concurrent_agents` and `max_agents_per_model` at least `128` whenever `N=128` is selected.
- `--models`, `--tasks`, `--populations`, and `--repeats` can narrow a launch into the same `--out` (for example running one model family at a time).
- Only pass `--max-run-cost-usd` if you verified the gateway reports numeric `usage.cost`. Both this and `--max-run-tokens` stop **new** requests at the reported threshold, including retries. Concurrent requests already in flight can still incur charges. Use a provider-side cap for a hard spending limit.

### Step 6: Monitor and resume until `pending_cohorts == 0`

- Watch `../swarmorg-v5/index.json`. While running, it refreshes on transitions and every `scheduler.status_interval_seconds` (default 15) during long rollouts. Check `active_agents`, `sandbox_memory`, `gateway_concurrency` (actual `inflight` vs `current_limit`), per-model `usage`, `completed`, `in_progress`, `retry_history` and `stop`.
- If an invocation exits nonzero, inspect `index.json` (`stop`) and each incomplete attempt's `summary.json` (`reason`, `errors`, `finished`). Lower pacing caps if rate-limited or resolve host/disk errors, then **re-run the exact same Step 5 command** against the same `--out`. Completed archives are checksum-verified and skipped (`skipped_archived`); incomplete attempts stay untouched and retry in fresh `-attempt-NN` directories.
- If preflight stops with `Missing archive`, `Unpaired archive evidence`, `Missing started attempt`, or `Recorded scratch`, restore the missing file or remount the original scratch volume and preview again. Do not delete `index.json` to force a retry.

### Step 7: Final verification and handback

1. Repeat the preview for the selected scope (keep the same `--populations` and `--model-map` if used). Verify `pending_cohorts == 0` and every selected row has `status == "skipped_archived"`.
2. Rescore and checksum-verify every sealed archive offline:
   ```sh
   python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --json-out ../swarmorg-v5/matrix-summary.json
   ```
   Confirm exit code `0`, 660 cohorts after the main stage or 792 after both stages in `matrix-summary.json`, all `complete: true` and `model_identity: "matched"`. Check `served_models`, `sandbox_image_id` and `usage.missing_usage_responses`. You can repeat this command. An older top-level `summary.json` can stay in place; never replace an individual attempt's `summary.json`.
3. Return the entire `--out` directory (`.tar.gz` archives, `.archive.json` manifests, incomplete attempts, `index.json`, `invocations/`, `analysis.json`, `matrix-summary.json`, and `.swarmorg-scratch.json` if present; plus any unsealed external scratch directories) through the agreed private channel. Do **not** include API keys or credentials. Do not perform proof review unless asked.

## Concurrency, retries, and completion

**Concurrency.** The scheduler admits entire swarms, up to 512 active agents overall, 128 agents and 10 cohorts per model. It preserves each model's queue order and fits larger ready swarms first. As each sandbox closes, the slots become available for inference while a separate queue seals up to two archives at once.

`sandbox_memory` in the preview uses physical RAM and local cgroup limits; execution also checks Docker's memory capacity. The scheduler reserves each container's full limit, including the command and per-agent minimums, against 75% of the smallest detected capacity. For example, on a 16 GiB host the default 12 GiB pool fits one 8 GiB N=128 and one 4 GiB N=64 swarm, not two N=128 swarms. A pending swarm that cannot fit alone stops the launch before inference. This budget is per invocation, not shared between independent processes.

HTTP limits are separate and can be smaller than a swarm:

- Every HTTP attempt uses both model and gateway windows. Slot waiters enter in FIFO order. Token pacing uses estimated in-flight demand and reported usage, not a hard token cap. When a reservation is released, waiters recheck immediately. Known exhausted RPM/TPM windows also defer new sandboxes.
- The gateway doubles its startup window only after filling it and receiving a window of successful responses. Low-volume traffic alone cannot raise the ceiling for the next swarm. HTTP 429/503/529 slows the affected model (or the gateway for `X-RateLimit-Scope: global`). Each overload wave halves that limit once. Recovery grows by a quarter per clean window. Waiting through a cooldown consumes no HTTP slot.
- Inspect `gateway_concurrency` and each model's `usage[alias].concurrency` in `index.json`. `inflight` counts actual HTTP attempts, `queued` and `peak_queued` count slot waiters, and `reservation_waits` counts waits for estimated tokens, not rejected requests. A shared budget stop wakes queued callers without sending them.

**Retries.** Both levels are automatic, bounded and included in the same invocation's usage ledger. Either can incur additional charges.

- `--max-retries` (`max_retries`, default 8) counts HTTP attempts **including the first send** for one turn. Transient failures back off with jitter. On overload the client honors `Retry-After` or `retry-after-ms`, then falls back to rate-limit reset headers or bounded exponential backoff. A successful reply reporting an exhausted request or token window with a reset time also defers new sends.
- A partial stream never dispatches tools. With a spend threshold, an explicit rejection of `stream_options` triggers a JSON retry within the same attempt limit (`json_fallback` in the model ledger). A successful response or interrupted stream missing required usage still stops the run. Inspect `missing_usage_causes` for missing token reports; never assume missing usage means zero cost.
- `--max-attempts` (`max_attempts`, default 3) counts **fresh attempts per cell per invocation**, including the initial attempt. On startup failure, exhausted transient HTTP retries or sandbox RPC timeouts, the runner closes the sandbox, releases its slots, preserves the failed directory and queues a new `-attempt-NN` after backoff. The entire swarm starts fresh; no tool is retried in the previous attempt. `retry_history` records scheduled retries. Use `--max-attempts 1` to disable whole-swarm retries.
- A normal command timeout (exit 124), a swarm deadline, a permanent request rejection, export failure or operator cancellation is not a reason for an automatic fresh attempt. Credential/billing denials, spend stops, model identity errors and sealing failures stop new requests across models. An explicit resume starts a new invocation and its own budget.

**Completion.** A participant hitting `length`, `context_limit` or `content_filter` stops individually, without dispatching truncated tools. If these are the only stops across the entire swarm, the attempt is `all_participants_limited`: it remains incomplete, retains its evidence and does not count toward the matrix. Review `stop_counts` separately from scores: a completed rollout need not have a valid candidate. Older v5 records that incorrectly marked an all-limited cohort complete are flagged on analysis and block resume. Preserve those records and rerun only the affected cell in a separate output directory.

**Recovery guarantees.** The preview's `matrix_sha256` identifies the experiment, including the full roster, task source, tools and budgets. Filtering the matrix or adjusting request pacing does not change it. A different or missing experiment fingerprint or rebuilt `swarmorg-sci` image digest blocks reuse. The runner records `in_progress` in `index.json` before dispatch and while awaiting archival. On resume it checks selected cells against current and previous invocation indexes, including attempts on earlier scratch volumes:
- A verified archive and manifest are reused. A complete working directory can be sealed without inference, under a fresh name if either final file already exists.
- If recorded work is missing, or only one final file survives without a complete source, preflight stops **before any model calls**.

## Offline scoring and proof review

Collection requires no reviewer. The default `analysis.json` includes construction scores and pending proof claims. Both analysis paths reject duplicate completions, mixed v5 fingerprints and inconsistent sandbox images. Analyze each experiment root separately. `--json-out` writes reports atomically and refuses evidence, ledger and review-packet paths.

To [rescore](swarmorg/analyze.py) sealed archives without executing participant code:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --export-reviews ../proofs --json-out ../before-review.json
# After independent review:
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --reviews ../proofs --at-tokens 1000000 --json-out ../reviewed.json
```

`--export-reviews` publishes a new private directory only after the collection passes validation. Packets omit model, N and timing labels. The review copy replaces explicit participant names such as `Research114` with consistent aliases local to each proof. This is not general text anonymization: inspect other free-text clues before sharing. The sealed proof and candidate digest never change.

Have an independent subject expert check the exact statement, hypotheses, reasoning and claimed numerical bound. Change only `decision` (`accepted`, `rejected` or `pending`), `reviewer` and `reason`; both text fields are required for a decision. `--reviews` verifies the packet against the sealed proof, including exact text for older unmasked packets. Use only trusted operator files. Missing decisions stay pending. Neither automatic checks nor expert review establish optimality.

`progress.best_so_far` records strict improvements at their original observation time, with cumulative responses and tokens across **all** participants. `progress.best` is the strongest computed or accepted submission, even if overwritten later. No result is `null`, not zero. Inspect `progress.counts` for pending, invalid, rejected and duplicate entries. A result is provisional while reviews are outstanding.

Compare only like tasks under the same protocol. For a three-size comparison use the four common tasks. The per-agent turn cap gives larger swarms more total resources. `--at-tokens` adds a common checkpoint using gateway-reported total tokens of returned responses, including cached tokens, excluding in-flight calls and HTTP retries. Checkpoints strictly reached before any missing-usage response remain scored, while checkpoints at or beyond a usage gap report `unknown_usage` and checkpoints with pending proof reviews set `best` to `null` (`pending_review`). Compare `exact` rational values rather than rounded floats when breaking close ties. Use the invocation ledger for billing. Earlier archives retain only their historical project scores, never an inferred progress curve.

Communication metrics describe messages and reads. `targeted_lcc` includes mutual reads through public topic channels, not just private exchanges. File counts and filename matches do not establish research progress or peer review.

### Did the turn cap interrupt communication?

For registered v5 runs, `turn_budget.agents` reports each participant's actual model responses and stop reason. A turn can contain several tools. `reached_cap` includes final answers on the last turn; `stopped_by_cap` counts only `turn_limit`. A swarm deadline (`time_limit`) and individual command timeouts are separate.

For a deeper check, replay the existing evidence offline. This reads transcripts without running participant code or making API requests:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v5 --audit-turns --score --at-tokens 1000000 --json-out ../turn-audit.json
```

- `turns_after_first_read` counts actual subsequent responses, not unused budget. It is `null` if the participant never read a peer message. Empty reads, self-messages and rereads of the same ID do not count.
- `turn_budget.communication.capped_on_fresh_read` counts participants who received new peer information on the turn that exhausted their allowance, leaving no next response. `read_send_read` requires three distinct turns in order; `read_send_read_with_followup` also requires a response after the second read. These are opportunities for coordination, not evidence of adoption or authorship.
- Compare repeated rollouts within each model, task and size. Check whether new interactions, use of peer work or verified improvements still appear near the cap. Look for actual reuse or corrections before attributing a good score to self-organization. Do not extend individual runs based on communication or score.

Directory sweeps cover sealed archives. Inspect `index.json` and incomplete attempts separately: passing an individual attempt directory with a summary and final export reports its observed turns, with `communication: null` if incomplete. A different turn cap requires a separate pilot and output root.
