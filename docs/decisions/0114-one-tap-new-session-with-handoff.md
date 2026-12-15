# ADR 0114: One-tap new session with the previous answer as handoff

Current routing: [ADR 0132](0132-one-project-recipient.md) retires new pairs; retained decisions still require a reader.

Status: accepted policy (owner decisions, 2026-11-23, 2026-11-25 and 2026-11-27);
implemented in source. Release, enabling and live Telegram acceptance are
separate.
Date: 2026-11-25.
Adds: REQ-CTX-009. Amends: REQ-CTX-002 (wording only).

## Context

Long sessions re-read their whole conversation on every turn, which is slow,
costly and risks compaction. Agents already end a large task with a short
handoff (state, open checks, next step) and recommend `/new`. The owner then
had to send `/new`, confirm it and type or paste a start message, and the
choice buttons under that last answer stopped working, because they are bound
to the old session (ADR 0097). The owner asked for one tap that opens the new
session and passes the handoff and, optionally, the chosen option into it.

The first plan carried the handoff as a separate staged file shown as a Hub-bot
document, like an agent letter (ADR 0112). That needs file tools, a new table,
display evidence and sender retries. An independent architecture consultation
(GPT Astra, high) agreed that the answer itself is the better carrier and asked
for four changes, all adopted below: rotation and first input in one
transaction, no acceptance after a manual `/new`, authority from the recorded
delivery of the control, and a default-off owner setting.

## Decision

1. **Marker.** A final answer MAY end with one exact last line `[[handoff]]` or
   `[[handoff: A | B]]` (one to five options; Hub numbers them and appends «Свой вариант», see the 2026-12-09 amendment)
   outside an open code fence. Being the last line, it cannot be combined with
   `[[choices]]` or a letter. A malformed line stays visible. Progress messages
   never carry it.
2. **Content.** The handoff is the saved visible answer of that job without the
   marker line, so the owner sees exactly what the new session receives. Its
   files and earlier turns are excluded. Forwarded files waiting in a model
   successor remain available for ordinary input. The answer and the fixed request
   must fit the ingress budgets: an answer longer than 16,000 characters gets a
   short notice instead of the control. If Hub appended its own notice to the
   answer, the marker is no longer the last line and no control appears, as for
   choices.
3. **Control.** Like choices, the Hub bot sends the control after every part
   and file of the answer: «Продолжить в новой сессии:» with «Новая сессия с
   handoff» and one «▶ <option>» per option. The outbox part stores the options
   and a short binding of the source job; the binding is a stale-reference
   guard, not authorization. Agent text can never form such a part: Hub
   escapes the control prefix in the answer, which still displays unchanged.
4. **Authority.** Only the configured owner's press acts, and only on the exact
   delivered control: the pressed Hub-bot message must be the one recorded
   delivery in the same numeric chat and topic, the last part of its answer,
   carrying that job's own binding, and the
   topic must still belong to the source project. Missing, pruned or ambiguous
   evidence refuses; there is no fallback. The request text and the option are
   rebuilt from the saved answer, never taken from Telegram.
5. **One transaction.** When the source is still active, the owner's press
   archives it, opens a successor with the same agent, model and effort, and
   admits the fixed request as its first input in one SQLite transaction.
   After a Codex `/model` selection, the same control admits the request as
   the first input of the successor already opened with the selected model
   and effort. Consecutive selections retain the original card while their
   successors stay empty. Hub records the origin and exact successor in the
   session replacement transaction and checks both again at admission.
6. **Refusals.** Later input to the source or any successor and manual
   `/new` make the original control stale. Agent switches invalidate the
   recorded model-selection chain. Work and retained
   result delivery must settle before the press, and Telegram must own the
   writer. The admission transaction rechecks these guards, so neither a
   concurrent session change nor another input can be overtaken. An earlier
   runtime may ignore the recorded origin, so the check also binds the
   successor's original row timestamp to detect a provider switch during
   rollback. The direct rotation keeps its existing durable root refusal.
   When reusing a model successor, a root or permission refusal leaves the
   control unused. Once admitted, a repeat reports the first use, including
   after restart, with the setting off or when pressed on another option.
