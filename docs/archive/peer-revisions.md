# When does a revision of a teammate’s code improve the team’s best result?

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

In an eight-member Astra team, two agents opened the same teammate’s solution to AHC004.
Both submitted revisions that beat it. While the second revision was waiting for a result,
the first became the team’s best. The second then beat that higher score and became the
final public selection. This example comes from bundle 1 of the
[released runs](https://huggingface.co/buckets/Ayushnangia/swarmharm-rollout-data/tree/swarmorg-4528476d).

## Reproduce the analysis

From the checkout, point the command at a local copy outside the repository.

```sh
python3.12 -m swarmorg.peer_revisions /path/to/swarmorg-4528476d --per-project
```

For the public release, keep `SHA256SUMS`, each `registration.json` and the interactive
teams’ `progress.jsonl` and `timeline.jsonl` in their original layout. The program checks
each input against the manifest. It also accepts a complete default pilot directory
with `plan.json` after the pilot audit, or sealed size-pilot archives with their manifests.
Analyze different schedules separately. Output contains counts, with a breakdown by
team size. The optional project rows identify the run and project. No model, private
grader or execution of submitted programs is needed.

## What counts as a revision?

Within one programming project, use the [existing handoff rule](../../swarmorg/reallocation.py).
A teammate’s valid version must have a public result before the reader opens its exact
bytes. A later response by the reader must submit a different valid version. At least
30 distinctive, identifier-bearing 16-token windows from the source must match, covering
at least 10% of the later version’s windows. This can miss advice and substantial rewrites.

Count the later version once. If several versions match, compare it with the strongest
matching source on that project. Use the [public replay](../../swarmorg/portfolio.py) for
quality, eligibility and tie replacements. Read the event log in recorded order, including
when two events share a timestamp. A queue comparison uses the best public result just
before submission entered the queue. A delivery comparison uses the best just before
the result came back. Neither tells us which results the agent had seen.

## Results for the earlier release

The release at `4528476d` contains 64 interactive teams and 16 solo runs. Exclude the
solo runs and the exact math projects. Each of the 64 teams had two programming projects.
Of 2,598 valid eligible versions, 1,651 had a qualifying earlier file open. Of these,
1,224 met the default match threshold, including 559 with multiple matching sources.

| Outcome of a revision | Versions |
| --- | ---: |
| Scored at or below the strongest matched source | 462 |
| Beat that source but tied or trailed the team’s best when queued | 501 |
| Beat the team’s best when queued but another result overtook it before delivery | 46 |
| Set a new record at delivery and was later replaced | 160 |
| Set a new record at delivery and remained the final choice | 55 |

Thus 762 revisions beat the source, 261 beat the best at queue entry, and 215 set a
record at delivery. Four final choices were revisions that replaced an equal score.
Including these ties, **59 of 128 final public choices** contained detected teammate code.

| Agents | Matched versions | Beat source | Beat best at queue entry | Set record at delivery | Final choices with a match |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | 98 | 74 | 51 | 44 | 15/32 |
| 16 | 145 | 108 | 50 | 43 | 15/32 |
| 32 | 323 | 214 | 81 | 61 | 14/32 |
| 64 | 658 | 366 | 79 | 67 | 15/32 |

Counting only the first matched revision per reader and project in decision order gives
527 versions, of which 330 beat the source and 112 set a record. At 5% and 15% overlap
the number of final choices with a match is 64 and 53 respectively.

These are pooled counts. A prolific team contributes more versions. Each size has one
run per model and bundle. The counts describe public selection and cannot establish
that reuse caused a gain, that queue delays cost the team points, or that a selected
version did better on held-out cases.

The release manifest has SHA-256 digest `09d55e5776fcf6e4c806a5b30487fbd71403880edfe4f82b6359852b0b6538e4`.
