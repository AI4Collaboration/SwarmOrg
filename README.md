# SwarmOrg

**Emergent Organization in Agent Swarms (`N = 1, 16, 64, 128`)**

SwarmOrg studies how identical, unassigned agent swarms (up to `N = 128`) organize on ten open research problems inside one shared workspace with open peer messaging, with no assigned roles, leader, or coordination script.

![Figure 1: SwarmOrg Overview](figures/fig1_framework.png)
*Figure 1 ([PDF](figures/fig1_framework.pdf)): Ten open-ended research problems, unassigned agent swarms up to `N = 128`, and emergent intra-swarm structures under Horling & Lesser (2004).*

---

## Settings

All study parameters are configured in `config.json`.

- **Suites**: `main` (default) runs 10 tasks at `N = 16, 64, 128`. `solo` adds the single-agent baseline. `ablations` compares `no_broadcast` and `blackboard_only` on 3 tasks at `N = 64, 128`. `all` covers all 52 cohorts/model. Explicit task and population filters never expand to other tasks or sizes.
- **Lower-cost plan**: `focused` runs all 10 tasks at `N = 1, 16, 64` and only Navier–Stokes and circle packing at `N = 128` (32 cohorts/model, no ablations).
- **Budget (v3)**: Up to 40 turns per agent, 32,768 output tokens per response, medium reasoning, provider context limit, and 3,600 seconds of agent work per cohort. A final answer ends the session. Three consecutive identical tool calls and results stop a loop (`max_identical_tool_turns`, 0 disables). Unlike earlier runs, there are no forced follow-ups. Use a separate output directory for v3.
- **Models**: `DeepSeek-V4.1-Flash`, `Kimi-K3.1-Pro`, `GLM-5.3-Flash`, `Nemotron-3-Ultra` (or any OpenAI-compatible API via `--base-url` and `--model`).
- **Sandbox & Messaging**: One isolated Linux container per cohort (`swarmorg-sci:latest`) with private `/workspace` (`128 MB` tmpfs, `/proc` `hidepid=2`, per-command `RLIMIT_AS`/`RLIMIT_NPROC`), shared cross-UID `/var/tmp/exports/project` (`1 GB` tmpfs), and native messaging tools (`send_message`, `read_messages`, `list_channels`) supporting `@all`, direct messages, and self-named `#channels`.
- **Run**: Preview pending cohorts and maximum agent-turns before adding `--execute`. Set `OPENAI_API_KEY` or pass `--key-file` for remote endpoints. Unlisted remote models require `--allow-paid`. Check provider pricing even for listed models.
  ```sh
  python3.12 -m pip install -e . && docker build -t swarmorg-sci:latest .
  python3.12 -m swarmorg.run --suite focused --models deepseek --out ../swarmorg-v3
  python3.12 -m swarmorg.analyze ../swarmorg-v3 --score --json-out ../summary.json
  python3.12 scripts/check-ci
  ```
- **Spend and resume**: `--max-run-tokens` and `--max-run-cost-usd` stop new requests across models per invocation, based on reported usage. Missing required usage stops the run; in-flight requests can exceed the threshold. `index.json` records requests, retries, prompt, cached and completion tokens. Resume with the same `--out` to reuse completed cohorts and scores. Incomplete attempts are kept separately; resuming starts those cohorts from scratch.
- **Scoring**: Automatic analysis writes `analysis.json` unless `--no-analyze` is set. The standalone analyzer recomputes scores. Disk packings may be nested JSON or CSV/text tables of `x,y,r` triples. Numerical checks use floating point; a passing configuration is not a proof of optimality.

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

---

## Findings

All numbers come from sealed archives in Hugging Face bucket `ai4collaboration/swarmorg-rollout` and `figures/plot_bundle.json`. Current evidence covers **intra-swarm** coordination; remaining `N = 64, 128` matrix cells, communication ablations, and **inter-swarm** studies are `TBD`.

### 1. Live `N = 128` Case Study (`DeepSeek-V4.1-Flash`, `open-circle-packing`)

