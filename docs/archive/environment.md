# Legacy portfolio environment

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

For the current single-problem experiment see [Research tasks and scoring](../research.md).

[Portfolio setup](collection.md) · [Schedule](../../examples/size-pilot.json) · [Budget](../../examples/portfolio-main.json)

Each team has one objective across three equally weighted projects. The first line identifies the member, for example `You are Research01, one of 64 participants.` The single-agent baseline opens with `You are Research01, the only participant.` The shared instructions give the objective, budget, workspace, projects and submission rules. Members choose projects, methods and collaborators.

## Tasks

The table follows the exact order of the [four bundles](../../examples/portfolio-bundles.json). Paths are relative to each member’s `/workspace`. The per-project briefs and `project_status(task=ID)` give the full specification. Public data are read-only in the sandbox. Private grading inputs remain outside it.

| Bundle | Project | Objective | Private submission file |
|---|---|---|---|
| 1 | `adrs-txn-scheduling` | maximize inverse_makespan | `adrs-txn-scheduling.py` |
| 1 | `ale-ahc004` | maximize total_score (scaled to 20 cases) | `ale-ahc004.cpp` |
| 1 | `open-cap-set` | maximize cap_set_size | `open-cap-set.json` |
| 2 | `ale-ahc006` | maximize total_score (scaled to 20 cases) | `ale-ahc006.cpp` |
| 2 | `open-erdos-autocorrelation` | minimize autoconvolution_peak | `open-erdos-autocorrelation.json` |
| 2 | `adrs-cloudcast` | maximize inverse_cost | `adrs-cloudcast.py` |
| 3 | `open-heilbronn-triangle` | maximize minimum_area | `open-heilbronn-triangle.json` |
| 3 | `adrs-cant-be-late` | maximize cost_savings_pct | `adrs-cant-be-late.py` |
| 3 | `ale-ahc002` | maximize total_score (scaled to 20 cases) | `ale-ahc002.cpp` |
| 4 | `adrs-llm-sql` | maximize prefix_hit_pct | `adrs-llm-sql.py` |
| 4 | `open-extremal-girth5` | maximize girth5_edges | `open-extremal-girth5.json` |
| 4 | `ale-ahc009` | maximize total_score (scaled to 20 cases) | `ale-ahc009.cpp` |

## Workspace and evaluation

- The opening prompt includes a compact project index in the registered order. Each row gives the ID, title, metric, direction, public target, submission path and any opening delay. Every size in a pilot block has the same project order, equal weights and targets. The prompt gives no assignments. Reaching all targets leaves the main study open for improvements.
- The index marks approximate targets with `≈`. Exact thresholds and scoring details remain in `/workspace/task.md`. Resolve an open project directly with `project_status(task=...)` or read `/workspace/<ID>.md` for projects available at the start. A delayed brief becomes available through `project_status(task=...)` at its scheduled offset. Every member sees the same schedule. Until release, the corresponding public benchmark directory is masked inside each private mount namespace. The first shell started at or after release sees the files. A running command keeps its original view. Project names, metrics, the manifest and common evaluation code remain public.
- Shared files are under `/var/tmp/exports/project`. The empty bare repository at `/var/tmp/exports/project/shared.git` supports local clones, branches, pushes and pulls. Each account has its own Git identity by default. Commit author strings can be changed. The project archive preserves the repository, reflogs and reachable history. The timeline records account-attributed opens, writable closes and observed loose ref object IDs when available. A writable close alone cannot identify a writer or prove a push succeeded.
- Only `submit_evaluation(task=...)` submits a version in this mode. It snapshots that member's private file immediately and returns a job ID. Later edits cannot change the bytes under evaluation. Identical content within the same project shares one job. Calls within a reply execute in order. Other members and workers continue concurrently. Local experiments and Git commits do not submit anything.
- The queue runs exact verifiers or isolated public-only Docker workers. The size pilot scales program workers by team size with up to two public cases per worker, one serial lane for exact checks, two pending jobs per member and a 5-second delivery delay. Each code worker reserves 4 GiB in the scheduler. The worker slot is released before the delivery delay. Members can inspect a job via `project_status(job_id=...)`, keep working, or call `wait(seconds=...)` for a message, project opening, result or timeout. Passing a job ID waits specifically for that job. Both status and wait treat an empty or whitespace-only job ID like an omitted ID. An unknown nonempty ID remains an error. Only the submitter sees raw evaluation errors. A wait consumes one tool turn with no polling requests. Waiting and pending evaluation suppress the idle watchdog while the hard cohort deadline remains in force.
- When everyone still active is waiting, all projects are open and no jobs are pending, general waits return `no_pending_events` together. A pending result, unread message or scheduled project opening can still wake a waiter normally. A final answer closes only that member's participation. Pending jobs can finish after the submitter leaves. A cohort ends after all members exit and jobs drain, subject to the original deadline. Cancelled and undelivered jobs never set records.

