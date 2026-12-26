# Persistence and recovery requirements

Part of the [product requirements baseline](PRODUCT_REQUIREMENTS.md).
Supporting detail: [reference](REQUIREMENT_DETAILS.md#persistence-and-recovery).

## 13. Persistence, restart, monitoring, and recovery

- **REQ-OPS-001 (Implemented):** Numeric bindings, provider sessions, active agents, writers,
  context cursors and idempotency receipts MUST survive locally in SQLite.
- **REQ-OPS-002 (Implemented):** Duplicate Telegram updates MUST NOT create duplicate provider
  turns.
- **REQ-OPS-003 (Implemented):** Versioned migrations MUST have a consistent pre-migration backup
  and roll back on failure.
- **REQ-OPS-004 (Implemented):** Ordinary restarts MUST preserve topic/session state; monitoring
  MUST use passive, bounded, identity-free aggregates.
  - Status MUST distinguish saved results, pending delivery, unknown delivery and execution
    uncertainty, including historical owner-resolved totals and current blockers.
  - Expired execution, overdue eligible queues/deliveries and new unresolved outcomes MUST alert;
    healthy long-running work and resolved history MUST NOT create false blocking alerts.
  - Unknown nonblocking notices MUST remain separately visible; alerts MUST NOT authorize resend.
  - Every alert MUST carry an impact class (ADR 0084): `blocking` when requested or accepted work
    is stopped, `awaiting_owner` when it waits for a decision the system asked for, `degraded`
    when capacity is reduced but a healthy path remains, otherwise `diagnostic`. A failed provider
    worker is `blocking` only when its agent has no healthy worker left. Severity alone never sets
    the class.
- **REQ-OPS-005 (Implemented):** Hermes and tlive MUST remain independently monitored recovery
  channels; heartbeat proves liveness, not approval-card delivery.
  - An explicit local `tlive_enabled: false` (ADR 0116) MUST refuse to load unless Codex uses the
    local `full` profile and no confined Claude permission profile is configured. Then tlive is
    neither read, probed, polled nor alerted and its open approval-surface episode retires; with
    recovery-plane monitoring enabled, Hermes is the only monitored channel, its loss is a total
    recovery outage, and the external Codex server expectation is unchanged. While tlive is on,
    missing tlive evidence MUST count as unavailable.
  - Approval health MUST require fresh exact request/session/turn evidence and a positive delivery
    reference; unconfirmed waits MUST alert once without inference, replay, permission decisions or
    automatic repair.
  - Snapshots MUST exclude inputs, prompts, paths, credentials and callback tokens; restart or
    ambiguous evidence MUST NOT establish health.
  - Attach-only tlive MUST never spawn/stop the server. Migration MUST refuse active/unknown work.
    Fresh server start MUST refuse queued or in-flight work, unsettled controls, read claims except
    those left on final jobs, and non-Telegram writers. Both paths MUST refuse unowned servers or
    sockets and mismatched artifacts without killing processes or deleting sockets. Fresh server
    creation MUST be independent of historical delivery and execution uncertainty; apart from
    the boot reconciliation below, it MUST NOT resolve, resume, replay or confirm either.
  - An opt-in boot start MAY replace the operator receipt only for the first start attempt of
    a boot, after its own same-UID inventory finds no server or native client. It MAY remove
    only an owned link at the exact manifest socket path whose target is gone and which
    predates the current boot; it MUST NOT remove sockets, regular files or live links, and a
    refusal MUST NOT retry, repair or start anything else (ADR 0088).
  - Before its idle gate, that first attempt MAY run the ordinary model-free worker
    reconciliation of executions interrupted by the previous boot, against the same state
    database and through the verified pinned binary, within one bounded deadline. It MAY
    confirm a saved result or mark the job indeterminate; it MUST NOT replay, resume or touch
    queued work, and it MUST repeat its client and server refusal afterwards (ADR 0104).
  - When that attempt's same-UID inventory then finds no Hub process able to lease Codex jobs,
    failing closed on unknown forms, its idle gate MAY ignore `queued` and `retry_wait` Codex
    jobs; it MUST NOT change them, and leased or executing work and every other gate still
    refuse (ADR 0105).
  - Exact owner closure for an archived session's uncertain job and effective full-control delivery
    consent MAY remove only their own admission blockers; they MUST NOT prove execution/delivery or
    release other senders/writers.
  - Exact source/rollback identity, operator-native custody and separate live acceptance remain
    required.
- **REQ-OPS-006 (Implemented):** Bounded deduplicated operational alerts MUST use only the
  configured Hub Operations topic and Hub bot, with Hermes fallback to that same topic; missing Hub
  configuration MUST refuse.
  - Unchanged episodes MUST NOT repeat; recovery or retired conditions release them, and transport
    failures MUST degrade once at the third consecutive failure and recover once after success.
  - Monitoring MUST NOT send routine Codex context-size advice; compaction remains explicit.
- **REQ-OPS-007 (Retired by ADR 0047):** Monitoring MUST NOT read Codex rotation counters or send
  rotation notices.
- **REQ-OPS-008 (Accepted):** Lost-host writer leases MUST reset safely only after proving old
  processes cannot still exist.
- **REQ-OPS-009 (Implemented):** Every required component/worker slot MUST report bounded
  clean-build identity with exact revision; passive status MUST detect and alert on mixed/unknown
  revisions without private content, paths, commands, environment or account identities.
  - A refusal of one request before execution (its session, materials or launch binding) MUST stay
    visible as the worker's last error but MUST NOT make a live worker degraded or its provider
    unavailable; only fresh evidence, such as a later success, may claim restored readiness. A
    component failure, or a third refusal in a row without a success, still degrades the worker
    (ADR 0084).
- **REQ-OPS-010 (Implemented):** Activation and rollback MUST verify exact clean immutable
  artifacts, configuration, consistent backup and target schema; both executables MUST support
  retained state and use the candidate's hash-locked dependencies. Manifest preparation/checking
  MUST remain read-only, without migration, services or provider calls.
  - During attended maintenance a private local startup hold MAY keep the
    Controller and provider polling processes alive for inspection. While
    held they MUST NOT poll Telegram or advance offsets. Only explicit local
    removal releases the hold. A stop MUST leave it in place.
  - With explicit local opt-in, only the configured numeric owner's single press on
    the Hub's verified reply in the requesting project topic MAY submit one already
    qualified release (ADR 0135). An existing exact-topic pin MUST NOT widen on upgrade.
    The topic MUST come from unambiguous Hub execution and original Telegram evidence.
    Only the central Controller MAY claim the exact callback. Bind the live card, bot,
    destination, release and plan digest without a deadline for the owner. Waiting MUST
    release the requesting job after verified publication. A fresh Telegram confirmation
    of the callback, the same live installer and Controller, a bounded machine exchange
    and a fresh check of the exact latest release and unchanged plan MUST precede launch.
    Withdrawal or restart invalidates the card. Text, model output, stale or indirect
    input and ambiguous evidence MUST NOT
    authorize installation. The independent installer MUST fence the update and plan
    before acknowledgement, verify receipt, recheck the plan and never retry uncertain
    submission. Migration, recovery, deployment and provider approval gates stay independent.
  - Paired handoff compatibility MUST cover retained decisions and new input from first
    startup through rollback, including interrupted recovery. Unknown evidence MUST NOT
    authorize an incompatible reader, even with an idle queue and equal schemas (ADR 0131).
  - First entry into project routing MUST refuse outstanding handoff text waits, pending
    paired closeouts or unverified evidence at admission and again after quiescence. It MUST
    NOT consume or withdraw an owner's choice. Compatible return remains available (ADR 0133).
    A return to project routing after topic selections diverge MUST enforce the same
    handoff guard, never normalize saved selections or replay input (ADR 0134).
  - Generated migration rollback releases MUST reproduce the exact reviewed compatibility
    patch on the previous sealed release source, including explicit classification of every new
    table and refusal of new document-loss declarations and receipt-bound cleanup. A prepared
    pair MUST bind two separately validated and published revisions with the same target schema
    and a successful temporary rollback. It MUST NOT authorize activation (ADR 0128).
  - A native versioned installed backup description MUST bind supported configured consumers to
    accepted artifact provenance and verified installed bytes, distinguishing installed files,
    observed process identities and schema compatibility from runtime acceptance. Unknown inputs
    MUST refuse without replacing old operations. Schema-compatible mixed backup consumers MUST
    remain visible without forcing convergence or changing independent component ownership.
  - Installed snapshots MUST retain original intent and uncertain outcomes, use bounded consistent
    native backup and support read-only original-result inspection without replay. Captured and
    uncaptured recovery scope MUST be explicit; archive/storage/scheduling ownership stays external.
    The first source slice does not complete installation publication or foreign-state-consumer
    compatibility integration (ADR 0090).
  - A nightly Hub admission ticket MUST bind the exact prepared plan, installed backup inputs,
    candidate and compatible rollback evidence. Scheduled eligibility MUST require a successful
    archive for the same run that binds those inputs. A ticket MUST be read-only. The archive and
    activation remain separately owned (ADR 0117).
  - Unattended selection (accepted, ADR 0123) MUST admit only the highest stable tag on main
    with exact publisher and successful workflow evidence, a known compatible transition and a
    rehearsed rollback. A selection MUST expire in one backup window and bind a qualified
    toolchain. A confirmed installation requires independent observation and verified archive
    adoption. A rollback or unknown outcome MUST pause future unattended changes.
  - In the supervised same-schema profile (ADR 0141), an independent local observer
    MAY restore an interrupted window only after proving its executor and pending
    service effects have settled. It MUST NOT launch forward work, repeat an
    uncertain restoration or archive hand-off, or replace live state. A switched
    release MUST keep Telegram polling held through independent verification of
    the running services and archive. Only the exact recorded holds MAY be
    released. A fresh successful Controller poll MUST precede confirmation.
    Blocked outcomes MUST be visible independently, with no blind notification retry.
  - A manual deploy of an installation with an external archive consumer MUST hand the
    independently observed release to that consumer at most once, only after Hub's own window
    record agrees, and MUST pause later writers behind a durable hold, created before the hand-off,
    until the consumer's final read confirms the same release. An unknown outcome MUST NOT be
    retried or rolled back on an exit code alone; rollback stays available. Unattended selection
    never performs this hand-off for a schema migration (ADR 0127).
  - Document-artifact coverage MUST be classified from a closed snapshot through its supported
    reader. Exact receipt retirement and narrow verified `unknown` receipt evidence may account for
    an absent file; owner-attested loss is explicitly `degraded_explicit_loss`, not complete
    recovery coverage or an update-ready backup. Any update-policy exception is owned and explicit.
- **REQ-OPS-011 (Implemented as an offline dry-run):** Release acceptance MUST rehearse candidate
  migration and distinct compatible runtime rollback entirely under temporary state, proving queued,
  outbox and uncertain work unchanged. It MUST NOT access deployment state, providers, Telegram or
  services.
- **REQ-OPS-012 (Hub application recovery planned; host recovery externally owned):** Hub MUST
  define an encrypted versioned recovery set with explicit captured scope and a verified isolated
  restore before consumers/network access. Restore MUST preserve uncertainty and spool/store
  integrity, never replay or claim uncaptured data; external host/storage/key/drill work stays
  separately owned and authorized, not a first-editor gate.
  - Hub MUST hand off the set and restore procedure, identifying off-machine storage and separately
    held keys as external prerequisites without claiming a passed host drill.
  - On explicit cold restore as a new Claude CLI baseline, Hub MUST verify the whole capture
    and the exact saved active pair, preserve bans and proof limits, and start without earlier
    rollback targets or candidates. Subsequent updates retain the normal rollback guarantees
    ([ADR 0130](../decisions/0130-claude-store-archive-capture.md#start-a-new-rollback-history)).
- **REQ-OPS-013 (Planned; ADR 0048):** Each monitoring cycle MUST record every evaluated alert in a
  bounded private atomic incident journal before Operations delivery, with episode identity/times
  and a runbook recommendation. It MUST contain no user content, paths, credentials or deployment
  identities and require no runtime-rollback migration.
  - Each episode MUST record its impact class. When the bound is reached, open `blocking` and
    `awaiting_owner` episodes MUST be kept first, omissions MUST be counted per class, and an
    omitted actionable episode MUST make the monitor visibly saturated (ADR 0084).
- **REQ-OPS-014 (Planned; ADR 0048):** Enabled Hermes incident cards MUST remain model-free,
  read-only and owner-specific, with options, consequences, recommendation and explicit controls;
  only an authorized Analyze press MAY invoke a model with the incident as data.
  - Stale journals MUST alert and cold starts summarize open episodes once; cards do not replace
    Operations delivery.
  - A default-off notices-only increment MUST omit functional analysis and completion claims until
    supported; missing Gateway lifecycle support MUST refuse opt-in.
  - Exact private owner/destination, private cursor and callbacks MUST stay pinned; configuration
    changes retire controls instead of retargeting evidence.
  - Attempts MUST be saved before sending; only exact positive receipts prove delivery, ambiguity
    MUST NOT resend, and only proven rejection permits bounded retry.
  - Unsafe existing evidence MUST be retained and refused; Dismiss MUST bind the delivered card and
    owner without recovery/update/approval authority, and shutdown MUST leave no competing writer.
- **REQ-OPS-015 (Planned; ADR 0048; Claude CLI part implemented, ADR 0113):** Managed components
  MUST use immutable versions and a private stack manifest with passive drift detection; an
  independent deterministic updater MUST apply only an exact owner-confirmed plan
  or a version change covered by an explicit, bounded standing authorization.
  - **Shared provider tools (planned, [ADR 0152](../decisions/0152-shared-host-cli.md)).** Setup MUST discover
    existing user installations and verify their identity and compatibility before adoption.
    Hub MUST use the same verified native installation as the user's command across workers,
    servers, fallback and recovery launchers for each supported tool in that environment.
    It MUST NOT require a Hub-private active copy or silently replace a user installation.
    Unsupported, ambiguous or externally changed tools MUST be identified per provider.
    New work MUST wait for revalidation when identity or compatibility is uncertain.
  - Coordinated mode MUST have one authorized host updater per tool, independent of Hub
    releases. It MUST select the newest eligible official stable build, never use a Hub pin
    as the release feed, and test before changing any shared entry point. Activation and
    verified rollback MUST cover all participating launches together, only while idle.
    Externally managed mode MUST preserve the existing updater and disclose its limits.
    Neither mode grants permission to change accounts, profiles or privileges.
  - Staging/check failure MUST leave links unchanged; failed health MUST restore them, with
    serialized apply/rollback and Hermes last.
  - Owner controls MUST be bounded, single-use, bound to current links/plan and invalid after
    restart; model turns MUST NOT stage/apply/rollback.
  - A Hermes-restarting switch MUST arm independent recovery of its previous version; Hub releases
    retain their own verified procedure.
  - Before activation the host MAY qualify an official Codex CLI pair under the deploy lock
    (ADR 0129). Qualification MUST verify the registry signature, archive integrity, layout and
    exact native seed, then use isolated model-free forward and reverse checks. A passing
    result MUST NOT change installed selections, services or shared Codex data. Evidence MUST
    bind the Hub revision and both immutable trees. A fixture cannot prove installed rollback.
  - In the existing Claude store mode (ADR 0113), the authorized CLI of unconfined workers
    MAY instead be promoted unattended, only in a configured nightly window and only to a digest
    that matches the publisher's version manifest, is stored once outside releases, aged one day
    on Hub's admission clock and passed the active release's model-free gate for that pair.
  - That switch MUST be one atomic pointer change serialized with deploy; a failed post-check MUST
    restore and recheck the previous selection, and every Hub release switch MUST keep gate
    evidence for the active pair. Confined profiles keep release-embedded binaries and MUST
    NOT be reported as sharing a host installation.

Only completed persisted state is recoverable after process/machine loss; history
cannot recreate unsaved context or guarantee an in-flight turn.

### Implemented queue compatibility and local provider-worker isolation

[Section 22](DURABLE_QUEUE_AND_CONTROL.md) owns queue and control outcomes.
