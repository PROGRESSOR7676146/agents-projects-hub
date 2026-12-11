# ADR 0097: Reply choices as Telegram buttons

Status: accepted, 2026-11-09. Source implementation is separate from installed acceptance.

## Context

The Telegram contract asked providers to state "option labels suitable for
inline buttons", but no component turned them into buttons, so the owner saw
only text. REQ-UX-006 required that such buttons stay persisted and bound to the
owner, topic and session, and that model-supplied commands never execute.

## Decision

A provider ends a visible answer with one last line `[[choices: A | B]]`: 2–6
distinct printable labels of at most 40 characters, none starting with `/`
(so a button cannot issue a Hub command), outside an open code fence.
Hub removes a valid line from the answer; an invalid one stays visible text.

The labels travel with the formatted answer and become one extra final outbox
part after every text part and file, bound to the job's Hub session by a short
public digest. The final sender delivers that part as a short prompt with an
inline keyboard through the Hub bot, because callbacks reach only the bot that
sent the message and the Controller polls the Hub bot. No schema change is
needed; an older release shows the stored part as text.

A press is handled by the Controller after the usual sender authorization and
topic resolution. The label is read from the pressed message itself. The press
must name the topic's current Hub session (after `/new` old buttons are refused),
and the first press per message wins through the persisted callback claim. The
keyboard is then replaced by one "✓ label" mark and the label enters normal
ingress as the sender's ordinary text reply. A press therefore grants nothing
beyond typing the same words: no command, path, approval or authority comes
from the model or the button.

## Consequences

- Choices work in project topics. Direct-message choices are not implemented.
- Buttons are sent by the Hub bot while the answer comes from the provider bot.
- A failed keyboard edit leaves stale buttons visible; the claim still refuses them.
- After a crash between admission and the claim, admission deduplicates a later
  press and the mark shows the label that was actually admitted.
- An expired callback query is acknowledged best-effort and never fails the press.
- Installed and live Telegram acceptance remain pending.

## Amendment 2026-12-09: numbered options and a last custom choice

Owner request: every choice among several options ends with «Свой вариант», and
the options are numbered or lettered so the owner can refer to them.

Hub enforces this when it extracts the line, not the model. A provider offers 2–5
options. Hub numbers them `1. …`, `2. …` unless one already starts with a number
or letter marker (`1.`, `A)`), and adds «Свой вариант» as the last label, so a
valid line always yields 3–6 buttons. A provider-written «Свой вариант» is not
duplicated. A line whose options are fewer than two or more than five, or whose
numbered label exceeds 40 characters, stays visible text as before; the contract
asks for labels of at most 36 characters. The rule applies to every choice line,
including a yes/no pair.

A press of «Свой вариант» was an ordinary reply that the agent answered with a
question (replaced, see below). Stored parts from earlier releases still parse and still work. `[[handoff]]`
continuation options follow the same rule (ADR 0114, same amendment date).

## Amendment 2026-12-11: «Свой вариант» asks for text without a model turn

The press no longer reaches the agent (owner decision). Hub spends the choice
(`choice:` record), marks it «✓ Свой вариант», answers and posts one line asking
for the variant. No state is kept: the owner's next message reaches the agent as
ordinary input exactly as if typed without the button, and the contract no longer
tells the agent to ask for the variant. A repeat press reports «Выбор уже сделан».
For `[[handoff]]` the same press waits for the text and opens the successor with
it (ADR 0114, amendment 2026-12-11).
