# ADR 0124: Model menus learn from real turns

Status: accepted, 2026-12-05 (owner decisions 2026-12-02, 2026-12-03,
2026-12-04 and 2026-12-05). Replaces the hiding rule of ADR 0120 part C and
completes the refusal notice ADR 0122 announced for Claude. Source
implementation is separate from installed acceptance.

## Context

Since ADR 0122 the menus list every model the route serves. The route's model
list is not the account's entitlement: on one installation the Claude menu
led with a model whose every turn failed with "Usage credits are required for
this model", and nothing remembered that. The owner wants the Hub to keep its
menus right on its own (2026-12-03), decided that unusable models are not
hidden and that a refusal passes on the provider's own reason (2026-12-04),
and chose automatic model checking as the next step (2026-12-05).

ADR 0120 part C planned that a new session's first real turn is the check for
a model, with no extra request, and that a definite refusal hides the model.
The 2026-12-04 decision removes the hiding.

GPT Astra was consulted (2026-12-05) and agreed with changes, which this
decision includes: learning from real turns needs no inference exception;
evidence ages by time because entitlements change without a version change;
transient failures prove nothing; a refused model is marked, not diagnosed;
the reason shown is a vetted provider field or nothing.

## Decision

**Evidence comes from turns the owner already ran.** The menu reads the
existing job records of the agent: no extra request, no new store, no
inference. For each model, the newest definite outcome within seven days
counts:

- *Working*: a completed turn (or one whose answer awaits delivery) whose
  recorded model is the requested one, reported by the provider where the
  adapter reports one. It is dated by its answer, not by a later delivery.
- *Refused*: a turn that failed with a model-specific refusal code. Today these
  are Claude's `claude_model_unavailable` (usage credits required) and
  `claude_model_not_found`; the Hub starts Claude without a fallback model, so
  the refusal belongs to the requested model. It is dated by the terminal
  failure. Codex and Antigravity have no adapter-tested
  model-refusal classification yet, so their models only gain *working*
  evidence.
- Everything else, such as a limit, an overload, an outage, a timeout, an
  authorization failure, a stop or an uncertain end, records nothing and
  leaves the earlier outcome in place.

Evidence older than seven days no longer counts, so the model is unverified
again; nothing requests a check when that happens. Outcomes are per agent:
each agent has its own route and account. The direct-chat menu of an agent
reads that chat's own state, the topic menu the Hub state.

**The menu ranks; it hides and blocks nothing.** The topic's current model and
the configured default come first, even when refused, then working models,
then unverified ones, and recently refused ones last, each group in the
catalog's own order. A refused model keeps its button with a ⚠️ mark instead
of the "new" mark, stays selectable and can be retried deliberately. Below the
buttons the menu names every refused model on that page with the date and,
when there is one, the vetted provider sentence. Membership, the route check,
the "new" mark and selection validation are unchanged. The order is computed
for each page view, so a turn that completes between two page views can move a
model across pages; reopening `/model` shows the current order.

**The refusal notice passes the provider's sentence.** For a Claude model
refusal, the failure notice adds the provider's own words after "Ответ
провайдера:" only when they contain an exact sentence from a short list of
vetted provider sentences that carry no account, organisation, request or
credential value; today that is "Usage credits are required for this
model.". Any other provider text is neither quoted nor stored, and the Hub
never substitutes a guessed reason. The vetted sentence is stored as the job's
error detail, and the menu repeats only a stored sentence from the same list.
Limits, capacity and other failures keep their existing notices.

**No background inference.** The safety invariant stands: monitors, timers and
health checks invoke no model. Checking a model before anyone uses it (a
minimal request from the Hub itself) would need a separate owner decision that
amends AGENTS.md, maintenance rule 8, ADR 0121 and REQ-QUEUE/REQ-CMD-002A, with
the bounds GPT Astra set on 2026-12-04: a separate default-off one-shot, a
kill switch, a durable budget, a tiny fixed request to the loopback route, no
retries or paid spillover, and route evidence that never erases a real-turn
refusal.

## Consequences

- A model that fails for the account sinks to the bottom of its menu after its
  first refused turn, with the provider's words, and returns to the
  unverified group after seven days or to the working group after a success.
- The first turn on a never-used model can still fail; the owner then sees the
  provider's reason and the menu learns. Models of Codex and Antigravity are
  not marked refused until their adapters classify model refusals.
- One indexed read of the agent's recent job rows per menu page; no new state,
  no migration. A failed read shows the menu unranked.
- New vetted provider sentences need a code change; until then a refusal is
  marked and dated without a quote.
- The 2026-12-02 plan for a `models check` command with an explicit `--live`
  mode after stack updates (ADR 0120 part C, first bullet) is unchanged and
  still planned.
