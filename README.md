# SwarmOrg

## Run requirements

1. **Keep all traces from every attempt.** Preserve the full raw tree, interrupted and retried attempts, sealed archives, manifests and reports outside Git. Include all [provider-returned reasoning, tools, messages and candidate versions](docs/collection.md#trace-files).
2. **One swarm tackles one research problem per run.** Use **reasoning effort = high**, N = **1, 4, 8, 16, 64**, scheduling seed **7281**, 50 turns per member and 7,200 seconds per run. N = 1 is the **single-agent baseline** only.
3. **Ayush and Rishit each tune their own concurrency.** Start with `--parallel auto`. [Maximize sustained responses per minute](docs/collection.md#maximize-throughput-on-your-host) on your own host and gateway. Keep all five assigned models in the queue.
4. **Verify every authorized run.** Seal every completed run. Check trace coverage, missing results and flat scores before interpreting uplift.

| Owner | Assigned models | Set in your shell |
|---|---|---|
| **Ayush** | Claude (`opus`, `sonnet`) and OpenAI (`astra`, `sol`, `terra`) | `OWNER=ayush` |
| **Rishit** | Gemini (`neon`), DeepSeek (`ds-v4.1-flash`), GLM Flash (`glm-flash`) and Nemotron (`ultra`, `lightning`) | `OWNER=rishit` |

## Tasks and progress

The [500-run draft](config.json) covers 10 models × 10 problems × 5 sizes. Each owner has 250 runs including 50 single-agent baselines. **Start with the six main problems once collection is authorized.** Use fresh runs for inference. Screening for team-size gains enriches the sample for positive results.

| Set | [One problem per run](docs/research.md#ten-research-problems) | Runs per owner |
|---|---|---:|
| `--task-set main` | Sidon autoconvolution, Heilbronn triangles, star discrepancy, empty rectangles, 3D Navier–Stokes enstrophy growth, erasure-robust frames | 150 |
| `--task-set additional` | Barnard–Steinerberger autocorrelation, spherical codes, planar Hardy–Littlewood, disk covering | 100 |

The host [verifies](swarmorg/research_scoring.py) each construction and tracks the best bound over time. There is no pass score or manual grading. Compare full and matched token budgets. Inspect late gains, continued attempts without progress and missing results separately.

Members get `bash`, `send` and `read`. A solo participant gets `bash`. Everyone can discover installed tools, write programs and compile their own tools offline. Use `python3 check.py` to verify a candidate privately. Teammates can share and reuse them through files and Git.

## Run your assignment

Follow [setup](docs/research.md#setup), set `OWNER` from the table and preview without inference. Use `SET=additional` for the four remaining problems. Omitting `--task-set` selects all ten. Use separate output paths for each selection.

```sh
export SWARMORG_THINKING_LEVEL=high
SET=main
OUT="../research-${OWNER:?Set OWNER to ayush or rishit}-$SET"
python3.12 -m swarmorg.research --owner "$OWNER" --task-set "$SET"
python3.12 scripts/check-pilot --owner "$OWNER" --task-set "$SET" --parallel auto &&
  python3.12 scripts/check-concurrency --owner "$OWNER" --rounds 24
```

Check `capacity.fits` and [gateway credentials](docs/collection.md#environment-variables). After collection is authorized, run in the same shell. Resume with the same checkout, image, settings and output path. Keep [pilot data](docs/research.md#astra-screening) separate.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --task-set "$SET" --parallel auto \
  --agent swarmorg.axonhub_agent --out "$OUT" --execute --allow-paid
```

## Verify and retain traces

Keep `$OUT`, `$OUT-sealed`, the turn export and both reports. Compare each size with its matching N = 1 result at [full and matched budgets](docs/research.md#measuring-uplift).

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --task-set "$SET" --check "$OUT" --seal "$OUT-sealed" &&
  python3.12 -m swarmorg.cot_monitor "$OUT-sealed" \
    --out "$OUT-coverage.json" --export-turns "$OUT-turns.jsonl" &&
  python3.12 -m swarmorg.research_report "$OUT-sealed" --owner "$OWNER" --task-set "$SET" --out "$OUT-progress.json"
```

[Problem statements](swarmorg/continuous.py) · [Scoring and calibration](docs/research.md) · [Retries and resume](docs/collection.md#scheduling-retries-and-resuming-for-all-designs) · [Legacy portfolio replication](docs/collection.md#other-schedules)
