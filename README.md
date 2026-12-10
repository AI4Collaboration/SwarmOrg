# SwarmOrg (`v1.0.0`)

High-throughput benchmark and zero-trust analysis suite for **spontaneous emergent organization** in large autonomous multi-agent LLM swarms (`N = 1, 16, 64, 128`; `40` turns/agent; full `1M` context) tackling ten open research problems.

**Works out of the box with any OpenAI-compatible Chat Completions API** — OpenRouter, OpenAI, vLLM, SGLang, LiteLLM, Together, Fireworks, DeepSeek API, or local Ollama/llama.cpp. Provide one `--base-url` (or `OPENAI_BASE_URL`), one optional API key (`OPENAI_API_KEY`; unnecessary for local `localhost` servers), and one `--model` (or `OPENAI_MODEL`), and a single command runs the entire study with maxed concurrency, 4-layer auto-retry, lossless archiving, and zero-trust scientific verification.

---

## 3-Minute Quickstart (Any OpenAI-Compatible API)

### 1. Prerequisites & One-Time Setup

Requires Linux with **Python 3.12+**, **Docker Engine**, and optionally **`pigz`** (multi-core archive compression; falls back to `gzip` automatically).

```sh
git clone --depth 1 https://github.com/AI4Collaboration/SwarmOrg.git
cd SwarmOrg

# Install Python package (HTTP/2 async gateway + optional HF bucket sync)
pip install -e ".[hf]"

# Build the scientific execution container (gcc/g++, numpy, scipy, sympy, networkx, mpmath, matplotlib, pulp, z3, pysat)
docker build -t swarmorg-sci:latest .
```

### 2. Run All Experiments With Any OpenAI-Compatible Endpoint

Point `OPENAI_BASE_URL`, `OPENAI_API_KEY` (omit for local `http://localhost` / `http://127.0.0.1` servers), and `OPENAI_MODEL` at your endpoint — or pass `--base-url` and `--model` directly:

```sh
export OPENAI_BASE_URL="https://your-provider.example/v1"
export OPENAI_API_KEY="sk-..."                  # optional for localhost vLLM / SGLang / Ollama
export OPENAI_MODEL="Qwen/Qwen3-235B-A22B"      # any served model ID (comma-separated for multiple)

# 1. Dry-run preview (zero API calls): inspect the exact cohort plan
python3.12 scripts/run-swarmorg --env turbo --suite all --out ../swarmorg-runs

# 2. Execute ALL experiments for your model (52 cohorts: N=1 solo [10] + N=16/64/128 [30] + causal ablations [12])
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

# Run multiple arbitrary models in parallel on one OpenAI-compatible gateway
python3.12 scripts/run-swarmorg --env turbo \
  --base-url https://api.your-gateway.example/v1 \
  --model deepseek/deepseek-v4.1-flash-1017 qwen/qwen3-235b-a22b \
  --suite all --max-run-cost-usd 50 --out ../swarmorg-multi --execute

# Run the built-in 4-model OpenRouter OSS lineup (208 cohorts total for --suite all, 120 for --suite main)
export OPENROUTER_API_KEY="sk-or-..."
python3.12 scripts/run-swarmorg --env turbo --suite all --out ../swarmorg-oss --execute

# Remap the built-in 4 aliases to custom served IDs on your own proxy
python3.12 scripts/run-swarmorg --env turbo \
  --base-url https://my-litellm.internal/v1 \
  --model-map model-map.json \
  --suite main --out ../swarmorg-mapped --execute
```

`--suite` options:
- **`main`** (default): 10 open research problems × `N = [16, 64, 128]` (30 cohorts/model; 120 cohorts for the 4-model lineup).
- **`solo`**: 10 open research problems × `N = 1` clean single-researcher baseline (no peer/messaging tools; 10 cohorts/model).
- **`ablations`**: `no_broadcast` + `blackboard_only` causal communication ablations on 3 flagship problems (`open-circle-packing`, `open-ramsey-r55`, `navier-stokes-3d-possible`) × `N = [64, 128]` (12 cohorts/model).
- **`all`**: Runs `solo` (`N = 1`) + `main` (`N = 16, 64, 128`) + `ablations` (`no_broadcast`, `blackboard_only`) end-to-end in one command (52 cohorts/model; 208 cohorts for the 4-model lineup), then automatically runs `swarmorg.analyze --score` and writes `<out>/analysis.json`.

