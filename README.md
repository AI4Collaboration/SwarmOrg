# SwarmOrg

## Run requirements

1. **Keep all traces from every attempt.** Preserve the full raw tree, interrupted and retried attempts, sealed archives, manifests and reports outside Git. Include all [provider-returned reasoning, tools, messages and candidate versions](docs/collection.md#trace-files).
2. **One swarm works on one open research problem per run.** Use **reasoning effort = high**, N = **1, 4, 8, 16, 64**, scheduling seed **7281**, 50 turns per member and 7,200 seconds per run. N = 1 is the **single-agent baseline** only.
3. **Ayush and Rishit each tune their own concurrency.** Start with `--parallel auto`. [Maximize sustained responses per minute](docs/collection.md#maximize-throughput-on-your-host) on your own host and gateway. Keep all five assigned models in the queue.
4. **Verify all 250 runs per owner.** Seal every completed run. Check trace coverage, missing results and flat scores before interpreting uplift.

| Owner | Assigned models | Set in your shell |
|---|---|---|
| **Ayush** | Claude (`opus`, `sonnet`) and OpenAI (`astra`, `sol`, `terra`) | `OWNER=ayush` |
| **Rishit** | Gemini (`neon`), DeepSeek (`ds-v4.1-flash`), Kimi (`kimi-k3.1-pro`) and Nemotron (`ultra`, `lightning`) | `OWNER=rishit` |

[500 runs](config.json) cover 10 models × 10 problems × 5 sizes. Each owner has 50 baseline runs and 200 swarm runs, up to 232,500 member responses. [Model IDs](docs/collection.md#model-lineup-and-run-owners)

The [OpenAI size pilot](docs/research.md#openai-size-pilot) tests N = 16, 32 and 64 at 16 turns on two shortlisted tasks. Keep these runs separate from the 500-run design. Assess the size and turn results before launching that design.

## Tasks and progress

Each run has one metric. The [ten problems](docs/research.md#ten-research-problems) cover 3D Euler and Navier–Stokes, sharp convolution inequalities, Kakeya sums and differences, Shannon capacity, sphere contacts and Ramsey theory. Every result is a construction with an [automatic verifier](swarmorg/research_scoring.py). We measure the strongest verified bound reached over time. There is no pass score or manual grading. Check progress at 25%, 50% and 75% of the budget. Separate late improvements, continued search without improvement and missing results.

Members get `bash`, `send` and `read`. A solo participant gets `bash`. Everyone can discover installed tools, write programs and compile their own tools offline. Use `python3 check.py` to verify a candidate privately. Teammates can share and reuse them through files and Git.

## Run your assignment

Follow [setup](docs/research.md#setup), set `OWNER` from the table, then preview and test without inference.

```sh
export SWARMORG_THINKING_LEVEL=high
OUT="../research-${OWNER:?Set OWNER to ayush or rishit}"
python3.12 -m swarmorg.research --owner "$OWNER"
python3.12 scripts/check-pilot --owner "$OWNER" --parallel auto &&
  python3.12 scripts/check-concurrency --owner "$OWNER" --rounds 24
```

Check `capacity.fits` and [gateway credentials](docs/collection.md#environment-variables). After collection is authorized, run in the same shell. Resume with the same checkout, image, settings and output path. Keep the [Terra fast diagnostic](docs/research.md#terra-fast-diagnostic) separate.

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --parallel auto \
  --agent swarmorg.axonhub_agent --out "$OUT" --execute --allow-paid
```

## Verify and retain traces

Keep `$OUT`, `$OUT-sealed`, the turn export and both reports. Compare each size with its matching N = 1 result at [full and matched budgets](docs/research.md#measuring-uplift).

```sh
python3.12 -m swarmorg.research --owner "$OWNER" --check "$OUT" --seal "$OUT-sealed" &&
  python3.12 -m swarmorg.cot_monitor "$OUT-sealed" \
    --out "$OUT-coverage.json" --export-turns "$OUT-turns.jsonl" &&
  python3.12 -m swarmorg.research_report "$OUT-sealed" --owner "$OWNER" --out "$OUT-progress.json"
```

[Problem statements](swarmorg/research_tasks.py) · [Scoring and calibration](docs/research.md) · [Retries and resume](docs/collection.md#scheduling-retries-and-resuming-for-all-designs) · [Legacy portfolio replication](docs/collection.md#other-schedules)
