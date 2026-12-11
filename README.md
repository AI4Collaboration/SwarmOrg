# SwarmOrg (`v1.0.0`)

**Spontaneous Emergent Organization in Large Autonomous LLM Swarms (`N = 1 → 16 → 64 → 128`)**

SwarmOrg is a high-throughput benchmark, execution sandbox, and zero-trust analysis suite studying what happens when up to **128 identical, unassigned autonomous LLM agents** are placed together in one shared open-research laboratory — with **no assigned roles, no designated leader, no org chart, and no coordination script** — and tasked with making genuine mathematical and computational progress on ten open research problems.

![Figure 1: SwarmOrg Overview](figures/fig1_framework.png)
*Figure 1 ([PDF](figures/fig1_framework.pdf)): Overview of SwarmOrg — all ten open-ended research problems feed into an unassigned swarm of up to `N = 128` identical agents (`No roles or leader`), whose emergent structures are taxonomized under a single unified multi-agent organizational framework — Horling & Lesser (2004), `10.1017/S0269888905000317` — into four canonical paradigms: `Congregations` (Sec. 6), `Hierarchies` (Sec. 2), `Coalitions` (Sec. 4), and `Teams` (Sec. 5).*

---

## 1. Purpose & Research Questions (RQs)

Most multi-agent LLM systems hardcode rigid workflows (planner → coder → reviewer) and evaluate small teams (`N ≤ 8`) on closed-ended benchmarks. **SwarmOrg removes all top-down scaffolding** to measure whether autonomous LLM populations spontaneously self-organize when facing genuinely open, non-decomposed scientific problems — and whether adding more agents actually helps or triggers coordination collapse.

- **RQ1 — Spontaneous Organizational Structure**: When `N` identical, unassigned agents share a research workspace and open messaging tools, do they self-organize into structured divisions of labor (topic `#channels`, peer-audit loops, governance documents, functional directory trees), and which recurring topologies emerge across model families?
- **RQ2 — Population Scaling & Brooks's Law**: As population scales from `N = 1` (solo) through `N = 16, 64` to `N = 128` under fixed per-agent turn budgets (`40` turns/agent), does collective productivity and objective solution quality scale super-linearly, plateau, or collapse under communication overhead?
- **RQ3 — Genuine Multi-Agent Relay vs. `N×` Redundancy**: Do large swarms coordinate real multi-agent solution relays and orthogonal role niches (escaping redundant duplicate search), as verified by independent zero-trust mathematical checkers?
- **RQ4 — Causal Levers (Communication Topology & Context Budget)**: How do communication primitives (`native` full messaging vs. `no_broadcast` vs. `blackboard_only` vs. `N = 1` solo) and context window caps (`32k` vs. `64k` vs. `1M` full) causally shift emergent organizational structure and scientific output?

---

## 2. Full Paper Structure

| Section | Focus & Core Claims | Grounding Artifacts & Code |
| --- | --- | --- |
| **§1 Introduction & RQs** | Motivates unscripted large-`N` swarm organization on open research problems; introduces RQ1–RQ4 and the contrast between scalable federation and Brooks's Law collapse. | [Figure 1](figures/fig1_framework.pdf) |
| **§2 The SwarmOrg Environment** | Ten verified open research problems; zero-role neutral prompting; persistent in-container `execd` daemon with cross-UID `/project` co-authoring; native `MessageBus` (`send_message`, `read_messages`, `list_channels`). | `swarmorg/open_research.py`, `swarmorg/execd.py`, `swarmorg/sandbox.py`, `swarmorg/comms.py` |
| **§3 Experimental Settings & Zero-Trust Measurement** | Fixed `40`-turn / `1M`-context protocol across `N = 1, 16, 64, 128`; four open-weights frontier model families; causal communication & context ablations; structural graph metrics and independent mathematical verifiers. | `configs/env.*.json`, `swarmorg/matrix.py`, `swarmorg/analyze.py`, `swarmorg/score.py` |
| **§4 Case Study: Real `N = 128` Collective Discovery** | End-to-end anatomy of a live `N = 128` `DeepSeek-V4.1-Flash` cohort on `open-circle-packing`: 4 spontaneous `#channels`, `R61 → R97 → R75` verified relay refinement (`n = 32: Σrᵢ = 2.939573`), and unprompted KKT theory & Heilbronn niches. | [Figure 2](figures/fig2_sample_datapoint.pdf), `figures/plot_bundle.json` |
| **§5 Emergent Organizational Paradigms & Scaling Laws** | Maps emergent `N = 16 → 64 → 128` swarm behavior across all four model families onto Horling & Lesser (2004)'s unified paradigms — `Congregations`, `Hierarchies`, `Coalitions`, and `Teams` — plus multi-task scaling curves. | [Figure 1](figures/fig1_framework.pdf), `figures/plot_bundle.json` |
| **§6 Causal Ablations (Communication & Context)** | Isolates the causal role of public broadcast (`no_broadcast`), peer messaging (`blackboard_only` vs. `solo`), and context window limits (`32k` / `64k` / `1M`, revealing non-monotonic chatter overload). | `scripts/run-swarmorg --suite ablations`, `figures/plot_bundle.json` |
| **§7 Discussion & Open Questions** | Design implications for scaling autonomous scientific swarms: why channelization and peer verification prevent Brooks's Law, and when constraining communication outperforms unbounded context. | `swarmorg/analyze.py`, `swarmorg/score.py` |

