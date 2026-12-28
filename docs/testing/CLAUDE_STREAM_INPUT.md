# Native Claude streamed-input characterization

The original mode is an offline protocol characterization. An additional owned
runner mode exercises the product pipe and receipt parser against the same
fictional server. Neither is live Telegram acceptance. Owning behavior remains
[REQ-ROUTE-010](../product/IDENTITY_AND_INTERACTION.md#message-semantics).

## Reproduce

Use a standalone Claude Code binary, its exact SHA-256 and its matching version
string. The fixture recognizes 2.1.296, 2.1.316 and 2.1.357. It never infers
the expected version from the executable.

The host also needs `/usr/bin/bwrap`, permitted unprivileged user/PID/network
namespaces and `/usr/bin/python3` at least 3.10 inside the fixture. The ordinary
source suite requires Python 3.11 or later. Ubuntu AppArmor may deny namespace
creation; an unavailable prerequisite is a failed required native run, not evidence
about the CLI or Hub. Without the executable variable, developer environments
skip the native run; the require flag turns that absence into a failure.

```bash
HUB_NATIVE_CLAUDE_FIXTURE_EXECUTABLE=/home/example/tools/claude \
HUB_NATIVE_CLAUDE_FIXTURE_SHA256=EXACT_BINARY_SHA256 \
HUB_NATIVE_CLAUDE_FIXTURE_VERSION='2.1.357 (Claude Code)' \
HUB_NATIVE_CLAUDE_FIXTURE_INPUT_MODE=host-policy \
HUB_REQUIRE_NATIVE_CLAUDE_STREAM_INPUT_TESTS=1 \
PYTHONPATH=src:tests python -m unittest -v tests.test_claude_native_stream_input
```

The fixture copies and pins the supplied binary, then uses an empty filesystem,
network and PID namespace. It exposes only system runtime, a disposable project
and fictional local Messages server. Real credentials, provider routes, Hub
state, Telegram and installed services are absent. The server permits three model
requests for serial tools and two for each other scenario, with retries disabled; there is no remote inference.

The two original scenarios send the correction after the first model request reaches the server
and before its scripted response is released. The first case returns a Read
tool call; the second returns a final text answer. Stdin remains open until the
expected one or two terminal records have actually been read; only then does
the fixture send EOF. Writing the correction does not synchronize native
consumption: its position is established by the resulting receipt/request trace.

| Native scenario | Required observations |
| --- | --- |
| Tool loop | Second request includes original input, correction and successful Read content; correction echo precedes the only terminal result |
| Final answer | Two native terminal results occur in the same session; the first precedes the correction echo and request two includes the correction |
| Serial tools (explicit `host-policy` only) | Two Read calls use different files. The second request contains only the first correction. The third contains both corrections and the second file content. Three distinct exact replays precede the only result. |
| Running command (explicit `host-policy` only) | A fixed Bash command signals that it started, waits for the complete correction write, then returns the seed. Request two contains both the seed and the correction before the only terminal result. |

All scenarios require exact ordered input UUIDs/content, matching session, successful
process/results, request bounds (including unsupported methods, parser errors
and unhandled connections at shutdown)
and independent host-file/loopback exclusion.
An echo, successful pipe write or exit code alone does not prove consumption
within the original turn. The fixture does not test writes after the first result, idle behavior with an
indefinitely open pipe, native interruption, permissions, model comprehension or billing.

## Native evidence and scope

The default `owned` fixture checks the text-only policy on the final-answer
path. The explicit `host-policy` fixture uses the product host event parser
inside the same isolated namespace. It adds one fixed command under
`dontAsk`. The fictional server checks the tool list with tool search disabled.
These modes test the product pipe and receipts. They do not grant access to
the host or exercise a production permission host.

Claude Code 2.1.316 passed both modes. Versions 2.1.316 and 2.1.357 passed all four
`host-policy` scenarios including serial tools. Its command records include `written_at` in UTC
with milliseconds. The parser checks the optional field and still uses
stream order for the result boundary. The text-only guard refused new
built-in plugin metadata on 2.1.357. Keep that guard in place and qualify
the restricted profile separately before using this version there.

[ADR 0150](../decisions/0150-serial-claude-corrections.md) owns the opt-in
worker behavior. The fictional processes in `tests.test_claude_correction_worker`
exercise SQLite reservation, stop, receipt faults, one final delivery and
saved-result recovery. Native tests exercise no Telegram transport or Hub
state. [Installed acceptance](../operations/STABILIZATION_PLAN.md#live-acceptance-backlog)
remains separate.

## Provider refusal and resized Read image

`tests.test_claude_stream_stability` replays two reduced Claude Code 2.1.332
streams observed in an isolated native fixture with a fictional Messages server.
One request returned HTTP 403 `permission_error` after the input replay and the
CLI emitted a bound error result and `cancelled`. A separate turn read a
3000×2000 image, emitted its resized tool result and a synthetic coordinate note,
then completed normally.

The tests cover both orders of the refusal result and lifecycle record, foreign
bindings, duplicate events, pending corrections, earlier work and missing proof.
Any HTTP 4xx/5xx refusal bound to the submitted input settles the same way; its
status and error type only select the notice. A reduced 429 "usage credits are
required for this model" refusal, observed through a model route, becomes a
model-choice notice. The proof that no work began is the lifecycle itself: one
acknowledged input, `queued` and `started` only, and no activity other than the
synthetic error record.
The image note is accepted only immediately after an observed Read image result
with matching tool identity and dimensions. It cannot acknowledge a submitted
input or complete a turn. The fictional worker test also checks a single saved
failure notice and retained execution uncertainty when the stream lacks proof.

## Native continuation after interrupted text

In an offline Messages fixture with Claude Code 2.1.357 and 2.1.358, end the first
SSE response after a text `content_block_stop`, before `message_delta`. In two
other cases, send the complete stream with `stop_reason` set to `max_tokens` or
`model_context_window_exceeded`. A normal `end_turn` is the control. All four
emit the same initial assistant shape with a null stop reason. Only the first
three emit a fixed synthetic reminder and send another request in that process.
Answer it with a new message ID, different text and `end_turn`.

`tests.test_claude_stream_continuation` replays these reduced streams. Only an
exact reminder directly after the initial text replay and its bound assistant
can keep the turn open. It grants no authority and contributes no receipt or
result. Later inputs stay queued. The fresh response must match the terminal
text, the result must name the original input and the command must complete
after the result. An assistant event before the replay disqualifies recovery,
even if an old request reappears under a new event UUID. Without that evidence
the attempt stays uncertain.

The initial text stays in the local journal. Once the reminder is verified,
the reader withholds that message alone from interim delivery before the next
request can promote it. Check the saved result and one outbox row with no
progress delivery for the opening. A response that starts again with the same
opening, ignoring surrounding whitespace, appears once with its original
controls. Otherwise the result shows both texts separated by a continuation
label. A trailing control line stays literal in this combined answer, including
when a code fence spans the interruption. Reject empty fragments and results
that exceed the existing size limit. These fixtures do not establish the cause
of historical interruptions.

The lifecycle tests in `tests.test_claude_corrections` cover both the earlier
command shape and the optional millisecond UTC `written_at` field emitted by
2.1.357. Event order and exact identities still establish command boundaries.

## Native automatic compaction

Use an isolated Claude Code CLI with a fictional Messages server. On 2.1.316
report 190,000 input tokens for a saved session, then resume with a fresh
submission. In a second case report 175,000 input tokens and a successful
tool call. On 2.1.358 with a larger window repeat both cases at 990,000.
These counts induce compaction in the fixture. They are not acceptance
thresholds. Serve the summary request and a distinct final answer.

Check both sequences with `tests.test_claude_compaction` and the native
fixtures. Compaction starts and succeeds before a boundary and one synthetic
summary. On resume the verified input replay precedes the boundary and the
preserved segment binds that input to the summary. After a tool, the boundary
names the result of an observed tool call. Keep subsequent input in FIFO.
Only the original replay supplies a receipt. Neither the summary nor its
instructions enter visible output, diagnostics or result evidence.
Require a fresh matching answer, a successful result bound to that submission,
command completion and process exit. Break the sequence, parent, anchor,
session, receipt or result and check that the worker never replays the job.

This covers one automatic compaction of a single text input. Manual summaries,
overlapping corrections and unknown synthetic input remain unverified.
A saved transcript can end before the native summary is written. An earlier
large input count alone cannot identify the cause of an interruption.

## Refused synthetic events

Any other main-turn synthetic user event is refused. Its saved job detail adds
fixed protocol labels: whether an image note was expected and matched, the block
count, the ID category, the preceding event kind and an earlier compaction. It
never names a tool. Runtime events keep only the error class and code. The
process log receives no labels. A fictional process test covers the path to the
saved job with and without a correction. The labels narrow the source of an
event but do not prove it.

These observations establish protocol behavior with a fictional upstream.
Installed Telegram acceptance and real account entitlement require separate
evidence.

References: [official streaming input](https://code.claude.com/docs/en/agent-sdk/streaming-vs-single-mode.md),
[CLI replay flag](https://code.claude.com/docs/en/cli-reference.md#cli-flags),
[interruption and buffered results](https://code.claude.com/docs/en/agent-sdk/python.md#claudesdkclient).
