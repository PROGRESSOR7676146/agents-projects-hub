# ADR 0136. Recover missing parts in the original topic

Status: accepted in source, 2026-12-17. Amends [ADR 0126](0126-standing-topic-delivery-policy.md)
for saved provider finals. [REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md)
owns the contract. Live acceptance is separate.

## Why

A Telegram upload can time out after the server accepted it. The Bot API has
no send idempotency key or general lookup by a client request ID. Reopening
the same outbox would discard evidence and could repeat a confirmed prefix.
Queue consent and the standing policy answer whether later work may proceed.
Neither tells us whether a particular file arrived. A private text export
cannot fill the gap in the conversation.

## Decision

Keep the existing one-outbox-per-job constraint. Keep normal sends, proven
rejections, proven pre-send failures, stale unattempted leases and exact late
receipts on the normal delivery path. Its durable retry budget, cooldown and
spool validation already cover network recovery.

Use the delivered Hub warning as the control surface. The external sender includes
the action in the first warning, then binds it only on a positive warning
receipt. A lost edit cannot hide this first button. For older warnings or a
later gap the sender updates the same message. The newest source attempt
retires older edit work for that message.
If a rollout is reversed before Telegram confirms the first warning, its
provisional token has no authority. On return, the sender may bind the first
positive receipt of a conventional wait or gap warning for that exact answer
if the original warning is unknown or superseded. It must preserve the
original notice, recheck the snapshot, owners and bot, and rotate the token.
Consent, a send fence or a prior positive warning binding forbids this change.

The action is bound to a verified v1 prefix, the latest exact fenced attempt,
the complete ordered saved answer and the numeric destination. The Controller
checks the owner, Hub identity, registered project, root, message and snapshot
under the existing ingress and state boundaries. Only the sender uses the
resulting delivery authority. A policy change, queue release or changed active
session cannot make the file disappear. A changed project binding invalidates
the action.

Schema 64 adds a recovery record keyed by source attempt, a separate attempt
ledger and an outcome ledger. The existing migration runner owns backup and
the atomic additive migration. The delivery facade supplies HubState's immediate
transaction to TopicRecovery. It serializes callback acceptance, send fences,
late-receipt reconciliation and positive outcomes. No network request holds the
SQLite lock. A unique copy fence consumes the one allowed attempt even if the
sender dies before HTTP or Telegram explicitly rejects the copy. This deliberately prefers uncertainty to a second
copy. Safe failures of never-delivered trailing parts have a separate bounded
budget. The journal retains the actual sender, part, rendered payload digest,
original binding, consent and receipt. An unanswered fence means unknown.

An exact late original receipt wins before the copy fence. If a historic
decision pins the source, recovery can use that proof and send only the
untouched suffix. Once a recovery send is fenced, normal receipt projection
cannot also schedule the suffix. An in-flight copy cannot be recalled.
Completion releases only the matching delivery wait through the existing
predicates. The source stays unknown and supplies no new Reply, assessment,
approval, writer or cleanup proof. Its spool remains required by archive
inventory. A failed cosmetic edit cannot change queue authority.

A never-sent choice card requires the current Telegram-owned session. An
ambiguous original keyboard could already have been pressed. Replacing it
with another actionable message would allow a second choice. Such controls,
expired choices and controls requiring an original terminal receipt get a
plain explanation without new authority.

## Checks and rollout

Exercise the real Controller, external sender, SQLite and spool with simulated
Telegram in `tests.test_topic_recovery`. Check the populated upgrade, failure
rollback and previous binary refusal in `tests.test_topic_recovery_migration`.
Before a separate installation, qualify a schema-64 rollback artifact, archive
consumer and sender/Controller pair together. A schema-63 binary cannot open
schema 64. Do not restore the migration backup over newer writes. Verify the
warning, same-topic file, tail, queue and status edit on a disposable forum
topic only under separate live authority.

## Amendment for new warning buttons

[ADR 0147](0147-delivery-warning-actions.md) governs the new per-message
actions and their immediate effect on queue and session checks. Legacy
controls and recorded decisions keep their existing scope.
