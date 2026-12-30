# Offline evaluation and organization measures

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

[Portfolio setup](collection.md) · [Environment and task metrics](environment.md)

The pilot writes a directory per cell, with the registered model label, seed and bundle under `registration.json → size_cell`. The identity `external` indicates a caller-supplied adapter. Keep a separate record of the actual deployment, sampling settings, usage and request throttling.

## Seal a completed run

Use a separate destination for archives so the raw pilot directory remains intact for schedule audits. All data stay outside the checkout:

```sh
python3.12 -m swarmorg.portfolio_pilot --check ../results --seal ../sealed-cohorts
```

To seal a single cell programmatically:

```python
from pathlib import Path
from swarmorg import evidence

results = Path("results")
evidence.archive_cohort(results / cell_id, Path("sealed-cohorts"), require_complete=True, remove_source=False)
```

Use `--audit-turns` to verify send and read receipts, recipient lists and message bodies. For interactive teams, `turn_budget.message_delivery` counts published messages, legacy truncations, first reads per reader and message, and first reads followed by another model response. A last-turn read can return a complete page with no subsequent response. Report these separately. A later response establishes an opportunity to use the message. Its content and subsequent actions determine whether a member acted on it. Keep the N = 1 single-agent baseline out of communication statistics.

The following commands assume a checkout with the archives in `../sealed-cohorts`. Analyze all sealed cells together (or pass a single `.tar.gz` archive) with `python3.12 -m swarmorg.analyze ../sealed-cohorts --score --audit-turns --json-out ../report.json`. Held-out grades require the matching private benchmarks and evaluation image.

## Project ownership

For the released size pilot, [compare project submissions, local work and code reuse](project-patterns.md) across teammates. The measures below follow the same member over time.

- `ownership.projects` includes every member, delivered distinct versions, valid submissions by half, first selection, subsequent strict gains, explicit tie replacements, repeat submitters and final selection. Submission credit identifies who submitted a version. Authors and collaborators can differ.
- `submission_continuity` compares each member's early and late project shares by dot product. Average over members with valid submissions in both halves and subtract the exact mean over all permutations of late member profiles. At least three such members are required. This controls for common project popularity and gives each eligible member equal weight.
- `work` counts successful local technical responses with exactly one identifiable project in the command or directly invoked script. It reports ambiguous and unattributed responses separately. A member needs three labeled responses per half. Compare late work on the unique early favorite with the same identity shuffle among eligible members. Flag persistence when a unique favorite recurs with at least two observations and a share at least 15 percentage points above pooled eligible peers in each half. Insufficient evidence and solo peer comparisons return null. Report label coverage by size.
- Split at the midpoint of the registered turn cap, using the submitting member's turn for attribution and delivery order for changes to the public board. Compare matched runs, keeping proposals, actual receipt, subsequent action and reuse as separate process evidence. Preference alone cannot establish coordination.

### Following a change of project

Use the same sealed archive in all commands. Keep message exports and coding sheets private and outside Git. These commands are read-only and never run submitted code.

```bash
python3.12 -m swarmorg.reallocation "$ARCHIVE" > ../behavior.json
python3.12 -m swarmorg.reallocation "$ARCHIVE" --export-messages > ../messages.json
python3.12 -m swarmorg.reallocation "$ARCHIVE" --annotations ../labels.json > ../review.json
```

The default report follows each member's valid submissions in submission order. Count changes from the first to second submission among members with two, report their number, and inspect subsequent switches and returns separately. When no intention is observable, leave it missing. Match rates alone cannot identify adoption.

For message-enabled runs, code commitments and directed project proposals from the message export before consulting outcomes. The export includes message bodies and receipts. It omits grade and submission tables, although messages themselves can mention results. The label format below uses illustrative identifiers. Substitute actual archive, message, member and project identifiers. One row may contain both a commitment and proposals to other members.

```json
{
  "archive_sha256": "<archive digest>",
  "through_turn": 15,
  "labels": [
    {"id": "m000001", "commit": "project-a"},
    {"id": "m000002", "propose": {"member-2": "project-b"}},
    {"id": "m000003", "commit": "project-b", "accept": "m000002"}
  ]
}
```

