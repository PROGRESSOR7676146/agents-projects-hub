# Unavailable forum topic

For a closed or missing destination the original stays pending with
`topic_unavailable`. The sender skips it. The queue snapshot counts
`unavailable_topic_results` separately from retry age. Inspect queued work
and the saved original before any later cleanup. Never delete or retarget it
by title. A new identically named topic starts independently.

If the topic still exists, an authorized owner can reopen it in Telegram.
An observed reopen event resumes the rejected delivery. In the Hub private
chat, «Получить результат» returns the saved text only. If the topic was
deleted, the DM was blocked, the offer expired or the input predates owner
attribution, use the local saved-result audit. Keep the original attachments
and queue for explicit recovery. A missing DM receipt never permits a blind
resend. See [ADR 0140](../decisions/0140-unavailable-topic.md).
