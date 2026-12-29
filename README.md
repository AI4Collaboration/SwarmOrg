# SwarmOrg

## Run requirements

1. **Keep all traces from every attempt.** Preserve the entire raw directory and sealed archives outside Git, including [provider-returned CoT, tools, messages and results](docs/collection.md#trace-files). Keep failed, retried and partial runs.
2. **Maximize sustained throughput.** Each owner must [tune concurrency](docs/collection.md#maximize-throughput-on-your-host) on their host. Start with `--parallel auto` and measure completed member responses per minute.
3. **Use reasoning effort = high, N = 1, 4, 8, 16, 64 and seed 7281.** N = 1 is the single-agent baseline. Keep prompts, graders and budgets fixed.
4. **Verify all 100 runs per owner.** Seal completed runs and report missing reasoning text. Token counts alone do not establish text coverage.

## Ten-model scale study

| Owner | Models | Shell setting | Design |
|---|---|---|---|
| **Ayush** | Claude (`opus`, `sonnet`) and OpenAI (`astra`, `sol`, `terra`) | `OWNER=ayush` | [size-ayush.json](examples/size-ayush.json) |
| **Rishit** | Gemini (`neon`), DeepSeek (`ds-v4.1-flash`), Kimi (`kimi-k3.1-pro`) and Nemotron (`ultra`, `lightning`) | `OWNER=rishit` | [size-rishit.json](examples/size-rishit.json) |

Each owner runs 5 models × 4 [task bundles](examples/portfolio-bundles.json) × 5 sizes = **100 runs** and up to 93,000 member responses. The combined 200 runs include the [default pilot](examples/size-pilot.json) of **60 runs** (up to 55,800 responses) in Ayush's assignment. Count those once.

Each run gives **one swarm three projects at the same time**. The [team score](swarmorg/portfolio.py) averages the three project scores. Members choose what to work on and can switch projects. This lets us measure [specialization](docs/project-patterns.md) and [code reuse](docs/peer-revisions.md). The three projects share one budget of 50 turns per member and 7,200 seconds per run.

## Run and tune your assignment

Complete [host setup](docs/collection.md#environment-and-docker-setup) and set `OWNER` from the table above. From the repository root, preview your schedule and test the largest team without provider calls.

```sh
export SWARMORG_THINKING_LEVEL=high
DESIGN="examples/size-${OWNER:?Set OWNER to ayush or rishit}.json"
OUT="../results-$OWNER"
python3.12 -m swarmorg.portfolio_pilot --design "$DESIGN"
python3.12 scripts/check-pilot --design "$DESIGN" --parallel auto &&
  python3.12 scripts/check-concurrency --design "$DESIGN" --rounds 24
```

Check `capacity.fits` and the [gateway settings](docs/collection.md#environment-variables). Once collection is authorized, run in the same shell. Use a fresh directory for a changed prompt or revision. Resume unchanged runs in place. Keep Terra-only priority diagnostics separate.

```sh
python3.12 -m swarmorg.portfolio_pilot --design "$DESIGN" \
  --agent swarmorg.axonhub_agent --out "$OUT" --parallel auto \
  --execute --allow-paid
```

## Verify and retain traces

Keep `$OUT`, `$OUT-sealed` and both reports. Sealing covers completed runs. Earlier attempts remain under `$OUT`. Inspect `missing_cot_cells` and `partial_cot_cells` before interpreting reasoning.

```sh
python3.12 -m swarmorg.portfolio_pilot --design "$DESIGN" --check "$OUT" --seal "$OUT-sealed" &&
  python3.12 -m swarmorg.cot_monitor "$OUT-sealed" \
    --out "$OUT-coverage.json" --export-turns "$OUT-turns.jsonl"
```

[Trace files](docs/collection.md#trace-files) · [Environment and tasks](docs/environment.md) · [Model IDs](docs/collection.md#model-lineup-and-run-owners) · [Scoring and analysis](docs/analysis.md) · [Findings](findings.md)