- Record a commitment for a definite intended project. Exclude exploratory reading, hypothetical offers and changes of method within a project. Record a proposal only for a specific peer and project. Omit the sender from its own proposal. Use `accept` only for explicit adoption language. Use `crowding: true` on a commitment if the actor cites imbalance or unmet coverage. Label the full chosen horizon including conflicting plans, reversals and confirmations.
- An explicit change requires a different prior commitment, a matching proposal read after the earlier decision, and an acknowledgment in a later response. The analyst codes meaning. The program checks recipient, project and order. Earlier exposure, agreement without attribution, self-directed rebalancing and unexplained changes stay separate. A member can respond to others' intentions without following an assignment. A matching commitment before receipt is a confirmation at most. The proposal table includes unread and non-adopted proposals. Multiple proposals can refer to one choice.
- Audit realized switches across the entire run separately. An optional top-level `switches` list links the first new submission in each transition to a self-initiated proposal, a peer cue, or both. For example, `{"after":"j9","target":"project-b","initiative":"m000020","cue":"m000025","cue_type":"method"}`. Use `request` for a directed assignment, `method` for a suggestion about how to work and `general` for an open invitation. A prior offer or technical action establishes existing interest. A cue arriving first still needs semantic review. Do not infer autonomous intent from a missing cue. `after_notice` requires a later response than the member's completion notice.
- For a file-based proposal, add a `files` list containing the exact text (including final newline), `write_seq`, `author` and `propose` mapping. Use an empty `labels` list when only file evidence is available. The audit checks the close hash, process, inode, author open, peer open and rendered shell result separately. This stricter test can miss truncated, transformed or verbalized content. Temporal alignment with a file is never coded as explicit assent.
- Subsequent contributions must occur in a later response, before the next coded change. Track any preexisting target work, returns to earlier choices, strict public gains and final selection separately. The stable submission criterion requires the target to be the member's unique most frequent project in each half, with valid submissions in both after the change. Complementary coverage also requires a strict improvement on it and a different member with stable submissions and an improvement on another project. Report non-submitters and the sensitivity to technical labels.
- An improving relay uses an exact open of another member's valid version followed by a distinct, improving same-project submission with at least 30 distinctive identifier-bearing 16-token windows covering at least 10% of its windows. Other members' earlier submissions are excluded from the source fingerprint. This measure misses non-textual reuse. Early reciprocal direct-message components and later repeated ties are computed without using project assignments. Compare late project agreement on these edges with all eligible pairs in the same run. Early shared interests can explain both contact and later agreement. Neither graph components nor file matches alone establish specialization or causal effects.

For programming projects, [follow a teammate’s revision from submission to final selection](peer-revisions.md). The report compares each version with its source and with the team’s best result at two points in time.

### Parallel revisions

[What happened when two agents picked up the same code?](parallel-revisions.md) follows overlapping revisions through message receipts, public results and later attempts in the released size pilot.

### Public reliability checks

These commands only read a sealed portfolio archive and public benchmark assets. No model calls or private evaluations are involved. Supply a new output filename in an existing directory.

```bash
python3.12 -m swarmorg.public_checks /path/to/cohort.tar.gz --out ../coverage.json --parallel 2
python3.12 -m swarmorg.public_checks /path/to/cohort.tar.gz --out ../choices.json --selection-only
```

Each registered project has an adapter in [public_scenarios.py](../../swarmorg/public_scenarios.py). It enumerates public case IDs, supported settings and a scalar quality for each feasible result. A missed hard constraint is recorded separately. An unconfigured task is labelled `not_configured`. The first adapter uses the twenty public Spot traces, crosses them with the four existing deadlines, then repeats from an eight-hour offset within each trace. Each program runs in a disposable container with no private or workspace mount. The audit checks source hashes and public assets, verifies the frozen reference and reproduces the original public quality before reporting alternatives. The report identifies the diagnostic image and the historical image separately.

The full audit includes every publicly valid submission for the registered projects. `cumulative_checks` replays final choices under successively wider feasibility checks, retaining the original eligibility, public quality, delivery order and tie nominations. A failed or irreproducible check on an eligible candidate makes that choice unknown. Selection-only mode visits eligible quality levels from best to worst, checking every tie at a visited level. It stops once a level contains a version feasible under all checks. Use full mode for failure rates. The real board, acceptances, group objective and recorded trajectory are unchanged.

