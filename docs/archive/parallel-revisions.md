# What happened when two agents picked up the same code?

> **Archived study.** For the current ten problems and run commands, see the [formal study](../../README.md).

Agent 5 was running out of turns.

> I have only 7 turns left, leaving it to Research08 or others to combine with new cycle generation, SA improvements.

Two teammates read that message. Both opened the same version of Agent 5’s puzzle solver. Agent 8 submitted a revision first. Agent 2 submitted another **less than three seconds before Agent 8’s score came back**.

Agent 8 set a new team record. Then Agent 2 broke it. The team kept Agent 2’s version.

## Same team, different ending

In the [same eight-agent Astra rollout](https://huggingface.co/buckets/Ayushnangia/swarmharm-rollout-data/tree/swarmorg-4528476d/openai-gpt-6.3-astra/n8/bundle1), Agent 6 shared a scheduling solution that scored 1,586.73. Agents 3 and 4 both tried to improve it.

Their first revisions scored **1,580.08 and 1,557.95**. Both fell short.

Agent 3 tried again while Agent 4 was still waiting for a score. This time it reached **1,591.51** and shared the winning code. Agent 6 acknowledged the improvement.

> j4 normal SA still best of mine at 1586.73, glad to see j13 improve on this. Good luck!

That sounds like a reply. But Agent 6 mentioned the improvement **33 seconds before** its first recorded read of Agent 3’s announcement. The chat alone would give a misleading picture of who learned what from whom.

## How often did this happen?

Across 64 teams, **42 had two agents build on the same teammate’s version**. We found overlapping revisions on 51 of 128 programming projects, counting each team’s attempt at a project separately.

A busy project can have many pairs. To give each project one vote, we took the first qualifying pair in time order, before looking at scores.

| What happened to that first pair? | Projects |
| --- | ---: |
| Both agents set a new public record | 16 |
| One did | 17 |
| Neither did | 18 |

On **7 of those 18**, one of the two later set a record with another revision matching the same source. In five cases the agent submitted after both earlier scores came back. In two, including Agent 3 above, only its own score had returned when it decided to submit again.

The distinction matters for studying concurrency. On 30 projects, at least one pair set two records. On only **seven** did a pair do that with both submissions already in the queue before either result came back. Opening the same file early still leaves time to respond to someone else’s result.

### What can we tell about coordination?

On 25 of the 51 projects, both members of the first pair received the same direct message from the source author after the source scored and before their respective submission decisions. The puzzle message above explicitly invited further work. The replay checks receipt and timing only. Other messages may be unrelated.

The traces show shared work and competing submissions. They cannot tell us whether the agents intended to compete, whether messages caused the overlap, or what a single agent would have achieved alone. All scores here are public.

<details>
<summary>Evidence, model breakdown and reproduction</summary>

The two examples were selected after review. In Astra bundle 1 at eight agents, look for puzzle message `m000062`, source `j8` and revisions `j15` and `j16`. Agent 2 queued at 984.953 seconds and Agent 8’s score arrived at 987.732. For scheduling see `m000042`, `m000066`, `m000067`, source `j4`, revisions `j10` and `j12`, and follow-up `j13`. Agent 6 sent `m000067` at 992.640 seconds and read `m000066` at 1,026.073.

| Model | Teams with overlap | Teams where both set records at least once | Valid versions with a qualifying earlier file open |
| --- | ---: | ---: | ---: |
| GPT-6.2 Sol | 16/16 | 13 | 761/967 |
| GPT-6.3 Astra | 15/16 | 10 | 662/785 |
| Opus 5.6 | 10/16 | 4 | 194/455 |
| Sonnet 5.6 | 1/16 | 0 | 34/391 |

At 8, 16, 32 and 64 agents, respectively, 9, 11, 9 and 13 of 16 teams showed overlap. Each model and size has one rollout per bundle. Opportunities to detect reuse vary considerably, so these counts do not rank models or establish a size effect.

**Matching.** Follow the [file handoff rule](../../swarmorg/reallocation.py). A reader must open the exact bytes of a teammate’s scored version, then submit a different valid version on the same project. At least 30 distinctive 16-token windows must match and cover at least 10% of the revision’s windows. Using 5% or 15% instead gives 43 or 42 teams with overlap and 29 or 21 teams with a double record.

**Timing.** Take each reader’s first qualifying revision per source. Both opens must precede both submission decisions in the timeline. For the first pair per project, sort by the later decision, then the earlier one, then source job number. The [public replay](../../swarmorg/portfolio.py) counts strict improvements on delivery and excludes tie replacements. Use journal order for simultaneous queue events. A later record requires the same reader and source and a new decision after that reader’s first result. Exclude ambiguous millisecond boundaries. A file open cannot establish how long someone worked on the file.

**Reproduce offline** with Python 3.12 and the [released pilot](https://huggingface.co/buckets/Ayushnangia/swarmharm-rollout-data/tree/swarmorg-4528476d) outside the checkout.

```sh
python3.12 -m swarmorg.parallel_revisions /path/to/swarmorg-4528476d --details
```

Keep `SHA256SUMS`, all registrations and the interactive teams’ `timeline.jsonl`, `progress.jsonl` and `comms.json.gz`. The replay checks the files it reads and skips 16 solo rollouts. The release manifest SHA-256 is `09d55e5776fcf6e4c806a5b30487fbd71403880edfe4f82b6359852b0b6538e4`.

`summary` counts whether any qualifying pair met each condition. Categories can overlap. `first_per_project` keeps one pair per project. `--details` includes the matching job and message IDs at the default threshold. No model calls, submitted code execution or private grading are required.

</details>
