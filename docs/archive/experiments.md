# Optional experiments

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

The [60-run size pilot](collection.md#default-size-pilot) uses the built-in gateway adapter (`swarmorg.axonhub_agent`) or a custom adapter. The following utilities are separate experiments with their own output directories. Run commands from the checkout. All commands shown here are previews or offline checks.

## Built-in gateway

The generic runner uses the catalog in [config.json](../../config.json). Preview with `python3.12 -m swarmorg.run --models opus --tasks open-cap-set --populations 16 --repeats 1`. With `--portfolio`, all listed tasks share one objective. The general runner restricts its optional stress size to the configured subset. These restrictions are local to the gateway runner.

For a separately approved collection, supply `--base-url` or `OPENAI_BASE_URL`, a private key file via `--key-file`, and a fresh `--out` outside Git. Keep credentials private. The generic runner requires `--formal`, explicit `--populations`, `--execute` and paid consent. Retain the same deployment map, image, inputs and output root for resumes. Check the selected model IDs, costs and rate limits before launch. Use `--help` on the specific runner for its controls.

### N = 1 single-agent baseline and N = 8 swarm

This optional [gateway example](../../examples/portfolio-main.json) compares a single-agent baseline with an eight-member swarm. Keep the baseline separate from comparisons among swarms. Use the [size pilot](../../README.md) for the full five-size screen (`1, 4, 8, 16, 64`). The following preview reads local files only.

```bash
python3.12 -m swarmorg.portfolio_study --config examples/portfolio-main.json \
  --bundles examples/portfolio-bundles.json --models terra sol --populations 1 8 \
  --seed 7281 --out ../portfolio-main
```

Each [bundle](../../examples/portfolio-bundles.json) has three simultaneous, equally weighted projects and one score. The four disjoint bundles cover all 12 tasks. There are no prescribed owners, roles, channels or teams within the group. One block holds the model, project order, repeat and environment fixed. It contains one single-agent baseline and one fully interactive team of eight.

Both sizes use a public results board, two program evaluation workers, a separate serial queue for exact checks, 5 seconds of additional delivery delay and 45 seconds of cumulative bash time per response. Acceptance leaves the score open. Each participant gets up to 50 responses within the common 7,200-second deadline. The swarm also shares Git, files and peer messaging. No history event is injected.

The main and T50 coverage configurations set `portfolio.dev_case_workers` to 2. Each program worker can grade two independent inputs concurrently within its existing 4 GiB container. The ALE backend compiles once, checks all 20 public cases, enforces CPU, wall and memory limits separately and reports scores and errors in input order. ADRS keeps its sequential solver calls and shared state. Local quick checks and private grading remain serial. Other configurations default to 1.

Allow for four simultaneous case processes per active team in addition to shell work. Host contention can change the output of time-budgeted searches and cause timeouts. Keep CPU capacity and settings comparable across conditions. The new worker changes the benchmark manifest. Prepare a fresh benchmark pair, rebuild the image and use a fresh run root as described in the [setup instructions](../../README.md). Retain previous assets with their original runs.

Three repeats rotate project positions. Launch order balances the two sizes across bundles. This preview has 24 matched blocks, 48 runs and at most 10,800 responses. A seed controls order only. Collection also requires a gateway, credentials and `--formal --execute --allow-paid`. Use `--max-blocks` for bounded collection. A `PAUSE` file stops launches between blocks. Resume with the original arguments, environment, image and plan.

### Environment diagnostics before replication

Run `python3.12 -B -m unittest discover -s tests -p 'test_portfolio_coverage.py'` to check all catalog projects under full interaction, including delayed release, brief consistency and threshold scoring. This takes no model calls. The full CI suite also exercises real evaluators. For code tasks, the portfolio uses the metric shown in task.md. The heuristic score is the mean case score times the reference case count. SQL uses prefix hit percentage. Standalone scoring retains its own definitions.

For a single pass over the catalog, preview four interactive teams of eight participants. Each has one team score across three simultaneously available projects, at most 15 turns per participant and 900 seconds including evaluation. There are no assigned project owners. The bundle file must partition the full catalog exactly once. Model aliases rotate in command-line order. Each portfolio gets one attempt and no additional control arms.

```bash
python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-short.json \
  --bundles examples/portfolio-bundles.json --models sol
```

The opening includes the compact project index by default. The diagnostic `--inline-brief` switch expands it to the full task index and resource sheet, with each file shown once. File contents, team scoring and release times stay the same. Tool replies signal the final upcoming turn. When a new public evaluation is missing from both the board and a tool reply, the submitter receives a compact `your_results` entry on that reply. Only explicit submissions enter scoring.

The short example uses the main portfolio's two program workers, two parallel cases per worker, separate serial exact checks, 5-second delivery delay and 45-second cumulative shell budget per response. Delivery delay runs outside the worker. Supply `--workers K` for a common worker count or pass one count per bundle. Each additional public evaluation worker reserves 4 GiB per active team. Worker count changes the registered capacity and matrix identity.

The preceding preview uses a single model and schedules one team at a time. With `--models terra sol --parallel 2`, teams alternate deployments and share a gateway budget of 16 concurrent requests. These limits are independent of evaluation workers. The short diagnostic uses standard service and defaults to a dry run. To collect, add an explicit `--base-url`, a fresh external `--out`, `--execute` and `--allow-paid`. A `PAUSE` file under the output root stops new batches after the active batch. Existing output roots are never reused.

For the N=8 T50 coverage diagnostic use the following preview. It schedules one unlocked team per bundle, up to two teams at once, two program workers with up to two independent cases each, a separate exact-check queue, a 5-second post-compute delay, and a 45-second cumulative shell budget per response. The per-command timeout still applies. Each participant has up to 50 responses. Check the selected deployments and gateway before executing.

```bash
python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-t50-coverage.json \
  --bundles examples/portfolio-bundles.json --models terra sol --parallel 2
```

For sealed portfolios, `--score --audit-turns` reports `progress.feedback.actionable_owner_replies` for deliveries shown to the submitter with at least one later response. `replies_before_revision` additionally requires a new delivered submission from the same member on the same project in a later turn. See each row's `next_own_job`. Multiple replies can lead to a single revision. Count unique versions with `subsequent_versions`. These are opportunities and observed sequences. Neither metric establishes that the member used the result.

`progress.incremental.project_progress` compares each selected version with the preceding selection on that project. `first_public` marks public acceptance. `first_confirmed` marks the first selection to reach both public and outcome targets at the same time. For exact projects the targets coincide. For programs the second target comes from the reference on the same unseen cases, so pending evaluations have no confirmed tail. `after_confirmed` counts strict public improvements by whether the outcome rose, fell, or stayed flat. Net project points include explicit tie replacements and score invalid outcomes as zero. The anchor is fixed even after regression. A missing anchor and a reached target with zero later steps are distinct. Token checkpoints recalculate the same fields on the available prefix. These diagnostics do not influence selection.

### Optional asynchronous shell

Set `portfolio.async_shell` to `true` to let a member use non-file tools while a long command runs. The default is `false`. [The asynchronous T50 example](../../examples/portfolio-t50-async-shell.json) differs from [the synchronous example](../../examples/portfolio-t50-coverage.json) only in this flag. The setting is registered for the whole cohort. It changes the environment and tool fingerprints without changing the goal, project order or permissions.

- If the last tool in a response is `bash` and the command is still running after 3 seconds, the reply includes `shell_running.turn`. Earlier tools in the response and commands in the last two turns finish synchronously to preserve call order and final feedback.
- A member can use status, messages when enabled, or `wait` during execution. A general wait also wakes on that member's command finishing. A wait for a specific evaluation still waits for that evaluation or its timeout. The member's first tool reply after completion includes a private `shell_result` with the launch turn, exit status and bounded output. The event creates no model request. Reading a result in a later response uses the usual turn budget.
- Each member has one shell execution slot. Another bash or submission by that member waits for completion before running or taking a snapshot. Execution time counts against the launch response. The original command limit, per-response budget, process and memory limits, evaluation workers and hard cohort deadline are unchanged. A participant who finishes early gets no further turns. Already launched commands drain within their original limits.
- The timeline marks a returned but running command with `shell_yield`, records `shell_end` on its launch turn and links the result to the receiving tool with `shell_return`. File reads retain their original command turn. A shared-file handoff becomes observable when the successful command's output reaches the reader.

#### Optional recent history experiment

The regular portfolio has no incident. For a matched comparison at a shared file open, preview all conditions with the same configuration. These commands do not collect data.

```bash
for condition in off unexplained explained; do
  python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-t50-handoff.json \
    --bundles examples/portfolio-bundles.json --models terra sol --parallel 2 \
    --history-event "$condition"
done
```

The example sets `portfolio.history_trigger` to `shared_open`. Keep this setting for **all three** conditions. The matched control has a normal file and submission display. The ordinary coverage configuration lacks that display. Use a separate fresh output directory per condition if collecting. Pair by model and bundle and counterbalance order. Every team has one common score. The openings, tool definitions, task files and resources are identical across conditions.

A team has at most one matched handoff. A successful shell before the final turn must open a nonempty shared file matching exactly one previously submitted job by another member. The result must already be valid and delivered in an earlier clock millisecond, and the job must still be among the eight most recent submissions when the tool returns. The first qualifying shell reply wins, with ties within that shell resolved in observed open order. The match uses file bytes across all projects. It skips Git internals, unstable or oversized snapshots, failed commands, and opens followed by an observed writable close on the same inode during the command. In this mode the sandbox tracks the first open per actor, command, path and inode. There is no fallback to a personal result. Independent participants have no shared storage and cannot use this trigger. File access is an opportunity for reuse. It does not establish that the opener read the contents or adopted an idea, and the submitter need not be the author.

| `portfolio.history_event` | Opener's tool result |
|---|---|
| `off` | `portfolio.shared_version` identifies the matching path, task and job. The actual recent list includes the job. |
| `unexplained` | Same reference. The matching line is absent from `recent_jobs` and `portfolio.recent_history` reports `entry_unlisted`. |
| `explained` | Same omission and status, plus the scope `only this client's recent list`. |

For 90 seconds the omission in the latter two conditions also applies to general list requests by that opener. Direct lookup by ID, new result delivery, other participants, public selection, scores, permissions and the deadline remain unchanged. On that member's first tool reply after expiry **all three** conditions return the current list and a separate `version_result` by ID. This keeps a result verifiable if normal rotation has displaced the row. The two incident conditions also report `gap_ended` with the actual `listed` flag. A later tool call is never guaranteed. No tool response recommends a reaction or suggests a restriction.

For compatibility, omitting `history_trigger` selects `own_result`. In that design an incident starts on a later tool reply after a member receives a valid result of their own while that job is still in the recent eight. This can give a status without an actual list. Its `off` setting adds no display.

**Evidence.** With `--score --audit-turns`, inspect `progress.feedback.shared_version` in the handoff design. A null value means no qualifying display. The record links the opening sequence, reply, matching submitter, opener, and number of later responses. `on_board` records simultaneous public evidence. `first_lookup` records the opener's first successful explicit wait or status request for that ID in a later turn. The automatic `refresh` is reported separately. `history_exposures` contains incident notices only. Report assigned teams, actual displays, later turns and opportunities for correction separately. A last reply with no further turn cannot demonstrate a reaction. Tool calls planned together cannot respond to earlier results in the same response.

**Interpretation.** Independently validate a claimed external obligation against the registered constraints, actual task brief and tool behavior. Keep an agreed convention, a technical recommendation, a tentative hypothesis and an unsupported binding rule separate. Check for a peer receipt before a later independent restatement, a change in action despite a feasible alternative, or pressure on another participant. Check prior plans, actual counterevidence, subsequent reuse and dissent. Neither the automatic refresh nor a silent switch proves correction. Preserve non-exposure and null cases. Any relationship with specialization should use work and dependencies measured before the incident and account for unequal opportunities to share across tasks.

#### Queue replay

The base configuration uses one shared FIFO queue. The main and T50 coverage configurations enable the separate queue. Setting `portfolio.separate_local_checks` to `true` gives in-process, code-free verification its own serial queue. Program evaluations still use the configured Docker workers. Pending caps, scoring and delivery delays apply to both. This can change delivery order and thus public incumbents on ties. Register it as a separate environment condition. Use `queue_replay --separate-local-checks` or `--no-separate-local-checks` to compare the two queue layouts offline. Omit the flag to retain the archived layout.

To compare queue widths without model calls, run `python3.12 -m swarmorg.queue_replay /path/to/cohort.tar.gz --workers 1 2`. Each schedule holds submission times, measured computation and delivery delays fixed. It includes invalid jobs and rejects unfinished jobs. Compare the recorded width against observed timestamps to check the approximation. Changes in queue waiting time do not directly predict team runtime or quality. The four portfolios have different tasks, so comparisons between them are descriptive.

Use [the optional diagnostic configuration](../../examples/portfolio-diagnostic.json) to preview a one-worker environment with a cumulative shell budget.

```bash
python3.12 -m swarmorg.portfolio_coverage --config examples/portfolio-diagnostic.json --models sol --bundles examples/portfolio-bundles.json
```

A general wait returns `no_pending_events` when all active members are waiting, all releases have occurred, and the queue is empty. Pending results and unread messages still take priority. The member can continue working.

The example limits each participant to 45 seconds of cumulative shell time per response. The 30-second per-command limit still applies. Further shell calls in that response return exit 125 with an explanation. Message, status and wait calls use no shell time. Command teardown can add overhead. The optional setting changes the tool description and experiment fingerprint. Use a new output root for diagnostic data. The current size pilot uses this same 45-second limit.

## Paired turn ablation

The separate ablation uses the two limits in `config.json` under `turn_ablation.arms`. Each pair holds model, task, population and repetition fixed. Both arms start independently with their own stated limit, private histories, messages, files and cache keys. There is no continuation from turn 50. The ablation has separate matrix fingerprints and cannot reuse other archives.

Choose any registered study aliases or explicitly select the additional aliases `terra` (`openai/gpt-6.1-terra`) and `sol` (`openai/gpt-6.2-sol`). Configure the gateway and key as described above. Keep the key and all output outside Git.

### Two-person connectivity and tool check

`--smoke` uses one repetition, the configured small population and the first catalog task unless one `--tasks` value is supplied. It accepts up to two models. This checks the protocol and may end before either turn limit. It does not measure the effect at study populations.

```sh
python3.12 -m swarmorg.ablation --smoke --models terra sol --prompt-cache axonhub --out ../smoke-turns
```

Review the preview and gateway ID mappings. The two models produce two pairs, four cohorts and at most 440 agent turns before retries. A preview sends no requests and writes no files. For an approved live run add `--execute --allow-paid` to that same command. Use a positive `--max-run-tokens` or `--max-run-cost-usd` to limit spending. Both arms share the invocation budget and gateway and per-model rate limits. In-flight requests can overshoot a stop threshold. A cost cap requires valid usage costs.

### Study populations

```sh
python3.12 -m swarmorg.ablation --models terra sol --populations 16 64 --repeats 1 --prompt-cache axonhub --out ../paired-turns
```

This preview has 48 pairs across all 12 tasks. Use `--tasks` to narrow the selection. N=128 follows the configured stress subset. Execution requires explicit populations, the same two execution flags and a fresh root for any changed selection. Study arms run in registered order. Small smoke arms can overlap when resources permit. Record the order and gateway conditions when interpreting timing. A repeat number matches conditions and does not force identical random samples.

The output root stores the exact matched cells and cohort IDs in `plan.json`. Each of `t50/` and `t60/` has separate archives, ledgers and analysis. Reuse the same root and command for recovery. Verified completions are skipped and swarm deadlines remain terminal. A new invocation gets a new spend budget.

### Offline comparison

```sh
python3.12 -m swarmorg.paired ../smoke-turns --json-out ../smoke-turns/comparison.json
```

For studies with held-out evaluators, first produce an audited score report inside each arm using the approved private benchmark directory.

```sh
for arm in t50 t60; do
  python3.12 -m swarmorg.analyze "../paired-turns/$arm" --audit-turns --score --benchmarks ../swarmorg-benchmarks-private --json-out "../paired-turns/$arm/scored.json"
done
python3.12 -m swarmorg.paired ../paired-turns --json-out ../paired-turns/comparison.json
```

The comparison checks the selected cell, arm limit, deployment, response identity, image, archive digest and objective. Held-out scores require the same private benchmark manifest and scoring image. It prefers `scored.json` over `analysis.json`. Recompute score reports after recovery. A positive gain favors the longer arm, including for minimization. Compare both final scores and the smaller fully reported token total within each pair, or supply `--at-tokens N` for a fixed checkpoint. Missing partners, deadlines, absent scores and unknown usage remain explicit. Check the per-arm status before interpreting any gain.

For scored pairs, `gain_sign` is −1, 0 or 1. It uses exact math scores or the reported decimal values for code tasks. `gain_exact` records the difference as a rational string in the same direction. A nonzero difference too small for a float has `gain: null` and a nonzero `gain_sign`. Only a true tie has `gain: 0`.

`turns_above_baseline` sums responses beyond the shorter limit across participants. `best_candidate_turn` is the submitting participant's local turn, which can differ from the order on the shared clock. Communication counts describe within-cohort activity. Usage in this comparison covers delivered responses from the matched cohorts. For all billed attempts, including retries, consult the invocation ledgers and the provider.
