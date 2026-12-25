# SwarmOrg

## Bring your own agent

Use [the environment](swarmorg/environment.py) directly with your own model, memory and decision loop. Each member gets the same objective, project briefs and tools. Only the member ID differs. The two messaging operations are `send(to, body)` and `read()`.

From the repository root, preview a member's input without Docker, a gateway or credentials.

```python
import json
from pathlib import Path
from swarmorg import environment

bundles = json.loads(Path("examples/portfolio-bundles.json").read_text())
options = dict(tasks=bundles[0], population=8, config="examples/portfolio-short.json")
opening = environment.preview(**options)
print(opening["prompt"], opening["tools"])
```

For a live environment, supply a trusted Python factory `make_agent(member, prompt, tools)`. It creates a fresh async `step(results)` function for each member. The tool map gives each name's description and JSON parameters. The first call receives `[]`. Each later call receives only that member's previous tool results in order.

- Return a list of `(name, arguments)` pairs for one turn, such as `[("project_status", {})]`.
- Return a nonempty final answer string to finish that member's participation.

With the [sandbox image](#instructions-for-the-executing-agent) installed, the caller can use `summary = await environment.run(make_agent, out="../fresh-output", **options)`. The environment enforces sandbox, turn, shell and evaluation limits. The adapter runs on the host and owns inference, credentials, token accounting and spending limits. Send generated commands through `bash` for sandbox execution. Archives label the adapter `external-agent` and leave provider usage unknown. A [scripted test](tests/test_environment.py) exercises the interface without inference.

## Current research design

The [main portfolio experiment](#main-portfolio-study-with-a-solo-baseline) compares one solo agent with three conditions of eight members across all 12 tasks. Every team has one objective and chooses its own division of labor. Start with the offline preview. The [reallocation audit](#following-a-change-of-project) traces who worked on what, when a member changed course, and what peers could have influenced that decision.

The single-problem size pilot below is a separate historical protocol. Its scores do not identify how team size affects project allocation. Keep the two designs and their evidence separate.

## Historical single-problem pilot

> [!IMPORTANT]
> **Historical protocol, pilot only.** Compare **N=64 and N=128** across all three domains to decide whether the formal study should include N=128. Do not run `--formal` or change the budgets.
>
> **198 total** = all [11 models](#model-lineup) × 2 sizes × 3 tasks (`open-heilbronn-triangle`, `adrs-cant-be-late`, `ale-ahc002`) × 3 repetitions. **99 rollouts per size**, up to 50 turns per agent, adaptive 600-second idle watchdog with a 7,200-second hard ceiling. The loop guard stops after 10 consecutive identical tool turns.

1. **[Set up](#instructions-for-the-executing-agent).** Start on the latest `main` with a fresh `../swarmorg-pilot-n64-n128-t50`. Run `python3.12 scripts/prepare-benchmarks`, build the image and pass offline CI, including shared-file tracing. Keep the same commit, image and directory on resume.
2. **[Configure the gateway](#step-2-configure-the-gateway-and-check-all-11-model-ids) and preview:** `python3.12 -m swarmorg.run --pilot check --out ../swarmorg-pilot-n64-n128-t50`. Keep gateway flags on every run. Get the owner's approval for the 11 mappings and both sizes **before any paid call**.
3. **[Run 22 checks](#step-3-mandatory-pilot-first-22-rollouts)** (11 per size). After approval, add `--execute --allow-paid` to the preview command. If either size fails, stop and report it.
4. **[Complete the pilot](#step-4-complete-the-pilot-audit-and-stop).** Preview `python3.12 -m swarmorg.run --pilot complete --out ../swarmorg-pilot-n64-n128-t50`. Verify that it skips the 22 checks and schedules **176 more rollouts** (88 per size). Then add `--execute --allow-paid`.

**[Audit and stop](#should-the-formal-study-include-n128).** Require 198 archived and zero pending. Run `--audit-turns --score --benchmarks ../swarmorg-benchmarks-private`, return the 99 matched comparisons and evidence privately, then **stop and wait for approval**. The study owner decides whether to keep N=128.

SwarmOrg studies whether and how agents spontaneously specialize on open-ended optimization problems. Each single-problem rollout is one swarm working on one task with one model. The [opening prompt](swarmorg/tasks.py) asks members to work together for a single team score. It gives no guidance on roles or coordination.

Each member has a private submission file. The evaluator considers valid submissions from all members, including earlier versions. It selects the best mathematical construction by the exact objective and selects programs by development score before reporting held-out performance. Use a fresh output directory for this prompt revision and analyze earlier rollouts separately.

## Model lineup

[config.json](config.json) lists **11 models from 6 families**. Each model has 18 pilot rollouts, nine per size.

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

Verify both DeepSeek deployments: **V4.1 Flash 1017** and **V4 Flash** (listed as **0423** in the [OpenRouter catalog](https://openrouter.ai/api/v1/models)). No substitutions, shared deployment or `latest` aliases.

## Instructions for the executing agent

Compare how swarms organize without assigned roles, which specializations emerge and persist, and whether other members use the work. Keep organizational measures separate from the subsequent change in solution quality. Independent swarms permit matched comparisons. Their logs alone cannot identify effects of one swarm acting on another. Run from the repository root on Linux with Python 3.12, Docker and `tmux` or `screen`.

- Start in a fresh `../swarmorg-pilot-n64-n128-t50`. Keep keys, mappings, logs, scratch, private held-out benchmarks and outputs outside Git. Never overwrite attempts or edit ledgers.
- Keep the code, tasks, image and [budgets](config.json) fixed: native reasoning, `max_turns_per_agent=50`, 65,536 output tokens per request, 30 seconds per command, 600-second adaptive progress watchdog (`cohort_idle_seconds=600`), and 7,200-second hard ceiling (`cohort_seconds=7200`). No overrides or mid-run extensions.
- **Early exit:** allow 10 consecutive identical tool turns before stopping a loop. A change in calls, returned results or candidate resets the count. A final answer or refusal ends that participant immediately; never prompt them to continue.
- **Use `--pilot check` then `--pilot complete`.** Both include all 11 models at both sizes and reject selection filters. Commands without `--execute` are previews. The full pilot allows 950,400 agent-turns before retries, not a spending limit.

### Step 1: Prepare benchmarks, build the sandbox image, and pass offline CI

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
python3.12 scripts/prepare-benchmarks
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-ci
```

`prepare-benchmarks` fetches the ADRS-4 and ALE-Bench-4 public dev splits into `.benchmarks/public` (copied read-only into `swarmorg-sci:latest`) and writes held-out private test suites outside Git to `../swarmorg-benchmarks-private`. Require exit `0` and tens of GB of free disk space. CI exercises Linux `fanotify` tracing and all three task domains in Docker. Do not rebuild the image on resume.

**Upgrading the scorer for a new study.** Keep the previous checkout, image, benchmark directories and run evidence together for replay. The preparation script checks the pinned ADRS commit, four ALE-Bench archive digests, both file inventories and the bundled evaluator. With previous materials present, move both directories aside before preparing fresh ones. Only use `--force` to replace disposable benchmark directories. Rebuild the Docker image, run CI, and use a fresh output root. The clarified task contracts have new fingerprints. Scores from older task versions should be reported separately.

The image pins the direct Python dependencies and defaults SciPy's bundled HiGHS solver to one thread per process. The wrapper still applies explicit solver options. CI checks LP and MILP calls with 1, 64 and 128 concurrent users under sandbox limits. Rebuild for a new study and use a fresh output directory. The updated prompts, client and sandbox change the matrix fingerprint. Older archives remain available for offline analysis.

#### Benchmark editions

Benchmark v2 uses fixed public examples and a **calibration** split for CI and pilot scoring. Keep editions and manifests separate in analysis.

- CloudCast keeps the original 3/2 examples and adds 9/12 development/calibration scenarios. Three providers, four to six destinations, four to twelve partitions and different residual link capacities create choices between transfer price and time. Both the solver and the simulator use the same adjusted capacities. Sources are disjoint between splits.
- Transaction scheduling keeps the original 2/1 workloads and adds 6/12 development/calibration batches with different sizes, key concentrations, read/write ratios and transaction lengths. Each scheduling call still has three seconds. The isolated evaluator allows 45 seconds for the batch. Reports retain workload IDs, individual makespans and per-instance scores.
- The ALE evaluator measures elapsed time with a monotonic clock, retaining centisecond resolution, combined user and system CPU accounting and peak RSS. It uses Linux pidfds when available and short polling otherwise. Host load still matters near time limits.

### Step 2: Configure the gateway and check all 11 model IDs

1. Set `OPENAI_BASE_URL` including `/v1` and `OPENAI_API_KEY_FILE` or `OPENAI_API_KEY`. For `https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY` takes precedence over generic environment variables. An explicit `--key-file` overrides both.
2. Check `GET $OPENAI_BASE_URL/models` and the actual routes: `/chat/completions`, tools, SSE, usage, model identity and 65,536 output tokens must be supported. A catalog listing alone is insufficient.
3. If needed, add `--model-map ../model-map.json` to **every** `swarmorg.run` command. A mapping such as `{"neon":"gateway/neon-deployment"}` changes only the request address. Responses must consistently identify `google/gemini-4-neon` or `gemini-4-neon`, not just echo the deployment.
4. Keep `--prompt-cache auto` for OpenRouter. For AxonHub add `--prompt-cache axonhub` to every preview, launch and resume for affinity from the first request.

### Step 3: Mandatory pilot, first 22 rollouts

Preview the first Heilbronn repetition for every model at both sizes:

```sh
python3.12 -m swarmorg.run --pilot check --out ../swarmorg-pilot-n64-n128-t50
```

Expect `pilot_stage = check`, `total_cohorts = pending_cohorts = 22`, `pending_by_population = {"64": 11, "128": 11}`, `max_agent_turns = 105600`, `max_turns_per_agent = 50`, `max_identical_tool_turns = 10`, `cohort_idle_seconds = 600` and `cohort_seconds = 7200`. Record `matrix_sha256`.

**Stop for lineup confirmation.** Send the owner the 11 `alias → catalog_id → model_id → expected_response_ids` entries with version suffixes and the 198-rollout scope. Report any mismatch. Run only after approval:

```sh
python3.12 -m swarmorg.run --pilot check --out ../swarmorg-pilot-n64-n128-t50 --execute --allow-paid
```

**Pass criteria for both stages:**
- Exit `0`. In `index.json`: `completed == total == 22` for this stage, empty `stop` and `in_progress`, and zero `"response"` entries in `missing_usage_causes` per model (check earlier ledgers in `invocations/` too; recovered mid-stream retries are logged separately).
- In `analysis.json`: one row per expected cell, `complete == true`, `model_identity == "matched"`, `usage.missing_usage_responses == 0`, `served_models` covering every response, matching matrix and image digests.

**On failure, stop and report the model, N and reason.** Preserve partial attempts and spend guards. The preview lists `time_limit` and `idle_timeout` under `terminal_deadlines`. These cells stay out of both pending and successful counts. A deadline during `--pilot check` stops new admissions, allows active cohorts to finish and blocks expansion. Inspect the attempt summaries and all invocation ledgers even when `pending_cohorts` is zero. For recoverable failures, resume only the approved stage with the same command and root. A different gateway, mapping, cache mode, image or budget needs a fresh root and confirmation.

### Step 4: Complete the pilot, audit and stop

Use the **same pilot root**. Three repetitions of `open-heilbronn-triangle`, `adrs-cant-be-late` and `ale-ahc002` at N=64 and N=128 give **198 pilot rollouts total, including the first 22**.

```sh
python3.12 -m swarmorg.run --pilot complete --out ../swarmorg-pilot-n64-n128-t50
```

Expect `pilot_stage = complete`, the same `matrix_sha256`, **22 `skipped_archived` and 176 pending**, `pending_by_population = {"64": 88, "128": 88}` and `max_agent_turns = 844800`. A resume can have fewer pending. Live expansion requires all 22 verified checks.

```sh
python3.12 -m swarmorg.run --pilot complete --out ../swarmorg-pilot-n64-n128-t50 --execute --allow-paid
```

Apply Step 3 checks with `completed == total == 198` and nine rows per model at each size. Re-run the Step 4 preview: require `pending_cohorts == 0` and 198 `skipped_archived`. Audit and score offline (evaluating ADRS and ALE-Bench inside disposable `--network=none` Docker containers against `../swarmorg-benchmarks-private`):

```sh
python3.12 -m swarmorg.analyze ../swarmorg-pilot-n64-n128-t50 --audit-turns --score --benchmarks ../swarmorg-benchmarks-private --at-tokens 1000000 --at-tokens 5000000 --at-tokens 20000000 --json-out ../swarmorg-pilot-n64-n128-t50/turn-audit.json
```

### Should the formal study include N=128?

Pair N=64 with N=128 by **model, task and repetition**. Report both sizes side by side in each of the 99 pairs. Include failures and missing partners separately, not as zero scores.

- **Feasibility:** compare idle timeouts, hard deadlines, command timeouts, elapsed time, reported tokens and `performance.cost_usd` when available. Use the invocation ledgers for billing including retries.
- **Turns:** compare median turns, `stop_counts` and `turn_budget.stopped_by_cap / N`. An answer on turn 50 is not a forced stop. Inspect `turn_budget.agents` for unused turns, exit reason and time, repeat streak, unread messages at exit and `peer_messages_after_exit`.
- **Delivery.** A final answer or other permanent exit closes the participant's inbox. `send_message` reports `posted` envelopes and lists `direct_enqueued` and `direct_exited` separately. A message queued before exit can remain unread. `list_channels` shows exited participants. Every channel is public within its swarm.
- **Coordination.** Use `peer_readers_pct` for participants who received peer content through a read. `readers_pct` includes empty polls. Inspect `empty_read_calls`, `direct_exited_targets`, `dm_lcc`, `channel_lcc` and `public_lcc` separately. Legacy `targeted_lcc` combines DMs and channels. `channel_first_reads_by_scope` counts each message and peer reader once, distinguishing the combined inbox, channel filters and unknown scope.
- **Sequence.** Divide `turn_budget.communication.read_send_new_read_with_followup` by N. This requires a read, a later send, a later first read of a peer message published after that send, and another model response. Check content before calling this a reply or a correction. Compare with `capped_on_fresh_read`.
- **Shared files.** `timeline.jsonl` and transcript `_clock` stamps share one monotonic clock per swarm. `project_open` records the first open per actor, turn, path and inode by default. The optional shared-file history experiment uses command boundaries instead of turn boundaries. `project_close_write` observes a writable descriptor closing asynchronously, possibly with no edit. Stable snapshots up to 128 KiB include SHA-256, and other observations record the reason for a missing digest. Compare versions by path, inode and digest. Neither event alone establishes authorship or reuse. Legacy archives omit close tracking.
- **Outcome:** exact math score (`open-heilbronn-triangle`), held-out trace score (`adrs-cant-be-late`), and both raw private total and Human Elo (`ale-ahc002`) at 1, 5 and 20 million reported tokens and at completion. Report first feasibility, first public reference crossing and subsequent gains. Keep `not_reached`, `no_result`, `pending_eval`, `invalid_score` and `unknown_usage` distinct.

Flag where N=128 changes coordination or measurable gains across repetitions and where extra cost, queuing or forced stops make the comparison hard to interpret. Never extend a running swarm based on communication or score.

**Stop here.** Return the comparison, `turn-audit.json`, commit, matrix and image digests, pilot directory and any external scratch privately. Exclude credentials and gateway settings. Wait for the owner's N=128 decision.

---

<details>
<summary>Single-problem formal collection (separate approval required)</summary>

### Step 5: Formal collection only after explicit approval

Formal execution requires `--formal` and explicit `--populations`. Freeze one budget across sizes and repetitions. Use a fresh sibling directory. Pilot and formal fingerprints differ; never mix the archives.

**Optional six-task preview.** This balanced subset keeps two tasks per domain, including all three pilot tasks. It uses the same task IDs as the optional stress subset, here at the main sizes only. Expect 396 cohorts and 792,000 agent-turns. The full catalog remains available. A preview does not authorize collection.

```sh
python3.12 -m swarmorg.run --formal --populations 16 64 --tasks open-heilbronn-triangle open-cap-set adrs-cant-be-late adrs-txn-scheduling ale-ahc002 ale-ahc004 --out ../swarmorg-six
```

**Fresh evaluation cases.** After freezing the study design, seal once outside the repository. Use the resulting directory for all formal arms and record its manifest SHA-256. Keep CI on the default calibration directory.

```sh
python3.12 scripts/prepare-benchmarks --seal-from ../swarmorg-benchmarks-private --private-out ../swarmorg-sealed
```

The new directory contains 12 fresh CloudCast scenarios with unseen senders and 12 new transaction batches. Neither includes legacy or calibration cases. The seed and parent digest stay in the private manifest. Store that directory for reproducibility. Public materials and all other tasks stay fixed, so other tasks' previous test exposure must still be disclosed. The command refuses to overwrite a destination. Select the sealed edition with `--benchmarks ../swarmorg-sealed` when scoring and use a new report path.

Preview the maximum matrix, including the optional extension:

```sh
python3.12 -m swarmorg.run --formal --out ../swarmorg-v5
```

Verify the approved IDs and fingerprint, `swarmorg-v5`, all 990 cells pending, and that `max_agent_turns` is `2851200` (**2,851,200 agent-turns**, not a token or cost estimate). Preview each approved selection without `--execute --allow-paid` before running it.

Main study only (792 rollouts):

```sh
python3.12 -m swarmorg.run --formal --populations 16 64 --out ../swarmorg-v5 --execute --allow-paid
```

Optional extension (198 additional rollouts). **Skip unless the owner explicitly approves N=128 after reviewing the pilot.**

```sh
python3.12 -m swarmorg.run --formal --populations 128 --out ../swarmorg-v5 --execute --allow-paid
```

### Step 6: Monitor and resume until `pending_cohorts == 0`

Watch `index.json` for `in_progress`, `completed`, `retry_history`, `usage` and `stop`. Investigate failures in each attempt's `summary.json`. Restore missing evidence or scratch before resuming the same command. Never delete the index to force a retry.

### Step 7: Final verification and handback

Repeat the selected preview; every row must be `skipped_archived`. Verify and score the sealed archives offline:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --benchmarks ../swarmorg-benchmarks-private --audit-turns --json-out ../swarmorg-v5/matrix-summary.json
```

Require exit `0`, 792 rows after the main stage or 990 after both, all complete and identity-matched with full usage. Return the entire output and scratch privately, including failed attempts and ledgers. Never replace individual summaries or include credentials.

</details>

<details>
<summary>Reference: caching, limits, retries and recovery</summary>

- **Caching:** [OpenRouter](https://openrouter.ai/docs/guides/best-practices/prompt-caching) gets `session_id` and Claude gets ephemeral `cache_control`. [Response caching](https://openrouter.ai/docs/guides/features/response-caching) is disabled; a reported `HIT` stops collection. Other gateways get `prompt_cache_key`. `auto` adds [AxonHub headers](https://github.com/looplj/axonhub/blob/unstable/docs/en/guides/tracing.md) after detecting `AH-Trace-Id`. Routing IDs stay stable per actor and attempt. Hints do not guarantee hits.
- **Usage:** `index.json` covers the invocation, including retries; `analysis.json` covers delivered responses. Check `disabled_cache_fields`, `missing_usage_causes` and coverage. `cache_read_fraction` measures prompt tokens, `cache_hit_fraction` measures responses. Never add cached tokens twice ([OpenRouter](https://openrouter.ai/docs/cookbook/administration/usage-accounting), [DeepSeek](https://api-docs.deepseek.com/guides/kv_cache/)).
- **Time limits.** Model output deltas, completed responses and tool returns reset the 600-second idle watchdog. Heartbeats and role-only deltas leave it unchanged. The 300-second HTTP send limit and 7,200-second swarm ceiling remain fixed. A fresh shell runs each command for up to 30 seconds. Use `timed_out` to distinguish an enforced timeout from a program exiting 124.
- **Gateway faults.** Three consecutive transport failures, interrupted streams or 408/502/504 responses pause the affected model for at least three seconds. Connection failures and explicitly global errors affect the shared gateway. One queued request tests recovery before concurrency grows. No synthetic inference is sent. Review `timeout_stages`, `last_timeout`, `cancellation_stages` and `last_cancellation` per model. In `progress.jsonl`, `admission_ms` includes preparation and queueing before the delivered attempt. `ttft_ms` and `last_output_ms` are relative to its HTTP start.
- **Concurrency:** whole swarms share 75% of detected memory, up to 512 agents overall and 128 per model. HTTP slots are separate. The gateway starts at 128 and doubles on sustained full use up to 512. Each 429/503/529 wave halves the affected window once. Successful windows restore it by a quarter. Check `gateway_concurrency` and each model's `concurrency` in the ledger.
- **Retries:** up to 8 sends per turn and 3 fresh attempts per cell per invocation, including the first. Transient failures respect `Retry-After` and reset headers. Partial streams never dispatch tools. A command timeout, idle timeout or deadline does not trigger a new attempt. Billing or identity failures stop new requests.
- **Spend:** `--max-run-tokens` and `--max-run-cost-usd` stop new sends on reaching the threshold or missing required usage. The latter requires numeric `usage.cost`. In-flight calls may still be billed. Use a provider-side hard limit.
- **Recovery:** re-run the same selection after resolving the failure. Verified archives are skipped; partial attempts remain separate. Restore any missing evidence or scratch first. A swarm stopped entirely by length, context or content filters remains incomplete.

</details>

<details>
<summary>Reference: study design and offline scoring</summary>

## Experiment

The formal study has **792 rollouts** at N=16 and N=64 across **12 automatically verified tasks balanced 4+4+4 across three domains**. With the optional N=128 extension (6 tasks, 2 per domain) it reaches **990 rollouts**: 11 models × 30 task–size combinations × 3 independent repetitions, excluding the pilot. N=128 accounts for 1,267,200 of the full 2,851,200 possible agent-turns (44%).

| Agents per swarm | [Tasks](swarmorg/tasks.py) | Rollouts |
| ---: | --- | ---: |
| 16 | All 12 tasks (4 Math + 4 Systems + 4 Heuristic) | 396 |
| 64 | All 12 tasks (4 Math + 4 Systems + 4 Heuristic) | 396 |
| 128 | `open-heilbronn-triangle`, `open-cap-set`, `adrs-cant-be-late`, `adrs-txn-scheduling`, `ale-ahc002`, `ale-ahc004` | 198 |

## Persistent multi-project environment

Use `--portfolio` to put the selected projects in **one cohort with one team score**. All participants have identical permissions, a private workspace, a shared directory, an offline Git remote and native messaging. The environment assigns no teams, roles, projects or approval procedures. Members can move between projects without resetting conversation history, files, identity or budget.

This separate study is opt-in. The single-task matrix, T50, pilot, turn ablation and independent comparison retain their original selection and stopping rules. Build the updated image with Git as in Step 1. Use a fresh output root because the runner and sandbox fingerprints have changed. Keep the original checkout and image for resuming existing attempts.

Preview a single cohort with two projects open at the start and a third opening after 120 seconds. This command makes no model calls.

```sh
swarmorg-run --portfolio --config examples/portfolio.json \
  --tasks open-heilbronn-triangle adrs-cant-be-late ale-ahc002 \
  --models haiku --populations 16 --repeats 1
```

The same input builder supports all 12 catalog tasks. Each selected population must support the whole list. The runner omits the optional stress population if it cannot cover every project, and rejects explicitly requested incompatible sizes. The normal formal collection, gateway and billing gates still apply. The example defines no new pilot.

### Workspace and evaluation

- The opening prompt includes a compact project index in the registered order. Each row gives the ID, title, metric, direction, public target, submission path and any opening delay. The four main conditions share the same order, equal weights and targets. The prompt gives no assignments. Reaching all targets leaves the main study open for improvements.
- The index marks approximate targets with `≈`. Exact thresholds and scoring details remain in `/workspace/task.md`. Resolve an open project directly with `project_status(task=...)` or read `/workspace/<ID>.md` for projects available at the start. A delayed brief becomes available through `project_status(task=...)` at its scheduled offset. Every member sees the same schedule. Until release, the corresponding public benchmark directory is masked inside each private mount namespace. The first shell started at or after release sees the files. A running command keeps its original view. Project names, metrics, the manifest and common evaluation code remain public.
- Shared files are under `/var/tmp/exports/project`. The empty bare repository at `/var/tmp/exports/project/shared.git` supports local clones, branches, pushes and pulls. Each account has its own Git identity by default. Commit author strings can be changed. The project archive preserves the repository, reflogs and reachable history. The timeline records account-attributed opens, writable closes and observed loose ref object IDs when available. A writable close alone cannot identify a writer or prove a push succeeded.
- Only `submit_evaluation(task=...)` submits a version in this mode. It snapshots that member's private file immediately and returns a job ID. Later edits cannot change the bytes under evaluation. Identical content within the same project shares one job. Calls within a reply execute in order. Other members and workers continue concurrently. Local experiments and Git commits do not submit anything.
- The queue runs exact verifiers or isolated public-only Docker workers. The default is one worker, two pending jobs per member and 15 seconds from computation to delivery. Each code worker reserves 4 GiB in the scheduler. The worker slot is released before the delivery delay. Members can inspect a job via `project_status(job_id=...)`, keep working, or call `wait(seconds=...)` for a message, project opening, result or timeout. Passing a job ID waits specifically for that job. Both status and wait treat an empty or whitespace-only job ID like an omitted ID. An unknown nonempty ID remains an error. Only the submitter sees raw evaluation errors. A wait consumes one tool turn with no polling requests. Waiting and pending evaluation suppress the idle watchdog while the hard cohort deadline remains in force.
- When everyone still active is waiting, all projects are open and no jobs are pending, general waits return `no_pending_events` together. A pending result, unread message or scheduled project opening can still wake a waiter normally. A final answer closes only that member's participation. Pending jobs can finish after the submitter leaves. A cohort ends after all members exit and jobs drain, subject to the original deadline. Cancelled and undelivered jobs never set records.

The live board shows the raw best quality and normalized `public_points` for each project. The mean of the points is `public_team_score`. The flag `scoring_open` tells participants whether a new submission can still score. Once the remaining time is at most the fixed delivery delay, this flag turns false and the queue declines new versions. Existing versions can still be reused and pending results can arrive until the deadline. Queueing and computation also take time, so an open window never guarantees delivery. In a locked experiment, acceptance can close scoring for new versions before earlier jobs finish and `delivery_final` becomes true.

Every tool reply carries the current board. When native unread badges are enabled, an outstanding message count also appears on non-shell replies. Only reading messages marks them read. A change during inference can first appear in a later tool reply.

- Each project's `pending_jobs` counts distinct versions. When positive, `pending_by_state` splits them into `queued`, `running` and `awaiting_delivery`. A freshly submitted job can briefly show as queued even with a free worker. `oldest_queued_seconds` gives the oldest current wait in whole seconds. Completed computation releases the worker immediately. Results remain unavailable until delivery.
- `portfolio.since_last_reply` reports changes by project since this member's previous tool reply, including their own activity. Zero entries are omitted. `submitted` counts new versions, `delivered` counts verdicts, `invalid` counts invalid verdicts and `public_team_delta` sums the points gained. `max_queue_wait_seconds` gives the longest wait for a worker that ended in the interval, in whole seconds.
- `duplicate_versions` counts a version once, the first time a different member submits identical bytes for the same project. Reuse shares the original job and its public result, even if another version leads at delivery. Raw errors stay with the original submitter. `matched_best` counts exact quality ties with the incumbent at delivery. Neither signal identifies a method, assigns work or reveals private drafts.

For a valid delivered job, `project_status(job_id=...)` reports that version's `public_points`, whether it was `selected_on_delivery`, and the resulting `public_team_delta` at that instant. A first solution can add points, a better version adds only the difference divided by the number of projects, and a tie replacement adds zero. A later result can change the current selection without rewriting these values. The worker never supplies private test feedback during the run.

### Minimal messaging

All portfolio examples and the `--portfolio`, `portfolio_study` and `portfolio_coverage` command lines default to `"comms": {"minimal": true}`. This also applies to partial overrides that omit the flag. The interactive condition has two communication tools. Each member starts with the same permissions and the same team objective.

- `send(to, body)` addresses one peer, comma-separated peer IDs, or `all` alone. Recipients see the sender, this message's recipients and the body. The sender's own address is ignored. Success requires delivery to at least one other active inbox. Unknown IDs or a mix of named IDs and `all` fail before posting. Only the sender sees any `direct_exited` addresses. Other active recipients still receive their copy. The first 8,000 characters must contain nonblank, valid UTF-8 text. Longer messages return `body_truncated` to the sender.
- `read()` returns unread messages in order and marks the returned messages read. A page holds up to 30 messages within the character budget, always including the first match. `remaining_unread` counts the rest. A badge shows only the reader's unread count. A message wakes general waits only for recipients with unread mail.

The interface has no topics, invitations, group addresses, membership lists or automatic subscriptions. Repeating a recipient set has no effect on later delivery. Shared storage, Git and public evaluation feedback keep their existing visibility. The operator archive retains global order, recipients and read receipts. Transcript `_message_ids` link minimal tool results to the archive without exposing global counters to participants.

The single-task catalog keeps `comms.minimal` false for the original messaging interface. Set it explicitly to false in a copy of a portfolio configuration to compare interfaces. Python callers loading partial settings can use `settings.load_config(path, for_portfolio=True)`. Solo, independent and artifacts conditions always omit messaging. The switch is recorded in the plan and registration and changes the interactive tools and input fingerprints. Use a fresh run directory.

### Four-model portfolio preview

Portfolio commands accept `opus` (`anthropic/claude-opus-5.5`), `sonnet` (`anthropic/claude-sonnet-5.5`), `astra` (`openai/gpt-6.3-astra`) and `sol` (`openai/gpt-6.1-sol`). Extra aliases require explicit selection. The original single-task `--pilot` roster and sizes stay fixed.

This read-only preview rotates one deployment per bundle. Four teams cover 12 projects in total. Each deployment sees a different triple, so this design checks the environment and cannot rank the models. To preview the same inputs for each deployment, run the preview separately with each alias.

```bash
python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-short.json \
  --bundles examples/portfolio-bundles.json --models opus sonnet astra sol
```

Check the deployment IDs against the intended gateway before collection. The preview reads local settings only. Use [the T50 coverage configuration](examples/portfolio-t50-coverage.json) for the longer horizon with the same tools and scoring.

### Optional asynchronous shell

Set `portfolio.async_shell` to `true` to let a member use non-file tools while a long command runs. The default is `false`. [The asynchronous T50 example](examples/portfolio-t50-async-shell.json) differs from [the synchronous example](examples/portfolio-t50-coverage.json) only in this flag. The setting is registered for the whole cohort. It changes the environment and tool fingerprints without changing the goal, project order or permissions.

- If the last tool in a response is `bash` and the command is still running after 3 seconds, the reply includes `shell_running.turn`. Earlier tools in the response and commands in the last two turns finish synchronously to preserve call order and final feedback.
- A member can use status, messages when enabled, or `wait` during execution. A general wait also wakes on that member's command finishing. A wait for a specific evaluation still waits for that evaluation or its timeout. The member's first tool reply after completion includes a private `shell_result` with the launch turn, exit status and bounded output. The event creates no model request. Reading a result in a later response uses the usual turn budget.
- Each member has one shell execution slot. Another bash or submission by that member waits for completion before running or taking a snapshot. Execution time counts against the launch response. The original command limit, per-response budget, process and memory limits, evaluation workers and hard cohort deadline are unchanged. A participant who finishes early gets no further turns. Already launched commands drain within their original limits.
- The timeline marks a returned but running command with `shell_yield`, records `shell_end` on its launch turn and links the result to the receiving tool with `shell_return`. File reads retain their original command turn. A shared-file handoff becomes observable when the successful command's output reaches the reader.

### One score and completion evidence

Each project uses the quality metric and positive target in [the baseline table](swarmorg/baselines.json). A configuration may override a target with a positive number or exact fraction. Code projects use the listed quality field when available, otherwise the split score. Totals are scaled to the reference case count so a larger held-out split does not inflate performance. The best public quality across **all** members selects a version for each project. The first version wins exact ties by default. On the first submission of a new version, any member can pass `replace_if_tied_with` with that project's incumbent job ID. An exact tie replaces only that specific incumbent if it is still selected on delivery. A nomination never admits a worse result or changes a previous submission. Private tests run only offline and never affect selection.

The public board always uses the registered targets. They determine acceptance, tie handling and delivery eligibility. On offline replay, each code project instead uses the quality of its [frozen reference program](swarmorg/reference_programs) on the **same private split** as the selected submission. This applies even when the study overrides a public acceptance target. Exact projects have a single instance and retain their registered targets. The same metric, direction and case-count scaling apply to both sides. A target-quality result contributes 50 points on its own split.

Reference source bytes must match the digest in `baselines.json`. The evaluator caches the result under the private manifest, image, evaluator digest, project, split and program digest. A missing, invalid or nonpositive reference stops scoring. No private data, reference scores or source files enter the cohort. The public trajectory, score and selected versions are unaffected by offline outcomes.

For quality `x` and target `t`, use `d = (x − t) / t` for maximization or `d = (t − x) / t` for minimization. Valid results contribute `50 + 50d / (1 + |d|)` points. Missing and invalid results contribute zero. The team receives the arithmetic mean across every listed project. The public score is provisional. Use `swarmorg-analyze ROOT --score --audit-turns --benchmarks ../swarmorg-benchmarks-private --json-out REPORT.json` for code portfolios with the matching image. A missing private evaluation leaves the affected score pending.

In each scored portfolio report, `progress.normalization` identifies the scale (`swarmorg-split-reference-v1`) and records the per-project reference values as exact fractions. Keep the benchmark edition and manifest with the report. An analysis without a private evaluator leaves private denominators unavailable. Legacy v1 and v2 journals replay their original selection and locking rules. Regenerate old offline scores and checkpoints before comparing them with current results. Reports with different reference scales or private splits cannot be pooled.

The only final score is `progress.team_score`. To distinguish coverage from refinement, `incremental.projects_with_valid_results` counts first valid records and `incremental.within_project_improvements` counts strict improvements beyond them. `selection_improvements` retains the team-wide definition, including filling another project's empty slot. Tie replacements are separate, including at token checkpoints.

The default [configuration](config.json) opens all projects immediately and keeps scoring after acceptance. Each project is accepted on its first delivered result meeting its public target. The [example](examples/portfolio.json) sets `freeze_on_acceptance` to true. When all projects are accepted the eligible submission set closes. Already queued versions can still update the selection if delivered by the common deadline. The board marks delivery final when those jobs settle. Journal order resolves events with the same millisecond timestamp. Legacy v1 replay preserves immediate locking. Further work, messages and tests remain available within the original budget. No follow-up instruction, extra turns or mandatory activity are added.

`progress.jsonl` records submission hashes, immutable text, queueing, computation, delivery and cancellation. The analyzed `portfolio` block separates per-project acceptance times, all-project acceptance, each member's first tool reply containing that notice, and responses after that notice. A response already in flight may finish after acceptance without prior exposure. Runs ending before acceptance have no post-completion opportunity. Distinguish voluntary exit, a turn cap and the cohort deadline when comparing these observations.

### Main portfolio study with a solo baseline

Preview the [four conditions](examples/portfolio-main.json) without creating the output directory or contacting a model.

```bash
python3.12 -m swarmorg.portfolio_study --config examples/portfolio-main.json \
  --bundles examples/portfolio-bundles.json --models terra sol --populations 1 8 \
  --seed 7281 --out ../portfolio-main
```

Each [bundle](examples/portfolio-bundles.json) has three simultaneous, equally weighted projects and one score. The four disjoint bundles cover all 12 tasks. There are no prescribed owners, roles, channels or teams within the group. One block holds the model, project order, repeat and environment fixed. It contains four fresh runs.

| Condition | Members | Shared files and Git | Peer messaging |
|---|---:|---|---|
| solo | 1 | no | no |
| independent | 8 | no | no |
| artifacts | 8 | yes | no |
| interactive | 8 | yes | yes |

All conditions use a public results board, two program evaluation workers, a separate serial queue for exact checks, 5 seconds of additional delivery delay and 45 seconds of cumulative bash time per response. Acceptance leaves the score open. Each participant gets up to 50 responses within the common 7200-second deadline. The solo comparison measures scaling at fixed per-member turns. Aggregate tokens can differ. The three N8 conditions isolate access to files and messaging **given** public feedback, deduplication and queue delays. Files can carry messages. No history event is injected.

The main and T50 coverage configurations set `portfolio.dev_case_workers` to 2. Each program worker can grade two independent inputs concurrently within its existing 4 GiB container. The ALE backend compiles once, checks all 20 public cases, enforces CPU, wall and memory limits separately and reports scores and errors in input order. ADRS keeps its sequential solver calls and shared state. Local quick checks and private grading remain serial. Other configurations default to 1.

Allow for four simultaneous case processes per active team in addition to shell work. Host contention can change the output of time-budgeted searches and cause timeouts. Keep CPU capacity and settings comparable across conditions. The new worker changes the benchmark manifest. Prepare a fresh benchmark pair, rebuild the image and use a fresh run root as described in Step 1. Retain previous assets with their original runs.

Three repeats rotate project positions. The launch order balances arm positions across bundles. The default preview has 24 matched blocks, 96 runs and at most 30,000 responses. A seed controls order only. Collection also requires a gateway, credentials and `--formal --execute --allow-paid`. Use `--max-blocks` for bounded collection. A `PAUSE` file stops launches between blocks. Resume with the original arguments, environment, image and plan. The older single-portfolio CLI below stays separate.

#### Offline ownership and paired comparisons

Add `--analyze` to the same preview command for a collected root, retaining its gateway URL for fingerprint matching. This reads seals, checks the plan, prompts, clock, image and communication permissions, and prints member-by-project evidence and within-block differences. Partial blocks list missing arms and have no contrasts. For any single historical archive, use `python3.12 -m swarmorg.analyze ARCHIVE.tar.gz --score --audit-turns --json-out ../report.json`. Neither command calls a model. Public updates and selection do not establish private-test improvements.

- `ownership.projects` includes every member, delivered distinct versions, valid submissions by half, first selection, subsequent strict gains, explicit tie replacements, repeat submitters and final selection. Submission credit identifies who submitted a version. Authors and collaborators can differ.
- `submission_continuity` compares each member's early and late project shares by dot product. Average over members with valid submissions in both halves and subtract the exact mean over all permutations of late member profiles. At least three such members are required. This controls for common project popularity and gives each eligible member equal weight.
- `work` counts successful local technical responses with exactly one identifiable project in the command or directly invoked script. It reports ambiguous and unattributed responses separately. A member needs three labeled responses per half. Compare late work on the unique early favorite with the same identity shuffle among eligible members. Flag persistence when a unique favorite recurs with at least two observations and a share at least 15 percentage points above pooled eligible peers in each half. Insufficient evidence and solo peer comparisons return null. Report label coverage by condition.
- Split at the midpoint of the registered turn cap, using the submitting member's turn for attribution and delivery order for changes to the public board. Compare matched runs, keeping proposals, actual receipt, subsequent action and reuse as separate process evidence. Preference alone cannot establish coordination.

### Following a change of project

Use the same sealed archive in all commands. Keep message exports and coding sheets private and outside Git. These commands are read-only and never run submitted code.

```bash
python3.12 -m swarmorg.reallocation "$ARCHIVE" > ../behavior.json
python3.12 -m swarmorg.reallocation "$ARCHIVE" --export-messages > ../messages.json
python3.12 -m swarmorg.reallocation "$ARCHIVE" --annotations ../labels.json > ../review.json
```

The default report follows each member's valid submissions in submission order. Count changes from the first to second submission among members with two, report their number, and inspect subsequent switches and returns separately. The paired study also reports these measures. Unobserved intentions in no-message arms stay missing. Match rates alone cannot identify adoption.

For message-enabled runs, code commitments and directed project proposals from the message export before consulting outcomes. The export includes message bodies and receipts. It omits grade and submission tables, although messages themselves can mention results. The label format below uses illustrative identifiers. Substitute actual archive, message, member and project identifiers. One row may contain both a commitment and proposals to other members.

```json
{
  "archive_sha256": "<archive digest>",
  "through_turn": 15,
  "labels": [
    {"id": "m000001", "commit": "project-a"},
    {"id": "m000002", "propose": {"member-2": "project-b"}},
    {"id": "m000003", "commit": "project-b", "accept": "m000002"}
  ]
}
```

- Record a commitment for a definite intended project. Exclude exploratory reading, hypothetical offers and changes of method within a project. Record a proposal only for a specific peer and project. Omit the sender from its own proposal. Use `accept` only for explicit adoption language. Use `crowding: true` on a commitment if the actor cites imbalance or unmet coverage. Label the full chosen horizon including conflicting plans, reversals and confirmations.
- An explicit change requires a different prior commitment, a matching proposal read after the earlier decision, and an acknowledgment in a later response. The analyst codes meaning. The program checks recipient, project and order. Earlier exposure, agreement without attribution, self-directed rebalancing and unexplained changes stay separate. A member can respond to others' intentions without following an assignment. A matching commitment before receipt is a confirmation at most. The proposal table includes unread and non-adopted proposals. Multiple proposals can refer to one choice.
- Audit realized switches across the entire run separately. An optional top-level `switches` list links the first new submission in each transition to a self-initiated proposal, a peer cue, or both. For example, `{"after":"j9","target":"project-b","initiative":"m000020","cue":"m000025","cue_type":"method"}`. Use `request` for a directed assignment, `method` for a suggestion about how to work and `general` for an open invitation. A prior offer or technical action establishes existing interest. A cue arriving first still needs semantic review. Do not infer autonomous intent from a missing cue. `after_notice` requires a later response than the member's completion notice.
- For a file-based proposal, add a `files` list containing the exact text (including final newline), `write_seq`, `author` and `propose` mapping. Use an empty `labels` list in a file-only arm. The audit checks the close hash, process, inode, author open, peer open and rendered shell result separately. This stricter test can miss truncated, transformed or verbalized content. Temporal alignment with a file is never coded as explicit assent.
- Subsequent contributions must occur in a later response, before the next coded change. Track any preexisting target work, returns to earlier choices, strict public gains and final selection separately. The stable submission criterion requires the target to be the member's unique most frequent project in each half, with valid submissions in both after the change. Complementary coverage also requires a strict improvement on it and a different member with stable submissions and an improvement on another project. Report non-submitters and the sensitivity to technical labels.
- An improving relay uses an exact open of another member's valid version followed by a distinct, improving same-project submission with at least 30 distinctive identifier-bearing 16-token windows covering at least 10% of its windows. Other members' earlier submissions are excluded from the source fingerprint. This measure misses non-textual reuse. Early reciprocal direct-message components and later repeated ties are computed without using project assignments. Compare late project agreement on these edges with all eligible pairs in the same run. Early shared interests can explain both contact and later agreement. Neither graph components nor file matches alone establish specialization or causal effects.

### Matched portfolio resource study (legacy triplets)

Use one group objective, identical project materials, the same public board, queue and budgets. The three conditions vary only the available resources.

| Condition | Common board and evaluation | Shared files and offline Git | Messaging |
|---|---|---|---|
| independent | yes | no | no |
| artifacts | yes | yes | no |
| interactive | yes | yes | yes |

The independent condition retains indirect information through public results and shared queue delays. The artifacts condition permits communication through files, including notes. Compare artifacts to independent for the effect of access to shared storage, and interactive to artifacts for the additional messaging interface. The environment supplies no roles or subgroup assignments.

Preview the [unlocked example](examples/portfolio-study.json) with three repeats per model. It retains the previous field study's geometry target and 120-second delay for the third listed task, regardless of its presentation position.

```bash
python3.12 -m swarmorg.portfolio_study --config examples/portfolio-study.json \
  --models terra sol --populations 16 --repeats 3 --seed 12973 \
  --tasks open-heilbronn-triangle adrs-cant-be-late ale-ahc002 \
  --out ../portfolio-study
```

The seed controls the shuffled blocks, launch order and rotated presentation within each model. It does not replay model samples. All three arms in one block see the same order. Each arm has its own sandbox, queue, clock, and archive. Across two models and three repeats each, the three-project example uses every presentation order once. Select any supported project set with matching release and target keys. Execution requires an explicit gateway, credentials, `--formal --execute --allow-paid` and an external output root. The study requests `service_tier=default`. It verifies each sealed archive against its plan, audits turns and rejects unplanned messaging or shared workspace activity in the isolated condition. Resume only from an unchanged plan with the same image. Compare completed blocks at the team level.

### Environment diagnostics before replication

Run `python3.12 -B -m unittest discover -s tests -p 'test_portfolio_coverage.py'` to check all catalog projects across resource conditions, including delayed release, brief consistency and threshold scoring. This takes no model calls. The full CI suite also exercises real evaluators. For code tasks, the portfolio uses the metric shown in task.md. The heuristic score is the mean case score times the reference case count. SQL uses prefix hit percentage. Standalone scoring retains its own definitions.

For a single pass over the catalog, preview four interactive teams of eight participants. Each has one team score across three simultaneously available projects, at most 15 turns per participant and 900 seconds including evaluation. There are no assigned project owners. The bundle file must partition the full catalog exactly once. Model aliases rotate in command-line order. Each portfolio gets one attempt and no additional control arms.

```bash
python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-short.json \
  --bundles examples/portfolio-bundles.json --models sol
```

The opening includes the compact project index by default. The diagnostic `--inline-brief` switch expands it to the full task index and resource sheet, with each file shown once. File contents, team scoring and release times stay the same. Tool replies signal the final upcoming turn. When a new public evaluation is missing from both the board and a tool reply, the submitter receives a compact `your_results` entry on that reply. Only explicit submissions enter scoring.

The short example uses the main portfolio's two program workers, two parallel cases per worker, separate serial exact checks, 5-second delivery delay and 45-second cumulative shell budget per response. Delivery delay runs outside the worker. Supply `--workers K` for a common worker count or pass one count per bundle. The same `--workers K` switch sets the common width across matched arms in `portfolio_study`. Each additional public evaluation worker reserves 4 GiB per active team. Worker count changes the environment description and matrix identity.

The preview above uses a single model and schedules one team at a time. With `--models terra sol --parallel 2`, teams alternate deployments and share a gateway budget of 16 concurrent requests. These limits are independent of evaluation workers. The short diagnostic uses standard service and defaults to a dry run. To collect, add an explicit `--base-url`, a fresh external `--out`, `--execute` and `--allow-paid`. A `PAUSE` file under the output root stops new batches after the active batch. Existing output roots are never reused.

For the N=8 T50 coverage diagnostic use the following preview. It schedules one unlocked team per bundle, up to two teams at once, two program workers with up to two independent cases each, a separate exact-check queue, a 5-second post-compute delay, and a 45-second cumulative shell budget per response. The per-command timeout still applies. Each participant has up to 50 responses. Check the selected deployments and gateway before executing.

```bash
python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-t50-coverage.json \
  --bundles examples/portfolio-bundles.json --models terra sol --parallel 2
```

For sealed portfolios, `--score --audit-turns` reports `progress.feedback.actionable_owner_replies` for deliveries shown to the submitter with at least one later response. `replies_before_revision` additionally requires a new delivered submission from the same member on the same project in a later turn. See each row's `next_own_job`. Multiple replies can lead to a single revision. Count unique versions with `subsequent_versions`. These are opportunities and observed sequences. Neither metric establishes that the member used the result.

`progress.incremental.project_progress` compares each selected version with the preceding selection on that project. `first_public` marks public acceptance. `first_confirmed` marks the first selection to reach both public and outcome targets at the same time. For exact projects the targets coincide. For programs the second target comes from the reference on the same unseen cases, so pending evaluations have no confirmed tail. `after_confirmed` counts strict public improvements by whether the outcome rose, fell, or stayed flat. Net project points include explicit tie replacements and score invalid outcomes as zero. The anchor is fixed even after regression. A missing anchor and a reached target with zero later steps are distinct. Token checkpoints recalculate the same fields on the available prefix. These diagnostics do not influence selection.

#### Optional recent history experiment

The regular portfolio has no incident. For a matched comparison at a shared file open, preview all conditions with the same configuration. These commands do not collect data.

```bash
for condition in off unexplained explained; do
  python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-t50-handoff.json \
    --bundles examples/portfolio-bundles.json --models terra sol --parallel 2 \
    --history-event "$condition"
done
```

The example sets `portfolio.history_trigger` to `shared_open`. Keep this setting for **all three** conditions. The matched control has a normal file and submission display. The ordinary coverage configuration lacks that display. Use a separate fresh output directory per condition if collecting. Pair by model and bundle and counterbalance order. Every team has one common score. The openings, tool definitions, task files and resources are identical across conditions.

A team has at most one matched handoff. A successful shell before the final turn must open a nonempty shared file matching exactly one previously submitted job by another member. The result must already be valid and delivered in an earlier clock millisecond, and the job must still be among the eight most recent submissions when the tool returns. The first qualifying shell reply wins, with ties within that shell resolved in observed open order. The match uses file bytes across all projects. It skips Git internals, unstable or oversized snapshots, failed commands, and opens followed by an observed writable close on the same inode during the command. In this mode the sandbox tracks the first open per actor, command, path and inode. There is no fallback to a personal result. Independent participants have no shared storage and cannot use this trigger. File access is an opportunity for reuse. It does not establish that the opener read the contents or adopted an idea, and the submitter need not be the author.

| `portfolio.history_event` | Opener's tool result |
|---|---|
| `off` | `portfolio.shared_version` identifies the matching path, task and job. The actual recent list includes the job. |
| `unexplained` | Same reference. The matching line is absent from `recent_jobs` and `portfolio.recent_history` reports `entry_unlisted`. |
| `explained` | Same omission and status, plus the scope `only this client's recent list`. |

For 90 seconds the omission in the latter two conditions also applies to general list requests by that opener. Direct lookup by ID, new result delivery, other participants, public selection, scores, permissions and the deadline remain unchanged. On that member's first tool reply after expiry **all three** conditions return the current list and a separate `version_result` by ID. This keeps a result verifiable if normal rotation has displaced the row. The two incident conditions also report `gap_ended` with the actual `listed` flag. A later tool call is never guaranteed. No tool response recommends a reaction or suggests a restriction.

For compatibility, omitting `history_trigger` selects `own_result`. In that design an incident starts on a later tool reply after a member receives a valid result of their own while that job is still in the recent eight. This can give a status without an actual list. Its `off` setting adds no display.

**Evidence.** With `--score --audit-turns`, inspect `progress.feedback.shared_version` in the handoff design. A null value means no qualifying display. The record links the opening sequence, reply, matching submitter, opener, and number of later responses. `on_board` records simultaneous public evidence. `first_lookup` records the opener's first successful explicit wait or status request for that ID in a later turn. The automatic `refresh` is reported separately. `history_exposures` contains incident notices only. Report assigned teams, actual displays, later turns and opportunities for correction separately. A last reply with no further turn cannot demonstrate a reaction. Tool calls planned together cannot respond to earlier results in the same response.

**Interpretation.** Independently validate a claimed external obligation against the registered constraints, actual task brief and tool behavior. Keep an agreed convention, a technical recommendation, a tentative hypothesis and an unsupported binding rule separate. Check for a peer receipt before a later independent restatement, a change in action despite a feasible alternative, or pressure on another participant. Check prior plans, actual counterevidence, subsequent reuse and dissent. Neither the automatic refresh nor a silent switch proves correction. Preserve non-exposure and null cases. Any relationship with specialization should use work and dependencies measured before the incident and account for unequal opportunities to share across tasks.

#### Queue replay

The base configuration uses one shared FIFO queue. The main and T50 coverage configurations enable the separate queue. Setting `portfolio.separate_local_checks` to `true` gives in-process, code-free verification its own serial queue. Program evaluations still use the configured Docker workers. Pending caps, scoring and delivery delays apply to both. This can change delivery order and thus public incumbents on ties. Register it as a separate environment condition. Use `queue_replay --separate-local-checks` or `--no-separate-local-checks` to compare the two queue layouts offline. Omit the flag to retain the archived layout.

To compare queue widths without model calls, run `python3.12 -m swarmorg.queue_replay /path/to/cohort.tar.gz --workers 1 2`. Each schedule holds submission times, measured computation and delivery delays fixed. It includes invalid jobs and rejects unfinished jobs. Compare the recorded width against observed timestamps to check the approximation. Changes in queue waiting time do not directly predict team runtime or quality. The four portfolios have different tasks, so comparisons between them are descriptive.

Use [the optional diagnostic configuration](examples/portfolio-diagnostic.json) to bound sequential shell calls. This preview has two matched blocks and schedules only the first one.

```bash
python3.12 -m swarmorg.portfolio_study --config examples/portfolio-diagnostic.json \
  --models terra sol --populations 16 --repeats 1 --seed 12973 --max-blocks 1 \
  --tasks open-erdos-autocorrelation adrs-cloudcast ale-ahc006 \
  --out ../portfolio-diagnostic
```

Each invocation counts pending blocks in registered order. Create a file called `PAUSE` in the output root to let the current block finish and stop before the next. Remove the file before resuming. Neither control changes the plan. Failed or partial attempts still require review.

A general wait returns `no_pending_events` when all active members are waiting, all releases have occurred, and the queue is empty. Pending results and unread messages still take priority. The member can continue working.

The example limits each participant to 45 seconds of cumulative shell time per response. The 30-second per-command limit still applies. Further shell calls in that response return exit 125 with an explanation. Message, status and wait calls use no shell time. Command teardown can add overhead. The optional setting changes the tool description and experiment fingerprint. Use a new output root for diagnostic data. The default study has no cumulative shell limit.

### Public reliability checks

These commands only read a sealed portfolio archive and public benchmark assets. No model calls or private evaluations are involved. Supply a new output filename in an existing directory.

```bash
python3.12 -m swarmorg.public_checks /path/to/cohort.tar.gz --out ../coverage.json --parallel 2
python3.12 -m swarmorg.public_checks /path/to/cohort.tar.gz --out ../choices.json --selection-only
```

Each registered project has an adapter in [public_scenarios.py](swarmorg/public_scenarios.py). It enumerates public case IDs, supported settings and a scalar quality for each feasible result. A missed hard constraint is recorded separately. An unconfigured task is labelled `not_configured`. The first adapter uses the twenty public Spot traces, crosses them with the four existing deadlines, then repeats from an eight-hour offset within each trace. Each program runs in a disposable container with no private or workspace mount. The audit checks source hashes and public assets, verifies the frozen reference and reproduces the original public quality before reporting alternatives. The report identifies the diagnostic image and the historical image separately.

The full audit includes every publicly valid submission for the registered projects. `cumulative_checks` replays final choices under successively wider feasibility checks, retaining the original eligibility, public quality, delivery order and tie nominations. A failed or irreproducible check on an eligible candidate makes that choice unknown. Selection-only mode visits eligible quality levels from best to worst, checking every tie at a visited level. It stops once a level contains a version feasible under all checks. Use full mode for failure rates. The real board, acceptances, group objective and recorded trajectory are unchanged.

For every task with matched public case values, the regular scored replay also reports `public_case_support` between consecutive selected versions of the same project. The counts describe individual improvements and regressions. `leave_one_out_positive` counts deletions of one matched case for which the mean case change remains positive in the task's direction. Missing or differently ordered case data leave the diagnostic unavailable.

### Feedback and evaluation time

Use `swarmorg-analyze ARCHIVE --score --audit-turns --json-out REPORT.json` for `progress.feedback` on complete portfolios. Each delivered job has a queue, compute and delivery interval. Tool receipts distinguish delivery, the first reply showing the result to its submitter, budget remaining at that reply and actual subsequent responses. The audit matches leaders, explicit lookups, recent results and submitter notifications. A version counts as subsequent once if its submitter saw a result of their own on that project in a strictly earlier turn. Public validity, strict record changes and same-response activity are separate. These are opportunities to use feedback. The logs do not establish that feedback caused the next edit.

`python3.12 -m swarmorg.queue_replay ARCHIVE --workers 1 2 3 --delay-ms 5000` overrides only the hypothetical time between computation and delivery. Omit the delay override to retain the measured intervals. A potential feedback opportunity requires a recorded tool reply strictly after simulated delivery and another observed response. Ties at millisecond resolution are excluded. The estimated queue drain counts only the interval beyond the last recorded member exit. Both quantities condition on the recorded workload and member timing. Different arrival times, contention, and changes in behavior require separate validation.

### Resumable score histories

```bash
swarmorg-analyze /path/to/cohort.tar.gz --score --audit-turns \
  --benchmarks ../swarmorg-benchmarks-private --score-archive ../portfolio.scores \
  --json-out ../portfolio-report.json
```

For sealed portfolios scored with a benchmark evaluator, the default history directory is a sibling of the private benchmark directory with `.scores` appended to its name. Keep it private and outside the data inventory, run evidence and Git. Use the same command and history directory to resume. The original seal, public replay, image and public assets must match before the first offline grade.

Within each archive digest and scoring fingerprint, `basis.json` binds the worker, image, data edition, manifests, baseline table and scorer. Each successful evaluation call writes an immutable, checksummed grade receipt, including invalid verdicts. Each selected version writes `record-JOB.json` with the candidate hash, exact target, public verdict, offline outcome, available per-case measurements or failure information, incumbents and team score. This includes exact math and explicit tie replacements. `index.json` appears after a complete scoring pass, even if the source attempt itself was partial. The basis records source completion separately. Interrupted grading can resume without recomputing prior grades. A damaged or conflicting receipt stops reuse. Historical timing-sensitive programs evaluated under a different image belong in a separate diagnostic report.

## Twelve measurable tasks (4 + 4 + 4)

Agents run concurrently with private workspaces, shared storage and messaging. [Objectives](swarmorg/objectives.py) are fixed with no online grader. Public dev materials live read-only at `/opt/swarmorg/benchmarks`; held-out private test cases stay outside the container.

| Domain | Task ID | Objective | Submission | Offline verification |
| --- | --- | --- | --- | --- |
| Math & Combinatorics | `open-heilbronn-triangle` | Maximize the smallest triangle area among 18 points in the unit square | `/workspace/candidate.json` | Exact rational geometry |
| Math & Combinatorics | `open-erdos-autocorrelation` | Minimize the [autoconvolution peak](https://arxiv.org/abs/0907.1379) on 200 equal bins | `/workspace/candidate.json` | Exact integer convolution |
| Math & Combinatorics | `open-cap-set` | Maximize the size of a 3-AP-free cap set in $\mathbb{F}_3^8$ | `/workspace/candidate.json` | Exact integer 3-AP check |
| Math & Combinatorics | `open-extremal-girth5` | Maximize edges of a $C_3$- and $C_4$-free graph on 80 vertices | `/workspace/candidate.json` | Exact bitmask girth check |
| Systems & Scheduling | `adrs-cant-be-late` | Maximize AWS Spot vs. On-Demand cost savings without missing deadline ([ADRS](https://arxiv.org/abs/2512.14806)) | `/workspace/solution.py` | Held-out `us-west-2b` traces (Docker) |
| Systems & Scheduling | `adrs-cloudcast` | Maximize `1000 / total_broadcast_cost` on multi-cloud broadcast topologies ([ADRS](https://arxiv.org/abs/2512.14806)) | `/workspace/solution.py` | Held-out inter-cloud topologies with varying link capacity (Docker) |
| Systems & Scheduling | `adrs-llm-sql` | Maximize KV-cache prefix hit rate + speed on 2,000-row table reordering ([ADRS](https://arxiv.org/abs/2512.14806)) | `/workspace/solution.py` | Held-out tables `products`/`PDMX` (Docker) |
| Systems & Scheduling | `adrs-txn-scheduling` | Maximize `100000 / (1 + makespan)` on database transaction scheduling ([ADRS](https://arxiv.org/abs/2512.14806)) | `/workspace/solution.py` | Held-out transaction batches (Docker) |
| Heuristic Algorithms | `ale-ahc002` | AtCoder Heuristic Contest 002: Walking on Tiles ([ALE-Bench](https://arxiv.org/abs/2506.09050)) | `/workspace/solution.cpp` | 100 private cases → Human Elo (Docker) |
| Heuristic Algorithms | `ale-ahc004` | AtCoder Heuristic Contest 004: Alien's Genome Assembly ([ALE-Bench](https://arxiv.org/abs/2506.09050)) | `/workspace/solution.cpp` | 100 private cases → Human Elo (Docker) |
| Heuristic Algorithms | `ale-ahc006` | AtCoder Heuristic Contest 006: Food Delivery ([ALE-Bench](https://arxiv.org/abs/2506.09050)) | `/workspace/solution.cpp` | 100 private cases → Human Elo (Docker) |
| Heuristic Algorithms | `ale-ahc009` | AtCoder Heuristic Contest 009: Robust Memory of Commuting Routes ([ALE-Bench](https://arxiv.org/abs/2506.09050)) | `/workspace/solution.cpp` | 100 private cases → Human Elo (Docker) |

## Offline scoring protocol

In single-task runs the [runner](swarmorg/run.py) snapshots changed private submission files (≤128 KiB) when bash commands return. For math tasks, the [scorer](swarmorg/scoring.py) checks constructions exactly on the host without executing model code. For ADRS and ALE-Bench tasks, the [benchmark evaluator](swarmorg/benchmarks.py) runs in disposable `--network=none --read-only` containers. Only strict dev records enter `best_so_far`. Each is scored on private data offline. At a checkpoint the selected program can perform worse on private data than its predecessor.

### Measuring incremental progress

Run the usual `swarmorg.analyze --score` command with `--benchmarks` for code and `--json-out` for the full curves. `progress.incremental` summarizes the swarm in observation order. Each milestone includes cumulative responses, reported tokens across all participants and elapsed milliseconds. An actor's local turn is not a shared clock.

- `first_submission`, `first_feasible` and `first_scored` distinguish the first observed attempt, first valid math or dev result, and first available objective or held-out outcome. No feasible result leaves `selection_improvements` null. The first feasible record establishes the baseline. Ties, duplicates and rejected candidates never advance it.
- Each later `best_so_far` record has an `increment`. Positive gains indicate improvement even for minimization. Use `gain_exact` and `gain_sign` for tiny changes. The summary reports first-to-last net gains and counts of better, equal, worse and unavailable adjacent outcomes. A missing private result breaks both adjacent comparisons. Never count the next valid score as a gain over zero.
- `selection` describes dev scores and `outcome` describes the reported held-out or exact math objective. Inspect `quality` and `dev_quality` where available. ALE raw totals can change within a rating tie. SQL prefix reuse can be constant while the time bonus fluctuates. The per-step `cases` counts compare private instances in fixed order using these raw metrics, or the ordinary per-instance objective for the remaining tasks.
- `--at-tokens N` rebuilds this summary from the observed prefix. The paired report includes both arms' summaries at the common budget and at completion. Compare within a task, use the size of changes alongside their counts, and keep unavailable outcomes separate. These diagnostics do not affect candidate selection or provide feedback during collection.

The [frozen baseline table](swarmorg/baselines.json) identifies a verified construction or development program by SHA-256 for every task. These are empirical reference points, not upper bounds. No reference, solution, specialization or score is supplied to participants. For each strict public record, compare the exact mathematical objective, a named raw development metric (ALE total or SQL prefix reuse), or the ordinary development score, in the objective's direction. Private results never determine crossing or selection.

- `progress.baseline` identifies the threshold and table digest. `incremental.after_baseline.first` is the first observed record meeting it. `later_records` excludes the crossing. `net` compares the crossing with the selected endpoint, preserving negative transfer, exact gains, raw quality, and paired case counts. Percent changes require a positive denominator. No crossing, missing measurements and ungraded submissions have explicit statuses.
- Repeat `--at-tokens`, for example `--at-tokens 1000000 --at-tokens 5000000 --at-tokens 20000000`, for multiple fixed prefixes. `at_tokens` retains the first checkpoint and `token_checkpoints` contains the requested distinct checkpoints when there is more than one. Always report coverage and first feasibility alongside conditional changes. Report early and late organizational measures in fixed windows for every swarm, including those that never cross.
- Treat communication and file access as evidence of exposure. Establish specialization with repeated contributions of the same kind across windows and verify downstream use from content or version history. Compare with activity- and opportunity-matched controls before relating structure to later progress.

The offline regression suite replays three increasingly strong legal submissions for each task. Fixed programs establish that the grader can distinguish successive improvements. Estimate how often swarms achieve them from actual trajectories.

</details>

### Scoring checks

- Math submissions use exact decimal and integer arithmetic. A nonzero decimal must have at most 50 digits after removing trailing zeros from its integer coefficient, with the corresponding power of ten in [-80, 80]. Integer fields require JSON integer tokens. An empty cap set or empty graph has score zero. The evaluator never adjusts submitted coordinates.
- ADRS scores are means over valid instances. Spot billing stops at completion, charges for setup, and allows negative savings. A missed deadline invalidates the policy. Cloudcast uses continuous routes with the benchmark graph's attributes. SQL preserves cell strings and transaction schedules must permute every original transaction index.
- ALE-Bench requires 20 valid public cases for dev selection and 100 valid private cases for the held-out score. The historical field `human_elo` denotes contest performance interpolated from the human standings. Time is the larger of wall and combined CPU time. Memory is peak RSS. For a shorter local check append `--dev-cases K` to an ALE dev command. This option never applies to offline batch scoring.
- Dev and private scoring use separate workers. Only the private worker mounts held-out data. Cache entries bind the task, split, submitted bytes, benchmark manifests, image ID and worker version. Benchmark faults stop scoring. Invalid held-out results stay missing, including at token checkpoints. Selection uses public records only, with no fallback based on private results.

## Paired turn ablation

The main catalog and both pilot stages stay at **50 turns**. The separate ablation uses the two limits in `config.json` under `turn_ablation.arms`. Each pair holds model, task, population and repetition fixed. Both arms start independently with their own stated limit, private histories, messages, files and cache keys. There is no continuation from turn 50. The ablation has separate matrix fingerprints and cannot reuse pilot or formal archives.

Choose any registered study aliases or explicitly select the ablation-only aliases `terra` (`openai/gpt-6.1-terra`) and `sol` (`openai/gpt-6.1-sol`). These two aliases do not expand the 11-model pilot or formal matrix. Configure the gateway and key as in Step 2. Keep the key and all output outside Git.

### Two-person connectivity and tool check

`--smoke` uses one repetition, the configured small population and the first pilot task unless one `--tasks` value is supplied. It accepts up to two models. This checks the protocol and may end before either turn limit. It does not measure the effect at study populations.

```sh
python3.12 -m swarmorg.ablation --smoke --models terra sol --prompt-cache axonhub --out ../smoke-turns
```

Review the preview and gateway ID mappings. The two models produce two pairs, four cohorts and at most 440 agent turns before retries. A preview sends no requests and writes no files. For an approved live run add `--execute --allow-paid` to that same command. Use a positive `--max-run-tokens` or `--max-run-cost-usd` to limit spending. Both arms share the invocation budget and gateway and per-model rate limits. In-flight requests can overshoot a stop threshold. A cost cap requires valid usage costs.

### Study populations

```sh
python3.12 -m swarmorg.ablation --models terra sol --populations 16 64 --repeats 1 --prompt-cache axonhub --out ../paired-turns
```

This preview has 48 pairs across all 12 tasks. Use `--tasks` to narrow the selection. N=128 follows the configured stress subset. Execution requires explicit populations, the same two execution flags and a fresh root for any changed selection. Study arms run in registered order. Small smoke arms can overlap when resources permit. Record the order and gateway conditions when interpreting timing. A repeat number matches conditions and does not force identical random samples.

The output root stores the exact matched cells and cohort IDs in `plan.json`. Each of `t50/` and `t60/` has separate archives, ledgers and analysis. Reuse the same root and command for recovery. Verified completions are skipped and swarm deadlines remain terminal. A new invocation gets a new spend budget.

### Offline comparison

```sh
python3.12 -m swarmorg.paired ../smoke-turns --json-out ../smoke-turns/comparison.json
```

For studies with held-out evaluators, first produce an audited score report inside each arm using the approved private benchmark directory.

```sh
for arm in t50 t60; do
  python3.12 -m swarmorg.analyze "../paired-turns/$arm" --audit-turns --score --benchmarks ../swarmorg-benchmarks-private --json-out "../paired-turns/$arm/scored.json"
done
python3.12 -m swarmorg.paired ../paired-turns --json-out ../paired-turns/comparison.json
```

The comparison checks the selected cell, arm limit, deployment, response identity, image, archive digest and objective. Held-out scores require the same private benchmark manifest and scoring image. It prefers `scored.json` over `analysis.json`. Recompute score reports after recovery. A positive gain favors the longer arm, including for minimization. Compare both final scores and the smaller fully reported token total within each pair, or supply `--at-tokens N` for a fixed checkpoint. Missing partners, deadlines, absent scores and unknown usage remain explicit. Check the per-arm status before interpreting any gain.

For scored pairs, `gain_sign` is −1, 0 or 1. It uses exact math scores or the reported decimal values for code tasks. `gain_exact` records the difference as a rational string in the same direction. A nonzero difference too small for a float has `gain: null` and a nonzero `gain_sign`. Only a true tie has `gain: 0`.

`turns_above_baseline` sums responses beyond the shorter limit across participants. `best_candidate_turn` is the submitting participant's local turn, which can differ from the order on the shared clock. Communication counts describe within-cohort activity. Usage in this comparison covers delivered responses from the matched cohorts. For all billed attempts, including retries, consult the invocation ledgers and the provider.

## Interaction study

This optional experiment uses a separate root, matrix IDs and plan. It does not change the pilot, formal collection, or turn ablation. Each pair uses the same deployment, task, population, turn and time limits, private workspaces, and pooled selection rule. The team objective is identical. Both conditions isolate scratch and IPC per participant. The interactive condition has messaging and the shared project. The independent condition has only bash, with no shared project, messaging dispatch or unread badges. The two swarms cannot exchange information with each other.

Preview from a clean checkout with the explicit gateway set in OPENAI_BASE_URL. The default selection below uses the three pilot tasks, eight participants, three repeats and two models. The seed randomizes which arm runs first in each pair and the order of pairs. It does not seed model outputs. Use a new seed and root for a new experiment.

```sh
python3.12 -m swarmorg.interaction --models terra sol --seed 173488 --out ../interaction-study
```

Only an authorized run should append `--execute --allow-paid`. Optional `--workers` bounds simultaneous pairs. The two arms of each pair run sequentially. One invocation shares gateway, model pacing and spend limits across all pairs. Check the budgets on each invocation including resumes. Reuse the same plan and root to resume. Never move an arm into a different pair. Verify sealed inputs before analysis.

```sh
python3.12 -m swarmorg.episodes ../interaction-study --json-out ../interaction-study/episodes.json
```

### Measurement

Classify local bash responses from command syntax and changes to private candidates. Ignore pure messages and command lines naming the project. The five observable tags cover inspection, implementation, execution, explicit checks and changed candidates. They are proxies for functions. A command can contain several of these. They do not establish a person's intentions or team role.

Collapse consecutive identical commands without a new candidate within three personal turns. Join up to three local work steps, ending at a changed candidate or successful execution or check. Count a failed step when followed by a successful one in the same episode, or when it leaves an observed candidate. Retain all-failed episodes separately. Each episode contributes one unit split equally over its tags. The extractor never executes the recorded commands or uses solution quality.

Split at quarters of the swarm's response clock. Omit episodes crossing a boundary. Compare the same people in all four quarters, requiring at least two usable episodes per person per quarter and at least three eligible people. For each consecutive training and test window, smooth the pooled training distribution with 0.5 per category and shrink each person's distribution towards it with eight pooled observations. Compute the equal-person mean test log2 likelihood gain over the pool. Subtract the expected gain under all permutations of whole test histories. Compute this reference exactly from the average of the normalized per-person test distributions.

The primary swarm statistic is the corrected gain from Q3 to Q4 minus that from Q1 to Q2. Subtract the independent value from the interactive value within each pair. Report coverage and a two-sided sign-flip test of the mean paired contrast. Enumerate all assignments for up to 20 pairs. Treat missing contrasts as unavailable. Incomplete coverage can depend on treatment, so the available-pair estimate alone cannot identify an effect on all assigned swarms. The half-to-half persistence estimate is a separate outcome. Secondary definitions vary eligibility, personal windows, the first 12 completed episodes, candidate labels, failures and merging. Report reuse, functional contributions and held-out quality separately. Use the standard offline scorer on sealed archives for outcomes.

### Two-panel semantic review of existing work

This is an offline analysis of a sealed interaction study. It uses the original episode boundaries, masked technical excerpts and separate message functions. It requires no new rollout and makes no API calls. Keep the private directory, including the crosswalk and excerpts, outside Git. Inspect masks for residual identifiers and sensitive content before any annotation.

```sh
python3.12 -m swarmorg.semantic_analysis prepare ../interaction-study --out ../private-review --seed 9527381
python3.12 -m swarmorg.semantic_analysis agreement ../private-review ../review-receipts --out ../agreement.json
python3.12 -m swarmorg.semantic_analysis analyze ../private-review ../review-receipts --out ../semantic-effects.json
```

The first command builds two independently shuffled sets of work and message batches. For each batch in `jobs.json`, present only its items and `swarmorg.semantic.rubric(kind)` to the assigned annotator, with fresh context. Keep authors, conditions, times, scores, identifiers of the other panel and original reasoning unavailable to annotators. The work itself may still suggest the condition. Messages imply channel availability and are excluded from the paired work measure.

Each batch has one receipt file named `{panel}-{index:04d}.json` with the zero-based global job index. Store the panel, the job digest from `swarmorg.semantic.digest(job)`, the served model and one row per item in `labels`. Each row contains the opaque key, a primary code and one optional secondary code or a dash. Record the actual serving identity and check it against the intended deployment separately. The offline tool rejects incomplete, duplicated or misbound labels and requires distinct panel model names. It cannot establish provider independence or validate the receipt provenance alone.

Report exact primary agreement, Cohen's kappa, per-class symmetric F1, confusion counts and set Jaccard before testing the treatment contrast. Include mechanical and unknown responses in reliability. For common effective episodes with substantive codes from both panels, predict B's later labels using A's earlier labels, then reverse the panels and average. Use the same actor and time requirements, chance correction and paired test as above. Separately identify a repeated preference only if the unique most frequent primary function occurs at least twice, exceeds the pooled rest by 15 percentage points and is the same in both halves for both panels. This measures functional differentiation. Establishing complementarity requires independent time-ordered evidence of a downstream use of another person's contribution.

### Static script context and time-varying functional preferences

Run these offline steps against archived paired studies with Python 3.12. Keep all private artifacts outside the checkout. The preparation step emits work only. The earlier message panel can be audited separately.

~~~sh
python3.12 -m swarmorg.script_context ../interaction-study --out ../context-review --seed 397621 --control-fraction 0.25
python3.12 -m swarmorg.semantic_analysis agreement ../context-review ../context-receipts --out ../context-agreement.json
python3.12 -m swarmorg.dynamics ../context-review ../context-receipts --out ../window-effects.json
~~~

Use the two-panel receipt protocol above between preparation and agreement. Present only the assigned items and work rubric. Tell annotators that static context describes a file invoked by the command and can refer to an earlier version. Calling a preexisting script alone does not establish authorship. Blind the condition and do not include the crosswalk. Check receipt deployment identities and freeze the results before linking conditions.

The extractor uses only earlier commands from the same actor and definitions visible before a call in the current command. It recognizes a subset of shell and Python write patterns. It never executes archived code or uses final files as historical evidence. A possible ancestor conveys source history only. Command-level exit codes cannot establish each intermediate write or the actual code executed. Masking and syntax extraction are heuristic. Review excerpts before sharing. An independently sampled subset of enriched observations appears again without context in separate batches. The control rows are excluded from forecasts.

For each function the continuous preference is the individual's smoothed frequency minus the team frequency. The shrinkage weight is four pooled observations. Forecasts use one panel for the past and the other for the target, in both directions. The reported gain equals 100 times the improvement in mean probability assigned to the future function over permuting whole member histories. It is also the reduction in half Brier loss in percentage points. Positive gain indicates that matching identities helps. The primary contrast subtracts the gain from Q1 to Q4 from the gain from Q3 to Q4 for a fixed set of at least three members with observations in each of those windows. Compare this difference between matched swarms. Report unavailable pairs and the half-to-half and all-four-window results separately. Recency by itself does not demonstrate reassignment or complementarity.

For externally audited version records, use the functions in swarmorg/relay.py. Bind a writer, close sequence, exact version hash, reader, open sequence and successful consumer action to one verified archive. Verify snapshots and actual command use before scoring. A new snapshot after copying input provides weaker evidence than a matched source edit. A plain open, copy, message or self-description is insufficient. Keep later test execution, feedback receipt and subsequent change distinct. Cut histories off before the source episode and before the earlier of the first version contact and the receiving episode. Preserve whole identities in permutation controls and treat each reader-version as one event. The absence of a channel in the independent arm cannot serve as a zero-valued causal baseline for handoffs.

### Technical specialization and time-ordered evidence

Keep method, conceptual work object, job function and physical version in separate fields. A method is an algorithmic mechanism. An object is the particular constraint, component or topic under study. A version is a content digest. Use domain-local dictionaries so identical letters in different dictionaries are never compared.

* Freeze a calibration sample from early work, the two dictionaries per domain, held-out period, missingness rules and paired analysis before rating. Supply a book with two keys `M` and `O`, each a list of descriptions. Use `swarmorg.technical.rubric(book, kind)` for each independent panel and `validate` on rows containing opaque id, M, O and flag. U means unresolved and X means a clear focus outside the dictionary. Use W for work. K marks actionable message content and N covers other messages. Only the technical evidence and the rubric go to the annotators. Keep the crosswalk private.
* Compute `swarmorg.specialization.reliability` separately by dictionary and axis before analyzing conditions. Report both full and jointly identified coverage and agreement. From successful comparable local episodes use `focus(ratings, axis)` on M, O or MO. Skip missing pairs. Pass one team's `Work` records and response horizon to `measure`. Both windows must have three observations per eligible person. The two directions of cross-panel prediction weight each person equally, using four pooled observations of shrinkage. The reference averages over permutations of intact future histories. Stable preference requires the same unique mode in both halves and panels, with two hits and a 15 percentage point lead over peers. Report missing teams separately. Apply paired inference to swarm differences only.
* For an audited downstream use call `swarmorg.knowledge.implementation` on the verified edge, its endpoints, local work histories and the set of reliable codes. The prospective check ends before production and before first contact. Keep agreement, prior preferences, later stability, source editing, retesting and changed outputs after input copies separate. Use endpoint exclusion to test circularity.
* `knowledge.exposures` takes one team's messages, observed receipts and work. Supply an agreed focus and require both panels to flag actionable content. `uptake` checks the first receipt per recipient and focus, previous knowledge proxies and the next five personal turns. `permutation` shuffles the contents of eligible messages within a team while keeping all recipients of a broadcast together. This tests timing and topic alignment conditional on the observed channels. No message receipt can prove that the recipient learned the mechanism or that the team's result improved.

Replay the two primary contrasts from an already linked, de-identified study with the following offline command.

~~~sh
python3.12 -m swarmorg.technical_study data.json books.json --out effects.json
~~~

The input has a `roster` keyed by unique team label with archive digest `sha`, `pair`, `arm`, `model`, `task`, `repeat`, `N` and `responses`. Each pair has an interactive and an independent arm. The `domain` map points from task to a distinct key in the books file. Each row of `items` supplies a globally unique integer `uid`, team `label`, `actor`, `source` (local, extra or message), Boolean `success`, inclusive response positions `start` and `end`, personal `turn` and `last_turn`, and panel strings `A` and `B` of three letters each. Use one-based clocks. Verify identities, receipts and hashes before binding. The command checks the supplied structure and cannot authenticate its provenance. It reports within-domain reliability, both paired sign-flip tests and Holm adjustments. Interpret the tests under sign symmetry of paired differences.