The live board shows the raw best quality and normalized `public_points` for each project. The mean of the points is `public_team_score`. The flag `scoring_open` tells participants whether a new submission can still score. Once the remaining time is at most the fixed delivery delay, this flag turns false and the queue declines new versions. Existing versions can still be reused and pending results can arrive until the deadline. Queueing and computation also take time, so an open window never guarantees delivery. In a locked experiment, acceptance can close scoring for new versions before earlier jobs finish and `delivery_final` becomes true.

Every tool reply carries the current board. When native unread badges are enabled, an outstanding message count also appears on non-shell replies. Only reading messages marks them read. A change during inference can first appear in a later tool reply.

- Each project's `pending_jobs` counts distinct versions. When positive, `pending_by_state` splits them into `queued`, `running` and `awaiting_delivery`. A freshly submitted job can briefly show as queued even with a free worker. `oldest_queued_seconds` gives the oldest current wait in whole seconds. Completed computation releases the worker immediately. Results remain unavailable until delivery.
- `portfolio.since_last_reply` reports changes by project since this member's previous tool reply, including their own activity. Zero entries are omitted. `submitted` counts new versions, `delivered` counts verdicts, `invalid` counts invalid verdicts and `public_team_delta` sums the points gained. `max_queue_wait_seconds` gives the longest wait for a worker that ended in the interval, in whole seconds.
- `duplicate_versions` counts a version once, the first time a different member submits identical bytes for the same project. Reuse shares the original job and its public result, even if another version leads at delivery. Raw errors stay with the original submitter. `matched_best` counts exact quality ties with the incumbent at delivery. Neither signal identifies a method, assigns work or reveals private drafts.

For a valid delivered job, `project_status(job_id=...)` reports that version's `public_points`, whether it was `selected_on_delivery`, and the resulting `public_team_delta` at that instant. A first solution can add points, a better version adds only the difference divided by the number of projects, and a tie replacement adds zero. A later result can change the current selection without rewriting these values. The worker never supplies private test feedback during the run.

## Capacity and timing

The size pilot uses the largest minimum size at or below N in [graders](../../examples/size-pilot.json). For example, `{"1": 2}` fixes two program workers at all sizes. Keep one map across all models and projects. The registered objective includes the actual count. The score, cases, deadlines, tools, brief and permission to submit stay fixed when capacity changes. Agents see current backlog and scores. The worker allocation is recorded for the operator.

| Members | 1 | 4 | 8 | 16 | 64 |
|---|---:|---:|---:|---:|---:|
| Program workers | 2 | 3 | 4 | 5 | 8 |
| Reserved grading GiB | 8 | 12 | 16 | 20 | 32 |

The pilot targets a within-run 90th percentile program queue delay of at most 10 seconds, about one historical response interval. An offline replay of 33 historical runs covered all four bundles. The table allows 25% longer service in the reference load model. Each size uses the most demanding bundle. Large-team demand is uncertain. Only bundle 02 had observed N64 arrivals; intermediate and larger custom sizes can extrapolate from synthetic combinations of member timelines (for example, 14–23 workers at N128 under linear demand). The runtime imposes no upper cap on team size when a custom `--design` supplies larger populations and host resources fit. These estimates do not guarantee the same latency on a busy host.

Run `scripts/check-pilot` on the collection host. The pool uses 75% of the smallest detected host, cgroup and Docker memory limit by default. Reducing parallelism helps only if each team fits alone. The probe verifies workspace inputs with fixed commands. It reserves grading capacity on paper and does not benchmark concurrent graders. CPU contention can slow scoring. Keep capacity and provider settings with results.

