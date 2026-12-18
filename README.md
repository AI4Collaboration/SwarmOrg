all pushed ready2run

# SwarmOrg

## Final pilot instructions

> [!IMPORTANT]
> **Tonight's assignment: PILOT ONLY.** Compare **N=64 and N=128** to decide whether the formal study should include N=128. Do not run `--formal` or change the budgets.
>
> **132 total** = all [11 models](#model-lineup) × 2 sizes × 2 tasks (`open-circle-packing`, `open-collatz`) × 3 repetitions. **66 rollouts per size**, up to 50 turns per agent, 3,600 seconds per swarm. The loop guard stops after 10 consecutive identical tool turns.

1. **[Set up](#instructions-for-the-executing-agent).** Start on the latest `main` with a fresh `../swarmorg-pilot-n64-n128-t50`. Pass offline CI, including shared-file tracing. Keep the same commit, image and directory on resume.
2. **[Configure the gateway](#step-2-configure-the-gateway-and-check-all-11-model-ids) and preview:** `python3.12 -m swarmorg.run --pilot check --out ../swarmorg-pilot-n64-n128-t50`. Keep gateway flags on every run. Get the owner's approval for the 11 mappings and both sizes **before any paid call**.
3. **[Run 22 checks](#step-3-mandatory-pilot-first-22-rollouts)** (11 per size). After approval, add `--execute --allow-paid` to the preview command. If either size fails, stop and report it.
4. **[Complete the pilot](#step-4-complete-the-pilot-audit-and-stop).** Preview `python3.12 -m swarmorg.run --pilot complete --out ../swarmorg-pilot-n64-n128-t50`. Verify that it skips the 22 checks and schedules **110 more rollouts** (55 per size). Then add `--execute --allow-paid`.

**[Audit and stop](#should-the-formal-study-include-n128).** Require 132 archived and zero pending. Run `--audit-turns --score`, return the 66 matched comparisons and evidence privately, then **stop and wait for approval**. The study owner decides whether to keep N=128.

SwarmOrg studies how agents organize on open-ended research tasks without assigned roles or a designated leader. Each rollout is one swarm working on one task with one model.

## Model lineup

[config.json](config.json) lists **11 models from 6 families**. Each model has 12 pilot rollouts, six per size.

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

Check whether doubling the swarm changes how agents organize and whether the turn or time limit interrupts coordination. Run from the repository root on Linux with Python 3.12, Docker and `tmux` or `screen`.

- Start in a fresh `../swarmorg-pilot-n64-n128-t50`. Keep keys, mappings, logs, scratch and outputs outside Git. Never overwrite attempts or edit ledgers.
- Keep the code, tasks, image and [budgets](config.json) fixed: native reasoning, `max_turns_per_agent=50`, 65,536 output tokens per request, 30 seconds per command and 3,600 seconds per swarm. No overrides or mid-run extensions.
- **Early exit:** allow 10 consecutive identical tool turns before stopping a loop. A change in calls, returned results or candidate resets the count. A final answer or refusal ends that participant immediately; never prompt them to continue.
- **Use `--pilot check` then `--pilot complete`.** Both include all 11 models at both sizes and reject selection filters. Commands without `--execute` are previews. The full pilot allows 633,600 agent-turns before retries, not a spending limit.

### Step 1: Install, build the sandbox image, and pass offline CI

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-ci
```

Require exit `0` and tens of GB of free disk space. CI exercises Linux `fanotify` on the sandbox's shared filesystem. If tracing is unavailable, stop before inference. Do not rebuild the image on resume.

### Step 2: Configure the gateway and check all 11 model IDs

1. Set `OPENAI_BASE_URL` including `/v1` and `OPENAI_API_KEY_FILE` or `OPENAI_API_KEY`. For `https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY` takes precedence over generic environment variables. An explicit `--key-file` overrides both.
2. Check `GET $OPENAI_BASE_URL/models` and the actual routes: `/chat/completions`, tools, SSE, usage, model identity and 65,536 output tokens must be supported. A catalog listing alone is insufficient.
3. If needed, add `--model-map ../model-map.json` to **every** `swarmorg.run` command. A mapping such as `{"neon":"gateway/neon-deployment"}` changes only the request address. Responses must consistently identify `google/gemini-4-neon` or `gemini-4-neon`, not just echo the deployment.
4. Keep `--prompt-cache auto` for OpenRouter. For AxonHub add `--prompt-cache axonhub` to every preview, launch and resume for affinity from the first request.

### Step 3: Mandatory pilot, first 22 rollouts

Preview the first circle-packing repetition for every model at both sizes:

```sh
python3.12 -m swarmorg.run --pilot check --out ../swarmorg-pilot-n64-n128-t50
```

Expect `pilot_stage = check`, `total_cohorts = pending_cohorts = 22`, `pending_by_population = {"64": 11, "128": 11}`, `max_agent_turns = 105600`, `max_turns_per_agent = 50`, `max_identical_tool_turns = 10` and `cohort_seconds = 3600`. Record `matrix_sha256`.

**Stop for lineup confirmation.** Send the owner the 11 `alias → catalog_id → model_id → expected_response_ids` entries with version suffixes and the 132-rollout scope. Report any mismatch. Run only after approval:

```sh
python3.12 -m swarmorg.run --pilot check --out ../swarmorg-pilot-n64-n128-t50 --execute --allow-paid
```

**Pass criteria for both stages:**
- Exit `0`. In `index.json`: `completed == total == 22` for this stage, empty `stop` and `in_progress`, and zero `"response"` entries in `missing_usage_causes` per model (check earlier ledgers in `invocations/` too; recovered mid-stream retries are logged separately).
- In `analysis.json`: one row per expected cell, `complete == true`, `model_identity == "matched"`, `usage.missing_usage_responses == 0`, `served_models` covering every response, matching matrix and image digests.

**On failure, stop and report the model, N and reason.** Preserve partial attempts and spend guards. A swarm deadline is evidence for the size decision; do not rerun it to obtain a success. After resolution, resume only the approved stage with the same command and root. A different gateway, mapping, cache mode, image or budget needs a fresh root and confirmation.

### Step 4: Complete the pilot, audit and stop

Use the **same pilot root**. Three repetitions of `open-circle-packing` and `open-collatz` at N=64 and N=128 give **132 pilot rollouts total, including the first 22**.

```sh
python3.12 -m swarmorg.run --pilot complete --out ../swarmorg-pilot-n64-n128-t50
```

Expect `pilot_stage = complete`, the same `matrix_sha256`, **22 `skipped_archived` and 110 pending**, `pending_by_population = {"64": 55, "128": 55}` and `max_agent_turns = 528000`. A resume can have fewer pending. Live expansion requires all 22 verified checks.

```sh
python3.12 -m swarmorg.run --pilot complete --out ../swarmorg-pilot-n64-n128-t50 --execute --allow-paid
```

Apply Step 3 checks with `completed == total == 132` and six rows per model at each size. Re-run the Step 4 preview: require `pending_cohorts == 0` and 132 `skipped_archived`. Audit offline:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-pilot-n64-n128-t50 --audit-turns --score --at-tokens 1000000 --json-out ../swarmorg-pilot-n64-n128-t50/turn-audit.json
```

### Should the formal study include N=128?

Pair N=64 with N=128 by **model, task and repetition**. Report both sizes side by side in each of the 66 pairs. Include failures and missing partners separately, not as zero scores.

- **Feasibility:** compare swarm deadlines, command timeouts, elapsed time, reported tokens and `performance.cost_usd` when available. Use the invocation ledgers for billing including retries.
- **Turns:** compare median turns, `stop_counts` and `turn_budget.stopped_by_cap / N`. An answer on turn 50 is not a forced stop. Inspect `turn_budget.agents` for unused turns, exit reason and time, repeat streak, unread messages at exit and `peer_messages_after_exit`.
- **Coordination:** compare the share of agents with `read_send_read_with_followup` or `capped_on_fresh_read` in `turn_budget.communication` (divide each count by N). Inspect actual handoffs, checks and corrections. More messages alone do not establish better coordination.
- **Order:** `timeline.jsonl` and transcript `_clock` stamps share one host sequence and monotonic clock per swarm. `timeline.first_project_open` identifies the first observed opener per path. Repeated opens of the same file by one actor in one turn count once. An open is not proof of authorship, reading or a write.
- **Outcome:** best circle packing at one million reported tokens and at completion. Preserve `not_reached` and `unknown_usage`. Collatz claims stay pending independent review, never zero by default.

Flag where N=128 changes coordination across repetitions and where extra cost, queuing or forced stops make the comparison hard to interpret. Never extend a running swarm based on communication or score.

**Stop here.** Return the comparison, `turn-audit.json`, commit, matrix and image digests, pilot directory and any external scratch privately. Exclude credentials and gateway settings. Wait for the owner's N=128 decision.

---

<details>
<summary>Not for tonight: formal collection (separate approval required)</summary>

### Step 5: Formal collection only after explicit approval

Formal execution requires `--formal` and explicit `--populations`. Freeze one budget across sizes and repetitions. Use a fresh sibling directory. Pilot and formal fingerprints differ; never mix the archives.

Preview the maximum matrix, including the optional extension:

```sh
python3.12 -m swarmorg.run --formal --out ../swarmorg-v5
```

Verify the approved IDs and fingerprint, `swarmorg-v5`, all 792 cells pending, and that `max_agent_turns` is `2164800` (**2,164,800 agent-turns**, not a token or cost estimate). Preview each approved selection without `--execute --allow-paid` before running it.

Main study only (660 rollouts):

```sh
python3.12 -m swarmorg.run --formal --populations 16 64 --out ../swarmorg-v5 --execute --allow-paid
```

Optional extension (132 additional rollouts). **Skip unless the owner explicitly approves N=128 after reviewing the pilot.**

```sh
python3.12 -m swarmorg.run --formal --populations 128 --out ../swarmorg-v5 --execute --allow-paid
```

### Step 6: Monitor and resume until `pending_cohorts == 0`

Watch `index.json` for `in_progress`, `completed`, `retry_history`, `usage` and `stop`. Investigate failures in each attempt's `summary.json`. Restore missing evidence or scratch before resuming the same command. Never delete the index to force a retry.

### Step 7: Final verification and handback

Repeat the selected preview; every row must be `skipped_archived`. Verify the sealed archives offline:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --audit-turns --json-out ../swarmorg-v5/matrix-summary.json
```

Require exit `0`, 660 rows after the main stage or 792 after both, all complete and identity-matched with full usage. Return the entire output and scratch privately, including failed attempts and ledgers. Never replace individual summaries or include credentials.

</details>

<details>
<summary>Reference: caching, limits, retries and recovery</summary>

- **Caching:** [OpenRouter](https://openrouter.ai/docs/guides/best-practices/prompt-caching) gets `session_id` and Claude gets ephemeral `cache_control`. [Response caching](https://openrouter.ai/docs/guides/features/response-caching) is disabled; a reported `HIT` stops collection. Other gateways get `prompt_cache_key`. `auto` adds [AxonHub headers](https://github.com/looplj/axonhub/blob/unstable/docs/en/guides/tracing.md) after detecting `AH-Trace-Id`. Routing IDs stay stable per actor and attempt. Hints do not guarantee hits.
- **Usage:** `index.json` covers the invocation, including retries; `analysis.json` covers delivered responses. Check `disabled_cache_fields`, `missing_usage_causes` and coverage. `cache_read_fraction` measures prompt tokens, `cache_hit_fraction` measures responses. Never add cached tokens twice ([OpenRouter](https://openrouter.ai/docs/cookbook/administration/usage-accounting), [DeepSeek](https://api-docs.deepseek.com/guides/kv_cache/)).
- **Concurrency:** whole swarms share 75% of detected memory, up to 512 agents overall and 128 per model. HTTP slots are separate. The gateway starts at 128 and doubles on sustained full use up to 512. Each 429/503/529 wave halves the affected window once. Successful windows restore it by a quarter. Check `gateway_concurrency` and each model's `concurrency` in the ledger.
- **Retries:** up to 8 sends per turn and 3 fresh attempts per cell per invocation, including the first. Transient failures respect `Retry-After` and reset headers. Partial streams never dispatch tools. A command timeout or deadline does not trigger a new attempt. Billing or identity failures stop new requests.
- **Spend:** `--max-run-tokens` and `--max-run-cost-usd` stop new sends on reaching the threshold or missing required usage. The latter requires numeric `usage.cost`. In-flight calls may still be billed. Use a provider-side hard limit.
- **Recovery:** re-run the same selection after resolving the failure. Verified archives are skipped; partial attempts remain separate. Restore any missing evidence or scratch first. A swarm stopped entirely by length, context or content filters remains incomplete.

</details>

<details>
<summary>Reference: study design, scoring and independent proof review</summary>

## Experiment

The formal study has **660 rollouts** at N=16 and N=64. With the optional N=128 extension it reaches **792 rollouts**: 11 models × 24 task–size combinations × 3 independent repetitions, excluding the pilot. Compare only the four shared tasks across all three sizes. N=128 accounts for 844,800 of the full 2,164,800 possible agent-turns (39%).

| Agents per swarm | [Tasks](swarmorg/tasks.py) | Rollouts |
| ---: | --- | ---: |
| 16 | All 10 tasks | 330 |
| 64 | All 10 tasks | 330 |
| 128 | `navier-stokes-3d-possible`, `open-collatz`, `open-circle-packing`, `open-erdos-autocorrelation` | 132 |

## What counts as progress

Agents run concurrently with private workspaces, shared storage and messaging. [Objectives](swarmorg/objectives.py) are fixed; there is no score feedback. Proof and construction tasks each account for half the rollouts.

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

## Offline scoring and proof review

The [runner](swarmorg/run.py) snapshots changed private `/workspace/candidate.json` files (≤128 KiB) when commands return. The [scorer](swarmorg/scoring.py) checks constructions exactly. `progress.best_so_far` tracks swarm improvements; a submitter need not be the sole author. Compare `exact` scores at a common reported-token checkpoint, including cache reads but excluding retries and in-flight requests.

For authorized review of sealed evidence only:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --export-reviews ../proofs --json-out ../before-review.json
# After independent review:
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --reviews ../proofs --at-tokens 1000000 --json-out ../reviewed.json
```

Keep review packets private and inspect free text for identifying details. An independent expert checks the statement, hypotheses, argument and bound. Edit only `decision` (`accepted`, `rejected` or `pending`), `reviewer` and `reason`. The [analyzer](swarmorg/analyze.py) verifies the packet against the sealed proof. Missing decisions stay pending.

</details>