7. **Request.** The fixed owner request records the press, identifies the
   answer as the previous agent's notes, asks to check them against the
   repository and names the chosen option as the owner's decision.
8. **Setting.** `session_handoff` is off by default and needs the Hub bot and
   the external queue and outbox. The Controller checks it at the press. Workers
   may read another configuration copy, so the sender projects the setting into
   the database at start; workers then add a short per-turn instruction and Hub
   creates the control only while it is on. `hub_deploy reconfigure` may change
   it. There is no schema change, so rollback is the previous release; a
   control already shown by a rolled-back or disabled installation is refused.

## Alternatives

- *Separate handoff file* (first plan): heavier for no gain on a short text
  handoff; kept as a later option if answers prove insufficient.
- *Two steps* (reset, then a synthetic message through ingress): a crash or an
  ingress refusal between them leaves the old session archived without its
  handoff, and another message could become the first input. Rejected.
- *Accept the press in a fresh successor after a manual `/new`*: database
  adjacency is not owner intent; the owner may have opened that session for
  other work. Rejected.
- *Automatic handoff without a press*: Hub would start model work on its own.
  Rejected (REQ-CTX-002, REQ-CTX-004).

## Consequences

- One tap replaces `/new`, its confirmation and a pasted start message, and the
  chosen option survives the session change.
- The previous answer may quote injected text from tools; it reaches the new
  session labelled as the previous agent's notes. That is provenance, not an
  injection defense, which matches the trusted-installation model (ADR 0072).
- Every turn carries a few more prompt tokens while the setting is on.
- Text-only runtimes can use it, since no file is involved.

## Verification and rollout

`tests/test_session_handoff.py` covers the grammar, the formatter, the control
after the answer from the Hub bot, the off setting, the size notice, a press
that opens exactly one successor with the answer as its first input, a repeat
press, a plain press, foreign and forged presses, the off setting at the press,
presses after later work or a manual `/new`, refusal after queued work and
under a local writer, the rollback of the whole transaction on a failing
admission, admission that refuses to rotate another session, a manual `/new` or
later input arriving between the press checks and the transaction, a used
button with the setting now off, a recorded control carrying another job's
binding, and agent text that tries to forge a control part. An independent
source review (GPT Astra, high) found two concurrency blockers and three major
issues in the first candidate; all are fixed with these tests. The model-selection
extension covers first input, restart, repeated selection, an input race, manual
reset, older-runtime agent switching and isolation from staged forwarded files. Release, enabling and owner live acceptance
are tracked in the [stabilization plan](../operations/STABILIZATION_PLAN.md).

## Amendment (2026-12-08): input absorbed into the source turn is not later input

