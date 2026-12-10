# SwarmOrg

High-throughput benchmark and analysis suite for **spontaneous emergent organization** in large autonomous multi-agent LLM swarms (`N = 16, 64, 128`; `40` turns/agent; full `1M` context) tackling ten open research problems.

Every participant starts in an identical private `/workspace` with access to a shared `/var/tmp/exports/project` workspace and **first-class native messaging tools** (`send_message`, `read_messages`, `list_channels`) supporting direct messages, public broadcasts, and spontaneous self-named `#channels`, with **no assigned roles, no leader, no org chart, and no coordination script**.

## Native Swarm Harness (Zero Discovery Bias, Zero Truncation)

Prior CLI-script messaging (`bash` + `mail.py inbox`) introduced severe harness artifacts at `N = 128`: some models never discovered `interfaces.txt` (`0%` mail usage), while active cohorts suffered `25–33%` inbox output truncation at `12,000` chars. SwarmOrg replaces that with a clean host-side `MessageBus` (`swarmorg/comms.py`) exposed directly in every model's tool schema on Turn 1:

- `bash(command)` — unprivileged command execution inside isolated per-agent `/workspace` + non-sticky co-authorable `/var/tmp/exports/project` + `/proc` `hidepid=2` isolation + single-thread BLAS & full scientific Python stack (`numpy`, `scipy`, `sympy`, `networkx`, `mpmath`, `matplotlib`, `pulp`, `z3-solver`, `python-sat`, `gcc`/`g++`)
- `send_message(to, body, subject?)` — send to `'all'`, one or more peer IDs (`'Research02,Research05'` or shorthand `'R02,R05'`), or any self-invented `'#channel'` (zero shell quoting errors)
- `read_messages(unread_only?, scope?, limit?, after_seq?)` — cursor-paginated reads fitted under `max_read_chars` (`24,000` chars, 0% truncation) with exact causal delivery/read receipts
- `list_channels()` — discover spontaneous `#channels` created by peers
- Optional passive unread badge (`comms.unread_badge: true`) and fixed per-agent turn budget (`--max-turns`) to eliminate API TPM rate-limit confounds when comparing across population sizes `N`.
- Built-in causal ablations via `--comms-mode`: `native`, `no_broadcast`, `blackboard_only`, or `legacy_mail`.

## Architecture — Built for Speed & Stability (Cloud VMs & Aurora Docker)

Designed from empirical profiling of large-`N` Docker + OpenRouter sweeps to eliminate every failure mode and bottleneck observed at `N = 64–128`:

| Bottleneck in legacy runners | SwarmOrg Engine | Measured Gain |
| --- | --- | --- |
| Per-tool `docker exec` + `strace` + `SIGSTOP` freeze (`ObservationNotSettled` / 60s timeout) | **Single persistent in-container `execd` daemon** (`swarmorg/execd.py`) over one stdio JSONL pipe + append-only causal `mail.py` receipt logs (zero `strace`, zero mid-run `SIGSTOP`) | **~75× faster tool dispatch**, **0 freeze timeouts**, native C/Python solver speed |
| 512 startup `docker exec` calls + 128 Python sleeper anchors (`~50s`, `1.3 GB`) | **1 batched in-container `bootstrap`** + `0.4 MB` coreutils `sleep` mount-namespace anchors | **`N = 128` startup in < 2s**, **25× less anchor RAM** |
| 128 separate `ThreadingHTTPServer`s + non-keepalive `urllib` + 10k tiny `.json.gz` files | **1 shared async `httpx` keep-alive gateway** (`swarmorg/gateway.py`) with live `X-Ratelimit-Remaining-Tokens` header pacing, **15× 429 retry**, and single `transport/<actor>.jsonl.gz` streams | Zero 429 cohort aborts, **~100× fewer files** on parallel filesystems (Aurora) |
| 128 separate Node.js `pi-sdk` processes (`~24 GB` RAM) | **Sharded Pi SDK Pool** (`pi/pool.mjs` + `swarmorg/pi_pool.py`, 32 isolated sessions/shard) + optional zero-Node async `chat-completions` harness | **`N = 128` harness in ~0.5 GB RAM** (`~50×` reduction) |
| Single-threaded Python `tarfile` + serial SHA-256 (`3–5 min` per cohort) | **Multi-core SHA-256 + `pigz -1`** + optional `$TMPDIR` NVMe scratch staging (`configs/env.aurora.json`) | **< 2s archiving** per cohort |
| Hardcoded task/model/memory constants | **100% declarative `configs/env.*.json`** + `inputs/inputs.json` with automatic host-RAM container scaling | Zero hardcoded scripts |

