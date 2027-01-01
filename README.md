# SwarmOrg

**Keep every trace from every attempt.** One problem per run, up to 20 turns per agent, reasoning effort = high.

| Owner | Current assignment | Where to stop |
|---|---|---|
| [Ayush](#ayush-assignment) | Complete the **250** single-problem runs, including 50 solo baselines | Verify and upload. No extra solos or N = 64 runs. |
| [Rishit](#rishit-independent-search) | Collect **228** new independent solos for the historical cases | Stop after Stage 1. The additional 288 are on hold. |

## Ayush assignment

**Pull the latest main for a new collection. Use [the owner commands](#run-your-assignment) with `--owner ayush` only.** Check existing output before launching. The target is 250 total runs across the five models in [config.json](config.json). Resume only missing work.

- **Five models** — Claude Opus 5.6 (`opus`), Claude Sonnet 5.6 (`sonnet`), GPT-6.3 Astra (`astra`), GPT-6.2 Sol (`sol`) and GPT-6.1 Terra (`terra`).
- **One swarm, one problem per run.** For each model, run all [10 problems](#selection-protocol) once at each N = **1, 4, 8, 16, 32**. That gives 40 swarm runs and 10 single-agent baselines (N = 1 only) per model.
- **Up to 20 turns per member**, **reasoning effort = high**, scheduling seed **7281**, 7,200 seconds per run. Keep messaging, shared files and Git enabled for every swarm.

**Stop after verification and upload.** Keep the original 50 solo baselines as score targets. Rishit's 228 controls match specific historical teams. Once the 200 Ayush swarm traces are available, we will apply the [same role-change criterion](docs/research.md#independent-search-controls) and register any additional controls separately. Do not run `swarmorg.independent` for Ayush now.

The 12 runs in [`pilot-n64-s7281/`](https://huggingface.co/buckets/ai4collaboration/swarmorg-rollout/tree/pilot-n64-s7281) belong to the completed three-project pilot (N = 64, 50 turns). **Leave that folder intact and exclude it from the 250.** If you already uploaded the single-problem runs elsewhere, share that link before starting another run.

## Run your assignment

**1. Preview the plan without inference.** For a new collection, update `main` with `git pull --ff-only` and follow [setup](docs/research.md#setup) using the same saved research image and memory limits as Rishit. Run all steps from the repo root in the same shell.

```sh
. .venv/bin/activate
OWNER=ayush
OUT="../research-${OWNER}-t20-headroom3-openrouter"
export SWARMORG_THINKING_LEVEL=high
export OPENAI_BASE_URL=https://openrouter.ai/api/v1
export SWARMORG_PROMPT_CACHE=openrouter
python3.12 -m swarmorg.research --owner "$OWNER"
```

Confirm `phase=research`, `owner=ayush`, `turns=20`, `peak_members=32` and one problem in each run's `tasks` list. Each size has 50 runs. The full matrix allows up to 61,000 model responses.

If you already started this assignment, keep the original checkout, image and settings. Point `OUT` at the original raw directory and run `python3.12 -m swarmorg.research --owner "$OWNER" --check "$OUT"`. If complete, skip to [verification](#verify-and-retain-traces). A partial batch returns status 1 and lists pending or incomplete runs. [Resuming](docs/collection.md#retries-and-resume) skips completed runs.

**2. Check the host without inference.** With `--owner ayush`, `check-pilot` tests the single-problem setup. Expect `cells=250`, `settings=50`, `workspaces=610` and `capacity.fits=true`.

```sh
python3.12 scripts/check-pilot --owner "$OWNER" --parallel auto &&
  python3.12 scripts/check-concurrency --owner "$OWNER" --population 32 --rounds 9
```

**3. Start or resume paid collection.** After both checks pass and collection is authorized, set [`OPENROUTER_API_KEY` or `OPENROUTER`](docs/collection.md#environment-variables) outside Git. This command queues all five models.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --parallel auto \
  --agent swarmorg.axonhub_agent --out "$OUT" --execute --allow-paid
```

The adapter uses OpenRouter with [prompt caching](docs/collection.md#prompt-caching) and disables context compression and response replay. Each owner should [maximize sustained responses per minute](docs/collection.md#maximize-throughput-on-your-host) on their host. Tune concurrency and request limits while keeping the [study settings](config.json) fixed.

## Verify and retain traces

**Preserve the entire raw directory**, including interrupted and retried attempts, [provider-returned reasoning, tool calls, messages and candidate versions](docs/collection.md#trace-files). Keep outputs outside Git. Inspect `review` for [output and context limits](docs/collection.md#message-integrity). Use fresh report and export filenames if you repeat verification.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --check "$OUT" --seal "$OUT-sealed" &&
  python3.12 -m swarmorg.cot_monitor "$OUT-sealed" \
    --out "$OUT-coverage.json" --export-turns "$OUT-turns.jsonl" &&
  python3.12 -m swarmorg.research_report "$OUT-sealed" --owner "$OWNER" --out "$OUT-progress.json"
```

**Ayush's completion check** — 250 sealed runs (200 swarms and 50 single-agent baselines). Confirm `ready=true`, `complete_runs=250` and `missing_runs=[]` in the progress report and `cohorts=250` in the coverage report.

**Ayush's upload** — Use `research-ayush-t20-headroom3-openrouter/` in the [SwarmOrg bucket](https://huggingface.co/buckets/ai4collaboration/swarmorg-rollout). Upload the contents of `$OUT/` under `raw/` and `$OUT-sealed/` under `sealed/`. Include both reports and the turn export alongside those folders. Share the folder link and verified count. Keep this prefix separate from the independent controls.

## Rishit independent search

**Start with Stage 1 only.** Use the [independent batches in config.json](config.json). Keep the 350 historical runs intact. Neither `--owner rishit` nor `--owner rishit-1214` selects these controls.

| Stage | What it checks | Original gateway | OpenRouter | New solos |
|---|---|---:|---:|---:|
| **1 · Priority** | All 10 dynamic specialization cases with feedback first read after the team matched the solo score | 164 | 64 | **228** |
| **2 · On hold** | Complete one 32-way comparison per problem, covering all seven historical deployments | 160 | 128 | **288** |

Each slot is a fresh **N = 1** run with a private sandbox. A batch of K slots matches one historical K-member swarm. Use the same problem, verifier, model version, image, **reasoning effort = high**, up to **20 turns** and **7,200 seconds**. Keep the original solo score as the target. Never include that run in the independent pool. Seed 7281 controls scheduling only. Each slot starts a new provider session.

Stage 1 matches the original concurrency in ten groups (1 × 4, 4 × 16 and 5 × 32). **Stop after 228.** Stage 2 needs separate approval. It reuses the 32 Neon projection-design solos from Stage 1 and adds nine groups of 32. Together they require **516 distinct solos**. Historical solo usage suggests roughly 152M tokens for Stage 1 and 126M more for Stage 2.

<details>
<summary>Exact batches by deployment</summary>

| Model | Route | Stage 1 | Stage 2 additions |
|---|---|---|---|
| Gemini 4 Neon | original | Navier–Stokes ×16, covering ×16, projection design ×32 | — |
| DeepSeek V4.1 Flash 1017 | original | Heilbronn ×16 and ×32 separately, star discrepancy ×32, unimodular energy ×4 | Unimodular energy ×32, erasure frame ×32 |
| GLM 5.3 Flash | original | Komlós ×16 | Covering ×32 |
| Nemotron 3 Ultra | original | — | Hardy–Littlewood ×32, dispersion ×32 |
| GPT-6 Luna | OpenRouter | Heilbronn ×32 | Navier–Stokes ×32 |
| DeepSeek V4.1 Flash 1214 | OpenRouter | Unimodular energy ×32 | Heilbronn ×32, Komlós ×32 |
| Nemotron 3.5 Lightning | OpenRouter | — | Star discrepancy ×32 |

GLM is included only to match historical cases. Flag unavailable deployments as missing. Do not substitute another version.

</details>

<details>
<summary>Preview, collect, verify and upload the independent solos</summary>

Update `main` with `git pull --ff-only`. Follow [setup](docs/research.md#setup) on the original host with its saved research image. Start in a fresh shell for each route. Keep the same output directory when resuming. Preview the full stage without inference.

```sh
. .venv/bin/activate
STAGE=1
OUT=../research-rishit-independent-s7281-t20
export SWARMORG_THINKING_LEVEL=high SWARMORG_PROMPT_CACHE=openrouter
python3.12 -m swarmorg.independent --stage "$STAGE"
```

Run the next two blocks once per route. Set **one** route per shell and supply its [credentials outside Git](docs/collection.md#environment-variables).

- `ROUTE=original` — restore the `OPENAI_BASE_URL` and credentials used for `research-rishit-t20-headroom3-v2/`.
- `ROUTE=openrouter` — set `export OPENAI_BASE_URL=https://openrouter.ai/api/v1` and supply `OPENROUTER_API_KEY` or `OPENROUTER`.

Preflight checks local settings and host capacity. Confirm the original endpoint separately. Preflight sends no model requests. The launcher prepares all K private workspaces before starting the clock, staggering requests across 25 seconds. A 32-way batch requires 64 GiB in the sandbox pool (2 GiB per solo). Keep the original memory limits.

```sh
python3.12 -m swarmorg.independent --stage "$STAGE" --route "$ROUTE" --preflight
```

After approval, collect or resume the same route. The launcher runs one batch at a time, skips completed slots and preserves previous attempts. Use `--model ALIAS` to narrow a route if needed. On separate hosts, assign each batch once and merge the distinct raw batch folders before checking.

```sh
python3.12 -m swarmorg.independent --stage "$STAGE" --route "$ROUTE" \
  --formal --populations 1 --out "$OUT/raw" --execute --allow-paid
```

After **both routes**, verify the whole stage. Use fresh coverage and export filenames on repeat checks.

```sh
python3.12 -m swarmorg.independent --stage "$STAGE" --check "$OUT/raw" --seal "$OUT/sealed/stage-$STAGE" &&
  python3.12 -m swarmorg.cot_monitor "$OUT/sealed/stage-$STAGE" \
    --out "$OUT/coverage-$STAGE.json" --export-turns "$OUT/turns-$STAGE.jsonl"
```

Stage 1 should have `ready=true`, 228 completed solos and 10 synchronized batches. Inspect `review` and `missing_usage`. Exclude split batches (`synchronized=false`) from matched wall-time estimates and flag missing token records for analysis. Keep all raw attempts, plans, sealed traces, provider-returned reasoning, tool calls and candidate versions. Upload the entire output directory under `research-rishit-independent-s7281-t20/` in the [SwarmOrg bucket](https://huggingface.co/buckets/ai4collaboration/swarmorg-rollout). Only after separate approval, repeat with `STAGE=2` for 288 additions in nine batches.

</details>

**Analysis.** Select the best verified candidate across the K private runs offline. Compare equal total token budgets and elapsed time separately. Include misses and report post-target gains at equal additional token budgets. Keep the selected cases separate from the ten-problem sample. A gap against independent search alone cannot establish a causal effect of specialization. [Selection and measurement](docs/research.md#independent-search-controls).


## Model assignments

The [main plan](config.json) covers 400 runs across eight models. Ayush owns 250. Rishit owns 150 with Gemini 4 Neon (`neon`), DeepSeek V4.1 Flash 1017 (`ds-v4.1-flash`) and Nemotron 3 Ultra 550B A55B (`ultra`). Both owners use the same ten problems and five sizes. Rishit's 150 main runs are already collected.

The [combined report](docs/research.md#combined-report) covers 480 swarm size comparisons and 320 comparisons with the single-agent baseline. [Compare full and matched budgets](docs/research.md#measuring-uplift).

<details>
<summary>Rishit · DeepSeek 1214 cross-version comparison (completed, 50 separate runs)</summary>

The [`rishit-1214` assignment](config.json) pairs 50 runs with 1017 by problem and N at seed 7281. Keep them separate from the main plan and the earlier seed 7282 pilot. The commands below document the original collection.

Use the [original 1017 host and saved image](docs/research.md#setup). In a fresh shell restore its `OPENAI_BASE_URL` and [OpenRouter credentials](docs/collection.md#environment-variables). Keep the gateway defaults. Preview and check the host without inference.

```sh
OWNER=rishit-1214
OUT=../research-rishit-1214-s7281-t20
export SWARMORG_THINKING_LEVEL=high SWARMORG_PROMPT_CACHE=openrouter
export SWARMORG_MODEL_MAP='{"ds-v4.1-flash-1214":"deepseek/deepseek-v4.1-flash-1214"}'
python3.12 -m swarmorg.research --owner "$OWNER"
python3.12 scripts/check-pilot --owner "$OWNER" --parallel 32 --max-active-members 256 &&
  python3.12 scripts/check-concurrency --owner "$OWNER" --population 32 --rounds 9
```

After both checks pass, start or resume in the same shell with the 1017 concurrency limits. Then [seal and verify](#verify-and-retain-traces) with the same `OWNER` and `OUT`.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --agent swarmorg.axonhub_agent \
  --parallel 32 --max-active-members 256 --max-inflight 256 \
  --model-limit ds-v4.1-flash-1214=64 --out "$OUT" --execute --allow-paid
```

</details>

## Selection protocol

We study **self-organization and emergent specialization** within one swarm. We select **open-ended research problems with measurable progress**. Each admits many possible constructions and a deterministic [host verifier](swarmorg/research_scoring.py) that scores intermediate results. There is no pass score or manual grade.

1. **Calibrate at one size.** Use only the first complete Astra pilot per problem at N = 16, 16 responses per member, seed 7281 and high reasoning effort. Of 32 candidates, 27 had a matching pilot. Exclude repeats.
2. **Check continued progress.** Replay candidates in host order. Require at least two strict improvements after the first valid score and at least 0.01% improvement from team response 128 to 256 relative to the absolute nonzero midpoint score. Exclude known elementary plateaus.
3. **Require at least 3% verified headroom.** Score a separate published or offline construction with the same verifier. For positive pilot best `S` and reference score `W`, require **H ≥ 1.03**, where `H = W/S` for maximization and `H = S/W` for minimization. This shows how much improvement is demonstrably possible from that endpoint. It gives no guarantee of a gain from larger teams. Keep reference files out of agent workspaces.
4. **Freeze the first ten of 11 eligible problems.** Navier–Stokes leads if eligible. Then follow historical enrollment order. Selection excludes cross-size gains, communication patterns and specialization measures. The [retrospective calibration](docs/research.md#fixed-size-calibration) gives the same ten at thresholds from 2% through 3.5%.

| [Formal problem](docs/problems.md) | Verified objective | Headroom H |
|---|---|---:|
| 3D Navier–Stokes | Maximize instantaneous enstrophy growth | 1.3246× |
| Heilbronn, 20 points | Maximize minimum triangle area | 1.2503× |
| Star discrepancy, 100 points | Minimize worst anchored counting error | 1.0980× |
| Komlós discrepancy | Maximize a lower bound on the constant | 1.0454× |
| Centered Hardy–Littlewood | Maximize a certified planar weak (1,1) bound | 1.0568× |
| Dispersion, 50 points | Minimize largest empty rectangle area | 1.1610× |
| Square covering, 31 disks | Minimize covering radius | 1.0392× |
| Unimodular sequences, length 128 | Minimize aperiodic autocorrelation energy | 1.0395× |
| Erasure-robust frames, 12 vectors in 4D | Maximize worst squared normalized determinant | 2.1286× |
| Four-factor design, 16 points | Minimize worst projected L² star discrepancy | 1.0928× |

Members get `bash`, `send` and `read`. Solo participants get `bash`. Everyone can discover, write, compile and check tools offline. Teammates can share files and Git repositories.

[Problems and verifiers](docs/problems.md) · [Scoring and calibration](docs/research.md) · [Retries and resume](docs/collection.md#retries-and-resume)