A source turn can take in a follow-up while it runs: Codex steering writes a
`provider_job_absorptions` row and Claude stream input a `claude_input_children`
row. The follow-up job keeps a higher topic sequence, but the source turn's
saved answer already covers it. The first rule ("any job with a higher sequence
in the session is later input") therefore refused the card of a fully delivered
answer as stale, and the refusal showed only in the transient callback answer.

Decision: for the delivered source job, a higher-sequence job is **not** later
input only when durable state proves all of the following; every other later
job, and any doubt, still makes the card stale. No clock comparison is used:

- it is `completed`, has no answer of its own, and shares the source job's
  topic, session and session generation, and the source job has a saved result;
- it was absorbed into exactly the source job: for Codex the absorption names
  the provider turn recorded for the source job, the turn that produced the
  result (an absorption is written only while its parent executes, and the
  result commit leaves that state in its own transaction, so a steer cannot be
  absorbed after the result); for Claude the parent's completion was validated
  and the follow-up's terminal receipt lies inside the parent's terminal count
  (a follow-up is completed only inside the parent's result transaction).

The button check and the admission transaction use this one predicate
(`has_later_handoff_input` with the source job id, so an admission that does not
name its job keeps the strict rule). The press still refuses for a local writer,
pending provider work and a changed or foreign session, and stays one
transaction and idempotent. REQ-CTX-009 is unchanged: absorbed input is not
"later input after the source answer". Source implementation only: release,
installation and live acceptance are separate.

## Amendment 2026-12-09: numbered options and a last custom choice

Same owner rule as for `[[choices]]` (ADR 0097, 2026-12-09 amendment). When a handoff
line carries options, Hub extracts one to five, numbers them unless the agent
did, and appends «Свой вариант», so the card shows up to six «▶» buttons and
the callback index range is unchanged. A plain `[[handoff]]` has no options and
gets no custom button: «Новая сессия с handoff» already continues from the notes.
More than five options, or a numbered label over 40 characters, leaves the line
visible text.

A press of «Свой вариант» does not open a successor by itself, and amendment
2026-12-11 below replaces its handling. The labels shown on the card and on the
done mark include the number. Cards already stored keep their labels and presses.

## Amendment 2026-12-11: «Свой вариант» waits for the owner's text

Owner acceptance showed that forwarding the press to the current session as the
reply «Свой вариант» spent a model turn only to ask for the variant. This
replaces the 2026-12-09 forwarding rule (owner decision, 2026-12-11).

1. The press calls no model and opens no session. Under the same guards as any
   press (delivered control, saved answer, no later work, Telegram writer, active
   session still the one that wrote the answer) Hub spends the card, marks it
   «✓ ▶ Свой вариант», answers «Напишите ваш вариант одним сообщением» and leaves
   one passive mark for the topic.
2. The mark is two append-only `observed_callbacks` rows (`hwait:` opens,
   `hwend:` closes), so there is no schema change and an earlier release ignores
   them. It has no expiry, never blocks the queue or a session and survives a
   restart. A topic has at most one pending mark: a newer press supersedes an
   older one.
3. The owner's next plain text in the topic is the variant. The productive
   ingress path hands it to the card again, which rebuilds everything from saved
   state and repeats the guards. One transaction then archives the source and
   admits as the successor's first input the saved answer, the numbered options
   exactly as on the buttons (without the custom one) and the text verbatim, as
   data. Hub confirms the accepted text in one line. The text is the owner's real
   message, so duplicate delivery is idempotent.
4. Any other input withdraws the mark: a command, a stop, a forwarded message, a
   press of any button. A message with attachments or without text is not taken
   as the variant; Hub reminds once and keeps the mark, and the message proceeds
   as ordinary input. A transient refusal (running work, local writer) keeps the
   mark and asks to send the variant again. A card that went stale voids the mark
   and the text is ordinary input. A variant too long for the first message is
   refused and the mark kept.
5. The mark grants nothing: it only decides where the owner's next text goes,
   and the same text typed at any other time would be ordinary input. Wrong
   routing is visible, because Hub shows the accepted text before the successor
   works.
6. Rollback: the earlier release leaves the rows unused and a card pressed there
   forwards «Свой вариант» as before.

7. Hardening from the independent review (GPT Astra, high). The mark is opened
   before the card is spent, so a crash between them leaves a usable card. The
   text path rechecks the setting and requires the exact source session to be
   active; otherwise the mark is void. A failed durable admission raises the
   retryable acceptance error, so Telegram redelivers the text and the mark
   stays. The prompt, the keyboard edit and the callback answer are independent
   best-effort calls. An update another identity already recorded cannot
   withdraw a newer mark. For `[[choices]]` an already admitted numbered answer
   wins over a late custom press. A second review round (same reviewer, blockers
   only) added: each opening has its own numbered key, so a card whose earlier
   mark was withdrawn can open a new one; the setting is rechecked before any
   other guard; a text with a message id below the card's was sent before the
   owner saw it and is ordinary input; the `[[choices]]` prompt is independent of
   the keyboard edit and the callback answer too.

Known limits, accepted: the callback and the text arrive through different bots,
so a text typed between the card and the press but delivered after the press is
taken as the variant (Hub shows the accepted text, and the owner presses the
button first in practice); the check that a forward was already recorded and the
withdrawal of the mark are two adjacent statements, not one transaction; the
confirmation line is best effort and not persisted with the
admission.

Costs accepted by the owner: the previous session no longer clarifies the
variant; the successor, which receives the whole handoff, does.

## Amendment 2026-12-14: choose the primary when a satellite wrote the answer

The old control is conditional on the author being active. Under a satellite
answer that looks like a silent failure. Hiding it loses a useful action;
quietly promoting the author or passing notes to the current primary spends
work in the wrong conversation. The owner chose an explicit two-agent action,
not another provider switch and not a new collaboration role (REQ-CTX-009).

- The original single-agent and empty `/model` successor paths stay separate.
  For a satellite the Hub bot names both agents, the current primary, and the
  cost: the unchosen agent must first close out. With options the first press
  selects only a recipient; the next chooses the generic start, an option, or
  a wait for the owner's own text. Without options the named press is final.
  A normal switch, report, timer or recovery probe cannot authorize either job.
- Reuse the existing outbox envelope with a **different binding** derived from
  the saved answer, job, project, numeric topic, root, both session generations,
  provider bindings, selections and routing epoch. Old readers cannot match it
  to a single-agent job. New readers never reinterpret an old job binding.
  Recheck the entire delivered outbox proof, current pair, local selections,
  writers and later topic work inside admission. A switch away and back changes
  the epoch. Only proven input absorbed by the source turn and, on the second
  leg, the exact authorized closeout are exempt from the later-input guard.
- The final owner input claims the card and queues an ordinary FIFO job in the
  **other** existing session under the same immediate transaction. Its payload
  is a fixed closeout instruction, not the handoff, variant or files. A typed
  variant is the original local control input, not the worker payload. Another
  authorized sender receives a durable refusal, not the selector's wait. An
  unconfirmed database commit holds the input offset for redelivery; the
  committed input claim prevents repeating the closeout. A terminal refusal
  claims the text and closes its wait atomically so redelivery cannot fall
  through to the primary. The closeout receives no mail or handoff prompt,
  cannot absorb follow-up input,
  and its report generates no follow-on handoff or reply choices. The two jobs
  use the regular admission, writer, worker, root exclusion and delivery rules.
- `runtime_checkpoints` stores a passive choice, a switch epoch and the single
  pending leg keyed by the closeout job, not free text or provider credentials.
  The job's unique key binds the card, role, option and pair. After a fully
  processed Telegram update batch, only the Controller drains explicitly
  requested work. It invokes no model itself. Successful execution requires
  a nonempty report ending in the exact separate line «Завершение подтверждаю.»
  and complete delivery receipts. This is the agent's attestation, not independent
  verification of its filesystem work. A statement in any other turn has no effect.
- After fresh project resolution, the Controller rechecks the intent, delivery,
  saved source and both sessions. One HubState transaction consumes the intent,
  archives exactly those two sessions, updates the primary, and queues one first
  message in the chosen agent's fresh generation. The delivered report's numeric
  message ID identifies this synthetic input; the report and earlier history are
  not copied. A savepoint rolls back both archives on refusal. An uncertain
  commit is read back via the checkpoint, never by repeating the closeout.
  Failure, indeterminacy, disabled policy, stale proof or unconfirmed report
  stops the sequence. No automatic fallback or assumption of successful cleanup.
  Telegram edits are best effort, not authority. Refusal diagnostics use reason,
  topic and card IDs only. A transient pre-admission refusal keeps the card.

No schema, service, configuration, credential or default changes. The previous
release ignores the dedicated checkpoints. As for other work, drain before
changing releases; never downgrade with a closeout outstanding. Verify both
choices, custom text, callback loss, unknown execution, rollback of both session
changes and restart in `tests/test_paired_handoff.py`. A real two-agent delivery
and operator acceptance are separate from automated evidence.