For every task with matched public case values, the regular scored replay also reports `public_case_support` between consecutive selected versions of the same project. The counts describe individual improvements and regressions. `leave_one_out_positive` counts deletions of one matched case for which the mean case change remains positive in the task's direction. Missing or differently ordered case data leave the diagnostic unavailable.

### Feedback and evaluation time

Use `swarmorg-analyze ARCHIVE --score --audit-turns --json-out REPORT.json` for `progress.feedback` on complete portfolios. Each delivered job has a queue, compute and delivery interval. Tool receipts distinguish delivery, the first reply showing the result to its submitter, budget remaining at that reply and actual subsequent responses. The audit matches leaders, explicit lookups, recent results and submitter notifications. A version counts as subsequent once if its submitter saw a result of their own on that project in a strictly earlier turn. Public validity, strict record changes and same-response activity are separate. These are opportunities to use feedback. The logs do not establish that feedback caused the next edit.

`python3.12 -m swarmorg.queue_replay ARCHIVE --workers 1 2 3 --delay-ms 5000` overrides only the hypothetical time between computation and delivery. Omit the delay override to retain the measured intervals. A potential feedback opportunity requires a recorded tool reply strictly after simulated delivery and another observed response. Ties at millisecond resolution are excluded. The estimated queue drain counts only the interval beyond the last recorded member exit. Both quantities condition on the recorded workload and member timing. Different arrival times, contention, and changes in behavior require separate validation.

### Resumable score histories

```bash
swarmorg-analyze /path/to/cohort.tar.gz --score --audit-turns \
  --benchmarks ../swarmorg-benchmarks-private --score-archive ../portfolio.scores \
  --json-out ../portfolio-report.json
```

For sealed portfolios scored with a benchmark evaluator, the default history directory is a sibling of the private benchmark directory with `.scores` appended to its name. Keep it private and outside the data inventory, run evidence and Git. Use the same command and history directory to resume. The original seal, public replay, image and public assets must match before the first offline grade.

Within each archive digest and scoring fingerprint, `basis.json` binds the worker, image, data edition, manifests, baseline table and scorer. Each successful evaluation call writes an immutable, checksummed grade receipt, including invalid verdicts. Each selected version writes `record-JOB.json` with the candidate hash, exact target, public verdict, offline outcome, available per-case measurements or failure information, incumbents and team score. This includes exact math and explicit tie replacements. `index.json` appears after a complete scoring pass, even if the source attempt itself was partial. The basis records source completion separately. Interrupted grading can resume without recomputing prior grades. A damaged or conflicting receipt stops reuse. Historical timing-sensitive programs evaluated under a different image belong in a separate diagnostic report.

## Offline scoring protocol

In single-task runs the [runner](../../swarmorg/run.py) snapshots changed private submission files (≤128 KiB) when bash commands return. For math tasks, the [scorer](../../swarmorg/scoring.py) checks constructions exactly on the host without executing model code. For ADRS and ALE-Bench tasks, the [benchmark evaluator](../../swarmorg/benchmarks.py) runs in disposable `--network=none --read-only` containers. Only strict dev records enter `best_so_far`. Each is scored on private data offline. At a checkpoint the selected program can perform worse on private data than its predecessor.

### Measuring incremental progress

Run the usual `swarmorg.analyze --score` command with `--benchmarks` for code and `--json-out` for the full curves. `progress.incremental` summarizes the swarm in observation order. Each milestone includes cumulative responses, reported tokens across all participants and elapsed milliseconds. An actor's local turn is not a shared clock.