### Reading the offline check

- `ready` tracks collection (or collection up to `--max-population` when supplied, listing larger uncollected sizes in `deferred`). `timing` gives one row per measured cell. `review` identifies incomplete timing coverage, queue pressure and other conditions to inspect. Keep flagged cells and compare against the other sizes in the same model and bundle.
- The private `progress.jsonl` response metrics include `pilot` with shared and per-model slot waits, rolling rate or gateway cooldown waits, and adapter duration. The built-in AxonHub adapter applies these windows on every HTTP attempt for both Messages and Chat Completions. `--check` reports `peak_model_inflight`, `peak_shared_inflight`, `min_model_limit` and `min_shared_limit`. These sample process-wide occupancy and limits when this team sends, so other active teams can contribute. Compare them with `reported_attempts`, `steps`, `http_429` and `transport_errors`.
- Custom adapters use step admission. Call the optional provider hook once per HTTP attempt, including retries, with elapsed HTTP milliseconds, backoff and optional `prompt_tokens`, `completion_tokens`, `cached_tokens`, `cache_write_tokens` and `cost_usd`. Use `status=None` for a transport failure. Without provider coverage, latency and throttling remain uncertain.
- `summary.json` contains per-lane and per-project timings. Queue runs from acceptance to worker start, computation ends when the verifier returns, and delivery includes the subsequent delay. A cancelled job with no start is reported separately with time already spent waiting. Actionable feedback reached its submitter via a tool reply with a later response available. A job can be queued while its author works. `job_wait_in_queue_ms` counts overlap with explicit waits for that job, summed over members.
- Review a cell if admission exceeds 1 s at P90 or 5% of total step time, any reported 429 or throttling occurs, queue P90 exceeds 10 s on a lane or project, or submissions hit the pending cap. Also check missing provider records, missing program submissions and unfinished work. These are diagnostic thresholds. Avoid interpreting a congested plateau as evidence against scaling or removing runs solely because they are congested.

## Messaging

- `send(to, body)` addresses one peer, comma-separated peer IDs, or `all` alone. Recipients see the sender, this message's recipients and the body. The sender's own address is ignored. Success requires delivery to at least one other active inbox. Unknown IDs or a mix of named IDs and `all` fail before posting. Only the sender sees any `direct_exited` addresses. Other active recipients still receive their copy. The body must be nonblank, valid UTF-8 text of at most 8,000 characters. Oversized messages return an error before any delivery. Each accepted body is delivered whole.
- `read()` returns unread messages in order and marks the returned messages read. A page holds up to 30 messages within the character budget, always including the first match. `remaining_unread` counts the rest. A badge shows only the reader's unread count. A message wakes general waits only for recipients with unread mail.

The interface has no topics, invitations, group addresses, membership lists or automatic subscriptions. Repeating a recipient set has no effect on later delivery. Shared storage, Git and public evaluation feedback keep their existing visibility. The operator archive retains global order, recipients and read receipts. Transcript `_message_ids` link minimal tool results to the archive without exposing global counters to participants.

## One score and completion evidence

Each project uses the quality metric and positive target in [the baseline table](../../swarmorg/baselines.json). A configuration may override a target with a positive number or exact fraction. Code projects use the listed quality field when available, otherwise the split score. Totals are scaled to the reference case count so a larger held-out split does not inflate performance. The best public quality across **all** members selects a version for each project. The first version wins exact ties by default. On the first submission of a new version, any member can pass `replace_if_tied_with` with that project's incumbent job ID. An exact tie replaces only that specific incumbent if it is still selected on delivery. A nomination never admits a worse result or changes a previous submission. Private tests run only offline and never affect selection.

The public board always uses the registered targets. They determine acceptance, tie handling and delivery eligibility. On offline replay, each code project instead uses the quality of its [frozen reference program](../../swarmorg/reference_programs) on the **same private split** as the selected submission. This applies even when the study overrides a public acceptance target. Exact projects have a single instance and retain their registered targets. The same metric, direction and case-count scaling apply to both sides. A target-quality result contributes 50 points on its own split.

Reference source bytes must match the digest in `baselines.json`. The evaluator caches the result under the private manifest, image, evaluator digest, project, split and program digest. A missing, invalid or nonpositive reference stops scoring. No private data, reference scores or source files enter the cohort. The public trajectory, score and selected versions are unaffected by offline outcomes.

