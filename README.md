# SwarmOrg

## Run requirements

1. **Keep all traces from every attempt.** Preserve the full raw tree, interrupted and retried attempts, sealed archives, manifests and reports outside Git. Include all [provider-returned reasoning, tools, messages and candidate versions](docs/collection.md#trace-files).
2. **One swarm tackles one research problem per run.** Use **reasoning effort = high**, N = **1, 4, 8, 16, 32**, scheduling seed **7281**, up to 20 turns per member and 7,200 seconds per run. N = 1 is the **single-agent baseline** only. The size scan stops at N = 32.
3. **Ayush and Rishit each tune their own concurrency.** Start with `--parallel auto`. [Maximize sustained responses per minute](docs/collection.md#maximize-throughput-on-your-host) on your own host and gateway. Keep all five assigned models in the queue.
4. **Verify every authorized run.** Seal every completed run. Check trace coverage, missing results and flat scores before interpreting uplift.

| Owner | Assigned models | Set in your shell |
|---|---|---|
| **Ayush** | Claude (`opus`, `sonnet`) and OpenAI (`astra`, `sol`, `terra`) | `OWNER=ayush` |
| **Rishit** | Gemini (`neon`), DeepSeek (`ds-v4.1-flash`), GLM 5.3 Flash (`glm-flash`) and Nemotron (`ultra`, `lightning`) | `OWNER=rishit` |

## Tasks and progress

**3D Navier–Stokes leads the [ten problems](docs/research.md#ten-research-problems).** Search for a periodic initial velocity field that maximizes instantaneous enstrophy growth. The verifier scores the submitted Fourier coefficients. A team can improve the bound repeatedly without proving global regularity.

Every model gets all ten problems at all five sizes. Each owner has 250 runs including 50 single-agent baselines. That gives 500 runs and 400 paired comparisons. The [selection criteria](docs/research.md#how-we-chose-the-problems) favor problems with observable progress and prior size gains. Report every problem, including ties and losses, using fresh runs.

Track how teammates take up each other’s work and whether individuals specialize across successive turns. Keep these observations separate from score gains.

The host [verifies](swarmorg/research_scoring.py) each construction and tracks the best bound over time. There is no pass score or manual grading. Compare full runs and prefixes matched by tokens, elapsed time or responses. Inspect late gains, continued attempts without progress and missing results separately.

Members get `bash`, `send` and `read`. A solo participant gets `bash`. Everyone can discover installed tools, write programs and compile their own tools offline. Use `python3 check.py` to verify a candidate privately. Teammates can share and reuse them through files and Git.

## Run your assignment

Follow [setup](docs/research.md#setup), set `OWNER` from the table and preview without inference.

```sh
export SWARMORG_THINKING_LEVEL=high
OUT="../research-${OWNER:?Set OWNER to ayush or rishit}-t20"
python3.12 -m swarmorg.research --owner "$OWNER"
python3.12 scripts/check-pilot --owner "$OWNER" --parallel auto &&
  python3.12 scripts/check-concurrency --owner "$OWNER" --rounds 9
```

Check `capacity.fits` and [gateway credentials](docs/collection.md#environment-variables). After collection is authorized, run in the same shell. Resume with the same checkout, image, settings and output path. Keep [pilot data](docs/research.md#astra-screening) separate.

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

[Problem statements](swarmorg/continuous.py) · [Scoring and calibration](docs/research.md) · [Retries and resume](docs/collection.md#scheduling-retries-and-resuming-for-all-designs) · [Legacy portfolio replication](docs/collection.md#other-schedules)
