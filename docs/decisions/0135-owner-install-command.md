# ADR 0135 — One owner press requests one prepared Hub installation

Accepted 2026-12-16, amended 2026-12-18 after architectural consultation.
Amends the trigger in the [restart procedure](../operations/HUB_RESTART.ru.md).
[ADR 0115](0115-owner-requested-day-deploys.md) and nightly selection keep
their independent gates. REQ-OPS-010.

The owner asks in ordinary language. A shared provider server need not be a
child of the worker. An agent can ask for preparation but cannot authorize a
restart. A prompt, a staging path and a model-generated keyboard prove neither
origin nor approval. Replace the typed command with one Hub button. No second
confirmation. Retire text activation, including the patch shorthand.

Keep the feature off by default. Preserve the old exact-topic ceiling on
upgrade. A separately approved, mutually exclusive `request_topics: true`
pins the same numeric owner, registered project and chat, allowing the topic
of the request. Read one executing job in that group with fresh worker
ownership and immutable Hub ingress. Refuse ambiguity or a changed execution
before publication. This identifies a destination, not the invoking process.
Send as a required reply to the original message. Verify Telegram's returned
reply, including its author. General requires explicit stored topic 1 and
matching forum evidence on both messages. Never redirect a missing topic to
General. No source text or identifiers selected by the model enter this lookup.

One reviewed preparation entry runs under independent supervision outside
the restart set. It takes an exclusive lease, qualifies the latest stable
release, checks rollback and rehearsal evidence, pins the running Controller,
and binds a private one-shot listener before publishing. No new permanent
poller. The installation supplies verified tools, revocation checks, observer
and fixed launcher. Schema changes need independently verified forward and
rollback releases and recovery rehearsal. Refuse missing evidence. A first
supporting release uses an already approved bootstrap path.

The installer sends one exact Hub-bot keyboard and verifies its receipt.
Bind a fresh opaque token to the route, full offer including plan digest,
and original request. Keep the exact bot message ID in memory.

Owner amendment, 2026-12-18. The age of a message says nothing about when
the owner pressed its button. Remove both the card countdown and the prepared
offer timeout. Signal verified publication so the foreground command can end.
Only the independent supervisor keeps waiting, with one offer and a separate
preparation lock. It holds no deployment lock or worker lease. Withdraw before
replacing an offer. A lost listener or Controller invalidates it permanently.

Telegram supplies no press timestamp. Require a positive answerCallbackQuery
result for this exact press before sending the notice. An old queued callback
that Telegram refuses cannot launch anything. Bound the local exchange and
the time from connection through submission, including machine suspend.
Re-read the latest stable tag and revision, configuration and saved plan after
the press. A change requires fresh preparation. Never retarget the button,
resume an old grant or automatically republish.

Only the central Controller claims the owner's callback via HubState and
checks the accessible original card against the live offer. On the private
Linux sequenced packet connection the installer checks the kernel peer
against the pinned Controller incarnation. A fresh challenge binds both
responses. Durably fence the bot/update and plan separately before the
Controller sends its notice. Require a positive receipt for that exact
bot, text and numeric destination. Record it, recheck identity, freshness
and plan, then hand the live admission to the fixed launcher once. A
partial fence can cost a plan. Never import evidence as work, re-pin after
a restart or retry uncertain submission. No provider approval, schema
change to HubState or additional model call.

This is the trusted personal installation of ADR 0072. It does not defend
against a hostile process with the same UID. Source publication neither
installs a listener nor broadens trust. The worker-owned installation path
retains its own proof requirements.
