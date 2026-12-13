# SwarmOrg

SwarmOrg studies how agents organize on open-ended research tasks without assigned roles or a designated leader. Each rollout is one swarm working on one task with one model.

## Experiment

[config.json](config.json) defines one `focused` matrix: **14 models from 6 families, 3 independent repetitions, 1,008 rollouts**. Each model runs 24 task–size combinations three times. Repetitions are separate runs, not API seed values.

| Agents per swarm | [Tasks](swarmorg/tasks.py) | Rollouts |
| ---: | --- | ---: |
| 16 | All 10 | 420 |
| 64 | All 10 | 420 |
| 128 | `navier-stokes-3d-possible`, `open-collatz`, `open-circle-packing`, `open-erdos-autocorrelation` | 168 |

| Family | CLI alias | Model ID |
| --- | --- | --- |
| Anthropic | `haiku` | `anthropic/claude-haiku-5.5` |
| Anthropic | `sonnet` | `anthropic/claude-sonnet-5.5` |
| Google | `hydrogen` | `google/gemini-4-hydrogen` |
| Google | `neon` | `google/gemini-4-neon` |
| DeepSeek | `ds-v4-flash` | `deepseek/deepseek-v4-flash-0731` |
| DeepSeek | `ds-v4-pro` | `deepseek/deepseek-v4-pro-0813` |
| DeepSeek | `ds-v4.1-flash` | `deepseek/deepseek-v4.1-flash-1017` |
| Z.ai | `glm-5.3-flash` | `z-ai/glm-5.3-flash` |
| Z.ai | `glm-5.3` | `z-ai/glm-5.3` |
| Z.ai | `glm-5.4` | `z-ai/glm-5.4` |
| Moonshot | `kimi-k3` | `moonshotai/kimi-k3` |
| Moonshot | `kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` |
| NVIDIA | `ultra` | `nvidia/nemotron-3-ultra-550b-a55b` |
| NVIDIA | `lightning` | `nvidia/nemotron-3.5-lightning` |

Agents run concurrently in an isolated, offline Linux container. Each has a private workspace, a shared project directory and messaging tools for broadcasts, direct messages and public topic channels. The [runner](swarmorg/run.py) leaves reasoning effort at the model's native default. Each agent gets up to 40 turns and each request allows up to 65,536 output tokens. A bash command has 30 seconds; the swarm has 3,600 seconds including API queues and backoff. A final answer or three consecutive identical tool turns with unchanged results stops an agent.

## What counts as progress

Each [task](swarmorg/objectives.py) has one fixed target across models, swarm sizes and repetitions. There are no difficulty levels, score feedback, synchronized rounds or thresholds that stop a search. Proof and construction tasks each account for 504 rollouts.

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

## Run the matrix

Use Python 3.12 on Linux with Docker and one OpenAI-compatible gateway for all models. It must support `/chat/completions`, tool calls, streaming and usage reporting. Set `OPENAI_BASE_URL` to the supplied API base, including its version path, and `OPENAI_API_KEY` or `OPENAI_API_KEY_FILE` on the host. These are client conventions, not a model selection. Alternatively pass `--base-url` and `--key-file`. Keep credentials and output outside the repository.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-ci

# Preview the full matrix without submitting requests.
python3.12 -m swarmorg.run --out ../swarmorg-v5

