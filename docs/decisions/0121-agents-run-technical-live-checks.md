# ADR 0121: Agents run technical live checks; the owner accepts intent

Status: accepted (owner decision, 2026-12-02)
Date: 2026-12-03
Owner: repository owner
Amends: [ADR 0087](0087-autonomous-project-upkeep.md) (the owner's reservation
of live Telegram acceptance and live model probes),
[ADR 0092](0092-session-hygiene-and-agent-run-procedures.md) rule 1 of
"Agents run every technical procedure",
the [Autonomous upkeep](../../AGENTS.md#autonomous-upkeep) and
[Safety invariants](../../AGENTS.md#safety-invariants) in AGENTS.md, and
[maintenance policy](../product/MAINTENANCE.md#19-maintenance-and-change-policy) item 8

## Context

ADR 0087 kept live Telegram acceptance and live model probes with the owner,
and ADR 0092 let the agent run them only after the owner invoked each run.
So every live check waited for the owner, even when its answer was a plain
yes or no: does the bot answer, does the button do what the requirement says,
does the model reply at all. The live-acceptance backlog grew, and changes
stayed "implemented, live acceptance pending" for weeks.

The owner already has the means to hand this over. Private test accounts can
act as a user through the acceptance actor (`e2e-run`), test projects and
canary topics exist, and an outsider account can run negative checks. What
the owner does not want to hand over is the judgment of whether a change is
what was meant.

On 2026-12-02 the owner decided: the agent runs technical live checks itself
through the owner's test accounts, and the owner personally accepts what
depends on intent, such as a new interface or the `/widget` card. The agent
prepares those and asks the owner to look.

## Decision

### Technical live checks are the agent's job

An assigned interactive agent session runs a technical live check without
asking, when the check serves its assigned task: a deployed change, a
diagnosis, or an open item of the live-acceptance backlog. A check is
technical when its pass criterion is written before the run, in a
requirement, an acceptance criterion or the task, and an observation decides
it without taste. Examples: a message reaches the right provider, a button
gives the specified result, a stop interrupts, a model answers, a file
arrives.

Technical live checks include:

- Telegram E2E as a user through the owner's private test accounts: the
  acceptance actor with `e2e-run`, and the outsider account for negative
  checks;
- minimal live model probes: the smallest prompt at the lowest effort level,
  one turn per model under test, either directly through the provider CLI or
  through Hub in a test topic.

### The owner accepts intent

When the question is "is this what I meant", the owner decides: a new screen,
card or button layout, wording, a new flow, usability. The agent first runs
every technical check it can. Then it gives the owner one short scenario:
what to open or press and what should appear. It records the owner's verdict.
The agent never asks the owner to run the technical part (ADR 0092). When the
agent cannot tell which kind a check is, it treats it as an intent check.

### Bounds

- **Interactive sessions only.** Background monitors, timers, cron jobs and
  health checks stay model-free and passive. A live check runs inside an
  assigned session, once, with a bounded wait. No loop and no schedule.
- **Test accounts and test places only.** Checks run in test projects,
  canary topics and the test accounts' own direct chats with the bots. They do
  not write into the owner's working topics or act as the owner's main
  account. A topic that a real task is using stays untouched.
- **Existing credentials only.** The agent uses the private actor
  configurations and sessions that exist. Copies stay private (mode `0600`) in
  the session scratch directory and are removed, a session copy shredded, at
  the end of the session. Signing an account in, issuing a credential, and
  changing allowlists or `acceptance_actors` stay with the owner (ADR 0087).
- **Small spend.** Probes use the configured routes and subscriptions. No paid
  or extra usage is enabled for a check, and a failed probe is not repeated in
  a loop.
- **Disruptive checks keep their rules.** A check that restarts services, such
  as `p0_p1_live`, needs the maintenance window that the
  [testing guide](../testing/README.md#dedicated-acceptance-user) names. A day
  deploy for a check still needs the owner's request (ADR 0115).
- **No approvals.** A check never answers an approval or permission request.
  A check that would need one stops there, and that part goes to the owner.
- **Honest evidence.** A result names the exact revision and its evidence
  level ([engineering baseline](../operations/ENGINEERING_BASELINE.md)), and
  stays in private evidence outside Git. Public documents get only reusable
  criteria and status. An interrupted or contaminated run is not evidence.
- **Clean up.** Test state left by a check is settled through the supported
  commands of ADR 0087 rule 5, and test topics are reset only when idle.

The owner can still run or request any live check, and can reserve a specific
check for themself.

## Consequences

- Technical live acceptance no longer waits for the owner. Status can move
  from "live acceptance pending" to accepted with private evidence, while
  intent items stay visibly pending until the owner looks.
- The agent uses the owner's test accounts with the owner's authority in test
  places. A wrong check could send a message to the wrong test topic or spend
  a few probe turns. The test-only bounds and single bounded runs limit this.
- Live model probes now also happen in agent sessions, not only on the
  owner's command. Background automation stays as model-free as before.
- Unchanged: approvals, credentials, the deploy timing of ADR 0115, the
  maintenance window for disruptive checks, and private custody of evidence.
