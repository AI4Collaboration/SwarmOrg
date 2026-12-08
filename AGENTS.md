# Repository handoff — SwarmOrg

- Work directly on `main` and push verified changes cleanly.
- Keep all study parameters (models, populations, TPM limits, concurrency, scratch paths, archiving, sandbox limits) in declarative `configs/env.*.json` files — never hardcode study settings in ad-hoc scripts.
- Keep `oss_only: true` by default so large-`N` sweeps cannot accidentally incur paid API spend unless explicitly overridden with `--allow-paid`.
- Store API keys, tokens, and rollout trajectories outside Git (archives live in HF bucket `ai4collaboration/swarmorg-rollout`).
- Never overwrite existing completed or partial attempts; retries must preserve earlier attempt directories.
- Run `python3.12 scripts/check-ci` before pushing changes.