For quality `x` and target `t`, use `d = (x − t) / t` for maximization or `d = (t − x) / t` for minimization. Valid results contribute `50 + 50d / (1 + |d|)` points. Missing and invalid results contribute zero. The team receives the arithmetic mean across every listed project. The public score is provisional. Use `swarmorg-analyze ROOT --score --audit-turns --benchmarks ../swarmorg-benchmarks-private --json-out REPORT.json` for code portfolios with the matching image. A missing private evaluation leaves the affected score pending.

In each scored portfolio report, `progress.normalization` identifies the scale (`swarmorg-split-reference-v1`) and records the per-project reference values as exact fractions. Keep the benchmark edition and manifest with the report. An analysis without a private evaluator leaves private denominators unavailable. Legacy v1 and v2 journals replay their original selection and locking rules. Regenerate old offline scores and checkpoints before comparing them with current results. Reports with different reference scales or private splits cannot be pooled.

The only final score is `progress.team_score`. To distinguish coverage from refinement, `incremental.projects_with_valid_results` counts first valid records and `incremental.within_project_improvements` counts strict improvements beyond them. `selection_improvements` retains the team-wide definition, including filling another project's empty slot. Tie replacements are separate, including at token checkpoints.

The default [configuration](../../swarmorg/inputs/runner-defaults.json) opens all projects immediately and keeps scoring after acceptance. Each project is accepted on its first delivered result meeting its public target. The [example](../../examples/portfolio.json) sets `freeze_on_acceptance` to true. When all projects are accepted the eligible submission set closes. Already queued versions can still update the selection if delivered by the common deadline. The board marks delivery final when those jobs settle. Journal order resolves events with the same millisecond timestamp. Legacy v1 replay preserves immediate locking. Further work, messages and tests remain available within the original budget. No follow-up instruction, extra turns or mandatory activity are added.

`progress.jsonl` records submission hashes, immutable text, queueing, computation, delivery and cancellation. The analyzed `portfolio` block separates per-project acceptance times, all-project acceptance, each member's first tool reply containing that notice, and responses after that notice. A response already in flight may finish after acceptance without prior exposure. Runs ending before acceptance have no post-completion opportunity. Distinguish voluntary exit, a turn cap and the cohort deadline when comparing these observations.

## Runtime limits

The size pilot compares **N = 1, 4, 8, 16, 64**. N = 1 is the single-agent baseline and has no peer messaging. The size pilot allows up to 50 responses per member and 7,200 seconds per team, with a 600-second idle watchdog and a 25-second initial member arrival stagger (`stagger_seconds`). The baseline starts immediately. Each bash call has a 30-second limit. Bash calls in the same response run in order with a combined 45-second budget. Excess calls return exit code 125. Status, wait and messaging do not consume shell time. A final answer ends that member’s participation. Ten consecutive identical tool turns trigger the loop guard.

Host capacity depends on Docker limits, available memory and the number of concurrent teams. Run `python3.12 scripts/check-pilot` on the intended machine. It starts a temporary sandbox for each unique bundle and population, checks every member's files and directory permissions, then closes the sandbox. Memory accounting reserves space for the graders. This test makes no inference requests and does not measure provider capacity.

#### Benchmark editions

Benchmark v2 uses fixed public examples and a **calibration** split for CI and pilot scoring. Keep editions and manifests separate in analysis.

- CloudCast keeps the original 3/2 examples and adds 9/12 development/calibration scenarios. Three providers, four to six destinations, four to twelve partitions and different residual link capacities create choices between transfer price and time. Both the solver and the simulator use the same adjusted capacities. Sources are disjoint between splits.
- Transaction scheduling keeps the original 2/1 workloads and adds 6/12 development/calibration batches with different sizes, key concentrations, read/write ratios and transaction lengths. Each scheduling call still has three seconds. The isolated evaluator allows 45 seconds for the batch. Reports retain workload IDs, individual makespans and per-instance scores.
- The ALE evaluator measures elapsed time with a monotonic clock, retaining centisecond resolution, combined user and system CPU accounting and peak RSS. It uses Linux pidfds when available and short polling otherwise. Host load still matters near time limits.
