# Agents Projects Hub

Privacy-first orchestration hub connecting Telegram project topics to persistent
Codex, Hermes, and other agent sessions with explicit context retrieval, model
switching, approvals, and terminal takeover.

> **Status:** v0.11.86 alpha. Core multi-provider routing, persistent sessions,
> compact controls, privacy-preserving explicit context, and recovery monitoring
> are implemented and covered by the repository test gate.

New contributors and agents should start with the
[documentation map](docs/INDEX.md), then read the canonical
[product requirements](docs/product/PRODUCT_REQUIREMENTS.md) and
[current status](docs/status/PROJECT_STATUS.md).

## Why this project exists

Long-running software projects rarely fit into one chat or one agent session.
Agents Projects Hub turns a private Telegram forum into a durable project
control plane:

- one allowlisted Telegram supergroup maps to one local project;
- every numeric forum topic gets its own persistent provider sessions;
- ordinary messages go only to the agent currently active in that topic;
- switching agents or models is a deterministic local operation; context is
  shared only when the user explicitly requests a bounded topic excerpt;
- the same Codex thread can move safely between Telegram and a local terminal;
- local configuration, sandboxing, and human approvals remain authoritative.

The hub is deliberately a deterministic router, not another autonomous agent.
Telegram can select a pre-registered `project_id`, but it cannot choose a local
filesystem path, weaken the sandbox, or approve an action on the user's behalf.

## Goals

- Keep project conversations and agent sessions persistent across restarts.
- Isolate projects and forum topics using immutable numeric identities.
- Support multiple agent runtimes without making them share credentials or
  compete for the same incoming message.
- Transfer useful context without forwarding hidden reasoning, environment
  dumps, terminal buffers, or secrets.
- Preserve Codex's `workspace-write` sandbox. Shared app-server sessions use
  `on-request`; isolated headless fallback denies escalation without prompting.
- Make local interactive takeover explicit and race-free.

## How it works

```text
Telegram forum topic
        │  chat_id + message_thread_id
        ▼
Agents Projects Hub ─── local registry + SQLite state
        │
        ├── Codex app-server ─── persistent Codex thread ─── project worktree
        │
        ├── Hermes gateway/plugin ─── persistent Hermes topic session
        │
        ├── OpenCode/Antigravity CLI adapters ─── provider-owned sessions
        └── recovery plane ─── Hermes Telegram + tlive approvals
```

Topic identity is the numeric pair `(chat_id, message_thread_id)`; topic titles
are display metadata and may be renamed safely. Project roots come exclusively
from a local allowlist. Runtime state—including topic bindings, provider session
IDs, writer leases, deduplication receipts, and bounded topic journals—is stored in a
private SQLite database.

### Routing and explicit context

Each topic has its own provider, model, effort and conversation. New topics start
on Codex. Use `/agent` to resume a provider’s saved session in this topic, `/model`
to choose its settings, or `/new` to start fresh. On supported handoff cards,
«Передать» opens a new session with another provider and just the visible summary.
Send a follow-up in the same topic to clarify a running Codex task. When the
socket server cannot confirm an active turn before sending, the follow-up waits
in the queue. Attachments run separately.

