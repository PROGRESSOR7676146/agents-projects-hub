# ADR 0147. Decide a disputed delivery from any current warning

Accepted for source, 2026-12-24. Amends [ADR 0136](0136-topic-part-recovery.md)
and [ADR 0093](0093-hub-owner-delivery-hold-recovery.md) for new warning
buttons only. [REQ-QUEUE-005](../product/DELIVERY_AND_RECEIPTS.md) owns the contract.

## Problem

A saved answer can have a confirmed text, an upload of unknown outcome and a
control that has never been sent. Later inputs can wait indefinitely if their
notices suggest that recovery requires local access. Releasing FIFO alone
still prevents the owner using the latest new-session button after work drains.

## Decision

The external sender renders the warning and reminders from the same verified
attempt. Each has its own capability and must have a positive Hub message
receipt. One accepted choice retires every copy of that offer. Continue
declines further sends. Resend permits the existing fenced copy and eligible
suffix. Both choices release the matching FIFO and topic session wait at
acceptance. A private text export has neither effect. Historical queue-only
decisions and old copy-only buttons retain their original meaning.

Schema 67 adds a card table without backfill. The existing migration runner
owns backup and atomic upgrade. A card refers to the original recovery snapshot
and one lifecycle notice. Its epoch follows the rotating offer. The delivery
facade owns one immediate transaction for the exact receipt, project, bot,
owner, topic, expiry and snapshot checks, the unique decision and the recovery
transition. No Telegram operation runs under that lock. The sender retires
receipted reminders individually with bounded edit retries. Failure to edit
cannot revive an action. Late receipts stay in the ledger. Once a decision
owns the suffix the normal outbox cannot also schedule it.

The session and FIFO predicates recognize the new decision separately from
verified recovery. Raw unknown history, relocation, native ownership, drain,
stop, root and approval gates retain their own rules. No policy is enabled.
A session change still needs its usual independent checks and owner action.

## Qualification

Exercise both choices from a later reminder with two queued inputs, restart,
a missing copy receipt and a new delivered handoff. Verify late confirmation,
duplicate and foreign presses, expired controls, private export, lost first
warning and failed migration. The installed sender and Controller need a
matching schema-67 rollback build and archive compatibility check before an
attended upgrade. A schema-66 binary refuses this database.
