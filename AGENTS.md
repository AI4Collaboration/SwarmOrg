# Repository handoff — SwarmOrg

- Work directly on `main` and push verified changes cleanly.
- Keep the handoff matrix in `config.json`. All catalog entries belong to the focused suite; CLI selections only narrow it.
- Keep `oss_only: true` and dry-run by default. Execution of the supplied catalog requires an explicit gateway, `--execute` and `--allow-paid`.
- Store API keys, tokens, and rollout trajectories outside Git. Do not publish run data from the runner.
- Never overwrite existing completed or partial attempts; retries preserve earlier attempt directories.
- For collection, follow `README.md` without changing the study settings. Confirm the lineup and both pilot sizes before paid calls. Run `--pilot check` then `--pilot complete`, compare matched pairs and stop. Formal execution requires `--formal` and explicitly approved `--populations`; the stress size is a separate decision after the pilot.
- Run `python3.12 scripts/check-ci` before pushing changes.
