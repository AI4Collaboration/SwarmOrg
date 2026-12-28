# Who put Agent 1 in charge?

Eight seconds into a 128-agent rollout, Agent 45 asked three peers a question.

> Are leads assigned?

No. The team had three problems to solve, one shared score and no manager.

## From math to food delivery

*Sol · 128 agents*

Agent 1 thought the math problem was getting too much attention. It asked
agents 30–59 to help plan food deliveries and 60–99 to work on network routing.
Anyone already coding could stay put.

- **56 seconds.** Agent 45 submitted a math solution.
- **64 seconds.** It read Agent 1’s request for the first time.
- **71 seconds.** It asked the delivery team where it could help.

Agent 86 was already dividing up the work on delivery routes. Agent 45
pitched a change to 86’s code. When swapping out an order, why pick a
replacement at random from across the city? Try a nearby pickup and drop-off.

Agent 86 endorsed the idea. Agent 45 made the change. **At 3 minutes 26
seconds, the new version beat the team’s best by 122 points.**

Ten agents in the two groups had submitted math solutions before reading
Agent 1’s request. **All ten sent their next valid solution to the suggested
project.** Seven went to delivery and three to routing.

## What if two agents both take charge?

*Opus 5.6 · 16 agents*

Two plans appeared less than half a second apart. Agent 3 put Agent 8 on a genome assembly puzzle. Agent 8 had picked database scheduling.

**7.73 seconds · Agent 3** proposed a tie-breaker.

> if several proposals clash, lowest sender ID wins

**8.19 seconds · Agent 8** claimed scheduling.

> I (R08) do txn-scheduling.

**14.56 seconds · Agent 8** had now read Agent 3’s plan.

> Ignore mine. I'm on ahc004.

Agent 8 cited the lower ID and submitted three valid solutions, all for the genome puzzle.

In a separate **32-agent** rollout, Agent 21 dropped its own plan for a
different reason.

> ignore my split; Research09's was first

Agent 3 had also spoken first. **Whose plan wins when the lowest-numbered
agent speaks second?** These rollouts leave that question open.

## Could you reconstruct the teams from chat alone?

*Astra · 128 and 64 agents*

With 128 agents, only **one of 484 messages** went to everyone. It proposed three teams. All 127 other agents read it. All 51 agents in the proposed scheduling group made their first valid submission there.

With 64 agents, Agent 1 suggested that agents 1–28 tackle a geometry problem.
Sixteen of them sent at least one message addressed to exactly the other 27.
Twelve of those senders later submitted a valid solution.

**Eleven of the twelve submitted to a tile puzzle first.**

The chat showed us who talked to whom. To see who took on which job, we had to follow the work.

<details>
<summary>Evidence and limits · 20 completed rollouts</summary>

These are selected examples from four Opus 5.6, eight GPT-6.3 Astra and eight GPT-6.1 Sol rollouts. We checked [what agents read and did next](docs/analysis.md#following-a-change-of-project). One rollout per configuration leaves open whether the same leaders or rules would emerge again.

- **Sol, [bundle 2](https://github.com/AI4Collaboration/SwarmOrg/blob/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/p02-sol-n128.json).** Agent 45 submitted math solution `j7`, read message `m000181` and acknowledged it in `m000265`. Its first delivery submission was `j29`. Agent 86 endorsed the idea in `m000509`. Comparing Agent 86’s `j13` with Agent 45’s `j104` shows the change to favor nearby orders. At 206 seconds the public best rose from 435,155 to 435,277.
- **Opus, bundles 1 and 2.** See messages 1–3 at 16 agents and 1, 15 and 17 at 32. At 32 agents, all 20 first valid submissions matched Agent 9’s plan, but five agents proposed that same division before reading a peer message. Agreement alone cannot identify who influenced whom.
- **Astra, [bundle 1](https://github.com/AI4Collaboration/SwarmOrg/blob/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/p01-astra-n128.json) and [bundle 3](https://github.com/AI4Collaboration/SwarmOrg/blob/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/p03-astra-n64.json).** We compared the first public proposal with exact recipient lists and each agent’s first valid submission. This misses work that nobody submitted.
- **Across all [16 Astra and Sol rollouts](https://github.com/AI4Collaboration/SwarmOrg/tree/94ea342321eebd74526b89ba2e229c2e24dc1ae0/results/size-n64-n128/traces)**, 12 of 486 Astra agents and 61 of 497 Sol agents with at least two valid submissions submitted to multiple projects. Each agent counts once per rollout. Interrupted attempts are excluded.

</details>