---

## Declarative Profiles, Concurrency & 4-Layer Auto-Retry

All study parameters live declaratively in `configs/env.*.json` (never hardcoded in scripts):

| Profile (`--env`) | Harness | Concurrency (`max_concurrent_agents` / `max_agents_per_model` / `cohort_concurrency`) | Use Case |
| --- | --- | --- | --- |
| **`turbo`** *(default)* | Pure async HTTP/2 `chat-completions` (0 Node processes, parallel multi-tool calls, lossless `transcripts/*.json.gz`) | `512` / `128` / `10` | **~10× throughput** on cloud VMs & multi-core hosts (~130 MB host RAM at `N = 128`) |
| **`aurora`** | Inherits `turbo` + `hash_workers: 32`, `pids_per_agent: 128`, `$TMPDIR` NVMe scratch | `512` / `128` / `10` | HPC / multi-core Docker nodes (Aurora, 64+ cores) |
| **`default`** | Sharded Node.js `pi-sdk` pool (4 shards × 32 slots; requires `npm ci --prefix pi`) | `256` / `128` / `10` | Matched `pi-sdk` harness baseline |

### Built-In 4-Layer Auto-Retry, Auto-Adaptation & Idempotent Resume

1. **OpenAI-Compatible Auto-Adaptation (`swarmorg/gateway.py`)**: Sends standard OpenAI Chat Completions JSON over pooled HTTP/2 keep-alive connections (`keepalive_connections = 512`). Automatically detects and adapts to server quirks on HTTP 400 (e.g., strips unsupported `reasoning` / `reasoning_effort` or switches `max_tokens → max_completion_tokens`) and caches endpoint capabilities for zero-friction portability across vLLM, SGLang, OpenAI, LiteLLM, and OpenRouter.
2. **Request-Level Auto-Retry (`max_retries = 20`)**: Exponential jitter backoff on HTTP `408 / 409 / 425 / 429 / 5xx / 520–530`, `Retry-After` headers, predictive rolling-window TPM pacing (`X-Ratelimit-Remaining-Tokens`), transient HTTP 400 upstream rejections, broken streams, and empty responses. Fails fast on non-recoverable auth/billing errors (`401 / 402 / 403`) or optional `--max-run-cost-usd` budget caps.
3. **Actor-Level Auto-Recovery (`max_actor_recoveries = 3`)**: Transient per-agent tool/runtime exceptions recover in-place without losing conversation history.
4. **Cohort-Level Auto-Retry (`max_attempts = 5`) & Lossless Resume**: Repeating the exact same command skips every already-archived cohort (`<1 ms`) and allocates the **next free numbered attempt directory** (`-attempt-02`, `-attempt-03`, ...) without ever overwriting prior partial or failed attempts.

---

## Environment Architecture & Hardening (`v1.0.0`)

Every participant starts in an identical private `/workspace` (`128 MB` tmpfs) with access to a shared `/var/tmp/exports/project` workspace (`1 GB` tmpfs) and **first-class native messaging tools** (`send_message`, `read_messages`, `list_channels`), with **no assigned roles, no leader, no org chart, and no coordination script**:

