# Luna circle-packing stress rollouts

We ran `open-circle-packing` once at each size to check concurrency and completion with [SwarmOrg at e0dde4e](https://github.com/AI4Collaboration/SwarmOrg/tree/e0dde4e57100756079191f337693fcd8912fd1da). The gateway reported `openai/gpt-6-luna` for all 2,996 responses. These engineering checks are separate from the [pilot and formal study](../../README.md#experiment).

| Agents | Elapsed | Responses | Valid submissions | Best sum of 40 radii |
| ---: | ---: | ---: | ---: | ---: |
| 16 | 184.72 s | 354 | [16](n16.jsonl) | 3.2845668410 |
| 64 | 228.06 s | 854 | [71](n64.jsonl) | 3.2870250690 |
| 128 | 164.59 s | 1,788 | [88](n128.jsonl) | 3.2807362931 |

All three rollouts finished. Peak concurrency reached 128 HTTP requests, with no HTTP retries or rate limits. Separately, 39 of 2,141 sandbox commands timed out. Of 208 agents, 204 returned a final answer, three reached the turn limit and one stopped after repeated tool calls.

- [rollouts.json](rollouts.json) records settings, outcomes, usage, cache and latency metrics, communication counts, exact scores and SHA-256 digests. Totals combine the N=16 invocation and the subsequent N=64/128 invocation. Cost was not reported. Start times use Asia/Shanghai (UTC+8).
- [participants.csv](participants.csv) gives each agent's stop reason and usage. Participant numbers are local to each rollout.
- The JSONL files above contain every valid submission, deduplicated by content hash within each rollout and sorted by decreasing score. `candidate_json` preserves the original decimal coordinates and whitespace for hashing. Invalid and duplicate submissions are counted in the summary.

## Verify the results offline

Run from the repository root with Python 3.12. This checks the public data files and recomputes disk feasibility and exact scores without model calls, Docker or participant code.

```sh
python3.12 - <<'PY'
import json
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from swarmorg.objectives import OBJECTIVES
from swarmorg.scoring import parse_candidate

root = Path("rollouts/luna-circle-packing-e0dde4e")
report = json.loads((root / "rollouts.json").read_bytes())
assert OBJECTIVES[report["task"]].metadata() == report["objective"]
for name, digest in report["public_file_sha256"].items():
    assert sha256((root / name).read_bytes()).hexdigest() == digest, name
for run in report["rollouts"]:
    scores = {}
    for line in (root / run["candidates"]).read_bytes().splitlines():
        entry = json.loads(line)
        text = entry["candidate_json"]
        digest = sha256(text.encode()).hexdigest()
        assert digest == entry["candidate_sha256"] and digest not in scores
        scores[digest] = parse_candidate(report["task"], text).key
        assert str(scores[digest]) == entry["exact"]
    assert len(scores) == run["candidate_counts"]["computed"]
    best = scores[run["best_candidate_sha256"]]
    assert best == max(scores.values()) == Fraction(run["best_exact"])
    print(run["N"], len(scores), f"{float(best):.10f}")
PY
```

The sealed archives, prompts, messages, commands and logs stay outside Git. The `source_*_sha256` values identify private evidence for audit. Verifying event order, usage and the one-million-token checkpoint requires those archives.
