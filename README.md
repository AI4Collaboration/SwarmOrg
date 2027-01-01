# SwarmOrg

## Ayush assignment

**Collect 250 runs (5 models × 10 problems × 5 sizes). Keep all traces from every attempt.** Use [the commands below](#run-your-assignment) with `--owner ayush`.

- **Five models** — Claude Opus 5.6 (`opus`), Claude Sonnet 5.6 (`sonnet`), GPT-6.3 Astra (`astra`), GPT-6.2 Sol (`sol`) and GPT-6.1 Terra (`terra`).
- **One swarm, one problem per run.** For each model, run all [10 problems](#selection-protocol) once at each N = **1, 4, 8, 16, 32**. That gives 40 swarm runs and 10 single-agent baselines (N = 1 only) per model.
- **Up to 20 turns per member**, **reasoning effort = high**, scheduling seed **7281**, 7,200 seconds per run. Keep messaging, shared files and Git enabled for every swarm.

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

Confirm `phase=research`, `owner=ayush`, `turns=20`, `peak_members=32` and one problem in each run's `tasks` list.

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

**Ayush's upload** — Use `research-ayush-t20-headroom3-openrouter/` in the [SwarmOrg bucket](https://huggingface.co/buckets/ai4collaboration/swarmorg-rollout). Upload the contents of `$OUT/` under `raw/` and `$OUT-sealed/` under `sealed/`. Include both reports and the turn export alongside those folders. Share the folder link and verified count.

## Model assignments

The [main plan](config.json) covers 400 runs across eight models. Ayush owns 250. Rishit owns 150 with Gemini 4 Neon (`neon`), DeepSeek V4.1 Flash 1017 (`ds-v4.1-flash`) and Nemotron 3 Ultra 550B A55B (`ultra`). Both owners use the same ten problems and five sizes. Rishit's main command uses `OWNER=rishit`.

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