- **`bash(command)`** — executed inside a single persistent in-container `execd` daemon (`swarmorg/execd.py`) over one stdio JSONL pipe (`N = 128` startup in **`0.4s`**, 128 parallel commands in **`0.2s`**, zero `strace`, zero `SIGSTOP` freezes):
  - **True cross-UID co-authoring**: `/var/tmp/exports/project` is non-sticky `0o0777` (with `umask 000`) so Linux `fs.protected_regular=2` permits concurrent peer `open`/`append`/`os.replace` on shared synthesis docs and leaderboards, while parent `/var/tmp/exports` stays sticky `0o1777` so `/project` itself cannot be removed.
  - **Strict per-agent isolation**: per-agent mount namespaces (`/workspace` mode `0700`), `/proc` mounted with `hidepid=2` (agents see only their own processes), root-owned `0.4 MB` `sleep` anchors immune to `pkill -9`, per-command script-file execution (zero `pkill -f` self-kill), per-command `RLIMIT_AS` (`2 GB`) & `RLIMIT_NPROC` (`128`), `4 MiB` output-flood kill, single-thread BLAS (`OPENBLAS/OMP/MKL/NUMEXPR_NUM_THREADS=1`), full `/proc` session/descendant-tree reaping on `command_timeout`, and instant `kill_actor` reaping of orphaned background jobs when an agent finishes.
- **`send_message(to, body, subject?)`** — host-side `O(1)` `MessageBus` (`swarmorg/comms.py`) supporting `'all'`, comma-separated peer IDs (including case-insensitive `R02`/`research02` aliases), and spontaneous self-named `'#channel'` topics.
- **`read_messages(unread_only?, scope?, limit?, after_seq?)`** — exact per-message read receipts across every scope, cursor pagination up to `24,000` chars (`0%` truncation), plus passive unread badges on bash results.
- **`list_channels()`** — discover active `#channels` with live per-actor unread counts.
- **Zero-overhead archiving**: host-side multi-core SHA-256 + `pigz -1` streaming export (`< 0.3s` for `N = 128`).

---

## Ten Open Research Problems

| Task ID | Domain | Primary Reference | Zero-Trust Verifier (`swarmorg/score.py`) |
| --- | --- | --- | --- |
| `navier-stokes-3d-possible` | Mathematics | Fefferman (2000), Clay Millennium Problem (Formulation B) | Org & audit metrics |
| `open-euler-3d-blowup` | Applied Mathematics | Luo & Hou (2014), DOI `10.1073/pnas.1405238111` | Org & audit metrics |
| `open-erdos-straus` | Number Theory | Elsholtz & Tao (2013), arXiv `1107.1010` | Org & audit metrics |
| `open-collatz` | Number Theory | Lagarias (1985), DOI `10.1080/00029890.1985.11971528` | Org & audit metrics |
| `open-ramsey-r55` | Extremal Combinatorics | Angeltveit & McKay (2024), arXiv `2409.15709` | Exact $K_5$-free graph verifier |
| `open-cap-set` | Additive Combinatorics | Ellenberg & Gijswijt (2017), DOI `10.4007/annals.2017.185.1.8` | Exact $\mathbb{F}_3^n$ 3-AP-free verifier |
| `open-erdos-autocorrelation` | Extremal Analysis | Matolcsi & Vinuesa (`0907.1379`); White (`2201.05704`); Novikov et al. (`2506.13131`) | Exact discrete autoconvolution $C_1$ verifier |
| `open-circle-packing` | Discrete Geometry | Roth (1951), DOI `10.1112/jlms/s1-26.3.198`; Novikov et al. (`2506.13131`) | Exact $n=26,32$ disk & Heilbronn area verifier |
| `open-matmul-tensor-rank` | Algebraic Complexity | Strassen (1969); Bläser (2003); Fawzi et al. (2022); Novikov et al. (`2506.13131`) | Exact Brent-equation $\langle n,m,p\rangle$ verifier |
| `open-splay-optimality` | Algorithms | Sleator & Tarjan (1985), DOI `10.1145/3828.3835` | Org & audit metrics |

---

## Analysis, Zero-Trust Scoring & Verification

```sh
# Analyze any output directory or single .tar.gz archive (<1s/cohort) with zero-trust mathematical scoring
python3.12 -m swarmorg.analyze ../swarmorg-runs --score --json-out summary.json

# Optional: idempotently sync verified archives to a Hugging Face bucket
export HF_TOKEN="hf_..."
python3.12 scripts/sync-hf ../swarmorg-runs --bucket your-org/swarmorg-rollout --prefix swarmorg/v1

# Run full offline + Docker N=128 hardening & E2E fault-injection test suite (~10s)
python3.12 scripts/check-ci
```
