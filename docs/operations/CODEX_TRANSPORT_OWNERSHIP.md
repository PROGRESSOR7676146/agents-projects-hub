# Codex transport ownership and extraction

Supporting notes for the [stabilization plan](STABILIZATION_PLAN.md#closure).

## Completed-socket slice ownership and extraction

Owner: lead agent / Hub maintainer. Source lane
`fix/codex-successful-unsubscribe` owns this bounded slice, despite its historical
branch name; it performs connection retirement without an unsubscribe RPC.
Base/last canonical verified revision is
`9a70840f362bd28f860c9bede44ecacefebd3307` on `fix/codex-stdio-backpressure`.
The native notification test dependency comes from the independently reviewed
source corpus at `dc289f816cb6f83ae36641f89af857aa75cefd1e`, with a shorter
disposable socket path and explicit final phase for exact stored-output assertions.
After integration, recheck tracked/staged/untracked lane state before any removal.
Next trigger: exact clean publication, required Claude review, then an explicitly
authorized integration and live canary. No deployment acceptance is claimed.

HubState owns transactions, workers/Controller invocation and caches, transports cleanup.
`codex_connection_completion` owns exact completion proof;
`codex_result_lifecycle` owns optional context/quota and survived cleanup/report
failures; `inline_codex_execution` owns legacy inline invocation and its completion
journal. External execution retains checkpoint/publication/retirement order and
the reviewed 207-line exception in `hotspots.json`. Extraction review reopens at
stage 3 or a new lifecycle/transaction/invocation branch.
Failure before publication retains existing certainty/recovery rules; cleanup
after publication cannot cause productive replay. Stdio retirement awaits a
durable owned-process exclusion barrier and is outside this slice.

## RPC deadline follow-up ownership

Owner: lead agent / Hub maintainer. Source lane `fix/codex-rpc-deadlines`
owns fixed per-RPC response deadlines, with base/last verified source revision
`3b40ae80d8bc34f2ae4105d10b6c75085d6e43c6` (1,915 commit-gate tests; canonical
publication and opposite-runtime review are separate gates). Ownership remains
unchanged. The protocol client adds no retry authority, schema, shared preparation
budget or inference. Reviewed bounds are 120 seconds for responses, 20 for quiet
and 300 for turn submission, preserving caller deadlines.

Next trigger: exact clean publication and independent review, then integrated
regression and the separately authorized canary. After integration, inspect
tracked/staged/untracked lane state before changing or removing the worktree.
See [RPC recovery procedures](QUEUE_RECOVERY.md#codex-rpc-response-deadlines) and
the [testing guide](../testing/README.md). Native/live acceptance remains open;
legacy inline uncertainty, event-byte budgets and a durable owned-process
barrier including idle stdio restoration remain separate work.

## Stdio response-channel follow-up ownership

Owner: lead agent / Hub maintainer. Lane `fix/codex-stdio-tail-conservation` is
based on clean `ebd92469f0701c70539ce95a70bcbbd445868d62`, the independently
reviewed RPC-deadline candidate (1,926 canonical tests, typing/privacy and seven
hosted checks). This lane does not include the sibling schema-41 saved-task retry
candidate; integration must verify both together. Work is in progress: focused
synthetic regressions pass, while exact clean publication and opposite-runtime
review remain separate gates. No deployment or live acceptance is claimed.

Transport owns first cause, bounded FIFO and pipe cleanup; client owns submission,
accepted identity and visible completion. `codex_response_drain` owns deadlines,
notices and fault-time proof. State/worker ownership is unchanged. Astra closed
quiet fault detection, accepted-turn matching and partial retention, with no
blocker/high/medium or new hotspot exception.

Next trigger: exact clean publication/review, integrated regressions, then the
separately authorized two-worker canary above. Include approval before final
under a broken stdio response channel and verify the saved result carries the
fixed Hub notice without a grant or another invocation. Inspect tracked, staged
and untracked lane state after integration before any worktree change/removal.
See [queue recovery](QUEUE_RECOVERY.md) for the 20-second observed-fault drain
and its late-tail limits. Traceback retention and descendant-held pipe cleanup
remain open; restart is still temporary recovery, not incident closure.

The plan closes when stages 0–3 are merged into `main`, the hotspot ratchet
runs in the canonical gate, and the owner has either completed or explicitly
re-scoped every backlog item. Record the closing revision here.

Claude live tools retain the scoped installation/human gates under
[ADR 0072](../decisions/0072-trusted-personal-installation.md), amending ADR 0052.
