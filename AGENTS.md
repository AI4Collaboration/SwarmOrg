# Repository handoff — SwarmOrg

- Work directly on `main` and push verified changes cleanly.
- Keep the handoff matrix in `config.json`. All catalog entries belong to the focused suite; CLI selections only narrow it.
- Keep `oss_only: true` and dry-run by default. Execution of the supplied catalog requires an explicit gateway, `--execute` and `--allow-paid`.
- Store API keys, tokens, and rollout trajectories outside Git. Do not publish run data from the runner.
- Never overwrite existing completed or partial attempts; retries preserve earlier attempt directories.
- The size pilot uses the 80 entries generated from `examples/size-pilot.json`. The default command only previews the plan. Keep the registered models, sizes, seed, task order and budgets aligned. Live collection and confirmation runs require separate authorization.
- Keep other gateway studies in separate output directories. Formal gateway collection requires `--formal` and explicitly approved `--populations`.
- Run `python3.12 scripts/check-ci` before pushing changes (pass `--docker` when modifying container or benchmark worker code).
