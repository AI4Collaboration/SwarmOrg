# Repository handoff — SwarmOrg

- Work directly on `main` and push verified changes cleanly.
- Keep study settings declarative in `config.json` and `oss_only: true` by default unless explicitly overridden (`--allow-paid` or `--model`).
- Store API keys, tokens, and rollout trajectories outside Git (archives live in HF bucket `ai4collaboration/swarmorg-rollout`).
- Never overwrite existing completed or partial attempts; retries preserve earlier attempt directories.
- Run `python3.12 scripts/check-ci` before pushing changes.
