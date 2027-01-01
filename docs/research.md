# Single-problem study

## Setup

Use Linux with Docker Engine and Python 3.12 or later. Run from the repository root. Keep the same checkout across sizes. Both owners should load the same saved `research` image on hosts with the same CPU architecture.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
python3.12 scripts/check-ci
```

For an ongoing study, export the image used for the completed runs. For a new study, build it once with `docker build --target research -t swarmorg-research:latest .`. Transfer it with `docker image save -o ../research.tar swarmorg-research:latest` on the source host and `docker image load -i ../research.tar` on the other host.

Team memory is fixed at `max(2 GiB, N × 512 MiB)`. N = 1, 4, 8, 16 and 32 receive 2, 2, 4, 8 and 16 GiB respectively. The scheduler adjusts the number of concurrent teams to fit the host pool (75% by default). Keep these limits and the 2 GiB per-command limit unchanged when tuning concurrency.

Follow the [owner commands](../README.md#run-your-assignment). `check-pilot --owner` probes 50 distinct task/size settings and 610 workspaces per owner. The N = 32 dispersion test exercises all 20 turns, concurrent scientific imports, executable and script reuse, message pagination and three successive candidates per participant.

Each member starts with an identity such as `You are Research01, one of 32 participants.` The [opening](../swarmorg/research.py) supplies one research goal, the deadline and resources. Participants choose tools and methods. Each has a private `/workspace`. Swarms also share `/var/tmp/exports/project` and `shared.git`. Shell files persist between commands. Commands run for up to 90 seconds each and share 120 seconds per response. Run `python3 check.py [path]` for private feedback in the workspace. The host independently checks the saved `candidate.json` at each command boundary. A local check has no effect on the official result. Starts span the first 25 seconds of a multi-member run. The scheduling seed controls launch order. It does not guarantee deterministic model inference.

## Ten research problems

See [the research question, sources and scoring rule for each task](problems.md) and [how progress and uplift are computed](problems.md#common-measurement).

**The lead problem is instantaneous enstrophy growth in [three-dimensional Navier–Stokes flow](https://arxiv.org/abs/1605.05742).** A team chooses the Fourier modes of a smooth, divergence-free initial velocity on the periodic cube of side 2π. We fix normalized volume, enstrophy 1/2 and viscosity 1/100. The verifier checks interactions among modes and subtracts viscous dissipation. It certifies an instantaneous rate for that field. The global regularity question remains open.

The lead problem makes it possible to distinguish a change in the modes from a refinement of their coefficients. A team can share a promising set of modes before it has working coefficients. Compare the message timestamp with the first independently verified improvement and any downstream use. All ten tasks have the same run count and budget. No participant is assigned a role.

The [selection table](../README.md#selection-protocol) shows all ten objectives and their verified headroom in [registered order](../config.json). The [host](../swarmorg/research_scoring.py) checks mathematical data independently. The best verified result can improve until the deadline. A numerical improvement alone establishes neither optimality nor a new published record.

## How we chose the problems

Our selection criterion is **open-ended research problems with measurable progress and uplift**. We apply two tests to the task itself.

1. **Open-ended research.** The problem poses a difficult mathematical construction challenge. Participants choose the representation within the submission format, the search strategy and how to refine a candidate. A first valid answer leaves a meaningful research objective. There is no prescribed solution path or fixed score that ends the search.
2. **Measurable progress and uplift.** A deterministic verifier assigns an ordered numerical score to intermediate constructions. We can measure how far a single team progresses and compare two teams or a team and its single-agent baseline under the same budget. Uplift can be positive, zero or negative.

For example, Navier–Stokes participants can change the active Fourier modes or optimize the coefficients on an existing set. Each valid field gives a bound on the same instantaneous growth objective. The task is open-ended even with a fixed viscosity and a finite file format. We make no blanket claim that the exact optimum of every constrained benchmark instance is a recognized open conjecture.

The environment gives participants freedom to organize. Coordination, reuse and specialization are outcomes to measure from traces. None is required to qualify a task.

### Fixed-size calibration

The target of ten gives each problem the same 50 formal runs. It is a study budget choice. This is a retrospective selection from a research catalog, with the earlier pilot outcomes already known. The [selection code](../swarmorg/task_selection.py) uses only one complete Astra run per candidate and a separate mathematical construction. No score from another team size enters the rule or its inputs. The candidate pool itself grew during earlier pilots.

1. Review the mathematical source and the verifier for each candidate. Use the original Astra primary at N = 16, scheduling seed 7281, 16 responses per member, 256 total. Exclude selective repetitions, other models and other sizes. Only problems with a complete primary can enter. Keep missing pilots separate from failed tasks.
2. Replay the valid constructions in host order. Require two strict improvements after the first valid score. Require at least 0.01% improvement between cumulative responses 128 and 256, measured relative to the absolute nonzero score at 128. This measures continued search beyond the midpoint with only one trial per problem. Report 192 to 256 separately as a stricter sensitivity check. The final-quarter check does not determine eligibility.
3. Exclude known elementary plateaus. Verify one separate construction with the same scorer. Use a published example or offline optimization from this primary or a mathematical construction. Keep it outside the workspaces. For positive endpoint S and reference W, require **H ≥ 103/100**. Use `W/S` for maximization and `S/W` for minimization. Apply the threshold before display rounding. `headroom_pct` is 100 × (H − 1). A missing or nonpositive score leaves the ratio undefined.
4. Take the first ten eligible problems. Navier–Stokes enstrophy leads if eligible. The rest follow the archived enrollment order. Preserve the order regardless of gain magnitude. No coordination measure, specialization label or cross-size comparison enters selection.

**Calibration results.** Of 32 candidates, five lacked a complete primary. Of the 27 replayed, one lacked two strict improvements, four fell short after the midpoint and one reached a known local plateau. Of the remaining 21, ten lacked a verified 1.03× improvement. Eleven qualified. The 37-point mesh ratio was eleventh in order. It is outside the ten-problem budget.

**Why 3%.** We wanted a demonstrable range for comparing score ratios across sizes. This retrospective cutoff is a design choice. The same 11 candidates pass at 2%, 2.5%, 3% and 3.5%. At 4% only nine pass. The reference establishes a lower bound on the attainable improvement from that particular endpoint. It cannot identify the optimum, predict a size effect or rule out later saturation. A weaker calibration result can leave more room. Keep the formal 20-turn runs separate and report all outcomes.

### Interpreting organization and performance

Use one swarm on one problem as the observation unit. For **self-organization**, look for unassigned coordination in time order, such as a request followed by a shared tool and its use by a teammate. For **emergent specialization**, check whether a participant repeatedly performs a distinctive function across time windows after accounting for their activity. An announcement, a read receipt and actual reuse are separate observations. Neither a communication hub nor a winning score establishes specialization.

Use fresh runs to describe behavior on these ten problems. Report full-budget and matched-budget results per problem, including failures, ties and missing scores. The six direct size pairs reuse the same four swarms. All four comparisons to N = 1 share one baseline. These comparisons are dependent. One scheduling seed cannot estimate sampling variance within a cell. A score difference alone cannot isolate the causal contribution of communication.

### Reproduce the selection

Replay the fixed-size selection from its separate evidence directory. The folder contains the ordered candidate IDs in `order.json`, numerical submission events in `primaries.json`, content-addressed files in `witnesses/` and offline constructions in `references/`. Run data stays outside Git.

```sh
python3.12 -m swarmorg.task_selection "$CALIBRATION_DIR"
```

For the [H³ Kato problem](https://arxiv.org/abs/1009.2051), a three-mode family with squared wave numbers 1, 2 and 5 has squared amplitude ratio at most 13689/8000. A primary endpoint within relative 10⁻¹² of this value flags a local plateau. This statement applies only to that family.

## Measuring uplift

1. Each completed shell command snapshots the member’s private `/workspace/candidate.json` if it changed. Result files are limited to 2 MiB for Hardy–Littlewood and 128 KiB for the other nine formal tasks. A failed snapshot returns `candidate_error` privately to the author. Scores remain offline. The agent task file states its limit. Source files, tools and shared files are separate. The host timestamps candidates in observation order, keeps invalid results and deduplicates identical content for scoring. No evaluation tools, human decisions or agent-supplied proof text enter the score.
2. Replay each seal into a running best curve with elapsed milliseconds, total received responses and reported tokens across the whole team. Ties preserve the earlier witness. Full runs allow more aggregate work at larger N. The report also compares prefixes at the smaller of the pair's two final response counts, token totals and last observed journal times. Each comparison uses one common limit on one axis. Concurrent requests still in flight are excluded. Missing usage makes the token comparison unavailable.
3. Pair by model, problem and scheduling seed. Check the same objective, image and gateway settings. `size_pairs` contains all six direct pairs among N = 4, 8, 16 and 32. `smaller_population` is the reference size and `population` is the larger one. For positive scores, `ratio` is larger-team score divided by smaller-team score for maximization, and the reciprocal for minimization. A win means the larger team improved. Each pair has its own common budget per axis. `by_size_pair` includes the median defined ratio and its denominator `ratio_pairs` for each comparison, such as `32/16`. `pairs` and `by_size` separately compare each swarm with N = 1.
4. Signed gain is the larger team's score minus the reference score for maximization, with the difference reversed for minimization. Percentage uplift is 100 times that gain divided by the absolute reference score. Zero references retain absolute gain only. Nonpositive scores have no ratio. Keep missing, one-sided, tied and losing outcomes. Inspect raw scores per task alongside summary medians.
5. Inspect `task_diagnostics` before interpreting gains. It lists distinct endpoints, valid runs, improvements after first success and each fully observed model’s spread across the five sizes. `flat_swarm_models` repeats the check for N = 4, 8, 16, 32. `flat_models` flags a range no larger than 0.1% of the largest value, including all-zero ties. Read the absolute ranges in `spread_by_model` and `swarm_spread_by_model` too. A narrow spread can include useful progress on a sharp constant. Only identical verified keys enter `tied_models` and `tied_swarm_models`. The flag never filters observations or proves saturation. Always report missing witnesses and ties. One scheduling seed is exploratory. No fixed pass target clips an improvement.
6. Read `progress_by_budget` at 25%, 50% and 75% of realized tokens, responses and last observed journal time. Each checkpoint separates a missing result, a result with no later distinct verified attempt, and continued search with a measured gain. A flat endpoint with continued attempts is more informative about saturation than an early exit. Compare absolute gains too, especially for narrow ranges. One seed cannot rule out saturation at other budgets or isolate a causal effect of communication.

## Independent search controls

[Collection instructions](../README.md#rishit-independent-search) · [Batch assignments](../config.json)

**Two different questions.** Stage 1 checks every historical swarm where a member submitted a valid candidate, checked a peer's work, sent feedback that someone read, and submitted a new valid candidate after sending the feedback. The first read must follow the swarm's first match of the original solo score. Contact can start earlier. The return to solving may precede the read. There were 15 such episodes in ten swarms. Selection depends on behavior, so these cases cannot estimate a general benefit of organization.

Stage 2 completes an exploratory sample at K = 32. Use the historical order Neon, Luna, DeepSeek 1017, DeepSeek 1214, GLM Flash, Lightning, Ultra. With Python `random.Random(7281)`, append three models sampled without replacement from these seven, shuffle the ten entries with the same generator, then pair with the registered problem order. This covers all seven deployments without selecting for score, speed or interaction. Include `T10-M01-N32` once in each analysis and collect it only once. Report paired results for ten problems, with one independent group per comparison. These ten pairs do not support per-model conclusions.

**Independent search.** Compare each recorded swarm with K new native solo runs in separate workspaces. Select the best verified candidate across all K only during analysis. Keep the historical solo out of this pool. Repeated attempts of a single slot are never extra draws. Keep unsuccessful outcomes and report how many pairs have no valid candidate on either or both sides. Do not resample individual members out of observed swarms.

- **Equal tokens.** Order completed responses across each side by elapsed time. Use input plus output tokens, counting cached input once and reasoning already included in the output once. At 50%, 75% and 100% of the smaller final total, take the longest complete prefix within budget on each side. Count only verified candidates saved within that prefix. Report actual spend, wins, ties, losses and direction-adjusted uplift. Flag missing token records. Account separately for retries and check sensitivity to output tokens alone.
- **After matching solo.** Freeze the historical solo best as the threshold. Report misses and ties. When both sides reach it, compare improvement from each side's own first qualifying score at the same additional token budget. This removes the initial overshoot. Also compare both curves over their common cumulative-token window starting at the later crossing in tokens. Mark empty windows explicitly. Attribute no improvement to an event observed after the cutoff.
- **Elapsed time.** Use the same 7,200-second horizon and count misses in the denominator. For joint hits, report independent time divided by swarm time to the solo threshold. Inspect actual overlap, queuing and retries. Exclude split or refilled batches from matched time estimates. Even with matched launch width, serving conditions can change between collections. Report historical timing comparisons as descriptive.

This comparison measures the gap to independent best-of-K. It cannot isolate the effects of the shared workspace, discussion or a specific role change.


## Combined report

Place the two owners’ sealed directories under a common directory containing only the formal study archives. Run the report with a fresh output path.

```sh
python3.12 -m swarmorg.research_report ../sealed --owner all --out ../combined.json
```

The combined report covers 400 runs, 480 direct size pairs and 320 comparisons to N = 1. Ayush contributes 300 size pairs and 200 baseline comparisons. Rishit contributes 180 and 120, respectively. The report lists missing runs for partial inputs. Check [trace coverage](collection.md#reading-the-coverage-report) separately.
