# SwarmOrg

SwarmOrg studies how agents organize on open-ended research tasks without assigned roles or a designated leader. Each rollout is one swarm working on one task with one model.

## Experiment

[config.json](config.json) defines one `focused` matrix: **14 models from 6 families, 3 independent repetitions, 924 rollouts**. Each model runs 22 task–size combinations three times. Repetitions are separate runs, not API seed values.

| Agents per swarm | [Tasks](swarmorg/tasks.py) | Rollouts |
| ---: | --- | ---: |
| 16 | All 10 | 420 |
| 64 | All 10 | 420 |
| 128 | `navier-stokes-3d-possible` and `open-circle-packing` only | 84 |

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

## Run the matrix

Use Python 3.12 on Linux with Docker and one OpenAI-compatible gateway for all models. It must support `/chat/completions`, tool calls, streaming and usage reporting. Set `OPENAI_BASE_URL` to the supplied API base, including its version path, and `OPENAI_API_KEY` or `OPENAI_API_KEY_FILE` on the host. These are client conventions, not a model selection. Alternatively pass `--base-url` and `--key-file`. Keep credentials and output outside the repository.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
docker build -t swarmorg-sci:latest .
python3.12 scripts/check-ci

# Preview the full matrix without submitting requests.
python3.12 -m swarmorg.run --out ../swarmorg-v4

# Preview a single cell.
python3.12 -m swarmorg.run --models haiku --tasks open-circle-packing --populations 16 --repeats 1 --out ../swarmorg-v4
```

Check the gateway, model IDs, `pending_cohorts` and `max_agent_turns` before execution. The full matrix allows **1,774,080 agent-turns**; this is not a token or price estimate. Open weights do not imply free gateway access. To execute, repeat the intended preview command with **both** `--execute --allow-paid`.

- `--models`, `--tasks`, `--populations` and `--repeats` select subsets. `--repeats 1` selects the first repetition; the default selects all three.
- If the gateway uses different deployment names for the same models, pass `--model-map /path/to/map.json`, for example `{"neon":"gateway/neon-deployment"}`. Check `catalog_id` and `model_id` in the preview.
- `--rpm-limit` and `--max-inflight` apply **per model**. Use `--config` for JSON overrides such as `{"scheduler":{"cohort_concurrency":1,"max_concurrent_agents":128}}`. The global limit must fit the largest requested swarm. For shared gateway quotas, run one model at a time.
- `--max-run-tokens` and `--max-run-cost-usd` stop new requests based on reported usage across all models in one invocation. Caps default to zero (off); in-flight requests can exceed a cap. Only set a USD cap if the gateway reports `usage.cost`.

## Return results

Use a fresh `--out` for the study. Resume with the same gateway, deployment mapping and settings. The preview's `matrix_sha256` identifies the experiment, including the full roster, task source, tools and budgets. Filtering the matrix or adjusting request pacing does not change it. A different or missing experiment fingerprint blocks reuse. Completed archives are checksum-verified and skipped. An incomplete attempt stays in place; a retry uses a new attempt name.

Return the entire output directory through the agreed private channel, including `.tar.gz` archives, `.archive.json` manifests, incomplete attempts, `index.json`, `invocations/` and `analysis.json`. Do not include credentials. The index records usage for the latest invocation; retain earlier indexes to account for retries.

To [rescore](swarmorg/analyze.py) sealed archives offline without executing participant code:

```sh
python3.12 -m swarmorg.analyze ../swarmorg-v4 --score --json-out ../summary.json
```

Communication metrics describe messages and reads. `targeted_lcc` includes mutual reads through public topic channels, not just private exchanges. File counts and filename matches do not establish research progress or peer review. The five task-specific verifiers check candidate constructions in the final project, not optimality.