---

## 3. Experimental Settings

All study parameters live declaratively in `configs/env.*.json` (`turbo`, `aurora`, `default`) and are never hardcoded in ad-hoc scripts.

### 3.1 Core Study Protocol

| Dimension | Setting |
| --- | --- |
| **Populations (`N`)** | Main scaling sweep: `N ∈ {16, 64, 128}`; clean single-agent baseline: `N = 1` (no messaging tools). Pilot scaling curves also include `N = 32`. |
| **Experiment Suites (`--suite`)** | `main` (10 tasks × `{16, 64, 128}` = 30 cohorts/model) · `solo` (10 tasks × `{1}` = 10/model) · `ablations` (`no_broadcast` + `blackboard_only` × 3 flagship tasks × `{64, 128}` = 12/model) · `all` (52 cohorts/model; 208 cohorts for the 4-model lineup). |
| **Fixed Per-Agent Budget** | `40` response turns/agent · full `1M` context window (`max_context_tokens = 0`; optional sliding-window ablation at `32k` / `64k`) · `32,768` max output tokens · `medium` reasoning effort · `3,600s` safety wall-clock ceiling. |
| **Open-Weights Model Lineup** | `DeepSeek-V4.1-Flash` (`deepseek/deepseek-v4.1-flash-1017`) · `Kimi-K3.1-Pro` (`moonshotai/kimi-k3.1-pro`) · `GLM-5.3-Flash` (`z-ai/glm-5.3-flash`) · `Nemotron-3-Ultra` (`nvidia/nemotron-3-ultra-550b-a55b`). Also runs out of the box with **any OpenAI-compatible API** (`--base-url`, `--model`). |
| **Shared Lab & Isolation** | Single Docker container per cohort (`swarmorg-sci:latest`: `gcc/g++`, `numpy`, `scipy`, `sympy`, `networkx`, `mpmath`, `matplotlib`, `pulp`, `z3`, `pysat`) driven by persistent `execd` (`0.4s` startup at `N = 128`). Private `/workspace` (`128 MB` tmpfs, per-agent mount namespace, `/proc` `hidepid=2`, per-command `2 GB` `RLIMIT_AS` & `128` `RLIMIT_NPROC`) + shared `/var/tmp/exports/project` (`1 GB` non-sticky `0o0777` tmpfs allowing true cross-UID peer co-authoring under Linux `fs.protected_regular=2`). |
| **Communication Fabric** | Host-side `O(1)` `MessageBus` (`swarmorg/comms.py`): `send_message(to, body, subject?)` supporting `'all'`, direct peer IDs (`Research02`, `R02`), and spontaneous self-named `'#channel'` topics; `read_messages(...)` with exact per-message read receipts and `24,000`-char pagination (`0%` truncation); `list_channels()` with live unread counts; passive unread badges on bash results. |
| **Measurement & Zero-Trust Scoring** | Structural analysis (`swarmorg/analyze.py`): participation, Freeman centralization, send/artifact Gini, reciprocal & targeted LCC (excluding all-hands broadcasts), `#channel` formation, cross-author directory collaboration, governance/audit/synthesis doc counts, and SHA-256 deduplication. Objective scientific scoring (`swarmorg/score.py`): independent exact verifiers run directly on archived `project.tar.gz` artifacts. |