[Optional topic worktrees](docs/operations/QUEUE_RECOVERY.md#automatic-topic-worktrees)
let Hub workers run concurrently in separate Git checkouts. General keeps the
project checkout. Renaming a topic preserves its session and branch. Hub enforces
one writer per checkout within its own queue. Independent clients and native
gateways manage their own access.

A single Hub poller admits group input; providers keep their own response identities.
Replying to an old answer quotes it to the current topic executor, not its author.
A mention never switches providers. [Routing decision](docs/decisions/0134-topic-recipients.md).

Private bot chats are opt-in through `direct_message_project_id`. Codex polls
its private chat in the main router, while external provider services run
private-only pollers with isolated state databases. Those pollers ignore and
discard group updates, so they cannot duplicate the central group route. A DM
can therefore use only the explicitly registered project root and cannot select
an arbitrary filesystem path.

Completed visible turns are kept in a bounded topic journal. The advanced
`/context [agent_id] [1..20]` command exposes a bounded excerpt from the current
topic only when the user asks for it; the command is intentionally absent from
the compact menu. Hidden reasoning, tool output, credentials, and raw terminal
content are excluded. Merely observing another provider's exchange never starts
a turn or spends model tokens.

The Hermes integration is a native gateway plugin and turn-export hook. Hermes
continues to own its Telegram token and topic sessions, so the hub does not run
a second poller for the same bot.

### Terminal takeover

A Codex thread accepts only one active writer. `/terminal` therefore transfers a
writer lease from the Telegram bridge to a named tmux session and opens the same
thread with `codex resume`. While the terminal owns the lease, Telegram cannot
start another turn in that thread. `/release` closes the tmux session, reloads
the persisted thread, and returns the lease to Telegram.

Terminal launching is configuration-driven. Supported backends are WSL with
Windows Terminal, Linux terminal emulators, macOS Terminal, and `tmux-only` for
manual attachment. All backends create the same named tmux writer first.

### Native CLI transfer

`/local` transfers the persisted writer lease for the active Codex, OpenCode, or
Antigravity session from Telegram to a native CLI and returns an argv-safe resume
command for the registered project root. It does not launch a terminal or infer
process state. Telegram refuses productive turns while `local` owns the lease.
After closing the native CLI, `/return` explicitly gives the same provider
session back to Telegram. Hermes remains fail-closed until its native resume
contract is confirmed.

### Connect an existing Codex conversation

An owner can send `/connect` in a registered project topic and choose a bounded
saved-session label from Codex CLI or the Codex VS Code/app client. The Hub asks for an explicit client-closed confirmation,
publishes a service marker, and makes the next later ordinary message continue
that exact Codex thread. Replacement archives only the prior Hub binding; it
does not merge histories and needs no additional `/return`.

The Hub private chat offers `/start`, `/projects`, `/connect`, and `/cancel`.
Its `/connect` flow selects a registered project, saved session, and an existing
or newly created topic in that project's configured forum group. Private free
text is control input only and never becomes a provider prompt.

When explicitly enabled, `/projects` also starts project/group onboarding. The
owner chooses an opaque configured root, enters a safe project ID, and confirms
the derived path. A separate pinned Telegram user-session worker creates the
private forum and adds the Hub and provider bots because Telegram restricts
those methods to user identities. See the
[onboarding guide](docs/operations/PROJECT_GROUP_ONBOARDING_PLAN.md) for private
credential setup, failure recovery and live acceptance.

For an already registered project, `/projects` also offers owner-only local
editing. A display-name change does not rename the Telegram group. Git-root
relocation uses only opaque locally generated choices, preserves the numeric
group binding and both directories, and refuses attached provider sessions or
unfinished work. Provider history is never rebound to the new root. See
[ADR 0027](docs/decisions/0027-no-silent-session-rebind-on-project-relocation.md).

For a local assisted selection, run:

```text
agents-projects-hub session connect CONFIG
```

Choose the registered project and saved session, close its Codex client, then send the
returned `/connect CODE` in the destination topic. Sending the code to the Hub
private chat instead opens destination selection. Codes expire, are scoped to
the configured owner/project/source, and are consumed only with the final
activation commit. Configuration is never guessed when `CONFIG` is omitted.

## Implemented pilot

- Strict Telegram owner, private-supergroup, topic, and project allowlists.
- One persistent Codex session per topic through the Codex app-server.
- Idempotent Telegram update processing and local SQLite recovery.
- Codex metadata footer with model, reasoning effort, context, and available
  usage-window information read from structured app-server events.
- `/pilot`, normal text, confirmed `/new`, `/model`, `/agent`, `/terminal`,
  `/release`, `/local`, and `/return` flows, plus `/status` diagnostics.
- Fail-closed Hermes admission without automatic cross-provider handoff.
- Locally managed OpenCode and Antigravity headless adapters with structured output,
  persistent session IDs, explicit bounded context, and no auto-approval flags.
- Provider-identity Telegram typing indicators while durable work is accepted,
  executing, or awaiting delivery, without any additional model invocation.
- Ordered HTML-aware multipart replies without silent truncation; queued turns
  persist each part and resume delivery at the first unconfirmed part.
- Explicit terminal writer takeover/release using tmux and `codex resume`.
- Explicit native-CLI writer transfer for Codex, OpenCode, and Antigravity with
  provider-specific resume commands and fail-closed Telegram turns.
- Versioned SQLite migrations with automatic pre-migration backups and rollback.
- Local project administration plus explicitly confirmed topic binding and safe,
  branch-retaining cleanup for worktree-backed parallel lanes.
- Cooldown-deduplicated operational alerts for deployment health, Codex account
  availability/quota, and stuck dispatches, with a systemd timer template. They
  go only to the explicitly configured Hub Operations/Alerts topic; quota alerts
  include a masked account hint such as `ac***@***.com`. Hermes is a fallback
  sender to that same topic, not a second alert destination. Stale cached quota
  values stay visible but do not page as current low-quota events. Fresh Codex
  quota enters the warning band at 5%; that warning is sent once until recovery,
  and a quota-driven account transition reports the replacement's status.
- Hermes's native runtime footer and a public `agent:end` hook that can export
  bounded visible turns without injecting them into another provider.
- User-level service templates, installer, doctor, CI, CodeQL, and Dependabot.

See the [product requirements](docs/product/PRODUCT_REQUIREMENTS.md) for accepted
behavior and lifecycle status, and [project status](docs/status/PROJECT_STATUS.md)
for current reusable behavior and the next milestone.

## Repository layout

```text
config/       publishable configuration examples (real config is ignored)
docs/         product, status, architecture, decisions, risks, operations, and tests
integrations/ Hermes plugin and visible-turn export hook
scripts/      installer, doctor wrapper, and complete validation gate
src/          router, adapters, state, Telegram service, and terminal runtime
systemd/      user-service and Hermes gateway drop-in templates
tests/        unit and contract-style tests with fake external services
```

## Requirements

- Python 3.11+
- `aiohttp` 3.9+
- a current Codex CLI/app-server installation for Codex sessions
- Telegram bots configured for the intended private forum
- Hermes with user-plugin and hook support for the Hermes adapter
- Gemini CLI and/or OpenCode only when those adapters are configured
- tmux plus a supported terminal backend for `/terminal`
- Telethon 1.44+ only for the optional dedicated-user live E2E runner

The single ingress bot must receive ordinary group messages: disable its
Telegram Privacy Mode (or make it an administrator), then remove/re-add it after
the change. Provider identity bots can keep Privacy Mode enabled because the hub
routes their group turns centrally and sends replies with their own tokens.
Privacy Mode is a stable deployment setting; it is not switched when `/agent`
changes the active runtime. Keep the group private and restrict
`owner_user_ids` in local config.

For unattended live acceptance, a dedicated Telegram user may be listed under
`acceptance_actors` with one exact group and forum-topic scope. It is not a bot,
is never a global owner, and is rejected in every other topic and in direct
messages. Its MTProto configuration and session remain outside Git; see the
[testing guide](docs/testing/README.md).

## Local setup

Automatic discovery and coordinated updates of existing provider tools are
[planned](docs/decisions/0152-shared-host-cli.md). Today, check each configured
executable separately. Updating the terminal alone may leave a running server
or worker on an older build.

Run `./scripts/install.sh --check-codex` in the intended terminal to inspect
the existing Codex command before setup. This read-only check also works on
an installed host. After configuration, the local `doctor` command adds the
[running server and stdio comparison](docs/operations/CODEX_CLI_STORE.md#read-only-discovery).

For a user-service installation, review the script and run:

```bash
./scripts/install.sh
```

It creates a private virtual environment, copies configuration examples only
when local files do not already exist, installs the Hermes plugin/hook, and
installs—but does not enable—the systemd user units. Edit the generated files,
then run `scripts/doctor.sh` before enabling any service.

For development, install in an isolated environment:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
```

Create local configuration from the examples:

```bash
cp config/projects.example.json config/projects.json
cp config/hub.example.json config/hub.json
```

Then edit the ignored local files:

1. Set `allowed_roots` and register projects by stable `project_id`.
2. Set the exact Telegram owner IDs and private supergroup IDs.
3. Point `codex_socket_path` at the local Codex app-server socket.
4. Store bot tokens in separate mode-`0600` files and reference them through
   `token_file`; inline tokens are rejected.
5. Keep the state database in a private local state directory.
6. Optionally map providers to two-to-eight-character account prefixes through
   `provider_account_hints`. Keep this mapping only in ignored private config;
   full email addresses are rejected.

Validate before starting the service:

```bash
agents-projects-hub validate config/projects.json
agents-projects-hub validate-hub config/hub.json
agents-projects-hub migrate /path/to/state.db
agents-projects-hub doctor config/hub.json
agents-projects-hub controller config/hub.json
agents-projects-hub serve config/hub.json --agent codex
agents-projects-hub worker config/hub.json
agents-projects-hub worker config/hub.json --agent opencode
agents-projects-hub worker config/hub.json --agent antigravity
agents-projects-hub sender config/hub.json
```

The worker command is enabled only with `dispatch_mode: "queue"` and
`queue_runtime: "external"`. `external_worker_agent_ids` selects Codex,
OpenCode, and Antigravity independently; omitted providers keep the embedded
compatibility path. `max_parallel_roots` is a global limit from 1 to 16 across
Hub-owned workers and defaults to 1. Values above 1 require external queue mode
and allow only distinct canonical project roots or explicitly bound worktree
lanes; the number of configured provider workers remains an additional upper
bound. `outbox_runtime` defaults to `"controller"`, preserving the
stage-5 rollback path. Set it to `"external"` only when the standalone sender
is deployed; then the controller does not deliver durable outbox rows or build
isolated provider adapters. The standalone `sender` process fairly polls every
locally managed queue-agent identity, including embedded providers during a
mixed rollout, reads only those Telegram tokens,
and retries delivery without invoking a provider. Start one sender alongside
the selected workers before enabling external queue mode. Hermes remains
outside this worker mechanism.

The default service runs the central controller. The
`agents-projects-hub@AGENT.service` instances are provider direct-message
endpoints; they are not queue workers. External queue execution uses one
`agents-projects-hub-worker@AGENT.service` per selected local provider, plus one
`agents-projects-hub-sender.service` after the external outbox gate is enabled.
These units restart independently and deliberately do not require one another.
When `hub_bot` is configured, every locally managed productive provider must
have an external worker, the standalone sender must own outbox delivery, and
the corresponding `agents-projects-hub@AGENT.service` may be enabled to retain
that provider's private-chat endpoint. The Hub controller reads only the Hub
credential and never owns a provider runtime or response token.
The deliberately default-off Hub `/delivery` recovery control additionally
requires a positive `hub_bot.telegram_user_id` matching the Hub bot's Telegram
identity; a configured username alone never enables that remote capability.
Hermes remains owned by its native gateway and uses the included drop-in. Copy
the desired objects from `config/external-agents.example.json` into the local
`agents` array; the primary example does not require unused external bot
credentials.

Antigravity is supported through `agy` in sandboxed `accept-edits` mode; its dangerous
permission-bypass flag is never used. Automatic Google account rotation remains
disabled until `agy` exposes a stable account-pool or headless authentication
interface.

Codex uses the operator's official Codex login. The Hub prefers a shared Codex
app-server on `codex_socket_path` (leave `manage_codex_server` disabled when
another service owns it) and uses an isolated official stdio app-server when that
socket is absent or refuses connections; set `codex_stdio_executable` to the
official Codex executable for that fallback. A fallback turn starts a new
official thread with bounded visible context, except an explicitly adopted CLI
thread, which resumes exactly or fails visibly. The isolated stdio fallback
cannot expose an approval to a tlive companion connection, so it pins
`approvalPolicy: never` inside the same `workspace-write` sandbox: sandboxed work
proceeds, escalation is unavailable, and any unexpected approval request is
explicitly declined instead of hanging. The earlier `codex-multi-auth`
integration is retired ([ADR 0047](docs/decisions/0047-retire-codex-multi-auth.md)):
a configuration that still contains `codex_multi_auth_dir`,
`codex_multi_auth_executable`, or `codex_account_hints` fails to load until those
keys are deleted.

The monitor also refreshes deterministic provider model catalogs when their
private cache reaches 12 hours old. It uses provider discovery commands only,
never an LLM turn. New entries are retained with first-seen metadata for the
`/model` badge; a failed refresh leaves the last known-good menu active.

Hub Codex turns start with the `TLIVE APPROVAL-ONLY SESSION` transport marker.
A compatible tlive companion keeps remote Allow/Deny available for those turns
but does not mirror their prompt, completion, or reply-to-continue conversation
into Agent Session Remote. Project dialogue and continuation remain owned by
the Hub queue, writer lease, and project Telegram group. Interactive Codex
sessions on the same socket retain tlive's full monitoring and continuation UI.

### Independent recovery plane

A private Hermes Telegram chat can serve as the administrative and recovery
interface; it is not a project group and has no filesystem binding. Hermes
Gateway and tlive remain independently installed upstream components, while
this repository owns their integration contract: private config paths,
user-service health probes, cooldown alerts, startup templates, and recovery
runbooks. Tokens, sessions, dashboard tokens, and provider OAuth state remain
outside Git.

Enable `recovery_plane` in `hub.json` to make `doctor` and `monitor` report
Hermes and tlive separately. One failed channel is a warning; losing both is an
error. An installation where no Hub work can ask a human through tlive (Codex
`full`, no confined Claude profile) may set `"tlive_enabled": false`; Hermes is
then the only channel ([ADR 0116](docs/decisions/0116-local-no-tlive-mode.md)). The included `tlive.service` is installed only when no user unit already
exists, so a customized unit is never overwritten. See
[the recovery runbook](docs/RECOVERY_PLANE.ru.md).

Set `operational_alerts.project_id` to the registered Hub project and
`operational_alerts.telegram_thread_id` to its dedicated Operations/Alerts topic.
The monitor fails closed when this destination is absent; it never derives alert
destinations from ordinary project-topic activity.

Some custom account proxies do not implement Codex's model-discovery response
schema. In that topology, pass a validated local catalog to the app-server at
startup with `-c model_catalog_json="/absolute/path/models_cache.json"`. This
keeps model discovery local; the catalog is startup configuration, so apply it
only during a planned or natural service start.

Install BotFather tokens without echoing them or placing them in JSON:

```bash
./scripts/configure-telegram-token.sh antigravity
./scripts/configure-telegram-token.sh opencode
```

## Operations CLI

```bash
# Read-only diagnostics and persisted status
agents-projects-hub doctor config/hub.json
agents-projects-hub status config/hub.json
agents-projects-hub release-info
agents-projects-hub monitor config/hub.json

# SQLite-consistent backup and versioned migration
agents-projects-hub backup /path/to/state.db
agents-projects-hub migrate /path/to/state.db

# Local-only project administration
agents-projects-hub project list config/projects.json
agents-projects-hub project add config/projects.json \
  --id my-project --name "My Project" --topic "My Project" --root /allowed/root/project
agents-projects-hub project disable config/projects.json my-project

# Explicit Telegram user-session authority for project-group provisioning
agents-projects-hub project-provision-login config/hub.json
agents-projects-hub project-provisioner config/hub.json --once

# Separate Git worktree for a concurrent lane
agents-projects-hub lane create config/hub.json --project my-project --lane backend
agents-projects-hub lane list config/hub.json
agents-projects-hub lane bind config/hub.json --lane backend \
  --chat-id -1001234567890 --thread-id 73 --confirm=-1001234567890:73
agents-projects-hub lane archive config/hub.json --lane backend
agents-projects-hub lane cleanup config/hub.json --lane backend --confirm backend

# Notify one stable observed topic per project chat; repeated alerts are cooled down
agents-projects-hub monitor config/hub.json --notify --cooldown-seconds 3600
```

Project creation remains local: Telegram cannot submit or approve filesystem
paths. Lane creation makes a sibling Git worktree and records it in state. Topic
binding requires the exact numeric `chat_id:thread_id` confirmation locally.
Binding and archival require an idle topic and atomically change its execution
scope. A worker revalidates the derived path, allowlist, Git worktree registry,
and top level before using the lane as its cwd. Cleanup requires prior archival
and the exact lane ID; it removes only the derived worktree, retains the Git
branch, and records completion in state.

## Hermes integration

The publishable integration sources live in:

- `integrations/hermes-project-hub/` — fail-closed admission plugin;
- `integrations/hermes-project-hub-hook/` — bounded visible-turn exporter.

Install them using the Hermes user-plugin/hook mechanism, and provide:

- `HERMES_PROJECT_HUB_SOURCE` — the Python import root (`site-packages`) of the
  same clean immutable release used by Hub, never a production source checkout;
- `HERMES_PROJECT_HUB_STATE` — the same SQLite state path used by the hub;
- `HERMES_PROJECT_HUB_OWNER_IDS` — comma-separated allowed Telegram user IDs.

Admission fails closed when the database or binding is unavailable. In Hub groups a
mention is not an alternative to selecting Hermes in that topic.

Hub doctor reports `hermes:hub_plugin_compatibility` from the running gateway's
configured import root, clean revision and read-only state schema. Treat a
mismatch as a deployment gate failure, not a reason to disable private Hermes
rescue. Every schema rollout/rollback must include plugin/hook consumers, update
their import root, restart the gateway at an idle boundary and recheck. Native
Hermes model providers and credentials are not changed by this integration.

For response provenance, merge `config/hermes-display.example.yaml` into the
Hermes config. It enables Hermes's native runtime footer; the Hub hook does not
rewrite response bodies or inspect hidden reasoning.

## Tests and quality gate

The suite uses fake Telegram/provider transports and disposable Git/SQLite
fixtures; it does not contact Telegram, Codex, Hermes, Gemini, or OpenCode:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -q
```

Run the same formatting, lint, type, test, and example-validation gate as CI:

```bash
python scripts/validate.py
```

After the first CI run, an authenticated administrator can enable private
vulnerability reporting, Dependabot security updates, and the included `main`
ruleset with:

```bash
./scripts/configure-github.sh OWNER/agents-projects-hub
```

Configuration templates can be schema-checked without creating their example
paths:

```bash
PYTHONPATH=src python3 -m hermes_codex_router.cli \
  validate config/projects.example.json --allow-missing
```

## Security invariants

- Telegram input never supplies a filesystem path.
- Canonical project roots must be inside configured allowlisted roots.
- Subprocesses are constructed as argument arrays, never shell strings.
- `danger-full-access` and automatic approvals are rejected.
- Hermes and the hub cannot approve Codex actions; Codex/tlive retain approval
  ownership.
- One writer lease protects each Codex topic session.
- Duplicate Telegram updates are processed idempotently.
- Tokens, local config, state databases, sockets, logs, and runtime files are
  excluded from Git.

Read the complete [security model](docs/SECURITY.ru.md) before deploying the hub
outside an isolated pilot.

## Roadmap

- Complete owner-driven acceptance for provider/model selection and natural
  quota transitions in each deployment.
- Add automatic Antigravity account rotation only when its provider exposes a
  stable supported headless account-pool interface.
- Add additional terminal emulators only through reviewed argv-only backends.

## License

Released under the [MIT License](LICENSE). See [Acknowledgments](ACKNOWLEDGMENTS.md)
for the open-source projects and public interfaces that made this integration
possible. Agents Projects Hub is an independent project and is not endorsed by
the upstream product vendors.