- `first_submission`, `first_feasible` and `first_scored` distinguish the first observed attempt, first valid math or dev result, and first available objective or held-out outcome. No feasible result leaves `selection_improvements` null. The first feasible record establishes the baseline. Ties, duplicates and rejected candidates never advance it.
- Each later `best_so_far` record has an `increment`. Positive gains indicate improvement even for minimization. Use `gain_exact` and `gain_sign` for tiny changes. The summary reports first-to-last net gains and counts of better, equal, worse and unavailable adjacent outcomes. A missing private result breaks both adjacent comparisons. Never count the next valid score as a gain over zero.
- `selection` describes dev scores and `outcome` describes the reported held-out or exact math objective. Inspect `quality` and `dev_quality` where available. ALE raw totals can change within a rating tie. SQL prefix reuse can be constant while the time bonus fluctuates. The per-step `cases` counts compare private instances in fixed order using these raw metrics, or the ordinary per-instance objective for the remaining tasks.
- `--at-tokens N` rebuilds this summary from the observed prefix. For the separate turn ablation the paired report includes both arms at a common budget and at completion. Compare within a task, use the size of changes alongside their counts, and keep unavailable outcomes separate. These diagnostics do not affect candidate selection or provide feedback during collection.

The [frozen baseline table](../../swarmorg/baselines.json) identifies a verified construction or development program by SHA-256 for every task. These are empirical reference points, not upper bounds. No reference, solution, specialization or score is supplied to participants. For each strict public record, compare the exact mathematical objective, a named raw development metric (ALE total or SQL prefix reuse), or the ordinary development score, in the objective's direction. Private results never determine crossing or selection.

- `progress.baseline` identifies the threshold and table digest. `incremental.after_baseline.first` is the first observed record meeting it. `later_records` excludes the crossing. `net` compares the crossing with the selected endpoint, preserving negative transfer, exact gains, raw quality, and paired case counts. Percent changes require a positive denominator. No crossing, missing measurements and ungraded submissions have explicit statuses.
- Repeat `--at-tokens`, for example `--at-tokens 1000000 --at-tokens 5000000 --at-tokens 20000000`, for multiple fixed prefixes. `at_tokens` retains the first checkpoint and `token_checkpoints` contains the requested distinct checkpoints when there is more than one. Always report coverage and first feasibility alongside conditional changes. Report early and late organizational measures in fixed windows for every swarm, including those that never cross.
- Treat communication and file access as evidence of exposure. Establish specialization with repeated contributions of the same kind across windows and verify downstream use from content or version history. Compare with activity- and opportunity-matched controls before relating structure to later progress.

The offline regression suite replays three increasingly strong legal submissions for each task. Fixed programs establish that the grader can distinguish successive improvements. Estimate how often swarms achieve them from actual trajectories.

### Scoring checks

- Math submissions use exact decimal and integer arithmetic. A nonzero decimal must have at most 50 digits after removing trailing zeros from its integer coefficient, with the corresponding power of ten in [-80, 80]. Integer fields require JSON integer tokens. An empty cap set or empty graph has score zero. The evaluator never adjusts submitted coordinates.
- ADRS scores are means over valid instances. Spot billing stops at completion, charges for setup, and allows negative savings. A missed deadline invalidates the policy. Cloudcast uses continuous routes with the benchmark graph's attributes. SQL preserves cell strings and transaction schedules must permute every original transaction index.
- ALE-Bench requires 20 valid public cases for dev selection and 100 valid private cases for the held-out score. The historical field `human_elo` denotes contest performance interpolated from the human standings. Time is the larger of wall and combined CPU time. Memory is peak RSS. For a shorter local check append `--dev-cases K` to an ALE dev command. This option never applies to offline batch scoring.
- Dev and private scoring use separate workers. Only the private worker mounts held-out data. Cache entries bind the task, split, submitted bytes, benchmark manifests, image ID and worker version. Benchmark faults stop scoring. Invalid held-out results stay missing, including at token checkpoints. Selection uses public records only, with no fallback based on private results.

## Within-swarm specialization

Each team can be measured on its own. The episode extractor checks archive seals, rejects duplicates and records its own code digest.

```bash
python3.12 -m swarmorg.episodes ../sealed-cohorts --json-out ../episodes.json
```

### Measurement

Classify local bash responses from command syntax and changes to private candidates. Ignore pure messages and command lines naming the project. The five observable tags cover inspection, implementation, execution, explicit checks and changed candidates. They are proxies for functions. A command can contain several of these. They do not establish a person's intentions or team role.

Collapse consecutive identical commands without a new candidate within three personal turns. Join up to three local work steps, ending at a changed candidate or successful execution or check. Count a failed step when followed by a successful one in the same episode, or when it leaves an observed candidate. Retain all-failed episodes separately. Each episode contributes one unit split equally over its tags. The extractor never executes the recorded commands or uses solution quality.

