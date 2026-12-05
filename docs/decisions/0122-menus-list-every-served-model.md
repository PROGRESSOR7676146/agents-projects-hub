# ADR 0122: Model menus list every model the provider serves

Status: accepted, 2026-12-04 (owner decision, 2026-12-03). Amends ADR 0120 part A
and ADR 0103 (Claude route catalog). Source implementation is separate from
installed acceptance.

## Context

The owner wants the Telegram model menus for Codex, Claude and Antigravity to
show everything the provider really offers on the installation, without manual
lists, and to stay current on their own. OpenCode is out of scope.

ADR 0120 made the menus follow what the loopback route serves, but discovery
still came from each client's own list, and two of those lists were narrow:

- AGY's built-in selectors send the bare family name and carry the level in the
  request body, while the account's route serves mostly level-suffixed IDs. Only
  families with a bare alias on the route could work, so the Antigravity menu
  showed one family of eight. The route also serves models AGY's table does not
  list, such as Claude models offered through Antigravity.
- The Claude menu showed only the newest model of four hard-coded families, so
  older versions and any new family were unreachable.
- Codex discovery read only the first `model/list` page and dropped models that
  list no reasoning efforts.

AGY 1.5.22 accepts an exact selector, `--model gemini-api://<ID>`, which sends
the ID unchanged to the route, with the level in `--effort`. An isolated stub
test on one installation confirmed the path and body field for every served ID;
it does not prove that each model completes an agent turn.

GPT Astra was consulted and agreed with changes, which this decision includes:
group for display but resolve one exact launch descriptor; one resolver for
the menu, turns and native resume; keep legacy sessions' meaning; parse Claude
names for presentation, not admission; do not invent effort support.

## Decision

**Antigravity.** With a configured route (`catalog_route_environment`), the
menu comes from the exact IDs the route serves for the `antigravity` owner. IDs
that differ only by a closed-vocabulary level suffix form one model with those
levels; `default` stands for an ID without a suffix. A bare ID beside its
suffixed siblings stays its own choice: nothing assumes the two are the same
model. A model the route serves only without a suffix also offers the levels
AGY's own table lists for it, which is the request AGY's built-in selector
sends today. AGY's table orders the menu; the route's other models follow. A
table model the route does not serve stays in discovery, so the route check
hides and reports it.

One resolver turns a choice into AGY arguments for turns and native resume: a
level names its own suffixed ID when the route serves it; otherwise the bare ID
is used with the level in `--effort`, which is the request AGY's built-in
selector sends and which the proxy itself maps to a suffixed variant when one
exists. `default` sends no level. A level AGY cannot pass in `--effort`, and a
model whose built-in selector targets a different wire name (`gemini-3.1-pro`),
keep the built-in selector, so their meaning does not change. The exact form is
`--model gemini-api://<ID>` with a matching `--effort`, so a proxy that picks a
variant by the requested level keeps the suffixed ID. On that path IDs come only
from the route's cached model list and must fully match a conservative ASCII
character set, so no URL, path or option reaches the selector; the built-in
fallback keeps its existing trust in the stored selection. Without route
evidence, or without an exact match, AGY's built-in selector keeps today's
behavior.

The menu and the launch evidence come from one route read, recorded together.
The launch check judges the request itself, the model at its level, against
that read: a family with other levels on the route still refuses a level the
route does not serve, and the configured-default warning uses the same rule.

**Claude.** The menu lists every Anthropic-owned model on the route. The newest
model of each known family (Fable, Opus, Sonnet, Haiku) leads as a quick pick
with the efforts the selector always offered (ADR 0103). Older versions, new
families and names outside the usual pattern follow, offered at the configured
effort only, because a name is not evidence of effort support; equal versions
are ordered by ID. Aliases owned by other providers are still never
Claude choices. Choices remain availability-unverified until a later decision
adds evidence.

**Codex.** Discovery reads every `model/list` page within fixed bounds and
fails without a partial list on an invalid or repeated cursor. A model without
listed reasoning efforts is offered as `default`, which omits the effort when a
turn starts.

## Consequences

- New models and families on the route reach the menus on the next route read
  (hourly while the Hub is in use) without a code change.
- Menus can now list models that are served but unsuitable or unavailable to
  the account, such as image or completion models or a model that needs paid
  credits. Turns with them fail with the provider's refusal. The owner decided
  on 2026-12-04 that such models are not hidden and that the Hub invents no
  reason: a refused turn says the selected model is unavailable and passes on
  the provider's own reason when the provider returns one (for example "usage
  credits are required", "model at capacity", "weekly limit reached"), plainly
  or as bounded raw text, without credentials or account identifiers. ADR 0124
  adds that notice for Claude model refusals and ranks menus by recent real-turn
  outcomes; choices without such an outcome stay availability-unverified.
- Proxy aliases added only to make bare names work are no longer needed for
  Hub turns; they remain harmless for legacy sessions and other clients.
- Antigravity installations without a route keep today's menus and launches.
  Codex discovery changes everywhere by design: a second `model/list` page or a
  model without listed efforts now reaches the menu.
- A stored Antigravity choice whose level later appears as its own suffixed ID
  moves to that ID; the proxy already maps the bare name and level to that
  variant, so the target model and level stay the same.
