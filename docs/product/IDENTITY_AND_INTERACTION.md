# Identity and interaction requirements

Part of the [product requirements baseline](PRODUCT_REQUIREMENTS.md).
Supporting detail: [reference](REQUIREMENT_DETAILS.md#identity-and-interaction).

## 6. Project, group, topic, and session identity

- **REQ-ID-001 (Implemented):** Telegram MUST select a registered immutable project ID, never a
  filesystem path.
- **REQ-ID-002 (Implemented):** Before start or resume, the project MUST be the intended canonical
  Git root beneath an allowed root.
- **REQ-ID-003 (Implemented):** Numeric chat ID MUST identify a group; names and invite links grant
  no authority.
- **REQ-ID-004 (Implemented):** Numeric chat and thread IDs MUST identify a topic; renaming MUST NOT
  change its identity.
  The displayed title MUST follow an authorized owner rename in a bound group and MAY start from
  the topic's creation name; it never selects a session or route.
- **REQ-ID-005 (Implemented):** Topics MUST keep independent providers, models, efforts, sessions
  and histories, including after restart.
- **REQ-ID-006 (Implemented):** Unknown, disabled, mismatched or unbound identities MUST refuse work
  until local confirmation; Telegram MUST NOT rebind roots.
- **REQ-ID-007 (Accepted):** Saved sessions MAY be resumed on explicit switching; Hub MUST NOT merge
  native histories or allow direct input to a dormant session.
- **REQ-ID-008 (Implemented behind local configuration, ADR 0143):** An opted-in personal
  provider chat MUST use a private persistent Git directory per receiving bot and owner.
  New conversations and model changes MUST keep its files. Replace conversation context
  only on an explicit reset or handoff. Never migrate old sessions or fall back to a
  project if a directory is unavailable or replaced. The bot MUST remain the executor.
  - Scope topics, receipts, controls, materials, stops and replies by bot and owner
    across restarts. Reject foreign senders and stale session controls. Use the external
    queue and sender, keeping legacy DMs, Hub management and group identities separate.
  - First activation and each supervised reopening MUST observe an empty Telegram poll
    at the retained cursor before dispatch. A pending page MUST block the whole reader
    without acknowledgement or work, including after restart. Ordinary restarts MUST
    preserve the previous opening decision for that exact registration.
  - After an empty first poll, require a confirmed silent message from that bot to
    the owner. Check each subsequent page before dispatch. Owner messages and the
    source messages of buttons MUST be strictly newer than this boundary by both
    Telegram date and message ID. Otherwise pause the reader without advancing.
  - In an already opened inbox an unaccepted page MUST NOT hide an independently
    valid emergency stop. Pause before processing a stop out of order. Only a new
    owner stop pinned after a confirmed overflow warning MAY bypass a full page.
    Neither path grants a new task, a cursor change or automatic reopening.

Real deployment names, roots and numeric identities MUST stay outside this repository.
Published examples MUST be fictional.

## 7. Routing and agent behavior

### Topic routing

- **REQ-ROUTE-001 (Implemented):** Ordinary group input MUST reach only the executor of its numeric
  topic. Unselected topics default to Codex. Different saved selections are valid.
- **REQ-ROUTE-002 (Implemented):** Explicit selection MUST change only that topic. There MUST NOT be
  a project-wide switch. Other topics’ work, selections and pending choices MUST remain
  intact. Accepted work MUST NOT be retargeted. Writer exclusion follows REQ-QUEUE-003.
- **REQ-ROUTE-003 (Implemented):** One central group ingress MUST route allowlisted human input
  using local code.
- **REQ-ROUTE-004 (Implemented):** OpenCode and Antigravity group pollers MUST stay disabled; their
  bots MAY send responses.
- **REQ-ROUTE-005 (Accepted):** Hermes MUST retain its independent Gateway/channel and refuse
  project admission or context exchange when Hub checks fail.

### Message semantics

A real Reply supplies context to the topic executor, regardless of author. A topic-root
reply is only an anchor. Mentions MUST NOT select a recipient. Hub refuses an obsolete
leading address to another known provider instead of silently redirecting it (ADR 0132).
Forwards are passive quoted context and never commands, stops, mentions or productive
input; selected/pasted quotations and the replied-to message's text are context, not Reply
addressing (ADR 0111).

- **REQ-ROUTE-006 (Implemented):** Only targeted runtimes MAY be invoked or spend model tokens.
- **REQ-ROUTE-007 (Implemented):** Accidental transport delivery to an idle bot MUST stop before
  provider invocation.
- **REQ-ROUTE-008 (Accepted):** Agent switches MUST NOT toggle Privacy Mode; ingress must see
  ordinary messages, while non-polling providers SHOULD retain privacy.
- **REQ-ROUTE-009 (Implemented behind queue mode):** Compatible consecutive messages MAY form one
  bounded turn, but MUST each be saved. Only the same active session may extend an open batch;
  commands, binding changes and batch limits close it.
  - With batching enabled, compatible ordinary messages MUST still join the never-leased
    queued tail while a prior turn in that session is leased or executing. Expiry of the
    collection window MUST NOT delay dispatch again. Holds, albums, passive forwards and
    already claimed work MUST NOT gain this extension. Each input retains its own identity.
- **REQ-ROUTE-010 (Implemented for socket-backed Codex; opt-in Claude and Antigravity ACP source, live acceptance
  pending; deterministic fallback elsewhere):** Later Codex input SHOULD use safe native steering;
  explicit rejection returns it to FIFO and ambiguity MUST remain uncertain. Unsupported steering
  MUST produce a later FIFO turn without loss or simulation.
  - Explicit local Codex `full` MAY steer compatible queued Telegram text into the exact running
    socket turn. Missing pre-send proof MUST leave the text in FIFO. A mismatched turn receipt
    MUST prevent replay. A correction never grants approval or creates a second writer.
  - Opt-in queued Antigravity ACP MAY steer compatible Telegram text on qualified explicit
    model and level pairs. The worker MUST verify both in ACP and on the streaming request,
    using the same route snapshot and exact upstream ID as the print launch (REQ-CMD-002A).
    Each input MUST be reserved durably before transmission. Only an exact selected-route
    receipt MAY absorb it. Unconfirmed writes MUST remain uncertain. Unsent input keeps FIFO.
    Unqualified selections, materials and explicit context retain the print path. Native forms and
    permission requests MUST NOT receive automatic replies. See [ADR 0145](../decisions/0145-antigravity-acp-queue.md).
  - Explicit default-off Claude streamed input MAY deliver up to eight compatible text-only FIFO
    successors through the same owned external process. Only one correction MAY await a receipt.
    Each further reservation MUST wait for exact persisted receipts for all previous inputs.
    Excess, material, explicit-context, handoff, retry and leading-`/` inputs MUST retain
    ordinary FIFO, because the native CLI runs
    streamed slash text as its own command. `/goal` in a Claude topic MUST be refused without a
    job: its native session Stop hook would inject continuations the Hub cannot own.
  - A rejected stream event MUST keep only its protocol shape and input counts in the private
    job detail, never its text, identifiers or tool names; policy refusals stay generic.
  - Process, session, root, tool profile, permission host and writer ownership MUST stay with the
    parent until complete stream and cleanup settle; tools MUST NOT be interrupted to simulate
    steering.
  - Each child MUST be durably reserved before transmission and never requeued after that fence.
    Exact processing receipts MUST bind inputs to their covering result without becoming native
    turn IDs or claiming that the model followed the correction.
  - Success MUST require every submitted input's receipt and covering successful result, successful
    process exit and cleanup; raw completion MUST be saved before atomic parent result/outbox and
    child settlement. A later receipt MUST await its later result, and the first result closes
    further correction admission.
  - Missing/conflicting evidence, persistence failure and mixed/failed results MUST retain submitted
    inputs, uncertainty and root exclusion without replay. Exact confirmed owner stop MAY cancel
    the invocation and all submitted children. Unreserved input remains FIFO.

### Telegram interaction contract

- **REQ-UX-001 (Implemented):** Every productive turn MUST know it serves Telegram. Claude
  receives the full current contract in its system prompt on every invocation, whatever its
  acknowledged version (ADR 0013); other sessions receive it until a successful turn acknowledges
  it, then bounded reminders.
  - Runtimes with interim delivery (Codex, Claude and queued Antigravity) MUST be asked for an early message stating
    how the request was understood (goal, reasons, context, scope, approach) and for progress at
    milestones and at least every ten minutes; Claude texts followed by a tool call or a newer
    native request MUST be submitted to the progress outbox, subject to its rate limit and
    supersession, and the final answer MUST NOT be submitted as progress (ADR 0099).
  - Antigravity workers MUST submit only completed public response text followed by a tool
    step as agent progress. Hub MAY identify the first tool start when the agent is silent.
    The final step MUST match the successful result for the same conversation.
    Tool output, thoughts and unknown event payloads MUST stay private (ADR 0142).
- **REQ-UX-002 (Implemented):** Replies MUST be concise, outcome-first and copyable, with restrained
  emoji and visible progress but no hidden reasoning. Materially missing audience, facts, format or
  language MUST prompt one focused question before drafting; presentation notes cannot change safety
  or approvals.
- **REQ-UX-003 (Implemented for private-chat admission and external queue refresh):** Pending
  private-chat work SHOULD refresh one ephemeral Thinking draft; groups use bounded typing actions
  until equivalent support exists.
- **REQ-UX-003A (Accepted platform boundary):** Telegram owns read receipts; Hub MUST NOT imitate
  them with reactions.
- **REQ-UX-004 (Implemented):** Long output MUST arrive in ordered, replyable parts without
  truncation, with separate copyable blocks. Durable delivery MUST resume at the first undelivered
  part; legacy splitting does not claim durability.
- **REQ-UX-005 (Implemented for Hub-owned project and direct-message turns):** Attachments MUST come
  only from the exact job's project staging area, pass path/type/name/secret/size checks, and retain
  a private immutable, verified delivery copy until Telegram accepts it. Symlinks, archives, shared
  staging and prose paths MUST NOT authorize files; rejected files must be explained and valid files
  cannot disappear behind a count cutoff.
- **REQ-UX-006 (Implemented for project topics, ADR 0097):** Decision buttons MAY offer bounded
  choices, but callbacks MUST remain persisted and bound to the owner, topic and session;
  model-supplied commands MUST NOT execute directly. A press MUST act only as the sender's ordinary
  reply with the label. Every offered choice MUST consist of 2–5 numbered or lettered options
  followed by a last «Свой вариант» button that Hub adds when the provider did not. A press of
  «Свой вариант» MUST NOT start model work: Hub asks the owner to type the variant, and the next
  text is ordinary input.
  - For an explicitly enabled active Antigravity ACP form, Hub MUST bind a single choice or
    text Reply to its original Hub card and waiting invocation. «Свой вариант» only explains
    how to reply to that card. Unrelated text MUST retain normal routing. An old or duplicate
    answer MUST NOT start work or grant permission. See [ADR 0146](../decisions/0146-acp-native-questions.md).
- **REQ-UX-007 (Planned):** Complex reversible work MAY offer a durable 60-second
  Start/Clarify/Cancel grace period after explaining its approach; simple work starts immediately.
  Timer expiry MUST NOT authorize destruction or new authority, and restart, correction and stop
  MUST remain deterministic.
- **REQ-UX-008 (Accepted):** Hub owns actual Telegram effects and delivery confirmation; providers
  own meaning, execution and visible wording.
- **REQ-UX-010 (Implemented, ADR 0110; default-off; owner live-accepted 2026-11-23):** With the Hub bot, external
  queue/outbox and a local opt-in, a configured owner MAY open one status panel per registered
  project topic with `/panel`; `/panel off` stops updates and a repeated `/panel` replaces it. Hub
  edits that one message instead of sending status messages.
  - The snapshot MUST use only durable Hub evidence, without model calls, transcripts or invented
    progress: a headline by fixed priority (owner-needed durable blocker, stop requested, local
    writer, executing or queued, idle), the job's agent and model, time since start, queue and held
    counts, and the last observed event by kind with its time.
  - Agent activity, interim delivery and process observation MUST stay distinct; process liveness
    MUST NOT count as activity. Silence MAY be shown as an observation, never as a stop or by itself
    as a reason to intervene; "needs owner" MUST come only from a durable blocker with a supported
    action.
  - The only control is an owner-only read-only «Обновить» callback bound to the exact Hub bot,
    chat, topic, message and current panel instance; a stale or foreign press MUST change nothing
    and say the panel is outdated. Panel commands and callbacks are handled before routing and MUST
    NOT become prompts.
  - Panel sends and edits MUST rank below every mandatory delivery and notice, happen only when the
    displayed content changes, respect Telegram cooldowns and keep per-operation evidence. Unknown
    creates or edits MUST NOT be retried automatically, and a late receipt MUST NOT revive a
    replaced or disabled panel. An unknown edit may have applied: the last confirmed payload stays
    separate and neither version is claimed as shown.
  - Panel-only outcomes MUST NOT change jobs, queues, holds or provider health, or raise
    provider-delivery overdue alerts; a genuine shared Telegram transport failure still follows the
    existing sender-health rules.
  - The panel is group-visible: it MUST show only allowed status fields, never prompts, tool
    arguments, paths, raw errors or approval text.
- **REQ-UX-011 (Implemented offline):** The configured owner MAY select one registered project
  with `/widget <project_id>` in the central Hub bot's direct chat. With the external queue and
  sender, Hub MUST maintain a single current read-only Telegram HTML widget for that selection.
  A plain `/widget` lists eligible projects. `/widget off` stops updates.
  - The card MUST show the most actionable topic's durable state and distinguish an unresolved
    outcome, an approval wait and a saved answer awaiting delivery. A delivered result MAY include
    a bounded prose excerpt from the receipted text and a count of receipted files. A single
    Telegram link opens the matching request, result or topic. The source topic owns the history.
  - Personal data goes in message-local state. The sender MUST bind the owner's private chat,
    sending bot and registered project group, confirm creation before pinning, and update the
    caption for clients that display it. Optional UI operations yield to mandatory deliveries.
    An ambiguous Telegram effect MUST stop automatic replay. The widget grants no execution
    or approval authority. See [ADR 0118](../decisions/0118-personal-turn-widget.md).
  - In an opted-in provider DM (REQ-ID-008), the owner MAY instead open a read-only
    session card in the current topic with `/widget`. Each invocation replaces the active
    card for that bot, owner and topic. `/widget pin` requests a single best-effort pin of
    the new confirmed card. `/widget off` stops updates there and retires its controls.
    Private topic creation anchors and verified owner renames affect only the display title.
  - The external sender MUST use the registered provider bot, yield to mandatory delivery
    and stop on uncertain sends. Only an explicit widget capability refusal permits an
    HTML fallback for that instance. Refresh MUST bind the owner, bot, topic, current
    instance and confirmed message. Neither view grants model, queue or approval actions.
    See [ADR 0154](../decisions/0154-personal-session-widget.md).
- **REQ-UX-009 (Implemented for Hub-owned durable queue ingress):** Every supported material MUST
  reach the selected project's exact root/session/turn as verified content, or both provider input
  and visible result MUST explain its absence.
  - Albums MUST form one bounded turn; late materials remain later FIFO work, never text steering,
    and file-only input gets a neutral instruction.
  - Replied-to, quoted, forwarded or file content MUST NOT change routing, roots, policy,
    approvals or writers; forwards alone invoke nothing.
  - The replied-to message's bounded text, author kind and named non-text content, and each burst
    part's own selected quote, MUST reach the turn as labelled quoted data; a forward arriving
    while the tail turn still collects its burst MUST join it (ADR 0111).
  - Unsupported, excessive or unavailable content MUST fail visibly; metadata alone is not reading,
    and the Bot API's 20 MiB file limit remains.
  - Queued Antigravity MAY receive PNG, JPEG, PDF and bounded XLSX via verified per-job
    snapshots. Hub MUST NOT render or extract documents. File availability MUST NOT imply
    native understanding. Malformed, unsupported and oversized files require visible refusal.
  - Claude images require explicit default-off opt-in, verified original bytes and disabled tools;
    protected file tools MUST NOT be combined with images. The unconfined `host` profile MAY carry
    images in the initial frame of its streamed input channel, with `claude_stream_input` enabled
    and the same bounds and replay check (ADR 0102).
  - When original images exceed the Claude byte budget, Hub MAY supply bounded copies
    from verified snapshots ([ADR 0144](../decisions/0144-claude-image-copies.md)).
    It MUST identify copies in the provider input and saved visible notice, preserve order
    and retain the originals until consumption. Conversion failure MUST be visible.
  - Success MUST require an exact caller/session receipt retaining supported image bytes, prompt,
    markers and image count/order; processing may transform bytes, so receipts prove neither pixel
    equivalence nor understanding.
  - Missing or conflicting processing evidence MUST retain materials, uncertainty and root exclusion
    without replay.

## 8. Shared visible context and spend policy

- **REQ-CTX-001 (Implemented):** Completed dialogue with current and previous executors MUST remain in a bounded
  per-topic journal.
- **REQ-CTX-002 (Implemented; supersedes automatic handoff):** Sharing MUST be explicit through the
  unadvertised `/context [agent_id] [1..20]` command using a bounded repeatable current-topic
  snapshot; ordinary turns receive no automatic journal injection. Omitting the agent selects all
  other agents' prior turns. Agent letters (REQ-CTX-008) and session handoffs (REQ-CTX-009) reach
  a turn only through the owner's press, never as journal sharing.
  - An explicitly authorized local worktree rotation (ADR 0138) MAY supply
    one bounded visible summary for the first job of that exact successor
    in the same topic. The summary MUST stay separate from user input and
    MUST NOT start work, authorize actions or follow a later generation.
- **REQ-CTX-003 (Implemented):** Provider/model switches MUST change local state only, without model
  calls, summaries, handoffs, journal-cursor movement or token spend.
- **REQ-CTX-004 (Implemented):** Passive observation MUST NOT invoke providers, force responses or
  spend tokens.
- **REQ-CTX-005 (Implemented):** Shared context MUST exclude hidden reasoning, raw tools/screens,
  credentials, private invite links and environment dumps.
- **REQ-CTX-006 (Implemented):** Requested history MUST retain speaker/addressee attribution as
  lower-priority context; forwarded quotes reach the still-collecting or next addressed turn as
  data, never commands.
- **REQ-CTX-007 (Accepted):** A request MUST NOT fan out to multiple providers.
- **REQ-CTX-008 (Implemented, ADR 0112; default-off; owner live-accepted 2026-11-24):** With the Hub
  bot, external queue/outbox and owner-configured directed routes between exact numeric topics,
  an agent MAY send one bounded text letter per final answer to a routed topic.
  - Addresses MUST be per-turn, bound to the whole route and offered only for the source topic's
    routes. The request MUST be the exact last line outside code fences naming one staged UTF-8
    `.md`/`.txt` file of at most 64 KiB; anything else MUST keep the answer and say that the
    letter was not sent.
  - The letter MUST commit with the source result and its exact route, and appear in the target
    topic only as a Hub-bot document with an owner-only «Обработать» button while that route and
    both endpoint bindings still hold. Only a receipt carrying the document confirms the display;
    an unknown display MUST NOT be resent, and a rejected or unknown one MUST be reported once in
    the source topic.
  - A letter MUST NOT start, steer or join a turn, reach an agent passively, or change routing,
    roots, policy, approvals or writers. Only the configured owner's press on the exact displayed
    letter, while its topic still belongs to the target project, MAY admit it, once, as the
    owner's ordinary message with the letter attached, to the topic's current agent.
- **REQ-CTX-009 (Implemented, ADR 0114; default-off):** With the Hub bot, external queue/outbox
  and a local opt-in, an agent MAY end a final answer with the exact last line `[[handoff]]` or
  `[[handoff: A | B]]` (one to five options) outside code fences. After every part and file of
  an active agent’s answer, the Hub bot MUST then show «Новая сессия с handoff» and one «▶ <option>» per option;
  Hub numbers the options and adds «Свой вариант» last. Its press MUST NOT call a model or open a
  session: Hub asks the owner to type the variant and leaves one passive, unexpiring mark per topic
  (a newer press replaces it, any other input withdraws it). The owner's next plain text then
  opens the successor, whose single first input holds the saved answer, the numbered options of
  the buttons and that text verbatim; Hub shows the accepted text first.
  - The handoff is the saved visible answer without the marker, at most 16,000 characters; a
    longer answer gets a notice instead of the control and a malformed line stays visible. Files
    and earlier turns are not carried.
  - Only the configured owner's press on the exact recorded delivery of that control, in its
    numeric topic of the same project, MAY act. One transaction MUST admit a fixed owner request
    with that answer and the chosen option, both rebuilt from saved state, as the first input.
    Normally that transaction also archives the session that wrote the answer and opens its
    successor. After one or more Codex `/model` selections, it MUST instead use the current
    successor whose uninterrupted chain of model changes from the source is recorded in local
    state and whose intermediate and current sessions received no input.
  - Later input after the source answer or a manual `/new` MUST make the card stale. An agent
    switch MUST invalidate the recorded model-selection chain. A press during pending or
    running work or while a local writer owns the target MUST refuse. A repeat MUST report the
    first use. The marker, delivery, retries and restarts MUST NOT admit input. The control
    grants no approval, stop, writer or implicit routing authority.
  - When another eligible external worker is configured, the owner MAY select it on the
    original delivered card. Opening and leaving the picker MUST NOT start work or change
    sessions. Only the exact final selection MAY atomically switch this topic, archive the
    topic’s source and any saved destination session, open a fresh destination session and
    admit the visible summary once. No prior dialogue, files or closeout job are sent.
    Same-provider options and custom choices remain independent of provider selection.
  - For another agent the picker MUST prefer its latest eligible model and effort in this
    topic, then the same project, then the configured default. A fresh cached catalog allows
    the owner to keep or change that pair. Opening, paging or leaving it MUST admit nothing.
    Every final press rechecks the offered pairs and card. With no fresh catalog only the
    explicit configured fallback is available. A catalog entry does not prove entitlement.
  - New paired handoffs and old pair buttons MUST be refused. A compatibility reader MUST
    preserve already accepted decisions, including waits and delivered closeouts (ADR 0131).

### Explicit Claude Code/Codex collaboration

- **REQ-COLLAB-001 (Retired by ADR 0065):** Hub does not manage or certify lead/advisor review;
  project instructions own it, with ordinary routing and session isolation unchanged.
- **REQ-COLLAB-002 (Retired by ADR 0065):** Retirement grants no sharing, invocation or replay
  authority; bots MUST NOT deliver bot-to-bot reviews and retired IDs MUST NOT be reused. Agent
  mail (REQ-CTX-008, ADR 0112) transports owner-processed letters, not reviews or obligations.

## 9. Provider identity and adapter contract

Every adapter MUST preserve stable identity, registered canonical roots, structured
session IDs, sandbox/approval policy and one writer. Subprocess arguments MUST be
arrays, never shell interpolation; bypass flags MUST be rejected. Output and metadata
MUST be bounded, and failures MUST be visible, isolated and free of secrets/raw output.

Codex retains persistent sessions and safe official transports; Hermes retains its
native Gateway; OpenCode and Antigravity retain structured, sandboxed adapters.
Claude remains text-only by default with explicit CPA/subscription routing and
separately accepted tool opt-ins under REQ-AUTH-009 and REQ-SEC-008; no implicit tools,
MCP, skills or permissions. Gemini CLI remains Rejected without a new decision.

Bots represent runtimes, not models or accounts. Observable model selection should
remain visible in status or response metadata.
