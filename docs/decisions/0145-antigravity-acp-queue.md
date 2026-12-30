# ADR 0145 — Queued Antigravity ACP input

Source decision, disabled by default. Amends the input policy of
[ADR 0142](0142-antigravity-turns.md) for REQ-ROUTE-010 and REQ-QUEUE-009.

## Why

The print stream starts another turn for each input. Antigravity 1.6.2 can
accept another ACP prompt while producing an answer, but an early end_turn
can precede the model receiving that correction. It can also ask another
model to generate a title from the initial prompt. The
[offline lab](../research/ANTIGRAVITY_ACP.md) reproduces both behaviours.

## Ownership and receipts

The external worker owns one CLI in its existing per-invocation scope.
The ordinary worker claim precedes the first write. Resume must return the
same native UUID. Setup verifies the client version, mode, model and level.
The worker advertises no elicitation capability. A request for permissions
or a form ends the invocation without an answer. Normal final-message
choices stay available. A stop interrupts the owned process and requires
the existing scope proof. There is no second invocation on transport loss.

While a model request is active the worker may reserve the next compatible
Telegram text. Root resolution precedes the HubState write transaction.
The transaction checks session, writer, FIFO head, lease, stop, holds and
ingress. It moves only that child to executing before any write. No SQLite
transaction spans network or CLI I/O. A single event loop polls the queue,
renews the child lease and runs the relay. A later correction must wait for
both a matching HTTP receipt and a single outstanding prompt.

Only a matching user block with a fresh input marker in a request accepted
by the selected route (HTTP 200 event stream) authorizes a child absorption.
The turn key groups receipts locally. This says nothing about whether the
answer followed the instruction. An unanswered reservation becomes
indeterminate on failure or stale lease recovery. Unclaimed messages keep
FIFO order. Existing tables and readers suffice. A new worker never tries
to reattach to a half-written prompt. Only a verified terminal response
after all receipts and process cleanup can enter final delivery. A second
prompt may be an independent question. Keep earlier public answers in the
same delivery, labelled as potentially superseded, with the last answer
at the end. A new prompt may start with a tool. An earlier prompt result
or a matching digest of the public response preceding the correction in
model history distinguishes an earlier answer from tool commentary. Only
ACP public chunks supply text to Telegram. After 32 public progress entries skip further commentary and
keep processing tool steps. Public text is bounded at 200,000 characters
across the invocation.

## Model and level selection

The qualified agy 1.6.2 ACP combinations for text are:

| Native family | Explicit levels |
| --- | --- |
| Gemini 3.8 Flash, Gemini 4 Carbon | low, medium, high |
| Gemini 4 Neon, Gemini 4 Hydrogen | low, medium, high, xhigh |

The opt-in applies to all these pairs. Missing or default levels, additional
suffixes and unqualified pairs keep print and FIFO. A catalog entry alone
cannot qualify ACP. This list does not change the menu or grant access to any
model. Requalify every pair on the intended route before opting in.

ACP rejects the exact `gemini-api://` selector used for print. It accepts a
family and a thought level, then sends the bare family in the URL and the
level in the body. Bind the queue's immutable selection at preflight using
[ADR 0122](0122-menus-list-every-served-model.md)'s resolver and the same single catalog read
as print. When the route serves a matching suffixed ID, only that exact ID
goes upstream. Otherwise keep the native family and explicit level. A recent
exclusion still refuses launch. Neither ACP nor Telegram supplies an upstream URL.

Check configuration after setup and on subsequent updates, including resume.
The relay verifies the native family path and thinking level on every request
before forwarding the original body. A mismatch cannot earn an input receipt.
Never switch a started invocation to print or retry it on another model.

## Local qualification

Keep the existing print launcher. To opt in on an Antigravity agent, set
all three local fields below. Do this only on an isolated qualified profile.

- `acp_executable` points to the trusted standalone Linux agy 1.6.2 binary.
- `runtime_home` is a private owner directory. Its
  `.gemini/antigravity-cli/settings.json` must contain only
  `{"modelProvider":"gemini"}`. Provision no other credentials or MCP
  servers there. Qualify native storage continuity with the print launcher
  and local resume before enabling this path.
- `acp_route_environment` is an explicit private inference route in the
  existing two-field route file format. Use a numeric 127.0.0.1 HTTP origin
  with a port and an authorized subscription-only Gemini route. When a
  catalog route is configured it must name the same file. Catalog access
  alone never enables ACP.

The ephemeral local relay supplies a random per-turn key to the child,
keeps the upstream key out of its environment and reconstructs headers.
Only the pinned streaming endpoint and selected level pass. Redirects, other
models and title requests are refused. This is a route filter for a trusted
client. It does not isolate hostile same-UID code, govern traffic from
other tools or prove billing. Requalify client and proxy changes offline.
To revert, drain the worker and remove the two ACP fields. Keep the native
history and existing queue state. No migration or restoration is needed.
