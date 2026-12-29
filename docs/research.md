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

Follow the [owner commands](../README.md#run-your-assignment). `check-pilot --owner` probes 50 distinct task/size settings and 930 workspaces. Both owners have the same inputs. The scheduler reserves at least 192 MiB per member, with a 2 GiB floor per team. An N = 64 sandbox needs at least 12 GiB within the default 75% pool. No live grader containers are required. Use the printed host forecast for sizing. The N = 64 stress test includes simultaneous scientific imports and arrays, local executable creation, reuse of a compiled program and a script, message pagination and three successive candidates per participant.

Each member starts with an identity such as `You are Research01, one of 64 participants.` The [opening](../swarmorg/research.py) supplies one research goal, the deadline and resources. Participants choose tools and methods. Each has a private `/workspace`. Swarms also share `/var/tmp/exports/project` and `shared.git`. Shell files persist between commands. Commands run for up to 90 seconds each and share 120 seconds per response. Run `python3 check.py [path]` for private feedback in the workspace. The host independently checks the saved `candidate.json` at each command boundary. A local check has no effect on the official result. Starts span the first 25 seconds of a multi-member run. The scheduling seed controls launch order. It does not guarantee deterministic model inference.

## OpenAI size pilot

Use `--owner ayush --scale-pilot` for a separate 18-run diagnostic. It crosses Astra, Sol and Terra with 16, 32 and 64 members on each of two tasks. Each participant has up to 16 turns. Each run has a four-hour wall limit to accommodate gateway queues. Also compare results at the two-hour main-study deadline. All calls request high reasoning effort and priority service. Distinguish requested service from the tier actually reported. Use a fresh output directory.

- Sidon autoconvolution is a continuous minimization problem. Earlier large groups made late improvements, even when a smaller group finished ahead.
- Schur S(7) is discrete. Earlier groups sometimes improved very late, with a substantial gap to published lower bounds. A valid longer coloring is an improvement.
- The other eight problems stay in the catalog for calibration. Recheck early ties, lack of valid submissions and further distinct attempts before promoting a problem. A published open bound can still give a flat experiment.

Preview and preflight without inference.

```sh
python3.12 -m swarmorg.research --owner ayush --scale-pilot
python3.12 scripts/check-pilot --owner ayush --scale-pilot --parallel auto
for n in 16 32 64; do
  python3.12 scripts/check-concurrency --owner ayush --scale-pilot --population "$n" --rounds 7
done
```

After authorization use the same selection with `--execute --allow-paid --agent swarmorg.axonhub_agent --out "$OUT"`. Use `SWARMORG_SERVICE_TIER=priority` and `SWARMORG_THINKING_LEVEL=high`. Optional HTTP/2 support uses `python3.12 -m pip install -e '.[http2]'` and `SWARMORG_HTTP2=1`. HTTP/1.1 is the default. Before enabling HTTP/2 at scale, check sustained delivery on long streams. An interrupted connection can affect multiple concurrent replies. The transport trace records the negotiated protocol. For external AxonHub runs, read the actual per-attempt timeout and maximum number of HTTP attempts from `pilot_limits.gateway` and the rollout attempt cap from `pilot_limits.max_cell_attempts`. Top-level retry settings describe the built-in runner. Use `--check "$OUT" --seal "$OUT-sealed"` with the same pilot selection.

Replay all 18 sealed runs together. Save the report outside the repository.

```sh
python3.12 -m swarmorg.scale_report "$OUT-sealed" --out "$OUT-scale-report.json"
```

The report gives pairwise cutoffs at the lower observed usage and a common cutoff for all three sizes. Token counts include inputs and outputs, including cached input. A run finished before two hours retains its last result at the two-hour checkpoint. Prefixes with fewer responses than the cap have `reached=false`. Read these together with the turn histogram, the number of later verified candidates and the model's actual stopping reasons.

**Decision measures.** Compare exact best bounds within each model and task. Count a new best only when it strictly improves on the smaller team's best. Compare N=64 with the better of N=16 and N=32 as well. Report improvements at full budgets, common usage and time cutoffs. Keep missing results separate. Count distinct higher-quality records and contributors as supporting evidence. Multiple revisions of a bound do not establish multiple independent discoveries.

Use `turn_sensitivity` to compare every prefix with the full run. Check whether the same sizes win, whether the complete ordering holds and how often the final bound has already been attained. Missing scores prevent a ranking. Treat the savings in reported tokens as a descriptive estimate. A fresh run with a shorter announced deadline may follow another strategy.

Use `schur_reference` to check for an elementary plateau. Starting with the empty string of length n = 0, concatenate the current string, n + 1 copies of an unused color, and the current string again. Seven iterations give length 1,093. The report validates this construction offline. It never seeds the workspace or changes the score. Equal length alone does not imply identical colorings. Inspect late verified attempts and progress above this reference before treating the task as evidence of frontier search.

Inspect host-ordered prefixes after 4, 8, 12, 14, 15 and 16 responses per member on average. Also report the best submissions by their author's turn. Peer messages may come from members at later turns. Neither prefix recreates an independent experiment with a shorter announced deadline. For Sidon report exact gains and sensitivity at 0.01% and 0.1%. For Schur report absolute coloring length gains. Do not require a minimum improvement for acceptance. One scheduling seed provides a pilot comparison, with no estimate of between-seed variance.

## Ten research problems

The goal is to tighten a bound on an unresolved mathematical quantity. Each team chooses its own method and submits a sequence of finite constructions. The host [verifies](../swarmorg/research_scoring.py) each distinct submission, including those below the literature reference. There is no completion threshold. Unresolved problems can still produce flat scores under a particular model and budget.

The table records comparison points checked on 2026-12-29. The entries for the [optimization constants](https://teorth.github.io/optimizationproblems/) use rounded, unstarred values. Some newer claims await independent verification. The Kato values come from the original paper. Treat these as reference points, never as a proof of current record status. No numerical reference is provided to participants.

| Problem | Bound a participant improves | Published or catalogued comparison range |
|---|---|---|
| [3D Euler and Navier–Stokes Kato inequality](https://arxiv.org/pdf/1009.2051) | ↑ sharp H³ constant from two divergence-free Fourier fields | 0.114 to 0.438 in the paper’s convention, Eq. (3.21) |
| [Sidon set autoconvolution](https://teorth.github.io/optimizationproblems/constants/1a.html) | ↓ peak of the full linear convolution | 1.38 to 1.502664614 |
| [Erdős minimum overlap](https://teorth.github.io/optimizationproblems/constants/1b.html) | ↓ maximum overlap of complementary densities at all signed shifts | 0.38063623 to 0.3808548363 |
| [Barnard–Steinerberger inequality](https://teorth.github.io/optimizationproblems/constants/1c.html) | ↑ minimum correlation on [0,1] | 0.4103781957 to 0.41076715 |
| [Kakeya restricted sums and differences](https://teorth.github.io/optimizationproblems/constants/3b.html) | ↑ sum-difference exponent from a weighted set of pairs | 1.77898884 to 1.82378855 |
| [Shannon capacity of C₇](https://teorth.github.io/optimizationproblems/constants/9a.html) | ↑ capacity from an independent set of size M at any positive power k | 3.258852557 to 3.3177 |
| [Kissing number in ℝ¹¹](https://leapsinbounds.org/constants/kissing-number-11/) | ↑ number of tangent spheres | 604 to 867 |
| [Schur number S(7)](https://leapsinbounds.org/constants/schur-7/) | ↑ seven-color prefix length n | 1,778 to 12,853 |
| [Ramsey number R(6,6)](https://leapsinbounds.org/constants/ramsey-6-6/) | ↑ n+1 from a coloring of the edges of Kₙ | 102 to 160 |
| [Van der Waerden number W(2,7)](https://leapsinbounds.org/constants/van-der-waerden-2-7/) | ↑ n+1 from a two-color prefix without a monochromatic progression of length seven | Lower bound 3,704. See the linked catalog for the upper bound. |

**What the score means.** The Kato score uses normalized volume on the 2π-periodic torus. Divide it by (2π)^(3/2) for the paper’s unnormalized L² convention. The target is the sharp constant in an inequality used in PDE analysis. A construction cannot establish global regularity. The verifier compares exact squared ratios. The three density problems admit 2 to 262,144 bins. Bin values accept JSON numbers and strings with the same decimal syntax and precision limits. The checker clears decimal denominators and tests every relevant knot, which suffices by piecewise linearity. Integer geometry, colorings and graphs are checked exhaustively.

**Kakeya.** Choose a finite probability distribution on integer pairs with distinct differences. The score is H(X−Y) / max(H(X), H(Y), H(X+Y)). For a large common multiple n of the mass denominators, take all sequences with the specified pair frequencies. Their differences determine the pair sequences. The log of their number divided by n tends to H(X−Y). Each projection has at most exp(n H) possible sequences for its own entropy H. Encoding coordinates as digits with a sufficiently large base preserves sums, differences and distinctness. This proves the lower bound and allows comparison across different support sizes.

**Shannon.** Choose the word length k. The verifier checks that every word pair has a coordinate separating them modulo seven. The score is M^(1/k). Repeating a code by Cartesian products increases word count without increasing the capacity bound. For Kakeya and Shannon, the checker uses outward rounding around correctly rounded logarithms or exponentials and returns a conservative rational bound at 40 decimal places. Ties at that precision are ties in the experiment.

**Version matching.** Earlier density prompts required unquoted numbers in the verifier. Preserve their original scores and label any replay accepting quoted decimals separately. Prior trials using a fixed 256-element budget or a fixed seventh power have different objective and matrix hashes. Keep their raw data and original checkout separate. Recompute new comparisons only within a common revision, image and routing profile.

## Measuring uplift

1. Each completed shell command snapshots the member’s private `/workspace/candidate.json` if it changed. Result files are limited to 16 MiB for the three density problems, 4 MiB for Shannon and 128 KiB elsewhere. A full 262,144-bin density can use 50-digit scientific notation within this limit. A failed snapshot returns `candidate_error` privately to the author. Scores remain offline. The agent task file states its limit. Source files, tools and shared files are separate. The host timestamps candidates in observation order, keeps invalid results and deduplicates identical content for scoring. No evaluation tools, human decisions or agent-supplied proof text enter the score.
2. Replay each seal into a running best curve with elapsed milliseconds, total received responses and reported tokens across the whole team. Ties preserve the earlier witness. Full runs allow more aggregate work at larger N. The report also compares prefixes at the smaller of the pair's two final response counts, token totals and last observed journal times. Each comparison uses one common limit on one axis. Concurrent requests still in flight are excluded. Missing usage makes the token comparison unavailable.
3. Pair by model, problem and scheduling seed. Check the same objective, image and gateway settings. Signed gain is swarm minus baseline for maximization and baseline minus swarm for minimization. Percentage uplift is 100 times that gain divided by the absolute baseline. Zero baselines retain absolute gains. Missing runs and one-sided or absent results have separate counts. Report wins, ties, losses and median defined percentage gain with its denominator. Keep raw metrics per problem.
4. Inspect `task_diagnostics` before interpreting gains. It lists distinct endpoints, valid runs, improvements after first success and each fully observed model’s spread across the five sizes. `flat_swarm_models` repeats the check for N = 4, 8, 16, 64 only. `flat_models` flags a range no larger than 0.1% of the largest value, including all-zero ties. Read the absolute ranges in `spread_by_model` and `swarm_spread_by_model` too. The entire reference gaps for minimum overlap and Barnard–Steinerberger are smaller than 0.1% of their respective reference values. Only identical verified keys enter `tied_models` and `tied_swarm_models`. The flag never filters observations or proves saturation. Always report missing witnesses and ties. One scheduling seed is exploratory. No fixed pass target clips an improvement.
5. Read `progress_by_budget` at 25%, 50% and 75% of realized tokens, responses and last observed journal time. Each checkpoint separates a missing result, a result with no later distinct verified attempt, and continued search with a measured gain. A flat endpoint with continued attempts is more informative about saturation than an early exit. Compare absolute gains too, especially for narrow ranges. One seed cannot rule out saturation at other budgets or isolate a causal effect of communication.

For the combined 400 comparisons, place both owners’ sealed directories under a common directory and run `python3.12 -m swarmorg.research_report ../sealed --owner all --out ../combined.json`. The report lists missing runs even for partial inputs. Use a fresh report filename on a repeated check. Review [trace coverage](collection.md#reading-the-coverage-report) independently.

## Terra fast diagnostic

Preview the isolated 50-run diagnostic with `python3.12 -m swarmorg.research --owner ayush --terra-fast`. This selects only Terra at all five sizes and ten tasks. For an authorized diagnostic use the same flag for collection, checks and scoring, a separate output directory and `SWARMORG_SERVICE_TIER=priority` scoped to that process. The runner checks the requested tier and high effort. A missing served tier remains unconfirmed. Do not pool diagnostic results with the main matrix. Scripted load tests use no model calls and cannot establish actual model uplift or gateway throughput.
