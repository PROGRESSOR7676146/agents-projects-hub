# ADR 0126: A standing per-topic policy to continue past an unknown final delivery

Status: accepted pilot, 2026-12-10 (owner decision 2026-12-10, "pilot of item 1").
Source implementation is separate from installed acceptance. Amends
[ADR 0061](0061-owner-delivery-hold-dispositions.md) and
[ADR 0063](0063-delivery-control-reconciliation.md) for finals only;
[REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md) owns the contract.

## Context

An answer whose Telegram delivery ended uncertain stays `unknown`. It blocks every
later request in its topic and every session control (`/new`, model and agent
change, `/local`, `/return`, connect/adoption, relocation) until the owner records
a per-answer decision for the queue (ADR 0061) and a second, separate one for the
controls (ADR 0063). In daily use this became manual rescue: the owner repeated the
same decision for answers that were almost always delivered, and a queue-only
decision alone leaves the controls blocked for good.

Auto-resend was dropped for this release: it needs a second outbox row per job,
which the schema does not allow, and a resend cannot be proven duplicate-free.

## Decision

1. **Setting, not evidence.** Schema 63 adds `topic_delivery_policies` (one row per
   topic: enabled, mode, authority `local_owner_cli`, time) and an append-only
   `topic_delivery_policy_changes` log. No row means off, which is the default and
   the state after migration. Only the local `delivery-policy` command writes it:
   preview by default, `--apply` with `--enable` or `--disable`, topic selected by
   numeric chat and thread. No Telegram setter exists in this decision.
2. **One read predicate.** `standing_final_release(outbox)` is true for a row that
   is `unknown`, has purpose `provider_result`, no lease, a `result_ready` job with a
   saved result and a reply target, and the same numeric chat, thread and sender as the
   topic whose policy is enabled; the destination must be one the notice can address. It is added to `outbox_delivery_hold_released` (queue, widget,
   outcomes, counts) and to `final_control_reconciled` (session controls, adoption,
   relocation, lane and scope guards, job-level control predicate). Legacy rows,
   execution notices and progress deliveries never match.
3. **Nothing is rewritten.** The row stays `unknown`; no receipt, attempt, hold
   disposition or control disposition is created; nothing is resent and no provider
   work repeats. Raw unknown counts and the incident stay visible, and a separate
   count reports rows released by the policy. Preview and retry text report such a
   row as released without claiming a per-answer decision.
4. **Visible gap.** While a policy-released answer stays unconfirmed the Hub sends
   one separate notice (`delivery-gap:<outbox>`, kind `delivery_wait`): the answer is
   saved but unconfirmed, work continues, nothing is resent, reply `/delivery` for a
   private copy. It is deduplicated, suppressed if the policy is switched off before
   its first send, and uses the existing exact-warning reply and private-copy flow,
   whose lookup now accepts both notice keys.
5. **Kill switch, prospective only.** Disabling removes the standing branch from every
   later guard evaluation, so a row that is still unknown blocks the topic again. It does
   not cancel work already admitted or a successor already leased, does not undo an
   accepted session change, and does not revoke any per-answer decision the owner
   recorded. The log keeps who changed what and when. A gap notice suppressed before its
   first send may serve again after a later enable; an attempted or delivered notice
   keeps its key and is never revived.
6. **Not weakened.** Stop requests, owner and native holds, local writers, capacity,
   the one-active-turn lane rule, native uncertainty, indeterminate provider outcomes
   and progress or execution-notice delivery keep their own guards.

## Consequences and limits

- A wrongly assumed "not delivered" is now a quiet gap: the notice and the copy
  command are the only recovery, which is why the policy is per topic and off by
  default.
- Enabling is a trust decision recorded by local owner authority only. It adds no
  Telegram authority and is not same-UID authentication.
- Schema 63 binaries cannot be opened by schema 62 executables. The migration takes
  a private backup first; rollback is a schema-62 executable with that backup, and a
  backup never overrides later accepted writes.
- Whether this removes the owner's rescues is measured in use, not assumed: the
  Hub journal shows few blocking episodes, so another cause may remain.

## Verification

Tests cover the predicate on and off per topic, other topics, destination and purpose
and result mismatches, queue and sender continuation without resend, control guards
(lane, adoption, activation), counts, the notice and its private copy, the CLI, the
setter, and the 62-to-63 migration with backup, DDL fault, fresh/upgraded equality
and refusal by a schema-62 binary. Publication needs canonical validation, the
privacy scan, exact-head hosted checks and an independent review (state, trust
boundary, schema). Deployment is a separate decision on an exact revision.
