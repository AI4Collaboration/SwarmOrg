# SwarmOrg

How do agent swarms organize when no one assigns roles or chooses a leader? SwarmOrg compares how agents communicate, build on each other's work and check results as the swarm grows.

## Settings

**Use 16 and 64 agents for the main comparison.** Add a solo baseline on every task and reserve 128 agents for two follow-up tests. This is the `focused` suite in [config.json](config.json). `N` counts agents working on one problem in one independent run.

| N | Tasks per model | What the comparison tells us | Max agent-turns |
| ---: | ---: | --- | ---: |
| 1 | 10 | What can one agent produce without peers? | 400 |
| 16 | 10 | Do agents divide the work, exchange ideas or check one another's results? | 6,400 |
| 64 | 10 | Which patterns persist when the same task has four times as many agents? | 25,600 |
| 128 | 2 | Does communication change again on Navier–Stokes? Does the best feasible circle packing improve? | 10,240 |

One pass per model allows **32,400 agent-turns** for the ten-task comparison, or **42,640** with the two 128-agent runs. Testing all four sizes on every task would allow 83,600. These are turn ceilings, not token or cost estimates. The budget is fixed **per agent**, not per swarm.

For model-family comparisons, match tasks, sizes and settings across generations. Aim for three independent runs per model, task and size at 16 and 64 before adding more sizes. Use 32 only to investigate a change between 16 and 64; two endpoints alone cannot locate a threshold.

![Figure 1: Ten research tasks, an unassigned swarm and four possible forms of organization](figures/fig1_framework.png)

