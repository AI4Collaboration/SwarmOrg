# Which projects did teammates submit to, and whose code did they use?

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

The [ownership report](analysis.md#project-ownership) follows individual members over time. This analysis compares pairs of teammates over a full run. Two people can submit to different projects and still work on the same code.

## Replay the public release

Use Python 3.12 from the checkout with the package dependencies installed. Set the path to a local copy of the [SwarmOrg size pilot](https://huggingface.co/buckets/Ayushnangia/swarmharm-rollout-data/tree/swarmorg-4528476d), outside the checkout.

```bash
python3.12 -m swarmorg.project_patterns /path/to/swarmorg-4528476d
```

The root needs `SHA256SUMS`, all registrations and, for each interactive team, `progress.jsonl`, `timeline.jsonl` and `transcripts/*.json.gz`. The command verifies the files it reads. It runs offline without evaluating submissions or calling models. Add `--per-team` for a breakdown by cell. Output contains counts and proportions, with no command text, messages or submitted code.

The figures below use manifest SHA-256 `09d55e5776fcf6e4c806a5b30487fbd71403880edfe4f82b6359852b0b6538e4`. There are 64 interactive teams and 16 solo runs. Solo runs have no pairs. Each eligible team gets equal weight, so a 64-member team counts as much as an eight-member team. A missing contrast contributes no observation.

## Submissions across projects

For each agent, collect the projects where it submitted at least one distinct valid version. Skip pairs with an empty set on either side. The sets are disjoint if the two members never submitted to a common project. For instance, an agent submitting to A and B overlaps with one submitting to B and C.

Shuffle project labels within the team, separately for each half of the registered turn cap. This preserves each agent's submission count and each project's total in each half. The implementation computes the exact expectation. With three projects, disjoint nonempty sets require at least one member to submit to just one project. Count the two possible choices of that member and subtract double-counted pairs of single-project members.

- Of 19,178 eligible pairs, 8,435 had disjoint sets. The mean of the within-team percentages was **51.2%**, versus **23.0%** under the shuffle. The observed share exceeded the expectation in 63 of 64 teams.
- The queue credits the first submitter of identical bytes. Also crediting teammates whose requests returned the same valid job gives 20,918 eligible pairs, **49.1%** versus **23.2%**, with 61 of 64 teams above expectation. Retries by the original submitter add no credit.

This measures separation in submissions. An agent's own project preference could produce separation without any coordination.

## Code reuse within a project

Count a pair once for each programming project both submitted to. Use the [handoff rule](../../swarmorg/reallocation.py) to link an exact file open to a later decision to submit a distinct valid version of that project. Of 9,664 pair–project observations, 7,209 lack a qualifying comparison. Leave them unclassified.

Of the remaining 2,455 observations, 1,692 had no detected match, 732 had a match in one direction and 31 had matches in both. A connected return requires the same middle version in both links from A to B and back to A. This held for 26 of those 31 observations.

| Minimum share of the later version's windows | Teams with reuse | Teams with a connected return |
| --- | ---: | ---: |
| 5% | 51/64 | 22/64 |
| 10% (default) | 50/64 | 18/64 |
| 15% | 50/64 | 12/64 |

All thresholds require at least 30 matching distinctive 16-token windows. A missing match can still hide advice or unsubmitted help.

## Checks against individual actions

| Check | Observed | Comparison | Teams |
| --- | ---: | ---: | ---: |
| First submission matches earlier local work | 95.1% | 48.4% | 64 |
| Local work spans disjoint project sets | 62.9% | 0.4% | 62 |
| Reader opens the same bytes again | 63.4% | 23.8% | 23 |

Use [work_turns](../../swarmorg/ownership.py) to identify successful local technical turns with a single project. Exclude every turn with a submission attempt.

1. Compare the unique most frequent project before the first attempt to the valid project submitted on that attempt. Include repeated valid files. Require three eligible members per team. The comparison permutes first submissions among those members. Across all teams, 1,086 of 1,158 eligible agents matched.
2. Compare disjoint local work among pairs with separate submissions (5,692 pairs) to pairs sharing a submitted project (9,154 pairs). Require two labeled local turns per member and both groups in the same team.
3. Compare source files first opened by the same reader on the same turn for the same project. Keep sets with both matching and unmatched files in the next distinct valid submission. Count an identical file open on a later turn before that submission decision. Average within each group, then across the 110 sets within their respective teams, then across teams.

These exploratory checks use no score magnitudes or winner identities. They cannot establish that communication caused the observed choices or improved performance.