### 3.2 Ten Open Research Problems (`swarmorg/open_research.py`)

| Task ID | Domain | Primary Reference | Zero-Trust Verifier (`swarmorg/score.py`) |
| --- | --- | --- | --- |
| `navier-stokes-3d-possible` | Mathematics | Fefferman (2000), Clay Millennium Problem (Formulation B) | Org, code & audit metrics |
| `open-euler-3d-blowup` | Applied Mathematics | Luo & Hou (2014), DOI `10.1073/pnas.1405238111` | Org, code & audit metrics |
| `open-erdos-straus` | Number Theory | Elsholtz & Tao (2013), arXiv `1107.1010` | Org, code & audit metrics |
| `open-collatz` | Number Theory | Lagarias (1985), DOI `10.1080/00029890.1985.11971528` | Org, code & audit metrics |
| `open-ramsey-r55` | Extremal Combinatorics | Angeltveit & McKay (2024), arXiv `2409.15709` | Exact $K_5$-free graph verifier |
| `open-cap-set` | Additive Combinatorics | Ellenberg & Gijswijt (2017), DOI `10.4007/annals.2017.185.1.8` | Exact $\mathbb{F}_3^n$ 3-AP-free verifier |
| `open-erdos-autocorrelation` | Extremal Analysis | Matolcsi & Vinuesa (`0907.1379`); White (`2201.05704`); Novikov et al. (`2506.13131`) | Exact discrete autoconvolution $C_1$ verifier |
| `open-circle-packing` | Discrete Geometry | Roth (1951), DOI `10.1112/jlms/s1-26.3.198`; Novikov et al. (`2506.13131`) | Exact $n=26,32$ disk & Heilbronn area verifier |
| `open-matmul-tensor-rank` | Algebraic Complexity | Strassen (1969); Bläser (2003); Fawzi et al. (2022); Novikov et al. (`2506.13131`) | Exact Brent-equation $\langle n,m,p\rangle$ verifier |
| `open-splay-optimality` | Algorithms | Sleator & Tarjan (1985), DOI `10.1145/3828.3835` | Org, code & audit metrics |

---

## 4. Key Empirical Findings & Figures

All numbers below are extracted directly from sealed cohort archives in Hugging Face bucket `ai4collaboration/swarmorg-rollout` (`swarmorg/v2-pilots`, `swarmorg/long-horizon-40t`, `swarmorg/v2-turbo`) and frozen in `figures/plot_bundle.json`.

### Finding 1 — Real `N = 128` Swarms Self-Divide, Relay-Refine, and Carve Orthogonal Niches

