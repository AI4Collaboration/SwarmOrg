# SwarmOrg

## Run requirements

1. **Keep all traces from every attempt.** Preserve the full raw tree, interrupted and retried attempts, sealed archives, manifests and reports outside Git. Include all [provider-returned reasoning, tools, messages and candidate versions](docs/collection.md#trace-files).
2. **One swarm tackles one research problem per run.** Use **reasoning effort = high**, N = **1, 4, 8, 16, 32**, scheduling seed **7281**, up to 20 turns per member and 7,200 seconds per run. N = 1 is the **single-agent baseline** only.
3. **Ayush and Rishit use the same [research image and team memory limits](docs/research.md#setup).** Each owner tunes concurrency independently. Start with `--parallel auto` and [maximize sustained responses per minute](docs/collection.md#maximize-throughput-on-your-host) with all assigned models in the queue.
4. **Verify every authorized run.** Seal every completed run. Check trace coverage, missing results and flat scores before interpreting uplift.

## Model assignments

The [400-run plan](config.json) covers **8 models × 10 problems × 5 sizes**. It includes 320 swarm runs and 80 single-agent baselines.

| Owner | Assigned models and aliases | Runs (including N = 1) | Set in your shell |
|---|---|---|---|
| **Ayush** | Claude Opus 5.6 (`opus`), Claude Sonnet 5.6 (`sonnet`)<br>GPT-6.3 Astra (`astra`), GPT-6.2 Sol (`sol`), GPT-6.1 Terra (`terra`) | 250 (50 solo) | `OWNER=ayush` |
| **Rishit** | Gemini 4 Neon (`neon`), DeepSeek V4.1 Flash 1017 (`ds-v4.1-flash`)<br>Nemotron 3 Ultra 550B A55B (`ultra`) | 150 (30 solo) | `OWNER=rishit` |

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

## Run your assignment

Follow [setup](docs/research.md#setup), set `OWNER` from the table and preview without inference. The shared adapter `swarmorg.axonhub_agent` selects OpenRouter from the URL. It enables [prompt caching](docs/collection.md#prompt-caching) and disables context compression and answer replay.

```sh
export SWARMORG_THINKING_LEVEL=high
export OPENAI_BASE_URL=https://openrouter.ai/api/v1
export SWARMORG_PROMPT_CACHE=openrouter
OUT="../research-${OWNER:?Set OWNER to ayush or rishit}-t20-headroom3-openrouter"
python3.12 -m swarmorg.research --owner "$OWNER"
python3.12 scripts/check-pilot --owner "$OWNER" --parallel auto &&
  python3.12 scripts/check-concurrency --owner "$OWNER" --rounds 9
```

Check `capacity.fits` and set [`OPENROUTER_API_KEY` or `OPENROUTER`](docs/collection.md#environment-variables) outside Git. After collection is authorized, run in the same shell. Resume with the same checkout, image, settings and output path. If the assignment changed, [reuse matching runs](docs/collection.md#reuse-matching-runs) before starting. Keep calibration files outside the run directory.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --parallel auto \
  --agent swarmorg.axonhub_agent --out "$OUT" --execute --allow-paid
```

## Verify and retain traces

Inspect `review` for [output and context limits](docs/collection.md#message-integrity). Keep affected runs and their stop reasons visible in the analysis.

Keep `$OUT`, `$OUT-sealed`, the turn export and both reports. Use the traces to assess coordination and specialization. The [combined report](docs/research.md#combined-report) covers 480 swarm size comparisons in `by_size_pair` and 320 comparisons with N = 1 in `by_size`. [Compare at full and matched budgets](docs/research.md#measuring-uplift). A ratio above 1 favors the larger size.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --check "$OUT" --seal "$OUT-sealed" &&
  python3.12 -m swarmorg.cot_monitor "$OUT-sealed" \
    --out "$OUT-coverage.json" --export-turns "$OUT-turns.jsonl" &&
  python3.12 -m swarmorg.research_report "$OUT-sealed" --owner "$OWNER" --out "$OUT-progress.json"
```

[Problems and verifiers](docs/problems.md) · [Scoring and calibration](docs/research.md) · [Retries and resume](docs/collection.md#retries-and-resume)
