# ADR 0151: Temporary topics, tasks and returning to work

Status: accepted product direction (owner decisions, 2026-12-14 to 2026-12-24).
Not implemented. The normative requirements are unchanged until the change that
implements a decision updates its owning module.
Date: 2026-12-25.
Related: [REQ-ID-004/005](../product/IDENTITY_AND_INTERACTION.md),
[REQ-CTX-001/002/008/009](../product/IDENTITY_AND_INTERACTION.md),
[ADR 0009](0009-explicit-context-no-automatic-handoff.md),
[ADR 0110](0110-read-only-topic-status-panel.md),
[ADR 0112](0112-agent-mail-between-topics.md),
[ADR 0114](0114-one-tap-new-session-with-handoff.md),
[ADR 0134](0134-topic-recipients.md),
[ADR 0138](0138-topic-worktrees-and-steering.md),
[ADR 0139](0139-provider-transcripts-as-history.md).

## Context

The owner runs several projects from Telegram for years. They give an
instruction wherever it is convenient, return after a month or switch models,
and expect the responsible agent to continue exactly the right work. The topic
list must stay short. The owner should not have to remember branches, retell
history or carry files and conclusions between agents by hand.

The problem became visible when two directions of one project shared a real
dependency. Their discussions mixed. After a short «продолжай» it was unclear
which work an agent would continue, who was waiting for an answer and where a
clarification should go. Each topic having its own worktree and branch did not
tell the owner what a topic was doing. Questions to a neighbouring project went
through General on both sides, and the owner relayed files between topics.
A lost addressee or a mixed-up answer is more dangerous than an extra tap, so
autonomy and routing accuracy are checked together.

## Terms

These terms describe the model. Storage format, tables and keys are not chosen.

| Term | Meaning |
|---|---|
| Permanent direction | A topic with a lasting responsibility for a kind of result. It may carry related tasks in turn and is never released by a timer. |
| Temporary topic | A place for separate work. While occupied it has one current goal. After a safe release it can host another task. |
| Task | What the owner wants to find and continue: meaning, decisions, results, materials, promises and links to discussions. Its name may change. |
| Stage | One stretch of work on one task in one topic. A returned task gets a new stage, possibly in another topic. An old stage never becomes current again. |
| Executor and session | The selected agent and its provider conversation. Replacing them does not end a task or cancel its promises. |
| Letter and question | A letter carries data. A request for an answer creates a separate expected obligation. Display, receipt, answer and use of the result are different events. |

## Decisions

1. **Temporary topics are reused for any task.** After a safe release, a
   temporary topic may host the next task, related or not. The owner compared
   three options: a shared feed for any task, reuse only between related
   tasks, and a new topic per task. They chose the first. Scrolling up under
   the title «Оплата» may show an earlier map discussion. A visible boundary
   between tasks is required. Sharing a feed never transfers state, mail or
   authority from one task to another.
2. **A task change is an explicit operation, not a rename.** «Начать другую
   задачу» differs from correcting a title. It needs a clean session, the
   right files, a new purpose, a mail-addressing check, an icon, a visible
   divider and a new single pin. A changed title alone does not start a task.
   A rename keeps the same work (REQ-ID-004).
3. **One Hub pin per topic: the latest plan message.** It shows the nearest
   result, progress, dependency and next step. Earlier plans stay in the feed.
   Hub never unpins someone else's pin. If Telegram did not confirm the pin,
   Hub shows the uncertainty and checks the actual state first. The earlier
   idea of two pins (purpose plus plan) is withdrawn.
4. **The direction's service document lives on disk.** It is the route to
   knowledge, constraints, tools, when to involve specialists, and how to
   verify. It is not pinned. A session reads the route of its direction, the
   last summary and the open obligations. A lost mandatory instruction is
   never replaced by a similar topic's. Until the reading rules are changed,
   the full established read order applies.
