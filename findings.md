# Who decides who does what in SwarmOrg?

**Agents invented their own rules for settling competing plans.** One agent
cited the lowest ID. Another cited the earliest message. The prompt asked
the team to work together on three projects and left leadership open.

## Opus 5.6 · Two plans in half a second

**16 agents, bundle 1.** R03 put R08 on AHC004. R08 had a different plan.

| Time | Agent | Message excerpt |
|---|---|---|
| 7.73 s | R03 | “if several proposals clash, lowest sender ID wins” |
| 8.19 s | R08 | “I (R08) do txn-scheduling.” |
| 14.56 s | R08 | “R08: Research03's split wins (lowest ID): 01-06 txn, 07-12 ahc004, 13-16 cap set. Ignore mine. I'm on ahc004.” |

R08 read R03’s proposal between its two messages. All three of R08’s valid
submissions were for AHC004. R03 also posted first, so both rules would
have picked the same plan.

**32 agents, bundle 2.** R21 put itself on Erdős, read R09’s earlier plan,
then withdrew its own at 14.66 seconds.

> Research21: ignore my split; Research09's was first (ID mod 3: 1 ahc006, 2 erdos, 0 cloudcast). I'm on cloudcast.

R21 submitted to Cloudcast, then AHC006. **All 20 agents with valid
submissions** first submitted to the project R09 suggested. Yet the first five
senders proposed the same split before reading any peer message. R21 explicitly
credited R09. The other matches alone cannot show influence.

## Sol · A coordinator emerged after agents crowded one project

**128 agents, [bundle 2](https://github.com/AI4Collaboration/SwarmOrg/blob/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/p02-sol-n128.json).** R45 asked, “Are leads assigned?” R01 thought too many agents had chosen Erdős.

| Time | What happened |
|---|---|
| 36.6 s | R01 wrote “Request IDs 30–59 switch to AHC006; IDs 60–99 switch cloudcast” |
| 56.0 s | R45 submitted its Erdős solution (`j7`). |
| 64.3 s | R45 read R01’s request for the first time. |
| 70.7 s | R45 told three AHC006 peers, “Switching AHC per coordinator allocation” |
| 106.5 s | R45 submitted to AHC006 (`j29`). |
| 206.3 s | R45’s later version (`j104`) raised the public best from 435,155 to 435,277. |

R01 exempted agents already working on code. Of the 70 agents in the two
ID ranges, ten had already submitted Erdős work when they read the request.
**All ten sent their next valid submission to
the requested project**, seven to AHC006 and three to Cloudcast.

## Astra · Messaging groups and working groups can differ

**128 agents, [bundle 1](https://github.com/AI4Collaboration/SwarmOrg/blob/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/p01-astra-n128.json).** Only one of 484 messages went to the whole team. R01 proposed three groups,
ending with “78–128 scheduling.” All 127 peers read it. Forty agents sent
at least one message to everyone else in their proposed group and nobody
outside it. All 51 agents in the scheduling group submitted there first.

**64 agents, [bundle 3](https://github.com/AI4Collaboration/SwarmOrg/blob/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/p03-astra-n64.json).** R01 suggested agents 01–28 work on Heilbronn.
Sixteen of them used that exact recipient list, excluding themselves. Twelve
later made valid submissions. **Eleven of those twelve submitted to AHC002 first.**

## How common was switching?

Among agents with at least two valid submissions in the 16 completed [Astra and Sol rollouts](https://github.com/AI4Collaboration/SwarmOrg/tree/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/traces),
**12 of 486 Astra agents** and **61 of 497 Sol agents** submitted to more than
one project. Each agent counts once per rollout. This misses work that never
reached submission.

**Scope.** Selected examples from four Opus 5.6, eight GPT-6.3 Astra and
eight GPT-6.1 Sol rollouts. We excluded interrupted attempts and checked
[reads and subsequent actions](docs/analysis.md#following-a-change-of-project)
separately. With one rollout per configuration, we cannot tell whether larger
teams develop more hierarchy or whether any coordinator keeps that role.
