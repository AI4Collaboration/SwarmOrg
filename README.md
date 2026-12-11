# SwarmOrg

**Emergent Organization in Agent Swarms (`N = 1, 16, 64, 128`)**

SwarmOrg is a benchmark and verification suite studying what happens when up to **128 identical, unassigned agents** work together on open research problems inside one shared workspace with open peer messaging, with no assigned roles, no leader, and no coordination script.

![Figure 1: SwarmOrg Overview](figures/fig1_framework.png)
*Figure 1 ([PDF](figures/fig1_framework.pdf)): Overview of SwarmOrg. Ten open-ended research problems feed into an unassigned agent swarm (up to `N = 128`), whose emergent intra-swarm structures are organized under the multi-agent paradigm taxonomy of Horling & Lesser (2004): `Congregations`, `Hierarchies`, `Coalitions`, and `Teams`.*

---

## 1. Research Questions

Large agent swarms are already being deployed on open mathematical problems (for example, OpenAI's September 2026 groups of ~100 to ~10,000 agents on the 3D Euler and Navier–Stokes problems), yet we have little open empirical evidence on how unscripted swarms organize internally. SwarmOrg centers on two research questions:

- **RQ1 (Emergent Organization)**: When identical, unassigned agents share a workspace and open messaging on an open research problem, what organizational structures emerge within a swarm?
- **RQ2 (Scaling Behavior)**: How do organizational structure, artifact output, and verified solution quality change as swarm size scales from `N = 1` to `N = 128`?

---

## 2. Paper Outline

| Section | Focus | Code & Artifacts |
| --- | --- | --- |
| **§1 Introduction** | Motivates agent swarms on open scientific problems from real deployments (OpenAI, 2026); states RQ1–RQ2 and separates intra-swarm evidence from planned inter-swarm studies (`TBD`). | [Figure 1](figures/fig1_framework.pdf) |
| **§2 Related Work** | Multi-agent organizational paradigms (Horling & Lesser, 2004; Brooks & Durfee, 2003; Freeman, 1978), scaling overhead (Brooks, 1975), and autonomous research swarms (Novikov et al., 2025; OpenAI, 2026; Paglieri et al., 2026). | — |
| **§3 Environment & Protocol** | Ten open research problems, isolated single-container sandbox (`sandbox.py`), native peer messaging (`comms.py`), fixed `40`-turn / `1M`-context budget, and independent mathematical verifiers (`analyze.py`). | `config.json`, `swarmorg/` |
| **§4 Intra-Swarm Organization & Scaling** | Real `N = 128` case study (`DeepSeek-V4.1-Flash` on `open-circle-packing`), four observed paradigms at `N = 128` under Horling & Lesser (2004), and partial `v2-turbo` multi-task scaling (`101/208` archived; full matrix `TBD`). | [Figure 2](figures/fig2_sample_datapoint.pdf), `figures/plot_bundle.json` |
| **§5 Communication-Topology Ablations** | Compares full messaging against `no_broadcast` and `blackboard_only` across 3 flagship tasks at `N ∈ {64, 128}` (`TBD`). | `python3.12 -m swarmorg.run --suite ablations` |
| **§6 Interactions Between Swarms** | Explicitly distinguishes intra-swarm evidence from planned inter-swarm studies (cross-pollination, cross-swarm verification, heterogeneous meta-swarms; `TBD`). | — |

---

## 3. Experimental Settings

All settings live in `config.json`:

- **Populations & Suites**: Main sweep `N ∈ {16, 64, 128}` across 10 tasks (`--suite main`), single-agent baseline `N = 1` (`--suite solo`), communication ablations `no_broadcast` + `blackboard_only` on 3 flagship tasks (`--suite ablations`), or all 52 cohorts/model (`--suite all`).
- **Fixed Budget**: `40` turns/agent, `1M` context (`32,768` max output tokens, `medium` reasoning, `3,600s` wall-clock ceiling).
- **Models**: Four open-weights models (`DeepSeek-V4.1-Flash`, `Kimi-K3.1-Pro`, `GLM-5.3-Flash`, `Nemotron-3-Ultra`), plus any OpenAI-compatible endpoint via `--base-url` and `--model`.
- **Sandbox & Messaging**: One isolated Linux container per cohort (`swarmorg-sci:latest`) with private `/workspace` (`128 MB` tmpfs, `/proc` `hidepid=2`, per-command `RLIMIT_AS`/`RLIMIT_NPROC`), cross-UID co-authorable `/var/tmp/exports/project` (`1 GB` non-sticky tmpfs), and native messaging tools (`send_message`, `read_messages`, `list_channels`) supporting `@all`, direct messages, and self-named `#channels`.

### Ten Open Research Problems (`swarmorg/tasks.py`)

| Task ID | Domain | Primary Reference | Exact Verifier (`swarmorg/analyze.py`) |
| --- | --- | --- | --- |
| `navier-stokes-3d-possible` | Mathematics | Fefferman (2000) | Org, code & audit metrics |
| `open-euler-3d-blowup` | Applied Mathematics | Luo & Hou (2014), `10.1073/pnas.1405238111` | Org, code & audit metrics |
| `open-erdos-straus` | Number Theory | Elsholtz & Tao (2011), `arXiv:1107.1010` | Org, code & audit metrics |
| `open-collatz` | Number Theory | Lagarias (1985), `10.1080/00029890.1985.11971528` | Org, code & audit metrics |
| `open-ramsey-r55` | Extremal Combinatorics | Angeltveit & McKay (2024), `arXiv:2409.15709` | Exact $K_5$-free graph checker |
| `open-cap-set` | Additive Combinatorics | Ellenberg & Gijswijt (2017), `10.4007/annals.2017.185.1.8` | Exact $\mathbb{F}_3^n$ 3-AP-free checker |
| `open-erdos-autocorrelation` | Extremal Analysis | Matolcsi & Vinuesa (`0907.1379`); White (`2201.05704`); Novikov et al. (`2506.13131`) | Exact discrete autoconvolution $C_1$ |
| `open-circle-packing` | Discrete Geometry | Roth (1951), `10.1112/jlms/s1-26.3.198`; Novikov et al. (`2506.13131`) | Exact $n=26,32$ disk & Heilbronn area |
| `open-matmul-tensor-rank` | Algebraic Complexity | Strassen (1969); Bläser (2003); Fawzi et al. (2022); Novikov et al. (`2506.13131`) | Exact Brent-equation $\langle n,m,p\rangle$ rank |
| `open-splay-optimality` | Algorithms | Sleator & Tarjan (1985), `10.1145/3828.3835` | Org, code & audit metrics |

---

## 4. Key Findings & Figures

All numbers come from sealed cohort archives in Hugging Face bucket `ai4collaboration/swarmorg-rollout` and `figures/plot_bundle.json`. All current evidence covers **intra-swarm** coordination; **inter-swarm** experiments and communication ablations remain `TBD`.

### Finding 1: Live `N = 128` Case Study (`DeepSeek-V4.1-Flash`, `open-circle-packing`)

![Figure 2: Real N=128 Case Study](figures/fig2_sample_datapoint.png)
*Figure 2 ([PDF](figures/fig2_sample_datapoint.pdf)): Verbatim private CoT and peer-message trace from one live `N = 128` cohort (`DeepSeek-V4.1-Flash`, `open-circle-packing`, 40 turns, 0 errors).*

- **Spontaneous channel split**: Agents noted `128×` redundancy in private CoT (`R05`) and public chat (`R51`), opening 4 `#channels` within `0.3–8.3 min` (`#circle-packing` 60, `#verification` 36, `#packing` 15, `#heilbronn` 3; `202` messages, `347` files, `82` audits).
- **Method adoption & verified relay**: `R97` adopted `R125`'s LP polisher inside private CoT, then refined `R61`'s `n = 32` seed (`2.939493`) with joint SLSQP and exact `Fraction` checks to `2.939573` (verified by `R75` alongside `n = 26: 2.635983`; AlphaEvolve reported `2.93794` and `2.63586`).
- **Role specialization & bug auditing**: `R05` provided KKT optimality certificates instead of running another packer, while `R07` (at `8.3 min`, followed by `R77`) audited every JSON in `/project` with exact `Fraction` arithmetic and flagged a factor-of-2 bug in circulating Heilbronn values.

### Finding 2: Four Emergent Paradigms at `N = 128` (Horling & Lesser, 2004)

Matched `navier-stokes-3d-possible` runs (`40` turns, `1M` context, `figures/plot_bundle.json`) exhibit interaction patterns consistent with four paradigms from Horling & Lesser (2004, `10.1017/S0269888905000317`):

| Model | Paradigm (Horling & Lesser, 2004) | `N = 16` Files | `N = 64` Files | `N = 128` Files (Code / Audits) | `N = 128` Msgs (`#Ch`) | `N = 128` Cent / TargLCC | `64 → 128` |
| --- | --- | ---: | ---: | --- | --- | --- | ---: |
| `DeepSeek-V4.1-Flash` | **Congregations** (Sec. 6) | `113` | `220` | **`693`** (`297` / `133`) | `356` (`5`) | **`0.123`** / `25%` | **`3.15×`** |
| `Kimi-K3.1-Pro` | **Hierarchies** (Sec. 2) | `32` | `125` | `313` (`1` / `58`) | **`926`** (`1`, `377` DM) | `0.504` / `59%` | `2.50×` |
| `GLM-5.3-Flash` | **Coalitions** (Sec. 4) | `43` | `229` | `229` (`46` / `53`) | `349` (`0`) | `0.495` / **`9%`** | `1.00×` |
| `Nemotron-3-Ultra` | **Teams** (Sec. 5) | `48` | `59` | `29` (`7` / `3`) | `275` (`4`, `1,286` sync pairs) | `0.416` / `57%` | `0.49×` |

### Finding 3: Partial Multi-Task Scaling (`101/208` Archived `v2-turbo` Cohorts)

| Model | `N = 1` (10 tasks) Mean Files / Code | `N = 16` (10 tasks) Mean Files / Code / Msgs | `N = 64` Mean Files / Code / Msgs | Notable Verified Artifacts |
| --- | --- | --- | --- | --- |
| `DeepSeek-V4.1-Flash` | `5.5` / `1.7` | `98.4` / `41.6` / `38.0` | `287.5` / `143.0` / `168.0` *(2 tasks)* | `C₁ ≤ 1.5189` (`m=160`); `N=128` circle packings |
| `GLM-5.3-Flash` | `4.0` / `2.5` | `60.4` / `25.2` / `31.8` | `342.2` / `143.2` / `198.2` *(4 tasks)* | Strong `N=16 → 64` output growth; flat past `N=64` |
| `Kimi-K3.1-Pro` | `10.2` / `2.7` | `88.5` / `23.7` / `99.2` | `365.2` / `107.8` / `481.2` *(4 tasks)* | Exact `c₅ = 45`; `C₁ ≤ 1.5125`; high code (`120–173`) on computational tasks at `N=64` |
| `Nemotron-3-Ultra` | `6.7` / `1.0` | `32.0` / `8.3` / `32.3` | `62.8` / `6.9` / `92.7` *(10 tasks)* | Exact `c₅ = 45`; `open-circle-packing` drops `-12%` from `N=16` (`2.4835 / 2.7992`) to `N=64` (`2.1927 / 2.4375`) |

---

## 5. Quickstart

Requires Linux with Python 3.12+ and Docker Engine (`pigz` optional).

```sh
git clone --depth 1 https://github.com/AI4Collaboration/SwarmOrg.git
cd SwarmOrg
pip install -e ".[hf]"
docker build -t swarmorg-sci:latest .

# Run against any OpenAI-compatible endpoint (omit OPENAI_API_KEY for localhost vLLM/SGLang/Ollama)
export OPENAI_BASE_URL="https://your-provider.example/v1"
export OPENAI_API_KEY="sk-..."
export OPENAI_MODEL="Qwen/Qwen3-235B-A22B"

# Preview plan (zero API calls), then execute
python3.12 -m swarmorg.run --suite all --out ../swarmorg-runs
python3.12 -m swarmorg.run --suite all --out ../swarmorg-runs --execute

# Analyze archives with exact mathematical verifiers
python3.12 -m swarmorg.analyze ../swarmorg-runs --score --json-out summary.json

# Regenerate figures or run the unit + Docker N=128 test suite
python3.12 scripts/make-figures.py
python3.12 scripts/check-ci
```

---

## 6. Repository Layout

```text
SwarmOrg/
├── config.json               # Declarative models, populations, budgets, and sandbox limits
├── Dockerfile                # Scientific container image (swarmorg-sci:latest)
├── pyproject.toml            # Package metadata & CLI entry points
├── figures/                  # fig1–2.{png,pdf}, agent sprites, and plot_bundle.json
├── swarmorg/
│   ├── tasks.py              # Ten open research problems and neutral prompt builder
│   ├── comms.py              # Host-side O(1) MessageBus (@all, DM, #channels)
│   ├── sandbox.py            # Single-container Docker sandbox and embedded execd daemon
│   ├── client.py             # Async HTTP/2 OpenAI-compatible client (400 auto-adapt, retries, TPM pacing)
│   ├── run.py                # Cohort runner, matrix scheduler, lossless resume, archiving, and CLI
│   └── analyze.py            # Sub-second org analyzer and 5 exact mathematical verifiers
├── scripts/
│   ├── make-figures.py       # Renders full-bleed vector PDF & 3x PNG figures
│   ├── sync-hf.py            # Optional idempotent Hugging Face bucket sync
│   └── check-ci              # Runs unit + Docker N=128 test suite
└── tests/test_swarmorg.py    # Unit, N=128 Docker isolation, and E2E fault-injection tests
```