Split at quarters of the swarm's response clock. Omit episodes crossing a boundary. Compare the same people in all four quarters, requiring at least two usable episodes per person per quarter and at least three eligible people. For each consecutive training and test window, smooth the pooled training distribution with 0.5 per category and shrink each person's distribution towards it with eight pooled observations. Compute the equal-person mean test log2 likelihood gain over the pool. Subtract the expected gain under all permutations of whole test histories. Compute this reference exactly from the average of the normalized per-person test distributions.

The primary swarm statistic is the corrected gain from Q3 to Q4 minus that from Q1 to Q2. Report coverage and leave unavailable estimates missing. The half-to-half persistence estimate is a separate outcome. Secondary definitions vary eligibility, personal windows, the first 12 completed episodes, candidate labels, failures and merging. Report reuse, functional contributions and held-out quality separately. Use the standard offline scorer on sealed archives for outcomes.

### Two-panel semantic review of existing work

This is an offline analysis of sealed cohort archives. It uses the original episode boundaries, masked technical excerpts and separate message functions. It requires no new rollout and makes no API calls. Keep the private directory, including the crosswalk and excerpts, outside Git. Inspect masks for residual identifiers and sensitive content before any annotation.

```sh
python3.12 -m swarmorg.semantic_analysis prepare ../sealed-cohorts --out ../private-review --seed 9527381
python3.12 -m swarmorg.semantic_analysis agreement ../private-review ../review-receipts --out ../agreement.json
python3.12 -m swarmorg.semantic_analysis analyze ../private-review ../review-receipts --out ../semantic-effects.json
```

The first command builds two independently shuffled sets of work and message batches. For each batch in `jobs.json`, present only its items and `swarmorg.semantic.rubric(kind)` to the assigned annotator, with fresh context. Keep authors, conditions, times, scores, identifiers of the other panel and original reasoning unavailable to annotators. The work itself may still suggest the condition. The work measure excludes messages.

Each batch has one receipt file named `{panel}-{index:04d}.json` with the zero-based global job index. Store the panel, the job digest from `swarmorg.semantic.digest(job)`, the served model and one row per item in `labels`. Each row contains the opaque key, a primary code and one optional secondary code or a dash. Record the actual serving identity and check it against the intended deployment separately. The offline tool rejects incomplete, duplicated or misbound labels and requires distinct panel model names. It cannot establish provider independence or validate the receipt provenance alone.

Report exact primary agreement, Cohen's kappa, per-class symmetric F1, confusion counts and set Jaccard before interpreting differences across teams. Include mechanical and unknown responses in reliability. For common effective episodes with substantive codes from both panels, predict B's later labels using A's earlier labels, then reverse the panels and average. Use the same actor and time requirements and chance correction as above. Separately identify a repeated preference only if the unique most frequent primary function occurs at least twice, exceeds the pooled rest by 15 percentage points and is the same in both halves for both panels. This measures functional differentiation. Establishing complementarity requires independent time-ordered evidence of a downstream use of another person's contribution.

### Static script context and time-varying functional preferences

Run these offline steps against sealed cohort archives with Python 3.12. Keep all private artifacts outside the checkout. The preparation step emits work only. The earlier message panel can be audited separately.

~~~sh
python3.12 -m swarmorg.script_context ../sealed-cohorts --out ../context-review --seed 397621 --control-fraction 0.25
python3.12 -m swarmorg.semantic_analysis agreement ../context-review ../context-receipts --out ../context-agreement.json
python3.12 -m swarmorg.dynamics ../context-review ../context-receipts --out ../window-effects.json
~~~

Use the two-panel receipt protocol above between preparation and agreement. Present only the assigned items and work rubric. Tell annotators that static context describes a file invoked by the command and can refer to an earlier version. Calling a preexisting script alone does not establish authorship. Blind the condition and do not include the crosswalk. Check receipt deployment identities and freeze the results before linking conditions.

The extractor uses only earlier commands from the same actor and definitions visible before a call in the current command. It recognizes a subset of shell and Python write patterns. It never executes archived code or uses final files as historical evidence. A possible ancestor conveys source history only. Command-level exit codes cannot establish each intermediate write or the actual code executed. Masking and syntax extraction are heuristic. Review excerpts before sharing. An independently sampled subset of enriched observations appears again without context in separate batches. The control rows are excluded from forecasts.

