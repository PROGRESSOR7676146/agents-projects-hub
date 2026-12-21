# Unavailable forum topic

A confirmed rejection leaves the original delivery failed with
`topic_unavailable` and its real attempt count. The saved job remains
`result_ready`. The sender skips it. `unavailable_topic_results` counts
unresolved cases separately from retry age. Never redirect by name.

If the topic exists, an authorized owner can reopen it in Telegram.
An observed reopen resumes the rejected delivery. If that update reached
Hub before the rejection committed, another close and reopen may be needed.
The Hub DM button «Получить результат» returns the text only. There is
one offer per original, including across repeat closures. Missing DM evidence,
a changed binding, an expired button or unknown authorship requires inspecting
the local saved result. Preserve the spool. Never retry an ambiguous DM.

## Permanent loss

Use the existing [local delivery control](DELIVERY_CONTROL.md) for the
exact failed final. It works without the deleted topic or a private notice.
Preview is read-only. If there is any unfinished successor, apply is blocked.
Inspect it with the queue audit. Do not release the wait to run queued work
against a missing destination. An agent can cancel an explicitly abandoned
queued or retry-wait job separately through `HubState.cancel_provider_job`.
Never infer that decision from deletion. Other unresolved work retains
its own recovery procedure.

After resolving the tail, obtain a fresh preview. Explicit acceptance of
that exact snapshot reconciles the delivery control wait and disarms
reopen and copy. It preserves the original rejection, session, history,
files and actual attempt count. A stale preview, including one taken before
the queue changed, refuses. See [ADR 0140](../decisions/0140-unavailable-topic.md).