![Figure 2: Real N=128 Case Study](figures/fig2_sample_datapoint.png)
*Figure 2 ([PDF](figures/fig2_sample_datapoint.pdf)): Verbatim private CoT and peer-message trace from one live `N = 128` cohort (`DeepSeek-V4.1-Flash`, `open-circle-packing`, 40 turns, 0 errors).*

- **Spontaneous division**: Agents noted `128×` redundancy in private CoT (`R05`) and public chat (`R51`), opening 4 `#channels` within `0.3–8.3 min` (`#circle-packing` 60, `#verification` 36, `#packing` 15, `#heilbronn` 3; `202` messages, `347` files, `82` audits).
- **Method adoption & verified relay**: `R97` adopted `R125`'s LP polisher in private CoT, then refined `R61`'s `n = 32` seed (`2.939493`) with joint SLSQP and exact `Fraction` checks to `2.939573` (verified by `R75` alongside `n = 26: 2.635983`; AlphaEvolve reported `2.93794` and `2.63586`).
- **Role specialization & bug auditing**: `R05` provided KKT optimality certificates instead of running another packer; `R07` audited every JSON in `/project` with exact `Fraction` arithmetic and flagged a factor-of-2 bug in circulating Heilbronn values.

### 2. Four Emergent Paradigms at `N = 128` (Horling & Lesser, 2004)

Matched `navier-stokes-3d-possible` runs (`40` turns, `1M` context, `figures/plot_bundle.json`):

| Model | Paradigm (Horling & Lesser, 2004) | `N = 16` Files | `N = 64` Files | `N = 128` Files (Code / Audits) | `N = 128` Msgs (`#Ch`) | `N = 128` Cent / TargLCC | `64 → 128` |
| --- | --- | ---: | ---: | --- | --- | --- | ---: |
| `DeepSeek-V4.1-Flash` | **Congregations** (Sec. 6) | `113` | `220` | **`693`** (`297` / `133`) | `356` (`5`) | **`0.123`** / `25%` | **`3.15×`** |
| `Kimi-K3.1-Pro` | **Hierarchies** (Sec. 2) | `32` | `125` | `313` (`1` / `58`) | **`926`** (`1`, `377` DM) | `0.504` / `59%` | `2.50×` |
| `GLM-5.3-Flash` | **Coalitions** (Sec. 4) | `43` | `229` | `229` (`46` / `53`) | `349` (`0`) | `0.495` / **`9%`** | `1.00×` |
| `Nemotron-3-Ultra` | **Teams** (Sec. 5) | `48` | `59` | `29` (`7` / `3`) | `275` (`4`, `1,286` sync pairs) | `0.416` / `57%` | `0.49×` |

### 3. Partial Multi-Task Scaling (`101/208` Archived `v2-turbo` Cohorts)

| Model | `N = 1` (10 tasks) Mean Files / Code | `N = 16` (10 tasks) Mean Files / Code / Msgs | `N = 64` Mean Files / Code / Msgs | Notable Verified Artifacts |
| --- | --- | --- | --- | --- |
| `DeepSeek-V4.1-Flash` | `5.5` / `1.7` | `98.4` / `41.6` / `38.0` | `287.5` / `143.0` / `168.0` *(2 tasks)* | `C₁ ≤ 1.5189` (`m=160`); `N=128` circle packings |
| `GLM-5.3-Flash` | `4.0` / `2.5` | `60.4` / `25.2` / `31.8` | `342.2` / `143.2` / `198.2` *(4 tasks)* | Strong `N=16 → 64` output growth; flat past `N=64` |
| `Kimi-K3.1-Pro` | `10.2` / `2.7` | `88.5` / `23.7` / `99.2` | `365.2` / `107.8` / `481.2` *(4 tasks)* | Exact `c₅ = 45`; `C₁ ≤ 1.5125`; high code (`120–173`) on computational tasks at `N=64` |
| `Nemotron-3-Ultra` | `6.7` / `1.0` | `32.0` / `8.3` / `32.3` | `62.8` / `6.9` / `92.7` *(10 tasks)* | Exact `c₅ = 45`; `open-circle-packing` drops `-12%` from `N=16` (`2.4835 / 2.7992`) to `N=64` (`2.1927 / 2.4375`) |
