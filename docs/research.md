# Single-problem study

## Setup

Use Linux with Docker Engine and Python 3.12 or later. Run from the repository root. Use the same revision and image for all sizes. The research target builds without fetching the legacy benchmark datasets.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python3.12 -m pip install -e .
python3.12 scripts/check-ci
docker build --target research -t swarmorg-research:latest .
```

Follow the [owner commands](../README.md#run-your-assignment). `check-pilot --owner` probes 50 distinct task/size settings and 610 workspaces per owner. It checks each task/size combination once because all five models receive the same setup. The Sidon concurrency test uses nine batches of two turns and two final turns to exercise the full 20-turn budget. The scheduler reserves at least 192 MiB per member, with a 2 GiB floor per team. An N = 32 sandbox needs at least 6 GiB within the default 75% pool. No live grader containers are required. Use the printed host forecast for sizing. The N = 32 stress test includes simultaneous scientific imports and arrays, local executable creation, reuse of a compiled program and a script, message pagination and three successive candidates per participant.

Each member starts with an identity such as `You are Research01, one of 32 participants.` The [opening](../swarmorg/research.py) supplies one research goal, the deadline and resources. Participants choose tools and methods. Each has a private `/workspace`. Swarms also share `/var/tmp/exports/project` and `shared.git`. Shell files persist between commands. Commands run for up to 90 seconds each and share 120 seconds per response. Run `python3 check.py [path]` for private feedback in the workspace. The host independently checks the saved `candidate.json` at each command boundary. A local check has no effect on the official result. Starts span the first 25 seconds of a multi-member run. The scheduling seed controls launch order. It does not guarantee deterministic model inference.

## OpenAI size pilot

Use `--owner ayush --scale-pilot` for a separate 12-run diagnostic. It crosses Astra, Sol and Terra with 16 and 32 members on each of two tasks. Each participant has up to 20 turns. Each run has a four-hour wall limit to accommodate gateway queues. Also compare results at the two-hour main-study deadline. All calls request high reasoning effort and priority service. Distinguish requested service from the tier actually reported. Use a fresh output directory.

- Sidon autoconvolution is a continuous minimization problem. Earlier large groups made late improvements, even when a smaller group finished ahead.
- Schur S(7) is discrete. Earlier groups sometimes improved very late, with a substantial gap to published lower bounds. A valid longer coloring is an improvement.
- Schur remains a discrete control for the size pilot. The ten-problem matrix uses continuous objectives. Keep the two plans in separate directories.

Preview and preflight without inference.

```sh
python3.12 -m swarmorg.research --owner ayush --scale-pilot
python3.12 scripts/check-pilot --owner ayush --scale-pilot --parallel auto
for n in 16 32; do
  python3.12 scripts/check-concurrency --owner ayush --scale-pilot --population "$n" --rounds 9
