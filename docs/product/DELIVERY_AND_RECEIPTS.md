# Telegram delivery and receipt requirements

Part of the [product requirements baseline](PRODUCT_REQUIREMENTS.md).
Supporting detail: [reference](REQUIREMENT_DETAILS_QUEUE.md#delivery-and-receipts).

## 23. Telegram result and progress delivery

- **REQ-QUEUE-005 (Implemented for embedded compatibility and the external sender; schema56 Hub
  recovery source candidate):** Saved results
  MUST survive independently of Telegram delivery; retrying delivery MUST NOT repeat provider work
  or imply execution success.
  - A durable outbox MUST preserve ordered text/artifacts and acknowledge context only after
    successful result commit; external delivery ownership MUST remain separate from
    Controller/provider execution.
  - External delivery MUST fairly serve all local queue agents with their own identities, including
    mixed rollout, without provider adapters or RPC access.
  - Retry deadlines MUST survive restart, respect Telegram cooldowns and bounded backoff, and
    consume no attempts while waiting.
  - Stop recording and its single Hub acknowledgement MUST commit together; acknowledgement MUST NOT
    release uncertain execution, while no-work stops may reply directly.
  - Progress MAY deliver completed visible commentary separately, bounded and rate-limited with
    silent notification requested; it MUST NOT complete work, acknowledge context or authorize
    replay.
  - Final results MUST take priority, terminal work supersedes pending progress, and final/owner
    decisions retain normal notifications; silent flags do not prove absence of client alerts.
  - Every send MUST first persist its exact attempt, sender, destination and next unreceipted
    part/payload/artifact snapshot; only a real positive Telegram receipt proves acceptance.
  - Retry MUST require proven rejection or verified failure before any HTTP send, including
    proxy/redirect paths; labels alone are insufficient.
  - Ambiguous or expired attempted sends MUST remain unknown, preserving saved results, delivered
    prefixes and artifacts; unattempted expiry MAY requeue and receipt cleanup MUST NOT resend.
  - Legacy delivery MUST remain conservatively unknown/unverified; historical IDs MUST NOT
    manufacture validated whole-result provenance.
  - Exact late receipts MUST remain recordable after lease expiry; persistence retries and restart
    projection MUST NOT send again, and conflicts MUST refuse.
  - Receipt evidence MUST survive separately from mutable bookkeeping; newer attempts, changed
    bindings or owner consent MUST NOT allow mutation of a pinned delivery snapshot.
  - A terminal-delivered document MAY have a separate append-only retirement record only when its
    v1 projection, exact immutable final attempt/receipt, payload/artifact snapshot and terminal
    outbox all agree. It records the original spool identity without claiming that a filesystem
    unlink itself is externally proven; unknown and partially delivered outboxes receive no record.
  - Migration MAY backfill that record only from already complete exact v1 evidence. Legacy v0,
    absent immutable ledger entries or any mismatch remain explicit blockers; an external consumer
    needs its own supported compatibility path and cannot infer a safe missing artifact from a
    terminal status alone.
  - A local owner MAY separately attest an irrecoverably absent parked document only through an
    exact private preview/apply operation. The immutable record MUST bind the source part, current
    final-part binding and artifact identity; it MUST NOT create or alter a receipt, delivery state,
    queue, hold, writer, provider or Telegram authority. A receipt retirement remains distinct and
    takes precedence if later exact evidence appears.
  - The native artifact-recovery reader MUST use an attestation only while its complete immutable
    chain, source binding and missing-file observation still match. A reappeared file, malformed or
    partial ledger, unsafe path, stale binding, unverified ID or another delivery state MUST remain
    required/unresolved. A local owner attestation is not an external signature or delivery proof.
  - Reconciliation MUST wait for an active notice send to settle; unknown notices MUST retain their
    parts/history even when later terminal proof and bounded completion are saved.
  - Replacing a certain notice MUST atomically archive all parts, receipts and artifact references;
    missing historical parts or unreferenced new artifacts MUST NOT be invented.
  - Unknown final/legacy delivery MUST hold later topic outboxes and saved-result FIFO; restart and
    age MUST NOT release it. Only a per-answer decision, the standing topic policy or verified
    completion of the separate recovery below MAY release it.
  - A local owner MAY enable, per topic and off by default, a standing policy that lets an unknown
    saved provider-result final stop blocking later topic work and session controls. The row MUST
    stay unknown, never be resent, gain no receipt and keep its counts and incident; legacy rows,
    execution notices, progress, stop, holds, writers, capacity and native uncertainty keep their
    own guards. While such an answer is unconfirmed the Hub MUST send one deduplicated notice that
    work continues and offer topic recovery where eligible, otherwise the existing private copy. Disabling MUST remove the standing release
    from later guard evaluations only, without cancelling admitted work, undoing accepted session
    changes or revoking per-answer decisions, and each change MUST be logged (ADR 0126).
  - Only an explicitly classified terminal resultless execution notice MAY avoid blocking later
    saved delivery; it grants no session/writer authority and leaves native/root/stop/hold checks
    intact.
  - Local-owner queue-only consent MUST use a read-only exact preview and explicit agreement, then
    atomically recheck and append one immutable decision without migration, credentials or network.
  - Consent MUST bind the job, canonical scope, project, numeric destination, result and all
    parts/receipt/artifact evidence; stale/conflicting apply MUST refuse and exact repeats report
    the original decision and current effect.
  - Preview MUST explain retained session-control, scope-transfer and drain restrictions; local OS
    authority MUST NOT be described as Telegram-authenticated identity.
  - With a configured Hub, its exact configured numeric Telegram bot identity, and external
    queue/outbox, a configured Telegram owner MAY Reply with the exact argument-free `/delivery`
    command to the one delivered Hub delivery-wait warning in its numeric topic. Forwarded,
    augmented, direct-chat, foreign-bot or acceptance-actor input MUST create neither productive
    fallback nor recovery authority. Missing numeric Hub-bot identity keeps this remote control
    disabled.
  - Hub recovery MUST use a distinct `telegram_owner_callback` ledger, never `local_owner_cli` or
    same-UID inference. A bounded opaque callback capability MUST be issued only for a
    complete exact snapshot and bound to the configured owner, Hub-Bot message origin, numeric
    chat/topic, delivered warning, positively returned preview message, outbox/job/result and every
    ordered part/receipt/artifact record. The capability expires in ten minutes; an ambiguous preview
    send MUST remain unusable without retrying it.
  - Callback apply MUST use one transaction to recheck the current configured owner, Hub origin,
    actor/chat/topic/message bindings and complete snapshot before appending the immutable remote
    decision. Expired, stale, foreign, cross-topic/message or conflicting callbacks MUST fail closed;
    an exact repeat by the same bound owner returns only its original decision. Telegram preview and
    callback text MUST expose no local paths, digests, deployment data or capability value. Only one
    continue decision may be recorded per capability; private copy presses may be repeated.
  - A separate copy button MAY send the exact saved visible result to the bound owner's private Hub
    chat after the same snapshot and origin checks. It MUST label the unconfirmed original and possible
    duplicate in the topic, disclose omitted attachments, and leave all delivery evidence and FIFO
    unchanged. Long text MUST be one private document; unavailable private chat permits only a
    content-free instruction in the topic. An ambiguous copy send MUST NOT be retried automatically.
  - Queue-only consent MAY release only that exact delivery/FIFO barrier; it MUST NOT change unknown
    evidence, saved work, permissions, stop/holds, writers, native uncertainty or other control
    guards.
  - Project/destination bindings MUST remain fixed; scope movement requires separate exact
    full-control consent for every retained queue-only hold.
  - Full-control consent MUST separately preview one parked unknown, policy-exhausted or
    explicitly rejected unavailable-topic target
    without a sender lease, retain exact historical identity/evidence and require explicit
    acceptance of unconfirmed delivery.
  - Its preview MUST be read-only and content/path-free; apply MUST recheck and append only
    immutable consent, never replace another snapshot or reinterpret queue-only permission.
  - Failed indeterminate notices MUST already have exact terminal proof or owner resolution so
    recovery cannot replace the pinned target; prerequisite references MUST survive.
  - Full final consent MAY reconcile delivery waits in session/model/agent, transfer,
    connect/adoption, lane, relocation and drain controls; progress consent MUST NOT release a
    final-result wait.
  - Legitimate later changes MUST preserve historical consent, but mismatched
    project/destination/job/target/generation MUST make its effect fail closed; each target needs
    separate consent.
  - Neither consent grants resend, provider replay, Reply, assessment or approval authority, nor
    overrides native uncertainty, origin/root checks, owner holds, stop, writers, workflows or
    capacity.
  - Status, retry, outcomes, alerts and drain MUST distinguish raw unknown history from currently
    effective blockers.
  - Activation MUST include all affected consumers, exact-candidate independent review, compatible
    rollback and separate owner deployment authorization; incompatible pre-existing consent ledgers
    MUST refuse migration without loss.
  - With Hub and external queue/outbox enabled, unknown saved-result delivery blocking FIFO MUST
    create one independent durable source-topic Hub notice, even without a successor.
  - Discovery/send MUST recheck exact bindings and effective blockage, suppress stale unattempted
    notices, preserve attempted/unknown evidence and avoid starving unrelated delivery.
  - A warning alone MUST grant no authority. For ineligible or historical answers the
    existing queue-only and private export controls retain their separate rules.

### Missing parts in the source topic (ADR 0136 and ADR 0147)

- The configured external sender MUST recover only saved provider finals in the original
  registered numeric group and topic. A released queue or standing policy MUST NOT remove
  recovery. A confirmed prefix MUST never be sent again. Recovery MUST use the verified
  immutable spool and MUST NOT invoke a provider, use private chat or modify another hold.
- Original sends and untouched trailing parts with proven non-transmission or temporary
  rejection MUST use bounded durable retries and server cooldowns. An exact late receipt MUST take precedence before any new fence. An attempted
  send without proof remains unknown. No automatic copy is allowed.
- For an exact unknown attempt, the Hub warning and each queued input reminder MUST
  distinguish the confirmed prefix, disputed part and unsent tail. They MUST offer
  “Продолжить без повтора” and, when eligible, “Дослать с возможным дублем” directly.
  Both MUST explain that the matching queue and session wait ends immediately, even
  if the copy fails. A separate private text export MUST disclose omitted attachments
  and leave both waits unchanged. Ineligible notices MUST explain the limitation and
  point to available recovery or status. No action repeats provider work.
- Each new control requires its own positive message receipt. The first valid choice
  across those messages MUST commit once, invalidate sibling buttons and release only
  this delivery's FIFO and session wait without changing the standing policy, starting
  a session or recording delivery. Historical decisions and legacy previews retain
  their original scope. Each action MUST bind the current configured owners and numeric Hub
  bot, exact warning receipt, project, root, topic, job, session generation, original attempt,
  result and complete ordered parts and evidence. It expires in seven days. A refreshed
  control MUST invalidate the previous token. Foreign, stale, conflicting and repeated presses
  MUST grant no additional authority.
- Only the resend choice MAY authorize one clearly labelled copy of the disputed part.
  A dedicated pre-HTTP fence MUST survive restart and every outcome MUST remain separate
  from the original unknown. The owner permits one
  copy attempt total, even on proven rejection or non-transmission. A missing copy receipt
  MUST NOT authorize another copy or success.
  Positive proof of the copy or the original permits only the untouched ordered suffix.
  A never-sent choice requires a current session and Telegram writer. A possibly used or
  expired action MUST NOT be reissued.
- Only confirmation of every required part MAY establish recovery. All independent
  FIFO, stop, writer, hold and capacity rules remain. The sender MUST retire all
  receipted warning buttons in place and show a truthful status on success or uncertainty. A stale
  visible button after an edit failure MUST be inert. Recovery receipts grant no original
  delivery, artifact retirement, provider replay or approval authority.

### Unavailable forum topic

Under REQ-QUEUE-005 (schema 65, ADR 0140, offline) the following rules apply.

- A proven Telegram rejection
  of a queued group result because its topic is missing, deleted or closed MUST
  retain the saved result, parts, files and same-topic FIFO barrier. Other
  topics stay eligible. Unrelated errors and ambiguous sends retain their
  existing handling. No topic polling, deletion, provider replay or rerouting
  by name is permitted.
- With Hub ingress and external queue and sender, the configured Hub bot MAY
  make one private notice attempt to the still-authorized requesting owner
  captured at admission. No other owner or inferred historical recipient may
  substitute. It MUST bind the returned private message to that owner, bot,
  opaque button, registered project, original topic and saved result snapshot.
  For seven days the owner MAY request a visible-text copy, with omitted
  attachments clearly identified. The copy MUST NOT release FIFO, assert
  delivery of the original or send to any fallback chat. Duplicate updates,
  missing receipts and stale buttons MUST NOT initiate another copy.
- An authorized owner reopening that exact topic through Telegram MAY resume
  the rejected original from its first unconfirmed part. The event MUST be
  idempotent and cannot authorize replay of an ambiguous send.
- Permanent loss MAY be settled only through exact local delivery control
  after separate resolution of unfinished successors. A changed tail MUST
  invalidate a pending preview. Consent MUST preserve the actual attempt
  count and original failed delivery and prevent any reopen or private copy.
