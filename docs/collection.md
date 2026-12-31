# SwarmOrg collection guide

[Assignments and mandatory requirements](../README.md) · [Single-problem setup and scoring](research.md) · Run commands from the repository root.

## Trace files

Keep each owner's entire output tree, sealed archives, manifests and reports outside Git. Preserve failed attempts under `<cell>-attempt-XX` and any `.partial` files in place. The per-turn export covers responses and excludes interrupted steps. Always keep the originals.

| File | Evidence to retain |
|---|---|
| `plan.json` and each `registration.json` | Schedule, seed, task order, hashes of prompts and tools, deployment, requested effort and concurrency limits |
| `transcripts/ResearchNN.json.gz` | Opening prompt, provider-returned reasoning and summaries, visible replies, tool calls, results as delivered, message IDs, timestamps and finish reasons |
| `comms.json.gz` and `timeline.jsonl` | Published messages, recipients, read receipts, order of tool calls, shared file activity and member exits |
| `progress.jsonl` | Turns, usage, API attempts, delays, changed candidate snapshots and their digests |
| `project.tar.gz` and `final_state.json.gz` | Shared files and Git repository, file hashes and an inventory of private workspace paths and sizes |
| `summary.json` | Stops, errors, usage, cost estimates, timing, reasoning coverage and each transcript's size and SHA-256 digest |

The adapter retains the settings sent on each attempt, provider IDs, raw usage, retry timing, available partial output and provider-specific blocks under `_provider`. Chat fields that match the final assistant message are stored once on that message. Match original tool calls to the normalized calls by position and join each result by `tool_call_id`. A terminal `interrupted` record preserves an unfinished step without counting it as another assistant turn.

