# ADR 0068: Proven-not-sent Telegram delivery retries

Status: bounded retry scope; exact source review/publication belongs to its PR.
Date: 2026-10-14.
Owner: Hub maintainer; product decision owner: repository owner.
Verified source base: `525f105`.

## Context and decision

The conservative policy in [ADR 0060](0060-final-and-progress-delivery-certainty.md)
parks an attempted send without a positive receipt unless Telegram rejects it.
Initial DNS/TCP connection failures transmit no HTTP request, but an exception
class alone does not prove their phase: the same error can occur after a
redirect, proxy CONNECT, write or read. The owning contract amendment is
[REQ-QUEUE-005/013](../product/DURABLE_QUEUE_AND_CONTROL.md).

The default urllib transport owns one fresh in-memory witness per call.
Both HTTP and HTTPS handlers wrap native connection creation and send, sharing
the witness across all redirects and proxy steps. Only an OSError from initial
socket creation before any HTTP send produces the typed not-sent error. Native
TLS verification, proxy handling, redirects and request timeouts remain in the
standard library. The API adapter binds projection to the exact default opener
captured for that request; a custom opener or retry wrapper cannot supply proof
by raising the same private error type. A custom opener has no inferred phase proof. The witness is
not a reusable permission, persistent control or exactly-once delivery claim.

The shared classifier returns `proven_not_sent`, `proven_rejected` or `unknown`.
Final text/documents in embedded and external senders, progress and independent
task notices use their existing retry transactions, attempts and backoff.
The send-start fence still commits before transport; only a proven failure
allows its existing retry operation to clear it. Multipart prefix receipts and
spool references stay intact. There is no schema change or second transaction
owner. Receipt-commit faults never use the transport classifier.

The small transport module owns only native attempt evidence. The Telegram API
adapter owns bounded error projection; delivery helpers own classification use;
existing domain facades and HubState retain SQL/transaction ownership. Provider
invocation and artifact cleanup owners are unchanged. No hotspot receives a new
responsibility, so a broad Controller/state extraction is unwarranted here.

## Amendment 2026-11-07: short connect limit and immediate unsent repeats

Some hosts stall about one TCP connect in ten while DNS answers at once; the
request timeout then expired before the not-sent proof, delaying deliveries and
failing chat actions and the alert check. The default transport now gives the
initial socket connect its own limit of at most 3 seconds and restores the
request timeout for TLS, send and read. Within one call it repeats up to three
attempts, each with a fresh witness, and only while the previous attempt raised
the proven not-sent error; any transmission, redirect or later failure ends the
call as before. Each attempt uses its own copy of the original request, because
urllib changes a request while applying a proxy and a reused one would lose its
HTTPS tunnel. A stalled call now costs at most three connect limits before it
fails. The delivery
fence, attempt caps and backoff are unchanged, and a custom opener still gets no
repeats or proof.

## Advisory activity exception (2026-12-29)

A repeated connect for an expiring indicator can delay an answer that arrives
during the request. Only `sendChatAction` (groups) and `sendMessageDraft`
(private chats) now use one attempt each, with the existing two-second socket
timeout. This is not a total request deadline. Admission and inline turns
use the same single signal as external refresh.

Each process schedules its own optional activity in memory. Healthy refreshes
wait four seconds after completion. A failure delays the next refresh for that
active destination by at least 30 seconds, respecting a longer Telegram
`retry_after`. Flood waits cover the bot's other indicators in the sender.
Initial signals pause on that ingress bot and inline refresh pauses for that
turn. Restart forgets advisory timers. No missed updates are replayed.

The sender checks durable work between indicators. It records the first failure
and summarizes failures, exact-destination recoveries, longest recovery time
and still pending failures over five minutes or at shutdown. A disappearing
destination does not count as recovery. Diagnostics are best effort. Delivery
retries, receipts and health follow their existing rules.

## Limits and next trigger

Crash before saving the proven retry, expired/stale ownership, TLS failure,
write/read failures, HTTP5xx, malformed success and uncertain receipt commit
retain the existing unknown policy. Neither current network recovery nor this
source change releases historical unknown rows. Notice FIFO bypass, ledger
dispositions and session/root/control authority remain separate work; this
increment implements none of them. Hermes PTB notice certainty remains unchanged.
Existing attempt caps and notice-obsolescence rules still apply: retries consume
attempts, and exhaustion follows the existing terminal delivery-failure policy.
This increment adds no unlimited outage retry or stale-notice policy.

Offline tests use real urllib/http.client orchestration with fake sockets and
temporary SQLite state. They must cover initial DNS/refusal/timeout, text and
documents, post-connect ambiguity, redirects, proxy CONNECT, native TLS settings,
persisted cooldown after restart, prefix/spool retention and independent notices.
Canonical exact-revision gates and independent review precede publication.
Live deployment/Telegram acceptance needs separate owner authorization.

Next trigger: exact-source review/publication, then owner integration and a
separately authorized rollout. This source increment may close when gates pass;
publication does not establish live recovery or complete the wider delivery work.