5. **Four rules for agents in topics.**
   - «Продолжай» refers to the current goal of this topic. Knowing about a
     more urgent neighbouring question does not change the addressee.
   - A neighbouring task stays with its owner. Agree a real dependency with
     them and keep doing your own independent steps.
   - When an instruction looks like a change of direction, say briefly what
     this topic is for and suggest a suitable topic, including a new temporary
     one when justified. Respect an explicit owner decision. Never redirect
     silently.
   - A substantial report names the direction, the result and the next step,
     reflected in a new current plan message. Never claim the pin was updated
     without Telegram's confirmation.
6. **The working topic owns its result.** It completes its change within the
   usual rights and checks. Strongly coupled changes stay with one executor.
   General coordinates disputed boundaries and priorities. It is not a
   mandatory integrator or a mail relay.
7. **Memory is a short current record plus on-demand search.** Full history
   stays in provider transcripts (ADR 0139). A task keeps a short current
   record: name, earlier names, the symptom in the owner's words, result,
   constraints, next step and, per stage, links, verification, open questions,
   promised answers and saved materials. Hub adds no second transcript
   archive, no parser for every provider and no automatic loading of another
   conversation (ADR 0009). Material is not saved while it is reachable only
   through a vanishing file link.
8. **Mail is data and must keep its origin.** A letter never grants merge,
   install, root, security profile, executor or approval authority. Mail does
   not have to pass through General. An answer must name its original
   question, task and stage. A name or the topic's current executor is not
   enough. Facts stay separate: queued, displayed, received, accepted, answered
   and applied are different events. A blind retry after an unknown outcome is
   not allowed. Until a separate decision on trust, spend and launches, the
   owner's press on «Обработать» stays mandatory (ADR 0112).
9. **Viewing is free, resuming never displaces.** Finding an old task from
   General does not occupy a place or start a model. Resuming opens the
   running stage or a free place. If neither exists, Hub says what blocks it
   and never displaces a working agent. Ambiguity is resolved before acting,
   never by the first match of a word.
10. **Widgets later, not instead.** The owner wants a widget in the plan
    message and a project summary in General built on Telegram Widgets, fed by
    the same data as the pins and keeping no history of its own. The
    temporary text dashboard in General is withdrawn. The current text topic
    panel (ADR 0110) and a future widget are different things. Availability in
    group topics, editing, bot rights and rate limits are rechecked before any
    implementation, and no Telegram release date is assumed.

## Rejected alternatives

| Alternative | Why not |
|---|---|
| Close every old topic | A closed ordinary topic stays in the list. Usable case by case; does not stop growth. |
| One shared «one-off tasks» topic | Mixes concurrent requests; one active turn blocks another. |
| Permanent directions only | Not every one-off task fits. Kept as the permanent part of the system. |
| A new topic per task | The list grows for years. The owner preferred reuse. |
| Reuse only between related tasks | Needs subjective classification and leaves free places idle. Not chosen. |
| Rename plus a new session as the task change | Not enough: late letters and Reply reached the new executor (see Evidence). |
| Delete a topic and rebuild history | Contradicts keeping work and discussions. Deletion is not archiving. |
| A mandatory integrator in General | Adds a queue, context transfer and a stopping point. |
| Dispatcher, model hierarchy, executor ranking, own merge queue, map of all dependencies | Permanent upkeep. One owner, an explicit question and ordinary Git are enough to start. |
| Shared synchronized memory of all sessions | Spends context and blurs project boundaries. |
| Automatic transfer of a task by a similar word | Suggesting a change and moving work are different actions. |
| Two pins, automatic archiving after inactivity | Withdrawn on 2026-12-24 in favour of one pin. A 14-day mark is only a reason to suggest a pause. |
| A copy of an external agent-coordination tool | Its wait command could see an executor finish, which does not prove the asked question was answered. Take the useful scenario, not the whole mechanism. |

A more complex option returns only when the simple one was tried, the problem
repeats on comparable tasks, the harm is measured and a reversible trial shows
a gain that covers debugging and upkeep. A risk of losing data or rights
stops work at once.

## Evidence so far