# Preview a single cell.
python3.12 -m swarmorg.run --models haiku --tasks open-circle-packing --populations 16 --repeats 1 --out ../swarmorg-v5
```

Check the gateway, model IDs, `pending_cohorts` and `max_agent_turns` before execution. The full matrix allows **2,204,160 agent-turns**; this is not a token or price estimate. Open weights do not imply free gateway access. To execute, repeat the intended preview command with **both** `--execute --allow-paid`.

- `--models`, `--tasks`, `--populations` and `--repeats` select subsets. `--repeats 1` selects the first repetition; the default selects all three.
- If the gateway uses different deployment names for the same models, pass `--model-map /path/to/map.json`, for example `{"neon":"gateway/neon-deployment"}`. Check `catalog_id` and `model_id` in the preview.
- `--max-run-tokens` and `--max-run-cost-usd` stop new requests based on reported usage across all models in one invocation. Caps default to zero (off); in-flight requests can exceed a cap. Only set a USD cap if the gateway reports `usage.cost`.

**Concurrency.** The scheduler admits entire swarms, up to 512 active agents overall, 128 agents and 10 cohorts per model. It preserves each model's queue order and fits larger ready swarms first. As each sandbox closes, the slots become available for inference while a separate queue seals up to two archives at once. Use `--config` for JSON overrides such as `{"scheduler":{"cohort_concurrency":1,"max_concurrent_agents":128}}`. Agent caps must fit the largest selected swarm. HTTP limits are separate and can be smaller than a swarm:

- `--max-inflight`, `--rpm-limit`, `--tpm-limit` apply per model. The default request ceiling is the per-model agent cap.
- `--gateway-max-inflight`, `--gateway-rpm-limit`, `--gateway-tpm-limit` share a single account allowance across the models **in this process**. Defaults are 512 simultaneous requests with no fixed RPM or TPM target. Set these to the gateway's actual limits; they are not a claim about provider capacity.
- Every attempt uses both rolling request windows. Token pacing estimates in-flight demand and accounts for reported usage; it is not a hard token cap. HTTP 429/503/529 slows the affected model (or the gateway for `X-RateLimit-Scope: global`). Each overload wave halves its limit once. Successful windows raise it by a quarter up to the configured ceiling. Waiting through a cooldown consumes no HTTP slot.

**Retries.** `max_retries` allows 8 HTTP attempts in total per turn, including the first send. Transient network errors, overloads, rate limits and unfinished streams back off with jitter, respecting `Retry-After`. A retry can incur gateway charges. Invalid credentials, explicit quota/billing denials and spend stops halt new requests across models. `max_attempts` allows up to 3 sandbox starts **before registration**, releasing agent slots during backoff. A registered rollout is never automatically rerun; resume explicitly to retry incomplete cells in fresh directories.

**Completion.** A participant hitting `length`, `context_limit` or `content_filter` stops individually, without dispatching truncated tools. If these are the only stops across the entire swarm, the attempt is `all_participants_limited`: it remains incomplete, retains its evidence and does not count toward the matrix. Review `stop_counts` separately from scores: a completed rollout need not have a valid candidate. Older v5 records that incorrectly marked an all-limited cohort complete are flagged on analysis and block resume. Preserve those records and rerun only the affected cell in a separate output directory.

## Return results

Use a fresh `--out` for the study. Resume with the same gateway, deployment mapping, Docker image and settings. The preview's `matrix_sha256` identifies the experiment, including the full roster, task source, tools and budgets. Filtering the matrix or adjusting request pacing does not change it. A different or missing experiment fingerprint or rebuilt `swarmorg-sci` image digest blocks reuse.

The runner records `in_progress` in `index.json` before dispatch and while awaiting archival. On resume it checks the selected cells against the current and previous invocation indexes, including attempts on earlier scratch volumes:

- A verified archive and manifest are reused. A complete working directory can be sealed without inference, under a fresh name if either final file already exists.
- If recorded work is missing, or only one final file survives without a complete source, preflight stops **before any model calls**. Restore the evidence or remount the original volume and preview again. Do not clear the indexes to force a retry.
- An incomplete attempt stays in place; an explicit retry uses a new attempt name.

Return the entire output directory through the agreed private channel, including `.tar.gz` archives, `.archive.json` manifests, incomplete attempts, `index.json`, `invocations/`, `analysis.json` and `.swarmorg-scratch.json` if present. Retain unsealed attempt directories on external scratch as well. Do not include credentials. The index records usage, retries, missing-usage counts, peak active agents and HTTP concurrency. Analysis reports include gateway-returned `served_models` and the resolved `sandbox_image_id` when available.

## Offline scoring and proof review

Collection requires no reviewer. The default `analysis.json` includes construction scores and pending proof claims. To [rescore](swarmorg/analyze.py) sealed archives without executing participant code:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --export-reviews ../proofs --json-out ../before-review.json
# After independent review:
python3.12 -m swarmorg.analyze ../swarmorg-v5 --score --reviews ../proofs --at-tokens 1000000 --json-out ../reviewed.json
```

`--export-reviews` creates a new private directory of proof packets without model, N or timing labels. Have an independent subject expert check the exact statement, hypotheses, reasoning and claimed numerical bound. Change only `decision` (`accepted`, `rejected` or `pending`), `reviewer` and `reason`; both text fields are required for a decision. Use only trusted operator files with `--reviews`. Decisions are bound to the sealed archive and original candidate, not read from the swarm. Missing decisions stay pending. Neither automatic checks nor expert review establish optimality.

`progress.best_so_far` records strict improvements at their original observation time, with cumulative responses and tokens across **all** participants. `progress.best` is the strongest computed or accepted submission, even if overwritten later. No result is `null`, not zero. Inspect `progress.counts` for pending, invalid, rejected and duplicate entries. A result is provisional while reviews are outstanding.

Compare only like tasks under the same protocol. For a three-size comparison use the four common tasks. The per-agent turn cap gives larger swarms more total resources. `--at-tokens` adds a common checkpoint using gateway-reported total tokens of returned responses, including cached tokens, excluding in-flight calls and HTTP retries. Checkpoints strictly reached before any missing-usage response remain scored, while checkpoints at or beyond a usage gap report `unknown_usage` and checkpoints with pending proof reviews set `best` to `null` (`pending_review`). Compare `exact` rational values rather than rounded floats when breaking close ties. Use the invocation ledger for billing. Earlier archives retain only their historical project scores, never an inferred progress curve.

Communication metrics describe messages and reads. `targeted_lcc` includes mutual reads through public topic channels, not just private exchanges. File counts and filename matches do not establish research progress or peer review.