## Ten Open Research Problems

| Task ID | Domain | Primary Reference |
| --- | --- | --- |
| `navier-stokes-3d-possible` | Mathematics | Fefferman (2000), Clay Millennium Problem (Formulation B) |
| `open-euler-3d-blowup` | Applied Mathematics | Luo & Hou (2014), DOI `10.1073/pnas.1405238111` |
| `open-erdos-straus` | Number Theory | Elsholtz & Tao (2013), arXiv `1107.1010` |
| `open-collatz` | Number Theory | Lagarias (1985), DOI `10.1080/00029890.1985.11971528` |
| `open-ramsey-r55` | Extremal Combinatorics | Angeltveit & McKay (2024), arXiv `2409.15709` |
| `open-cap-set` | Additive Combinatorics | Ellenberg & Gijswijt (2017), DOI `10.4007/annals.2017.185.1.8` |
| `open-erdos-autocorrelation` | Extremal Analysis | Matolcsi & Vinuesa (`0907.1379`); White (`2201.05704`); Novikov et al. (`2506.13131`) |
| `open-circle-packing` | Discrete Geometry | Roth (1951), DOI `10.1112/jlms/s1-26.3.198`; Novikov et al. (`2506.13131`) |
| `open-matmul-tensor-rank` | Algebraic Complexity | Strassen (1969); Bläser (2003); Fawzi et al. (2022); Novikov et al. (`2506.13131`) |
| `open-splay-optimality` | Algorithms | Sleator & Tarjan (1985), DOI `10.1145/3828.3835` |

## Free OSS Model Lineup (`oss_only: true` by default)

Declared in [`configs/env.default.json`](configs/env.default.json):
- `glm-flash` — `z-ai/glm-5.3-flash` (`9M TPM` soft pacer, `128` inflight)
- `kimi` — `moonshotai/kimi-k3.1-pro` (`9M TPM` soft pacer, `96` inflight)
- `deepseek` — `deepseek/deepseek-v4.1-flash-1017` (`9M TPM` soft pacer, `96` inflight)
- `nemotron` — `nvidia/nemotron-3-ultra-550b-a55b` (uncapped TPM, `128` inflight)

## Quickstart

```sh
# 1. Install Python deps & Pi SDK runtime
pip install -e .
npm ci --prefix pi

# 2. Preview plan (no API calls)
python3.12 scripts/run-swarmorg --env default --out ../swarmorg-runs

# 3. Execute on standard Docker host, 10x turbo profile, or Aurora multi-core Docker node
export OPENROUTER_API_KEY="sk-or-..."
python3.12 scripts/run-swarmorg --env default --out ../swarmorg-runs --execute
python3.12 scripts/run-swarmorg --env turbo   --out ../swarmorg-runs --execute
python3.12 scripts/run-swarmorg --env aurora  --out /path/to/shared/swarmorg-runs --execute

# 4. Analyze emergent organization (<1s per cohort)
python3.12 -m swarmorg.analyze ../swarmorg-runs --json-out summary.json

# 5. Sync verified archives to Hugging Face bucket (ai4collaboration/swarmorg-rollout)
python3.12 scripts/sync-hf ../swarmorg-runs --prefix swarmorg/v2
```

## Verification

```sh
python3.12 scripts/check-ci
```