Repository level only: temporary SQLite, the real Controller, external worker,
outbox and letter senders, simulated Telegram and providers. No live Telegram.
Characterization at `3bd39dc59efd457bac9f583b7686483b41e89fd8`, 2026-12-25:

- Inside one work everything holds. After a rename, a confirmed `/new` or an
  executor change, a late letter reaches the topic's current agent exactly
  once after the owner's press. Archived sessions keep their provider session
  IDs as the pointer to history.
- Map, then «Оплата» by rename plus confirmed `/new`: four late map events
  became input of the payment session. These were a letter displayed before
  the change, a letter in flight, an answer written after the change and a
  Reply to an old map answer. A stale `/new` confirmation of the map session
  did not reset «Оплата». A new topic for the returned map had no link to the
  earlier work.
- A process interruption between the rename and `/new` left «Оплата»
  continuing the map provider session.
- Two concurrent confirmations of one `/new` card created one new session.
- A model check on the same facts: a stage boundary (with the highest message
  ID observed before it) plus a stage stamp on each letter at preparation
  classifies every late event correctly. The boundary alone is not enough: a
  letter in flight is displayed after the boundary. An answer written after the
  change without a reference to its question has unknown ownership and must
  stop, not guess. Existing facts already help: outgoing answers map to jobs
  and sessions, and handoff and `/new` buttons check the session.

## Boundaries

This record grants no runtime behavior, enabling, installation, live check or
change of trust, credentials, registration or working topics. Hub-hosted turns
and background timers stay model-free. Implementation follows the normal
requirements, ADR, review and release rules. A mock-up or a local probe is not
evidence of a working feature.

## Consequences

- Implementing decision 2 amends REQ-CTX-008. Today a pressed letter is
  admitted to the topic's current agent. After an explicit task change, a
  letter of the previous stage must not become input of the new task.
  Reply, quote, buttons and handoff controls get the same ownership check
  (REQ-CTX-006, REQ-CTX-009, ADR 0111). Unknown ownership stops without a
  hidden launch.
- REQ-ID-004 stays: a rename changes only the title. A task change is a new
  recorded operation that must be atomic, or durable and resumable.
- Decision 3 must be reconciled with the topic panel plan, whose pinning
  stage is not started (ADR 0110).
- The owner's view stays phone-first. Every technical check is run by agents.
  The owner judges only whether it is clear which task is meant and where an
  action leads (ADR 0121).

## Open questions

1. What the explicit release looks like, where a product agreement on pausing
   is needed and what happens to expected answers. The 14-day mark is a
   hypothesis.
2. Where a mail route points after reuse. Today it points to the place (a topic).
   Recommendation: keep it on the place and stamp each letter with its stage.
   Also: how to show an answer that arrives without a reference to its
   question.
3. How returned tasks get their open letters back, and what happens to the
   letters of a task that is never returned.
4. How substantial materials are kept and restored when their links vanish.
   Try the simplest store first, inside the permitted backup.
5. Which mail access between projects and personal chats is acceptable, how
   spend is bounded and who may start a continuation. Archiving a whole group
   and several groups per project are separate questions.
6. Which Telegram capabilities exist at implementation time: bot rights for
   icons and pins, hiding ordinary topics, Widgets in group topics. If ordinary
   topics can be hidden, compare a topic per task with reuse again. Do not
   drop the chosen approach silently.
7. Not yet proven: that message IDs grow strictly in a live supergroup at the
   boundary, and what happens when the final answer of the old session is
   delivered after the change.

## Next step

One bounded change, «work boundary in a temporary topic»:

- Turn the characterization into standard tests.
- Add the requirement and this ADR's amendment.
- Record a stage boundary and a stage stamp on letters.
- Make the task change one atomic owner operation.
- Refuse late events of the previous stage with a pointer to its task.

Returning open letters to a resumed task, and answer references in the mail
grammar, follow separately. The change touches state, Controller and mail. It
needs the full normative read, a GPT Astra consultation on the design and an
independent review before merge.
