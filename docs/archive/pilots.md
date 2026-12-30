# Earlier research pilots

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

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

## Terra fast diagnostic

Preview the isolated 50-run diagnostic with `python3.12 -m swarmorg.research --owner ayush --terra-fast`. This selects only Terra at all five sizes and ten tasks. For an authorized diagnostic use the same flag for collection, checks and scoring, a separate output directory and `SWARMORG_SERVICE_TIER=priority` scoped to that process. The runner checks the requested tier and high effort. A missing served tier remains unconfirmed. Do not pool diagnostic results with the main matrix. Scripted load tests use no model calls and cannot establish actual model uplift or gateway throughput.