For each function the continuous preference is the individual's smoothed frequency minus the team frequency. The shrinkage weight is four pooled observations. Forecasts use one panel for the past and the other for the target, in both directions. The reported gain equals 100 times the improvement in mean probability assigned to the future function over permuting whole member histories. It is also the reduction in half Brier loss in percentage points. Positive gain indicates that matching identities helps. The primary contrast subtracts the gain from Q1 to Q4 from the gain from Q3 to Q4 for a fixed set of at least three members with observations in each of those windows. Compare this difference across sizes within each model and bundle. Report unavailable estimates and the half-to-half and all-four-window results separately. Recency by itself does not demonstrate reassignment or complementarity.

For externally audited version records, use the functions in swarmorg/relay.py. Bind a writer, close sequence, exact version hash, reader, open sequence and successful consumer action to one verified archive. Verify snapshots and actual command use before scoring. A new snapshot after copying input provides weaker evidence than a matched source edit. A plain open, copy, message or self-description is insufficient. Keep later test execution, feedback receipt and subsequent change distinct. Cut histories off before the source episode and before the earlier of the first version contact and the receiving episode. Preserve whole identities in permutation controls and treat each reader-version as one event.

### Technical specialization and time-ordered evidence

Keep method, conceptual work object, job function and physical version in separate fields. A method is an algorithmic mechanism. An object is the particular constraint, component or topic under study. A version is a content digest. Use domain-local dictionaries so identical letters in different dictionaries are never compared.

* Freeze a calibration sample from early work, the two dictionaries per domain, held-out period, missingness rules and analysis before rating. Supply a book with two keys `M` and `O`, each a list of descriptions. Use `swarmorg.technical.rubric(book, kind)` for each independent panel and `validate` on rows containing opaque id, M, O and flag. U means unresolved and X means a clear focus outside the dictionary. Use W for work. K marks actionable message content and N covers other messages. Only the technical evidence and the rubric go to the annotators. Keep the crosswalk private.
* Compute `swarmorg.specialization.reliability` separately by dictionary and axis before comparing team sizes. Report both full and jointly identified coverage and agreement. From successful comparable local episodes use `focus(ratings, axis)` on M, O or MO. Skip unresolved ratings. Pass one team's `Work` records and response horizon to `measure`. Both windows must have three observations per eligible person. The two directions of cross-panel prediction weight each person equally, using four pooled observations of shrinkage. The reference averages over permutations of intact future histories. Stable preference requires the same unique mode in both halves and panels, with two hits and a 15 percentage point lead over peers. Report missing teams separately.
* For an audited downstream use call `swarmorg.knowledge.implementation` on the verified edge, its endpoints, local work histories and the set of reliable codes. The prospective check ends before production and before first contact. Keep agreement, prior preferences, later stability, source editing, retesting and changed outputs after input copies separate. Use endpoint exclusion to test circularity.
* `knowledge.exposures` takes one team's messages, observed receipts and work. Supply an agreed focus and require both panels to flag actionable content. `uptake` checks the first receipt per recipient and focus, previous knowledge proxies and the next five personal turns. `permutation` shuffles the contents of eligible messages within a team while keeping all recipients of a broadcast together. This tests timing and topic alignment conditional on the observed channels. No message receipt can prove that the recipient learned the mechanism or that the team's result improved.

Measure method and object persistence within each team using an already linked, de-identified study.

~~~sh
python3.12 -m swarmorg.technical_study data.json books.json --out persistence.json
~~~

The input has a `roster` keyed by unique team label with archive digest `sha`, `task`, `N` and `responses`. The `domain` map points from task to a distinct key in the books file. Each row of `items` supplies a globally unique integer `uid`, team `label`, `actor`, `source` (local, extra or message), Boolean `success`, inclusive response positions `start` and `end`, personal `turn` and `last_turn`, and panel strings `A` and `B` of three letters each. Use one-based clocks. Verify identities, receipts and hashes before binding. The command checks the supplied structure and reports reliability within each domain and persistence within each team. It cannot authenticate the input provenance.
