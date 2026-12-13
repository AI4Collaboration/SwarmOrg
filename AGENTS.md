# Repository handoff — SwarmOrg

- Work directly on `main` and push verified changes cleanly.
- Keep the handoff matrix in `config.json`. All catalog entries belong to the focused suite; CLI selections only narrow it.
- Keep `oss_only: true` and dry-run by default. Execution of the supplied catalog requires an explicit gateway, `--execute` and `--allow-paid`.
- Store API keys, tokens, and rollout trajectories outside Git. Do not publish run data from the runner.
- Never overwrite existing completed or partial attempts; retries preserve earlier attempt directories.
- If executing the study rather than editing code, follow `README.md` (`Instructions for the executing agent`) without changing `config.json`, task objectives, or study budgets.
- Run `python3.12 scripts/check-ci` before pushing changes.