done
```

After authorization use the same selection with `--execute --allow-paid --agent swarmorg.axonhub_agent --out "$OUT"`. Use `SWARMORG_SERVICE_TIER=priority` and `SWARMORG_THINKING_LEVEL=high`. Optional HTTP/2 support uses `python3.12 -m pip install -e '.[http2]'` and `SWARMORG_HTTP2=1`. HTTP/1.1 is the default. Before enabling HTTP/2 at scale, check sustained delivery on long streams. An interrupted connection can affect multiple concurrent replies. The transport trace records the negotiated protocol. For external AxonHub runs, read the actual per-attempt timeout and maximum number of HTTP attempts from `pilot_limits.gateway` and the rollout attempt cap from `pilot_limits.max_cell_attempts`. Top-level retry settings describe the built-in runner. Use `--check "$OUT" --seal "$OUT-sealed"` with the same pilot selection.

Replay all 12 sealed runs together. Save the report outside the repository.

```sh
python3.12 -m swarmorg.scale_report "$OUT-sealed" --out "$OUT-scale-report.json"
```

For each budget axis the report compares both sizes at the lower observed usage. Token counts include inputs and outputs, including cached input. A run finished before two hours retains its last result at the two-hour checkpoint. Prefixes with fewer responses than the cap have `reached=false`. Read these together with the turn histogram, the number of later verified candidates and the model's actual stopping reasons.

**Decision measures.** Compare exact best bounds within each model and task. Count a new best for N = 32 only when it strictly improves on the N = 16 result. Report improvements at full budgets, common usage and time cutoffs. Keep missing results separate. Count distinct higher-quality records and contributors as supporting evidence. Multiple revisions of a bound do not establish multiple independent discoveries.

Use `turn_sensitivity` to compare every prefix with the full run. Check whether the same sizes win, whether the complete ordering holds and how often the final bound has already been attained. Missing scores prevent a ranking. Treat the savings in reported tokens as a descriptive estimate. A fresh run with a shorter announced deadline may follow another strategy.

Use `schur_reference` to check for an elementary plateau. Starting with the empty string of length n = 0, concatenate the current string, n + 1 copies of an unused color, and the current string again. Seven iterations give length 1,093. The report validates this construction offline. It never seeds the workspace or changes the score. Equal length alone does not imply identical colorings. Inspect late verified attempts and progress above this reference before treating the task as evidence of frontier search.

Inspect host-ordered prefixes after 4, 8, 12, 14, 16 and 20 responses per member on average. Also report the best submissions by their author's turn. Peer messages may come from members at later turns. Neither prefix recreates an independent experiment with a shorter announced deadline. For Sidon report exact gains and sensitivity at 0.01% and 0.1%. For Schur report absolute coloring length gains. Do not require a minimum improvement for acceptance. One scheduling seed provides a pilot comparison, with no estimate of between-seed variance.

## Ten research problems

Use one construction problem, one team and one metric per run. The [catalog](../swarmorg/continuous.py) includes the [original objectives](../swarmorg/research_tasks.py) for replay. Only the tasks in [research.tasks](../config.json) enter the study. The mathematical targets include sharp constants and finite extremal problems. A verified candidate improves a bound on the specified problem. It does not establish optimality or a new literature record.

| Problem and objective | Automatic verification |
|---|---|
| [Sidon](https://teorth.github.io/optimizationproblems/constants/1a.html) · minimize the peak of a nonnegative density’s autoconvolution | Full linear convolution on equal bins, including endpoint knots |
| [Heilbronn, 20 points](https://leapsinbounds.org/constants/heilbronn-square-20/) · maximize the smallest triangle in the unit square | All 1,140 absolute determinants |
| [Star discrepancy, 100 points](https://arxiv.org/abs/2407.11533) · minimize worst anchored rectangle error | Both sides of every jump and the outer boundaries |
| [Dispersion, 50 points](https://arxiv.org/abs/0909.3127) · minimize the largest empty axis-aligned rectangle in the square | All candidate vertical boundaries and gaps between strictly interior points |
| [3D Navier–Stokes](https://arxiv.org/abs/1605.05742) · maximize instantaneous enstrophy growth at fixed enstrophy | Integer divergence-free Fourier modes, exact interacting triads, conservative normalization |
| [Erasure-robust frames](https://minmaxarena.com/en/problems/erasure-frames/p65-d4-n12-v1) · maximize the worst squared volume among 12 normalized directions in four dimensions | All 495 four-vector determinants and norm products |
| [Barnard–Steinerberger](https://teorth.github.io/optimizationproblems/constants/1c.html) · maximize the minimum autocorrelation over shifts in [0,1] | Exact lag correlations at all knots |
| [Spherical code](https://spherical-codes.org/) · maximize the minimum squared chord between 80 points on the unit sphere in ℝ⁵ | All pairs, normalized inner products rounded upward |
| [Hardy–Littlewood](https://teorth.github.io/optimizationproblems/constants/47a.html) · raise the weak (1,1) lower bound for centered axis-aligned squares in ℝ² | Intersect squares for each atomic subset and measure the exact union of certified rectangles |
| [Covering the square](https://minmaxarena.com/en/problems/circles-covering-a-square) · minimize the common radius of 31 disks | Clip Voronoi cells by exact bisectors, check all vertices and round radius upward |

For Navier–Stokes we use normalized volume on the 2π-periodic cube, enstrophy 1/2 and viscosity 1/100. A finite initial velocity certifies an instantaneous rate. Global regularity remains outside this experiment. For densities the objective between adjacent knots is linear. The checker clears decimal denominators and includes every required knot. A candidate that only ties the current score leaves the earlier witness in place.

### Why these ten

We kept all ten selected problems to observe how teams organize across different search methods and different rates of progress. Each admits a concrete construction, independent automatic verification and a running best score without a fixed pass threshold. For nine problems we screened for repeated team-size gains and late progress. Sidon had separate multi-model pilot evidence. This selection favors problems where larger teams already showed promise. Estimate effects on these ten problems with fresh runs and report each one, including stalled searches.

For self-organization, trace a request, a response and downstream use of the resulting work in a message, command or shared file. For specialization, check whether the same participant repeatedly performs a distinctive function across time windows, accounting for how often each participant acts. A single handoff can show coordination. Persistent specialization requires repeated evidence. The score report measures progress separately. A higher score alone establishes neither behavior.

## Astra screening

A first run compares independent teams of 4 and 16 on a single candidate at 16 turns per member. Only qualifying candidates receive a fresh repeat. Seeds 7281 and 7282 schedule starts. They cannot seed provider sampling. Set high effort and request priority service. Record whether the gateway confirms that tier. Archive each round outside Git.

```sh
export SWARMORG_THINKING_LEVEL=high SWARMORG_SERVICE_TIER=priority
TASK=heilbronn-square-20
python3.12 -m swarmorg.research --owner ayush --screen-pilot "$TASK" --astra-round primary
python3.12 scripts/check-pilot --owner ayush --screen-pilot "$TASK" --astra-round primary
```

Use `--astra-round repeat` only for eligible repetitions. For authorized collection and sealing use the same flags and fresh paths. Put each round’s plan and raw runs in `raw/` and complete archives in `sealed/` within its own batch directory. Replay with `python3.12 -m swarmorg.screen_report --astra ../primary ../repeat --out ../screen.json`. For historical replay, `--pinned-plans` accepts the ordered list of original plan digests. The separate `--prior-plan-sha256` option binds the interrupted mixed-model enrollment when using its completed Astra pairs. Use the original saved digests.

Require complete budgets, a nonzero verified comparison baseline and matching model, image, tools, request settings and objectives. Both 16-member endpoints must improve by at least 0.10% over the respective 4-member result. At least one 16-member run needs three strict records including its first valid result, plus at least 0.01% gain between aggregate responses 192 and 256. Report matched-token comparisons separately. The historical Sidon pilot compared 16, 32 and 64 members and stays outside the two-round screening denominator. The formal study stops at 32. Recheck late progress at the new 20-turn budget.

Check for simple ceilings even when the numerical rule passes. One post-screen exclusion checks the [H³ Kato problem](https://arxiv.org/abs/1009.2051) for the elementary three-mode family with squared wave numbers 1, 2 and 5. Its squared amplitude ratio is bounded by 13689/8000 via a nonnegative square. Convergence of both larger teams to this value within relative 10⁻¹² flags a local plateau. The argument applies only to that family.

Preserve the original checker, prompts and traces when replaying earlier versions. The scored artifact is a machine-checkable `candidate.json`. Keep informal derivations and any Lean certificates separately with their provenance. State whether a proof verifies a specific construction, an arithmetic comparison or a theorem. No free-text grade enters the result.

## Measuring uplift

1. Each completed shell command snapshots the member’s private `/workspace/candidate.json` if it changed. Result files are limited to 16 MiB for the two density problems, 2 MiB for Hardy–Littlewood and 128 KiB for the other seven study tasks. A full 262,144-bin density can use 50-digit scientific notation within this limit. A failed snapshot returns `candidate_error` privately to the author. Scores remain offline. The agent task file states its limit. Source files, tools and shared files are separate. The host timestamps candidates in observation order, keeps invalid results and deduplicates identical content for scoring. No evaluation tools, human decisions or agent-supplied proof text enter the score.
2. Replay each seal into a running best curve with elapsed milliseconds, total received responses and reported tokens across the whole team. Ties preserve the earlier witness. Full runs allow more aggregate work at larger N. The report also compares prefixes at the smaller of the pair's two final response counts, token totals and last observed journal times. Each comparison uses one common limit on one axis. Concurrent requests still in flight are excluded. Missing usage makes the token comparison unavailable.
3. Pair by model, problem and scheduling seed. Check the same objective, image and gateway settings. Signed gain is swarm minus baseline for maximization and baseline minus swarm for minimization. Percentage uplift is 100 times that gain divided by the absolute baseline. Zero baselines retain absolute gains. Missing runs and one-sided or absent results have separate counts. Report wins, ties, losses and median defined percentage gain with its denominator. Keep raw metrics per problem.
4. Inspect `task_diagnostics` before interpreting gains. It lists distinct endpoints, valid runs, improvements after first success and each fully observed model’s spread across the five sizes. `flat_swarm_models` repeats the check for N = 4, 8, 16, 32. `flat_models` flags a range no larger than 0.1% of the largest value, including all-zero ties. Read the absolute ranges in `spread_by_model` and `swarm_spread_by_model` too. A narrow spread can include useful progress on a sharp constant. Only identical verified keys enter `tied_models` and `tied_swarm_models`. The flag never filters observations or proves saturation. Always report missing witnesses and ties. One scheduling seed is exploratory. No fixed pass target clips an improvement.
5. Read `progress_by_budget` at 25%, 50% and 75% of realized tokens, responses and last observed journal time. Each checkpoint separates a missing result, a result with no later distinct verified attempt, and continued search with a measured gain. A flat endpoint with continued attempts is more informative about saturation than an early exit. Compare absolute gains too, especially for narrow ranges. One seed cannot rule out saturation at other budgets or isolate a causal effect of communication.

For all 500 runs and 400 swarm-to-baseline comparisons, place both owners’ sealed directories under a common directory and run `python3.12 -m swarmorg.research_report ../sealed --owner all --out ../combined.json`. The report lists missing runs even for partial inputs. Use a fresh report filename on a repeated check. Review [trace coverage](collection.md#reading-the-coverage-report) independently.

## Terra fast diagnostic

Preview the isolated 50-run diagnostic with `python3.12 -m swarmorg.research --owner ayush --terra-fast`. This selects only Terra at all five sizes and ten tasks. For an authorized diagnostic use the same flag for collection, checks and scoring, a separate output directory and `SWARMORG_SERVICE_TIER=priority` scoped to that process. The runner checks the requested tier and high effort. A missing served tier remains unconfirmed. Do not pool diagnostic results with the main matrix. Scripted load tests use no model calls and cannot establish actual model uplift or gateway throughput.