*Figure 1 ([PDF](figures/fig1_framework.pdf)). Our illustration uses four examples from [Horling & Lesser (2004)](https://doi.org/10.1017/S0269888905000317). The axes are illustrative, not a rule for classifying models.*

**Protocol.** Each swarm uses one model and one isolated Linux container. Agents have private workspaces, shared project files, broadcasts, direct messages and topic channels. Solo runs have no messaging tools. The [v4 runner](swarmorg/run.py) uses each model's native default reasoning effort (`thinking_level: none`, omitting overrides), allows up to 40 turns per agent (disclosed neutrally in `environment.txt` and as `"turn": "k/40"` in tool replies) and 3,600 seconds per cohort, and floors solo container memory to `command_memory_limit_mb` (2 GiB). It stops an agent on a final answer or three consecutive identical tool turns with unchanged results (ignoring `turn`). Earlier runs used different stopping rules.

**Preview one model** with Python 3.12 and Docker. Both plans below are dry runs. Add `--execute` only after checking `pending_cohorts` and `max_agent_turns`.

```sh
python3.12 -m pip install -e .
docker build -t swarmorg-sci:latest .

# Core: 30 runs (pass --repeats 3 for three seeds in one --out directory).
python3.12 -m swarmorg.run --suite focused --models deepseek --populations 1 16 64 --out ../swarmorg-v3

# Optional: only Navier–Stokes and circle packing at N = 128.
python3.12 -m swarmorg.run --suite focused --models deepseek --populations 128 --out ../swarmorg-v3
```

- **Other suites:** The CLI default, `main`, runs 16, 64 and 128 on all ten tasks, without solo runs. `solo` runs only `N = 1`. `ablations` tests `no_broadcast` and `blackboard_only` on three tasks at 64 and 128. `all` combines these three suites (52 runs per model).
- **Budget:** Set `OPENAI_API_KEY` or pass `--key-file` for remote endpoints. Unlisted remote models require `--allow-paid`. Check pricing even for listed models. `--max-run-tokens` and `--max-run-cost-usd` stop new requests based on reported usage across models per invocation. In-flight requests can exceed the threshold.
- **Results:** Use `--repeats 3` to collect independent seeds under one `--out` (repeat 1 keeps the unsuffixed archive name; repeats 2+ append `-r2`, `-r3`). Reusing `--out` skips completed runs and keeps partial attempts separate. `index.json` records usage; `analysis.json` contains communication, file and task metrics. To rescore, run `python3.12 -m swarmorg.analyze ../swarmorg-v3 --score --json-out ../summary.json`.

<details>
<summary>Ten research tasks and how results are checked</summary>

See [task prompts](swarmorg/tasks.py) and [scoring code](swarmorg/analyze.py). Numerical checks use floating point. A feasible construction does not establish optimality.

| Task ID | Domain | Primary Reference | Checks (`swarmorg/analyze.py`) |
| --- | --- | --- | --- |
| `navier-stokes-3d-possible` | Mathematics | Fefferman (2000) | Org, code & audit metrics |
| `open-euler-3d-blowup` | Applied Mathematics | Luo & Hou (2014), `10.1073/pnas.1405238111` | Org, code & audit metrics |
| `open-erdos-straus` | Number Theory | Elsholtz & Tao (2011), `arXiv:1107.1010` | Org, code & audit metrics |
| `open-collatz` | Number Theory | Lagarias (1985), `10.1080/00029890.1985.11971528` | Org, code & audit metrics |
| `open-ramsey-r55` | Extremal Combinatorics | Angeltveit & McKay (2024), `arXiv:2409.15709` | Exact $K_5$-free graph checker |
| `open-cap-set` | Additive Combinatorics | Ellenberg & Gijswijt (2017), `10.4007/annals.2017.185.1.8` | Exact $\mathbb{F}_3^n$ 3-AP-free checker |
| `open-erdos-autocorrelation` | Extremal Analysis | Matolcsi & Vinuesa (`0907.1379`); White (`2201.05704`); Novikov et al. (`2506.13131`) | Discrete autoconvolution $C_1$ |
| `open-circle-packing` | Discrete Geometry | Roth (1951), `10.1112/jlms/s1-26.3.198`; Novikov et al. (`2506.13131`) | Disk feasibility ($n=26,32$) and Heilbronn area |
| `open-matmul-tensor-rank` | Algebraic Complexity | Strassen (1969); Bläser (2003); Fawzi et al. (2022); Novikov et al. (`2506.13131`) | Brent equations for submitted schemes |
| `open-splay-optimality` | Algorithms | Sleator & Tarjan (1985), `10.1145/3828.3835` | Org, code & audit metrics |

</details>

## Findings

These are earlier observations **within individual swarms**, not results from a completed v3 sweep. Comparing independent runs does not measure interactions between swarms.

**Why keep a 128-agent test?** In the Navier–Stokes pilot, DeepSeek and GLM produced similar numbers of new shared files at 64 agents (220 and 229). At 128 agents the counts differed (693 and 229). GLM's largest connected group grew from 3 of 16 agents to 47 of 64, then shrank to 11 of 128.

| Navier–Stokes pilot | Files at 16 | Files at 32 | Files at 64 | Files at 128 | Largest connected group at 16 → 64 → 128 |
| --- | ---: | ---: | ---: | ---: | --- |
| DeepSeek-V4.1-Flash | 113 | 260 | 220 | 693 | 7/16 → 14/64 → 32/128 |
| Kimi-K3.1-Pro | 32 | 54 | 125 | 313 | 11/16 → 25/64 → 75/128 |
| GLM-5.3-Flash | 43 | 91 | 229 | 229 | 3/16 → 47/64 → 11/128 |
| Nemotron-3-Ultra | 48 | 31 | 59 | 29 | 15/16 → 42/64 → 73/128 |

The [pilot data](figures/plot_bundle.json) contain one run per model and size. `proj_new` counts new files, not mathematical progress. For `targeted_lcc`, two agents are linked if each read a direct or topic message from the other. The table reports the size of the largest connected group, excluding broadcasts.

**What did collaboration look like?** In one 128-agent DeepSeek-V4.1-Flash circle-packing run, agents opened four topic channels. R97 reported refining R61's candidate for 32 disks, and R75 reported checking the submitted configurations. The [saved coordinates](figures/plot_bundle.json) pass the numerical feasibility check with a sum of radii of 2.939573. This is one example of reuse, not a comparison with 64 agents.

![Figure 2: Agents divide work, reuse a candidate and check peer results](figures/fig2_sample_datapoint.png)

*Figure 2 ([PDF](figures/fig2_sample_datapoint.pdf)). Selected exchanges from one circle-packing run, condensed for display.*

**Why repeat runs?** Nemotron produced 59 → 29 new files at 64 → 128 agents in the pilot above, but 4 → 40 on the same task in a separate `v2-turbo` sweep. The direction differed across runs, so we do not infer a general scaling trend from either pair.

**Coverage.** The `v2-turbo` snapshot (`ai4collaboration/swarmorg-rollout`, `swarmorg/v2-analysis/`) contains 101 runs: 40 at `N = 1`, 40 at `N = 16`, 20 at `N = 64` and one at `N = 128`. At 64 agents, DeepSeek covered 2 tasks, Kimi and GLM 4 each, and Nemotron 10. Compare matched tasks, not averages over different task sets.

**TBD:** repeated comparisons across model generations, communication ablations and interactions between separate swarms.
