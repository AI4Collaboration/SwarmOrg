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

Each member starts with an identity such as `You are Research01, one of 64 participants.` The [opening](../swarmorg/research.py) supplies one research goal, the deadline and resources. Participants choose tools and methods. Each has a private `/workspace`. Swarms also share `/var/tmp/exports/project` and `shared.git`. Shell files persist between commands. Commands run for up to 30 seconds each and share 45 seconds per response. Starts span the first 25 seconds of a multi-member run. The scheduling seed controls launch order. It does not guarantee deterministic model inference.

## Ten research problems

The table links to the mathematical problems and published bounds. Each [task](../swarmorg/research_tasks.py) asks for a finite witness that implies a bound on the corresponding problem. The [checkers](../swarmorg/research_scoring.py) calculate values from the witness, never from a self-reported score. An improvement over another run can still fall short of a published result.

| Research target | Metric for this run | How verification works |
|---|---|---|
| [3D Euler and Navier–Stokes Kato inequality](https://arxiv.org/abs/1009.2051) | ↑ lower bound on the sharp H³ constant | Check conjugate symmetry and zero divergence. Sum Fourier interactions with integers and compare exact squared ratios. |
| [Sidon set autoconvolution](https://teorth.github.io/optimizationproblems/constants/1a.html) | ↓ upper bound from peak convolution | Compute every coefficient of the full linear convolution. |
| [Erdős minimum overlap](https://teorth.github.io/optimizationproblems/constants/1b.html) | ↓ upper bound from maximum overlap | Normalize heights, check both complementary densities and test every signed shift. |
| [Barnard–Steinerberger inequality](https://teorth.github.io/optimizationproblems/constants/1c.html) | ↑ lower bound from minimum correlation | Handle all real shifts from 0 to 1 using the exact knots of a piecewise linear correlation. |
| [Kakeya restricted sums and differences](https://teorth.github.io/optimizationproblems/constants/3b.html) | ↑ distinct difference count D | Enumerate eligible pairs with sets of size at most 256. The exponent is at least log₍₂₅₆₎ D. |
| [Shannon capacity of C₇](https://arxiv.org/abs/2607.27869) | ↑ independent set size M in power seven | Check every pair of words for a separating coordinate. Capacity is at least M^(1/7). |
| [Kissing number in ℝ¹¹](https://leapsinbounds.org/constants/kissing-number-11/) | ↑ number of tangent spheres | Check every angle using integer dot products, treating obtuse angles separately. |
| [Schur number S(7)](https://leapsinbounds.org/constants/schur-7/) | ↑ seven-color prefix length n | Rule out all monochromatic x+y=z, including x=y. |
| [Ramsey number R(6,6)](https://leapsinbounds.org/constants/ramsey-6-6/) | ↑ certified lower bound n+1 | Search both edge colors for six-cliques in a symmetric n-vertex coloring. |
| [Van der Waerden number W(2,7)](https://leapsinbounds.org/constants/van-der-waerden-2-7/) | ↑ certified lower bound n+1 | Check all positive steps for monochromatic progressions of length seven. |

The Kato objective uses normalized volume on the 2π-periodic torus. Divide its value by (2π)^(3/2) when comparing to the unnormalized L² convention. This experiment bounds an inequality used in PDE analysis. It does not establish global regularity. The three step-function problems allow 2 to 4,096 bins. Their verifier clears decimal denominators before computing the extrema. For Kakeya and Shannon capacity, report percentage gains in D and M, respectively, with the implied exponent or capacity stated separately.

## Measuring uplift

1. Each completed shell command snapshots the member’s private `/workspace/candidate.json` if it changed. The 128 KiB limit applies to that result file. Source files, tools and shared files are separate. The host timestamps candidates in observation order, keeps invalid results and deduplicates identical content for scoring. No evaluation tools, human decisions or agent-supplied proof text enter the score.
2. Replay each seal into a running best curve with elapsed milliseconds, total received responses and reported tokens across the whole team. Ties preserve the earlier witness. Full runs allow more aggregate work at larger N. The report also compares prefixes at the smaller of the pair's two final response counts, token totals and last observed journal times. Each comparison uses one common limit on one axis. Concurrent requests still in flight are excluded. Missing usage makes the token comparison unavailable.
3. Pair by model, problem and scheduling seed. Check the same objective, image and gateway settings. Signed gain is swarm minus baseline for maximization and baseline minus swarm for minimization. Percentage uplift is 100 times that gain divided by the absolute baseline. Zero baselines retain absolute gains. Missing runs and one-sided or absent results have separate counts. Report wins, ties, losses and median defined percentage gain with its denominator. Keep raw metrics per problem.
4. Inspect `task_diagnostics` before interpreting gains. It lists distinct endpoints, valid runs, improvements after first success and each fully observed model's spread across the five sizes. `flat_models` flags a range no larger than 0.1% of the largest value, including all-zero ties. This sensitivity check neither proves saturation nor filters observations. Always report missing witnesses and ties. One scheduling seed is exploratory. No fixed pass target clips an improvement.

For the combined 400 comparisons, place both owners’ sealed directories under a common directory and run `python3.12 -m swarmorg.research_report ../sealed --owner all --out ../combined.json`. The report lists missing runs even for partial inputs. Use a fresh report filename on a repeated check. Review [trace coverage](collection.md#reading-the-coverage-report) independently.

## Terra fast diagnostic

Preview the isolated 50-run diagnostic with `python3.12 -m swarmorg.research --owner ayush --terra-fast`. This selects only Terra at all five sizes and ten tasks. For an authorized diagnostic use the same flag for collection, checks and scoring, a separate output directory and `SWARMORG_SERVICE_TIER=priority` scoped to that process. The runner checks the requested tier and high effort. A missing served tier remains unconfirmed. Do not pool diagnostic results with the main matrix. Scripted load tests use no model calls and cannot establish actual model uplift or gateway throughput.