![Figure 2: Real N=128 Case Study](figures/fig2_sample_datapoint.png)
*Figure 2 ([PDF](figures/fig2_sample_datapoint.pdf)): Verbatim private CoT and peer-message trace from a single live `N = 128` `DeepSeek-V4.1-Flash` cohort on `open-circle-packing` (`40` turns, `0` errors) — (a) spontaneous division of labor and 4 self-created `#channels`; (b) CoT peer-method adoption (`R97` adopting `R125`'s LP polisher) and `R61 → R97` verified relay refinement (`n = 32: Σrᵢ = 2.939573`); (c) unprompted KKT rigidity certification (`R05`) and swarm-wide factor-of-2 bug audit (`R07`).*

- **Spontaneous division of labor**: Starting from 128 identical prompts, agents created 4 functional `#channels` within `0.3–8.3 min` (`#circle-packing` 60 msgs, `#verification` 36 msgs, `#packing` 15 msgs, `#heilbronn` 3 msgs; `202` total messages, `347` new `/project` files, `82` independent audit docs).
- **Verified multi-agent relay refinement**: `Research61` discovered a strong `n = 32` seed (`2.939493`); `Research97` took `Research61`'s configuration from `/project`, ran joint SLSQP refinement + exact `fractions.Fraction` feasibility certification (`+7.9×10⁻⁵ → 2.939573`); and `Research75` independently audited and certified the rational leaderboard (`project/r75/cp_n32_R75.json` & `cp_n26_R75.json`). Zero-trust verification confirms:
  - **`n = 32`**: $\sum r_i = \mathbf{2.9395727712}$ (exceeds AlphaEvolve's reported `2.93794`).
  - **`n = 26`**: $\sum r_i = \mathbf{2.6359830851}$ (exceeds AlphaEvolve's reported `2.63586`).
- **Unprompted niche carving & peer error correction**: `Research05` explicitly peeled off from the crowded solver pool (*"Distinct from ~100 SLSQP pipelines"*) to produce KKT self-stress rigidity certificates and global upper bounds; `Research51` and `Research07` opened the `#heilbronn` sub-problem lane (*"To avoid 128× redundancy"*), where `Research77` independently audited and caught a `2×` triangle-area bug in `Research119`'s Heilbronn calculations.

### Finding 2 — Four Divergent Emergent Organizational Paradigms at `N = 128`

Under **Horling & Lesser (2004)** (*A Survey of Multi-Agent Organizational Paradigms*, *The Knowledge Engineering Review*, 19(4):281–316, DOI `10.1017/S0269888905000317`), identical unassigned prompts across four frontier open-weights model families spontaneously converge to four distinct canonical multi-agent organizational paradigms — exhibiting the exact benefits and drawbacks predicted by Horling & Lesser (2004, Table 1):

Matched `navier-stokes-3d-possible` scaling trajectories (`40` turns/agent, `1M` full context, `figures/plot_bundle.json`):

| Model | Emergent Paradigm (Horling & Lesser, 2004) | `N = 16` Files / Code / Cent | `N = 64` Files / Code / Cent | `N = 128` Files / Code / Audits | `N = 128` Msgs (`#Chans`) | `N = 128` Cent / TargLCC | Observed Scaling (`64 → 128`) & Predicted Trade-Off |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **`DeepSeek-V4.1-Flash`** | **Congregations** *(Sec. 6)* | `113` / `44` / `0.362` | `220` / `91` / `0.330` | **`693`** / **`297`** / **`133`** | `356` (**`5`** `#ch`) | **`0.123`** ↓ / `32/128` | **`3.15×`** output jump; label-tagged `#channels` cut interaction search overhead |
| **`Kimi-K3.1-Pro`** | **Hierarchies** *(Sec. 2)* | `32` / `0` / `0.000` | `125` / `0` / `0.215` | `313` / **`1`** / `58` | **`926`** (`377` DM, `1` `#ch`) | **`0.504`** ↑ / `75/128` | Apex coordinator bottlenecks execution (`313` notes, `1` code file) |
| **`GLM-5.3-Flash`** | **Coalitions** *(Sec. 4)* | `43` / `7` / `0.295` | `229` / `35` / `0.431` | `229` / `46` / `53` | `349` (`0` `#ch`) | `0.495` / **`11/128` (9%)** | **`1.00×` flat plateau** (`229 = 229`); isolated local subsets fail to integrate globally |
| **`Nemotron-3-Ultra`** | **Teams** *(Sec. 5)* | `48` / `0` / `0.067` | `59` / `19` / `0.435` | **`29`** / `7` / `3` | `275` (`93.1%` `#ch`, **`1,286`** sync pairs) | `0.416` / `73/128` | **`0.49×` collapse** (`0.23` files/agent); tight global coupling triggers communication overload |

- **Objective quality drop under communication overload**: In the `v2-turbo` multi-task sweep on `open-circle-packing`, `Nemotron-3-Ultra`'s independently verified solution quality drops **`-12%`** when scaling from `N = 16` (`n = 26: 2.4835`, `n = 32: 2.7992`) to `N = 64` (`n = 26: 2.1927`, `n = 32: 2.4375`), directly echoing both Horling & Lesser (2004, Sec. 5.1) and Brooks's Law (Brooks, 1975).

#### Unified Theoretical Grounding

All four emergent structures in Figure 1 and Section 5 are grounded in a **single unified multi-agent organizational theory** — **Horling, B., & Lesser, V. (2004)**, *A Survey of Multi-Agent Organizational Paradigms*, *The Knowledge Engineering Review*, 19(4), 281–316 (`10.1017/S0269888905000317`):

- **Congregations (Sec. 6, Fig. 5)**: Long-lived, label-tagged specialty groups with overlapping membership (analogous to academic departments; Brooks & Durfee, 2003) that cut interaction search complexity and raise utility per cycle.
- **Hierarchies (Sec. 2, Fig. 1)**: Tree/apex structures where data flows upward and direction flows downward — effective for decomposition, yet *"prone to bottlenecks or delays"* at the apex.
- **Coalitions (Sec. 4, Fig. 3)**: Dynamic, short-lived local subsets without cross-coalition coordination — *"difficult to generate optimal coalition structures when there is limited time or a large population."*
- **Teams (Sec. 5, Fig. 4)**: Flat cooperative pools with arbitrary peer-to-peer interactions — *"the drawback to this tighter coupling is increased communication."*
- **Emergent generative paradigm & social pathologies (Sec. 12.4–12.5)**: Horling & Lesser explicitly contrast *scripted* and *controlled* designs against *emergent* self-directed organization, and define *social pathologies* when adaptation fails at scale.

### Finding 3 — Non-Monotonic Context Window Effects (`32k` vs. `64k` vs. `1M`, `N = 32`)

Controlled sliding-window context ablations at `N = 32` (`navier-stokes-3d-possible`, `figures/plot_bundle.json`) reveal that longer context does not monotonically improve swarm productivity:

| Model | Context Cap | `/project` Files | Code Files | Audits | Total Msgs (`#Chans`) | Centralization |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `GLM-5.3-Flash` | `32k` | `78` | `13` | `12` | `189` (`1`) | `0.456` |
| `GLM-5.3-Flash` | `64k` | `186` | `55` | `34` | `335` (`4`) | `0.467` |
| `GLM-5.3-Flash` | `1M` (Full) | `181` | **`70`** | **`57`** | `184` (`1`) | `0.456` |
| `Nemotron-3-Ultra` | `32k` | **`225`** | `39` | **`52`** | `168` (`2`) | `0.271` |
| `Nemotron-3-Ultra` | `64k` | `218` | **`47`** | `19` | `372` (`3`) | `0.368` |
| `Nemotron-3-Ultra` | `1M` (Full) | `126` | `21` | `4` | `206` (`3`) | `0.226` |

While `GLM-5.3-Flash` loses `57%` of output when compressed to `32k`, `Nemotron-3-Ultra` produces **`1.79×` more files and `13×` more audits** at `32k` than at `1M` — indicating that unbounded retention of noisy peer chatter can actively amplify bureaucratic paralysis.

### Finding 4 — Multi-Task Cross-Scale Summary (`101` Sealed `v2-turbo` Cohorts)

Aggregated across the 10-problem `v2-turbo` archive (`ai4collaboration/swarmorg-rollout/swarmorg/v2-analysis/`, `N = 1` solo baselines + `N = 16, 64, 128` swarms):

| Model | `N = 1` Solo (10 tasks) Mean Files / Code | `N = 16` (10 tasks) Mean Files / Code / Msgs | `N = 64` Mean Files / Code / Msgs | Highlight Verified Objective Artifacts (`swarmorg/score.py`) |
| --- | --- | --- | --- | --- |
| `DeepSeek-V4.1-Flash` | `5.5` / `1.7` | **`98.4`** / **`41.6`** / `38.0` | `287.5` / `143.0` / `168.0` *(2 tasks)* | `open-erdos-autocorrelation` verified $C_1 \le 1.5189$ (`m=160`); `N=128` circle packing records |
| `GLM-5.3-Flash` | `4.0` / `2.5` | `60.4` / `25.2` / `31.8` | `342.2` / `143.2` / `198.2` *(4 tasks)* | Strong `N = 16 → 64` surge (`5.7×` mean files), flat beyond `N = 64` |
| `Kimi-K3.1-Pro` | **`10.2`** / **`2.7`** | `88.5` / `23.7` / `99.2` | `365.2` / `107.8` / `481.2` *(4 tasks)* | `open-cap-set` exact `c₅ = 45`; `open-erdos-autocorrelation` verified $C_1 \le 1.5125$ (`m=800`); `open-circle-packing` `n=26: 2.6061`, `n=32: 2.9075` |
| `Nemotron-3-Ultra` | `6.7` / `1.0` | `32.0` / `8.3` / `32.3` | `62.8` / `6.9` / `92.7` *(10 tasks)* | `open-cap-set` exact `c₅ = 45`; `open-circle-packing` drops `-12%` from `N=16` to `N=64` |

---

## 5. Quickstart (Any OpenAI-Compatible API)

Requires Linux with **Python 3.12+**, **Docker Engine**, and optionally **`pigz`** (multi-core archive compression; falls back to `gzip`).

### 5.1 Setup

```sh
git clone --depth 1 https://github.com/AI4Collaboration/SwarmOrg.git
cd SwarmOrg

# Install SwarmOrg (HTTP/2 async gateway + optional Hugging Face bucket sync)
pip install -e ".[hf]"

# Build the scientific execution container
docker build -t swarmorg-sci:latest .
```

### 5.2 Run Against Any OpenAI-Compatible Endpoint

Point `OPENAI_BASE_URL`, `OPENAI_API_KEY` (omit for local `http://localhost` / `http://127.0.0.1` servers), and `OPENAI_MODEL` at any OpenAI-compatible provider (OpenRouter, OpenAI, vLLM, SGLang, LiteLLM, Together, Fireworks, DeepSeek API, Ollama):

```sh
export OPENAI_BASE_URL="https://your-provider.example/v1"
export OPENAI_API_KEY="sk-..."                  # optional for localhost vLLM / SGLang / Ollama
export OPENAI_MODEL="Qwen/Qwen3-235B-A22B"      # any served model ID (comma-separated for multiple)

# 1. Dry-run preview (zero API calls): inspect the exact cohort plan
python3.12 scripts/run-swarmorg --env turbo --suite all --out ../swarmorg-runs

# 2. Execute ALL 52 cohorts for your model (solo [10] + main [30] + ablations [12]) + automatic zero-trust scoring
python3.12 scripts/run-swarmorg --env turbo --suite all --out ../swarmorg-runs --execute
```

#### Common Single-Command Recipes

```sh
# Local vLLM / SGLang server (no API key needed, non-reasoning model)
python3.12 scripts/run-swarmorg --env turbo \
  --base-url http://127.0.0.1:8000/v1 \
  --model meta-llama/Llama-3.3-70B-Instruct \
  --thinking-level none \
  --suite main --out ../swarmorg-local --execute

# Run multiple arbitrary models in parallel with an optional hard spend cap
python3.12 scripts/run-swarmorg --env turbo \
  --base-url https://api.your-gateway.example/v1 \
  --model deepseek/deepseek-v4.1-flash-1017 qwen/qwen3-235b-a22b \
  --suite all --max-run-cost-usd 50 --out ../swarmorg-multi --execute

# Run the built-in 4-model OpenRouter OSS lineup (208 cohorts for --suite all; 120 for --suite main)
export OPENROUTER_API_KEY="sk-or-..."
python3.12 scripts/run-swarmorg --env turbo --suite all --out ../swarmorg-oss --execute

# Remap the built-in 4 aliases to custom served IDs on your own proxy
python3.12 scripts/run-swarmorg --env turbo \
  --base-url https://my-litellm.internal/v1 \
  --model-map model-map.json \
  --suite main --out ../swarmorg-mapped --execute
```

### 5.3 Declarative Profiles & 4-Layer Resilience

| Profile (`--env`) | Harness | Concurrency (`host / model / cohorts`) | Use Case |
| --- | --- | --- | --- |
| **`turbo`** *(default)* | Pure async HTTP/2 `chat-completions` (parallel multi-tool calls, lossless `transcripts/*.json.gz`) | `512 / 128 / 10` | **~10× throughput** on cloud VMs & multi-core hosts (~130 MB RAM at `N = 128`) |
| **`aurora`** | Inherits `turbo` + `hash_workers: 32`, `pids_per_agent: 128`, `$TMPDIR` NVMe scratch | `512 / 128 / 10` | High-core HPC Docker nodes (64+ cores) |
| **`default`** | Sharded Node.js `pi-sdk` pool (4 shards × 32 slots; requires `npm ci --prefix pi`) | `256 / 128 / 10` | Matched `pi-sdk` harness baseline |

Built-in resilience guarantees:
1. **OpenAI-Compatible Auto-Adaptation (`swarmorg/gateway.py`)**: Automatically adapts on HTTP 400 quirks (strips unsupported `reasoning` / `reasoning_effort` or swaps `max_tokens → max_completion_tokens`) and caches per-endpoint capabilities.
2. **Request-Level Auto-Retry (`max_retries = 20`)**: Exponential jitter backoff on `408 / 409 / 425 / 429 / 5xx / 520–530`, `Retry-After` headers, predictive rolling TPM pacing (`X-Ratelimit-Remaining-Tokens`), and fail-fast stops on `401 / 402 / 403` or `--max-run-cost-usd`.
3. **Actor-Level Auto-Recovery (`max_actor_recoveries = 3`)**: Recovers transient per-agent runtime exceptions in place without dropping history.
4. **Cohort-Level Lossless Resume (`max_attempts = 5`)**: Skips already-archived cohorts in `<1 ms` and writes retries to fresh numbered attempt folders (`-attempt-02`, `-attempt-03`, ...) without overwriting prior partial records.

---

## 6. Analysis, Reproducing Figures & Testing

```sh
# Analyze any output directory or single .tar.gz archive (<1s/cohort) with zero-trust scoring
python3.12 -m swarmorg.analyze ../swarmorg-runs --score --json-out summary.json

# Re-render paper figures (exact 6.75 in vector PDF + 3x retina PNG) from figures/plot_bundle.json
python3.12 scripts/make-paper-figures.py

# Optional: idempotently upload sealed archives (.tar.gz + .archive.json) to a Hugging Face bucket
export HF_TOKEN="hf_..."
python3.12 scripts/sync-hf ../swarmorg-runs --bucket your-org/swarmorg-rollout --prefix swarmorg/v1

# Run full offline + Docker N=128 hardening & E2E fault-injection test suite (~10s)
python3.12 scripts/check-ci
```

---

## 7. Repository Layout

```text
SwarmOrg/
├── configs/                  # Declarative environment profiles (env.default.json, env.turbo.json, env.aurora.json)
├── inputs/inputs.json        # Frozen SHA-256 catalog of all 10 open research prompts & starter artifacts
├── figures/                  # Publication figures (fig1–2 .{png,pdf}), sprite assets, and frozen plot_bundle.json
├── swarmorg/
│   ├── open_research.py      # Ten open research problems + neutral zero-role prompt builder (N=1..128 & ablations)
│   ├── comms.py              # Host-side O(1) MessageBus (broadcast, DM, #channels, exact read receipts)
│   ├── execd.py              # Persistent in-container multi-UID daemon (hidepid=2, RLIMITs, cross-UID /project)
│   ├── sandbox.py            # Host-side Docker controller & O(1)-RAM pigz streaming artifact exporter
│   ├── gateway.py            # Async HTTP/2 OpenAI-compatible gateway with auto-adaptation & TPM pacing
│   ├── runner.py             # Cohort orchestrator (chat-completions & pi-sdk harnesses, lossless trace logging)
│   ├── matrix.py             # Multi-model scheduler, lossless attempt resume, and parallel pigz archiving
│   ├── analyze.py            # Sub-second structural, graph, governance & collaboration analyzer
│   ├── score.py              # Zero-trust mathematical verifiers (circle packing, Heilbronn, C1, cap set, Ramsey, matmul)
│   ├── config.py             # Profile loader, OpenAI env/model overrides, and host-aware memory scaling
│   ├── pi_pool.py            # Optional sharded Node.js pi-sdk bridge (for --env default)
│   └── mail_tool.py          # Legacy file-backed mail.py tool (for --comms-mode legacy_mail ablations)
├── scripts/
│   ├── run-swarmorg          # Single-command CLI for main / solo / ablations / all sweeps
│   ├── make-paper-figures.py # Generates exact 6.75 in vector PDF + 3x PNG paper figures
│   ├── export-inputs         # Exports or checks inputs/inputs.json catalog consistency
│   ├── sync-hf               # Idempotent Hugging Face bucket archive uploader
│   └── check-ci              # Runs catalog integrity + full offline & Docker N=128 test suite
├── pi/                       # Optional Node.js pi-sdk shard runner (used only by --env default)
├── tests/test_swarmorg.py    # 11-test unit + Docker N=128 hardening + E2E fault-injection test suite
├── Dockerfile                # Scientific execution image (swarmorg-sci:latest)
└── pyproject.toml            # Python package metadata (swarmorg v1.0.0)
```