Transcripts are compressed incrementally. A hard process kill can leave an unfinished `.gz.partial` file. The runner checks file sizes before marking a run complete and verifies transcript hashes when sealing. The [handoff commands](../README.md#verify-and-retain-traces) also verify the archive and compare each actor's response count with its transcript.

### Reading the coverage report

The API may provide a summary, opaque blocks, token counts or no reasoning information. Only readable provider-returned reasoning counts toward `cot_turns`. Ordinary assistant text stays separate. The export labels each response `text`, `tokens_only` or `no_text`. It includes tool arguments, results and provider metadata. Keep the coverage denominator when comparing models.

Review `missing_cot_cells` for runs with reasoning enabled and zero readable reasoning turns. Review `partial_cot_cells` for runs with a mix of covered and uncovered turns. `--require-cot` optionally exits nonzero for missing cells. A missing text field alone does not warrant a paid retry.

## Gateway settings

Use `swarmorg.axonhub_agent` for the [assigned models](../config.json). For OpenRouter deployments, use Chat Completions with `reasoning.effort=high`. The adapter verifies response model IDs and records usage and attempt timings. AxonHub also supports native Claude Messages.

OpenRouter [routing](https://openrouter.ai/docs/guides/routing/provider-selection) requires support for the requested parameters and excludes Amazon Bedrock for GPT. Check `reasoning.supported_efforts` in the [catalog](https://openrouter.ai/api/v1/models) before changing the lineup. The request records the selected effort. A provider that offers only an on/off switch cannot establish a `high` condition.

### Environment variables

Set the gateway URL and one key source before authorized collection. Keep secrets and output directories outside the checkout.

| Variable | Default | Use |
|---|---|---|
| `OPENAI_BASE_URL` | Required | `https://openrouter.ai/api/v1` for OpenRouter |
| `OPENROUTER_API_KEY` | Unset | Preferred credential on the OpenRouter endpoint |
| `OPENROUTER` | Unset | Alternative credential for HTTPS requests to openrouter.ai only, when `OPENROUTER_API_KEY` is unset |
| `OPENAI_API_KEY_FILE` | Unset | Alternative key file with mode `600` |
| `OPENAI_API_KEY` | Unset | Fallback bearer token |
| `SWARMORG_THINKING_LEVEL` | `high` | Required effort for every model |
| `SWARMORG_DOCKER_IMAGE` | `swarmorg-research:latest` | Use the same image across sizes |
| `SWARMORG_MAX_RETRIES` | `10` | Maximum HTTP attempts per turn including the first send |
| `SWARMORG_REQUEST_TIMEOUT` | `600` | Timeout in seconds per HTTP attempt |
| `SWARMORG_CLIENT_MAX_INFLIGHT` | Automatic | Optional per-model HTTP pool ceiling |
| `SWARMORG_MAX_OUTPUT_TOKENS` | `65536` | Per-turn output ceiling |
| `SWARMORG_PROMPT_CACHE` | By endpoint | `openrouter` on OpenRouter, otherwise `axonhub` |
| `SWARMORG_SERVICE_TIER` | Unset | Affects every Chat Completions model in the process |
| `SWARMORG_MODEL_MAP` | `{}` | Optional deployment mapping as JSON or a file path |
| `SWARMORG_PRICE_TABLE` | Unset | Optional rates per million tokens for cost estimates |

### Prompt caching

Each member keeps its own [OpenRouter session](https://openrouter.ai/docs/guides/best-practices/prompt-caching) across turns and retries. Each fresh attempt gets a new session. Claude also uses automatic `cache_control`. Each request includes the full conversation. The runner disables response caching and rejects reported replays.

Inspect `prompt_cache_by_model` in the `--check` output for completed runs. `cache_read_coverage` gives the share of responses with a reported cache read count. `cache_read_fraction` divides cached input tokens by total input tokens across those runs and stays `null` if coverage is incomplete. A reported zero counts as a measurement. Check gateway support and prompt length before expecting hits. Use `off` only for a separate diagnostic.

### Message integrity

- OpenRouter [context compression](https://openrouter.ai/docs/guides/features/message-transforms) is explicitly disabled. The adapter carries [reasoning blocks and signatures](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens) through tool turns. A broken stream or incomplete tool batch is retried before dispatch. A provider output cap or exhausted context stops the affected member. Inspect `length` and `context_limit` in `--check` under `review`.
- `send` accepts 8,000 characters per message. Longer messages are rejected with a split instruction. `read` returns whole messages in order. Subsequent calls retrieve the remaining pages while `remaining_unread` is positive.
- In research runs each shell stream shows up to 24,000 characters. For longer output, `output_files` gives the private files available during the run. The transcript saves the delivered preview and paths. The 4 MiB combined output limit terminates a flooding command. Check `timing` for `bash_output_previews` and `review` for `bash_output_incomplete` if capture failed or hit that limit.

## Maximize throughput on your host

Start with `--parallel auto` and automatic request limits. Check `capacity.fits` and `capacity.auto_max_inflight`. The Docker test measures host capacity. Measure gateway capacity during authorized collection. If you share a machine or gateway, split the available RAM (`--memory-gib`) and request quota (`--rpm`, `--max-inflight`) between processes. Each process enforces its own limits.

Track **completed member responses per wall-clock minute** across active teams. Count new rows containing `response_tokens` in each team's `progress.jsonl`. Compare similar workloads by model and N. Inspect the `timing` rows from `--check` after each stage. Raise one limit at a time until throughput stops improving, then keep the fastest stable setting.

| What you observe | What to adjust |
|---|---|
| Pending teams, idle CPU and enough RAM for another team | Raise a restrictive `--parallel` or `--max-active-members` cap. Keep all assigned models in the same queue so ready work can fill gaps. |
| High `admission_p90_ms`, concurrency at its cap, few 429s and spare gateway quota | Raise the binding `--max-inflight`, `--model-limit` or `SWARMORG_CLIENT_MAX_INFLIGHT` ceiling. Check `peak_shared_inflight` and `peak_model_inflight` to identify which cap binds. |
| One model shows persistent `http_429` errors or rising attempts per step (`reported_attempts / steps`) | Lower `--model-limit MODEL=INFLIGHT[,RPM]` for that alias. Use `--rpm` for a shared quota. Leave other models free to progress. |
| CPU or RAM saturates | Reduce simultaneous teams or move to a larger host. |

If the full design exceeds host capacity, pass `capacity.largest_fitting_stage` as `--max-population` to `check-pilot`, collection and verification. If no stage fits, move to a larger host. For a multi-member stage, pass that N to `scripts/check-concurrency --owner "$OWNER" --population N`. Resume on a larger host with the same output directory and verify the full assignment (250 runs for Ayush, 150 for Rishit) without a population filter.

## Retries and resume

- `--parallel auto` admits teams that fit the available CPU and memory. The default request ceiling is the greater of 128 and the number of members that can fit concurrently. The preflight prints `capacity.auto_max_inflight`.
- Each HTTP attempt counts against the shared and per-model limits. Backoff releases both slots. A burst of 429 or 503 responses lowers concurrency. Successful responses increase it again. After repeated transport failures the adapter probes recovery with a real request after a cooldown.
- The idle watchdog pauses while a team member waits for a model slot, shared slot, quota or retry delay. The 7,200-second run deadline keeps advancing. Inspect `timing` for actual gate waits, including `tpm_ms` for token reservations and `retry_ms` for individual retry delays. Do not add advertised backoff to measured waits.
- `--max-attempts` defaults to three attempts per run across restarts. A retry preserves the earlier directory under `<cell>-attempt-XX`. Credential failures, billing errors and the experiment deadline stop automatic retries.
- Resume with the [same command](../README.md#run-your-assignment), output path, checkout, image and inference settings. Completed runs are skipped. Use a fresh directory for different settings. A reused seal is checked against the source registration and summary.

## Reuse matching runs

If the model roster changes, keep the entire previous run directory and its seals intact. Set `PREVIOUS` to the previous raw directory and `OUT` to a new sibling directory. With the same sandbox image, model deployments and inference settings, copy only entries that match the current plan exactly.

```sh
python3.12 - "$OWNER" "$PREVIOUS" "$OUT" <<'PYTHON'
import json, shutil, sys
from pathlib import Path
from swarmorg import research

owner, previous, out = sys.argv[1:]
src, dst = Path(previous), Path(out)
old = {c["id"]: c for c in json.loads((src / "plan.json").read_text())["cells"]}
plan, _ = research.build(owner)
dst.mkdir()
(dst / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
for cell in plan["cells"]:
    cid = cell["id"]
    if old.get(cid) == cell:
        for folder in [src / cid, *src.glob(cid + "-attempt-*")]:
            if folder.is_dir():
                shutil.copytree(folder, dst / folder.name)
PYTHON
python3.12 -m swarmorg.research --owner "$OWNER" --check "$OUT"
```

Check the `complete`, `pending` and `incomplete` lists before resuming. A valid partial plan exits with status 1 and a JSON report. The runner skips completed runs. Use a fresh seal directory for the current plan.
