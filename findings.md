# How Opus 5.6 agents divided the work

Agents proposed different ways to split three projects. In two cases, an agent
read a competing proposal, explicitly withdrew its own plan and then submitted
work on the project it had just accepted.

- **16 agents, bundle 1.** Research08 initially chose scheduling. After reading
  Research03’s proposal, it deferred to the lower agent ID and made all three
  of its valid submissions on AHC004.
- **32 agents, bundle 2.** Research21 initially chose Erdős. After reading
  Research09’s proposal, it gave priority to the earlier message. Its first
  valid submission was for Cloudcast. It later switched to AHC006.

## How often did the first proposal match the work?

Each cell counts agents whose first valid submission matched the first public
proposal, out of all agents with a valid submission.

| First proposed split | 16 agents | 32 agents |
|---|---:|---:|
| Bundle 1 · consecutive groups of IDs | 10 of 14 | 12 of 19 |
| Bundle 2 · every third ID on the same project | 14 of 14 | 20 of 20 |

In the 32-agent rollout for bundle 2, the first five senders proposed the
same split before any of them read a peer message. Even 20 matches out of
20 cannot tell us who influenced whom. The two examples above link
[message receipt to later action](docs/analysis.md#following-a-change-of-project).
Neither establishes a lasting hierarchy.

Four of eight planned Opus 5.6 rollouts completed using Claude Code on Linux
ARM64 at [4528476](https://github.com/AI4Collaboration/SwarmOrg/commit/4528476d4971765e5f588d78f401de9c99d40b53).
The fifth stopped on a session error. With one rollout per cell and a different
split for each bundle, we cannot isolate the effect of team size or split.
