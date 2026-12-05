# ADR 0120: Model menus follow what the route serves

Status: accepted, 2026-12-02 (owner request). Layer B is implemented in source;
layer C is planned. Source implementation is separate from installed acceptance.
Part A is amended by [ADR 0122](0122-menus-list-every-served-model.md): with a
route, Antigravity discovery comes from the route's exact IDs, and the Claude
menu lists every Anthropic model on the route. Part C's marking from a
session's first real turn is decided by [ADR 0124](0124-menus-learn-from-real-turns.md):
a refused model is ranked last and marked, not hidden; the `models check`
command stays planned.

## Context

The owner asked for model menus that stay current for the three main providers
(Codex, Claude and Antigravity), for updates to be checked for breakage and list
changes, and for new models to join the menus without code changes.

Each menu came from the provider's own list: Codex `model/list`, AGY `models`,
and for Claude the route's Anthropic models. All three providers reach their
upstream through one loopback proxy, and nothing compared a menu with what that
proxy serves. Passive reads on one installation showed three kinds of drift:

- AGY lists levelled selectors such as `gemini-4-neon-high` from a client-side
  table. It sends the bare model name (`gemini-4-neon`) and carries the level in
  a separate field, while the proxy served only levelled names. Every
  Antigravity turn failed for two weeks. A raw intersection of the two lists is
  a false positive: `gemini-4-neon-high` appears in both.
- Codex offered a model that the proxy does not list.
- The proxy lists a Claude model that failed on its first turn. Only a live
  check catches this; the route list is the Claude menu's own source.

The AGY level parser also missed `xhigh`, so `gemini-4-neon-xhigh` appeared as
a separate model. A built-in Antigravity fallback list had gone stale too.

GPT Astra was consulted on the design and agreed with changes, which this
decision includes: a failed read is "route unknown", not "nothing served"; one
shared selector rule serves the menu and the launch check; a selection is never
silently reset; live evidence and the accepted baseline live outside the menu
cache and never advance from a timer.

## Decision

**A. Discovery stays with the providers.** Codex `model/list`, AGY `models` and
the Claude route list remain the sources. AGY levels come from one closed
vocabulary (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`). An unknown
trailing word stays part of the model name. Failed discovery falls back only to
the configured default model, never to a built-in list. The monitor rereads
these sources on the refresh interval (metadata only), so a new model reaches
the selector without a manual refresh. The interval follows Hub use (owner
decision, 2026-12-02): one hour while any Hub bot accepted a Telegram update in
the last three hours, else twelve hours. When use resumes, the next monitor
cycle (five minutes) refreshes what is older than an hour. A failed read waits
for the same interval instead of retrying every cycle.

**B. Passive route check (implemented).** A Codex or Antigravity agent may name
a private loopback route file, `catalog_route_environment`, in the same format
as the Claude route environment. The monitor reads that route's model list
once per refresh interval: metadata only, without inference, proxies or redirects, with a
bounded response. The check records which names the route serves for the
agent's owner (`openai` for Codex, `antigravity` for AGY).

- The wire name is the model ID for Codex. For AGY it is the selector without
  its level, with one verified exception: `gemini-3.1-pro` is sent as
  `gemini-3.1-pro-preview`.
- The menu leaves out discovered models whose wire name the route does not
  serve. A model returns as soon as the route serves it. The configured default
  is always offered, even when discovery does not list it, so a menu never
  becomes empty and the raw discovery is never overwritten. An unserved default
  raises a warning, which stays open while the route cannot be read.
- A read that fails, has a malformed or blank row, or lists no models for the
  owner means "route unknown": the last good result and its age stay in place.
- Discovery writes keep the last route result, so a new model list is checked
  on the next cycle without flapping. Every read-modify-write of the shared
  catalog file takes one reentrant file lock. Removing or replacing the route
  setting clears the old route result on the next cycle, even if the new route
  cannot be read yet.
- An Antigravity launch is refused before start (`external_model_unserved`)
  when a read of the same route file, under two hours old and not dated in the
  future, shows its model is not served. This includes the configured default:
  the menu still offers it, but a turn with it could only fail later with an
  unknown outcome. No work ran, and the owner is pointed to `/model`. Older
  evidence still shapes the menu, but it never refuses a launch.
- A model that the route starts serving after it was hidden gets the selector's
  "new" highlight for seven days, like a newly discovered model. The first
  route check marks nothing: what is already visible is not news.
- A cache left by an earlier release with the retired built-in list is not
  treated as a last good discovery.
- Claude needs no separate passive check, because its menu already comes from
  the route list.

**C. Checks of models in use (planned; owner decision, 2026-12-02).** Live
checks cover only what is used, so they never spend tokens on unused models:

- After a stack update or a Hub deploy, a `models check` command rebuilds the
  menus and reports the difference from the last accepted state: added,
  removed, no longer served, and any open session or default affected. It exits
  nonzero on breakage. Its explicit `--live` mode runs one minimal turn only for
  each distinct model and level that an open session uses. Live mode runs only
  on explicit invocation, by the owner or by the agent during an update
  acceptance the owner delegated, never from a timer.
- Every other model is checked when a session opens with it: the session's
  first real turn is the check, with no extra request. A definite refusal of
  that model by the provider or route marks it as not working on the current
  stack fingerprint (CLI versions, proxy version and configuration, catalog
  digest). The selector then hides it until the fingerprint changes, and the
  owner gets the usual "choose another model" notice. A success marks it
  working. A timeout, a limit or an outage proves nothing and marks nothing.
- For Claude, the selector then prefers the newest model per family that has
  not been rejected on the current fingerprint.

## Consequences

- A model that the CLI offers and the route serves joins the menu on its own
  within about an hour while the Hub is in use, marked new. A model the route
  stops serving leaves the menu at the next route read.
- The menu is only as current as the last successful route read; the age is
  kept, and the launch check ignores evidence older than two hours, so after an
  idle night the first turns rely on the provider until the next read. Hidden
  models and the unserved-default warning are judged from the last good read on
  every cycle, without a request. A changed default reaches the stored route
  result on the next read.
- The AGY wire rule is a small table that the next AGY update could invalidate.
  The planned update check is the guard: a wrong rule shows up as a hidden
  working model or a refused turn in the acceptance diff.
- Installations without a proxy keep today's behavior: no route file, no check.
- One loopback metadata request per route per monitor cycle; no inference.
