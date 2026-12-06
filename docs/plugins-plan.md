# Plan: a core engine and plugind plugins

Status: in progress, updated 2026-11-20. Four plugins are built (`github`, `jira`, `claude-code`, `agents`); see
"Progress log" and "What is left, and what to do next" at the end for the latest. Branch: `plugins`.

## Goal

The core is a small engine. It hosts plugins, owns the store and the config, moves events and data between them, and
runs the auto loop. Everything a user might want is a plugin: each integration, and the workflow itself. A plugin
ships as its own public repository and package. A user installs the plugins they need and enables them in config.

## Terms

| Term | Meaning |
|---|---|
| **Core** | The engine: host, contracts, event bus, outbox, store, config, scheduler, CLI and web shells. |
| **Plugin** | One installable package that provides everything for one integration or one feature (for example, all the Jira pieces). |
| **Contract** | A typed interface the core defines: a port, an event type, or a record. Names no vendor. |
| **Port** | A capability the core asks for by name (`ItemSource`, `SourceControl`, `ModelRunner`). Config picks the provider. |
| **Event** | A fact that happened, announced after commit. Many plugins may subscribe. Handlers return nothing. |
| **Hook point** | A named place in a core flow where handlers run in order and may veto or wrap. Only two in v1. |
| **Outbox** | A table written in the same transaction as a change and drained by the plugin that owns the external effect. |
| **Agent** | A named role: a prompt, a model provider, the tools it may use, and what it may do. Defined by the workflow plugin. |
| **Workflow** | A graph of agent steps and states, defined by the workflow plugin. An instance of a workflow belongs to one user's config. |

## Plugins

**Shipped in v1 (first users):**

| Plugin | Provides |
|---|---|
| `pokepod-jira` | Jira as an `ItemSource`: the REST client, the optional Claude-session transport, the webhook route, the sync payload, the write outbox. |
| `pokepod-github` | GitHub as a `SourceControl`: the `gh`-based forge, PR status, the webhook route, deploy status reads. |
| `pokepod-claude-code` | Claude Code as a `ModelRunner` and `AgentRunner`: the CLI runner, the MCP gateway the agents call, the usage events. |
| `pokepod-workflow` | The agent and workflow definitions: agents, workflows, the transition guard, the default workflow (today's five-step pipeline), and instance upgrades. |

**Later (not in v1):** `pokepod-slack`, `pokepod-webhooks` (generic inbound and outbound), `pokepod-usage` (token accounting; the
usage events are in `pokepod-claude-code` for now), `pokepod-orchestrator` (several workflows at once), `pokepod-gitlab`,
`pokepod-ollama`, `pokepod-anthropic` (Anthropic API).

**Rules for every plugin:**

- One distribution per integration. A plugin holds all of that integration's pieces.
- A plugin never imports another plugin's code. It uses ports, events, and its declared requirements.
- A plugin declares what it requires with a version range, for example `requires: {"pokepod-workflow": ">=1,<2"}`.
  Discovery refuses to load it when a range fails, and says why.
- A plugin's settings live in its own namespace in `workflow.json`. Secrets come from the environment or the OS
  keychain, never from config.
- A plugin owns its tables through its own numbered migrations.

## Mechanisms for moving data

1. **Ports (pull).** The core asks for a capability. Exactly one provider per port is chosen in config.
2. **Events (push, after commit).** The core announces facts such as `item.transitioned`, `change.opened`, and
   `run.finished`. Handlers run after the transaction commits. A failing handler is logged to the activity log and
   skipped; it does not undo the change.
3. **Outbox (external effects).** A change that must reach an outside system (a Jira status, a Slack post) writes an
   outbox row in its own transaction. The owning plugin drains the outbox. This gives at-least-once delivery without
   holding a transaction open across a network call.
4. **Hook points (chain).** Two only in v1:
   - `transition.guard`: may refuse a state change, with a reason. A guard that raises refuses the change (fails closed).
   - `model.around`: wraps a model call. Used by usage accounting.

   Handlers run in priority order, with plugin name as the tiebreak. Nothing depends on import order.

**Loop guard.** An event emitted while handling an event is counted. Past a fixed depth the engine stops and logs it.

**Payloads.** Events and outbox rows carry plain, JSON-serializable data, versioned by name. No ORM objects and no
runtime handles cross a plugin boundary.

## Example: a Jira change through the system

1. `pokepod-jira`'s webhook route receives an update and normalizes it to the core's `ItemSnapshot` type.
2. The core proposes a transition. `transition.guard` handlers run; `pokepod-workflow` checks the move against its states
   and agent rules. A refusal stops the move and returns the reason.
3. The core commits the transition and its outbox rows in one transaction.
4. The core emits `item.transitioned` after the commit.
5. `pokepod-jira` drains its outbox and writes the status back to Jira. `pokepod-slack`, when installed, posts from the same event.

## Compatibility and dependencies

- **Core and API.** `pokepod-plugin-api` follows semantic versioning. Within a major version it only grows. A removal takes
  one minor release of deprecation warnings first.
- **Plugins.** Each plugin follows semantic versioning. A change its dependents cannot absorb is a major bump. Dependents
  then update their declared range on their own schedule.
- **Plugins are not forced to stay compatible forever.** A plugin may break at a major version. What is guaranteed is
  that the break is declared: a dependent with a range that excludes the new version is refused at load, with the
  reason shown, and never fails silently.
- **Lock file.** `pokepod.lock` records the exact core and plugin versions. An install can be reproduced.
- **No automatic installs.** `pokepod update --check` (opt-in) shows what is newer. Nothing installs by itself.

## The workflow plugin

This plugin defines what agents exist and how they work together. It is the largest plugin in v1.

**Agents.** An agent definition has a name, a prompt, a model provider (by port name, resolved through config), the
tools it may use, and the actions it may take (for example, move an item to these states). The default plugin ships
the five current roles (product, staff, dev, qa, and the reviewers) with their prompts from `prompts/`.

**Workflows.** A workflow definition has:
- states and transitions for items, and which agent acts in each state;
- steps, each naming an agent and its inputs and outputs;
- the approval points where a person must decide.

The default workflow reproduces today's five-step pipeline (product, staff, gate, dev, qa). The existing LangGraph
code is replaced by this definition; its tests become tests of the default definition.

**Versions and runs.** Each workflow definition has a version. A run pins the version it started with, so a change to a
definition never reinterprets a run in progress.

**Instance upgrades.** A user's workflow instance stores the definition version it was created with, and its settings.
Upgrading is explicit:

- `pokepod workflow upgrade <id> --to <version>` always runs a dry run first, listing which items move where.
- Each definition version declares an upgrade step from the previous one: a state mapping and a settings migration.
- An item in a state the new version removes needs a mapping. Without one, the upgrade stops.
- The upgrade runs in one transaction, after a database backup, and is recorded in the activity log.
- The upgrade is refused while any run on the instance is active.

Schema migrations (the core's job) and instance upgrades (this plugin's job) are separate commands. A database
migration never changes how a workflow behaves.

## Versions of the Jira and GitHub plugins

Each plugin with settings follows the same pattern as the workflow plugin: a settings version, and a migration per
version applied by `pokepod upgrade`. Jira's status mapping is the main example.

## Config

`workflow.json`:

```json
{
  "schema_version": 2,
  "plugins": {
    "pokepod-workflow":    {"enabled": true, "settings": {"definition": "default", "instance": "main"}},
    "pokepod-jira":        {"enabled": true, "settings": {"transport": "rest", "site": "<set by user>"}},
    "pokepod-github":      {"enabled": true, "settings": {}},
    "pokepod-claude-code": {"enabled": true, "settings": {}}
  },
  "providers": {"item-source": "jira", "source-control": "github", "model": "claude-code"}
}
```

## The UI API

The engine exposes a versioned JSON API and an event stream. Every UI is a client of it: the built-in web app, a user's
Go/templ/htmx server, a plain HTML, JS, and CSS folder, or anything else. A UI never reads the store or imports engine code.

- **Document.** An OpenAPI description covers every endpoint and is versioned like `pokepod-plugin-api`. Clients are generated
  from it.
- **Reads.** Board, item, run, activity, and usage queries, returning view-ready JSON.
- **Commands.** Transition an item, comment, start or stop a run, approve a step. Each command passes the same guards
  as the CLI.
- **Events.** `GET /api/v1/events` as server-sent events. Each event has a name, a version, and a payload schema
  documented alongside the OpenAPI. A client resumes from the last event id it saw.
- **Access.** Two modes. An external UI server holds the API token and calls the engine server to server, so the token
  never reaches a browser. A browser-direct client exchanges the token for a short-lived session cookie; write calls
  require a CSRF token.
- **Binding and origins.** The API binds to 127.0.0.1. CORS is off by default; origins listed in config are allowed.
- **Static UIs.** The engine can serve a user's folder at `/ui/<name>` under a strict content security policy: no inline
  scripts unless the user opts in, and the API as the only connection out.
- **Theming.** The core defines design tokens (CSS variables). A theme is a token file plus an optional user stylesheet.
  Themes never run scripts.
- **Stability.** The API is declared stable together with `pokepod-plugin-api` at 1.0. Before then it changes only in the
  phase that adds the change.

## Browser testing behind Cloudflare Access (later)

Agents run regression logins in a headless browser against a staging host the owner controls. The engine gets a
`pokepod-browser` plugin (a browser port, Playwright or similar). No Cloudflare or Terraform plugin exists.

- **Access tokens are created outside the engine.** A Cloudflare Access service token, scoped to the staging host
  only, is created and rotated by Terraform in the owner's infrastructure repository. A person reviews and runs each change.
- **The engine only reads the token.** `pokepod-browser` takes the two header values (`CF-Access-Client-Id`,
  `CF-Access-Client-Secret`) from the system keychain through the `keyring` library (macOS Keychain, Windows Credential
  Manager, or Linux Secret Service), with environment variables as a fallback, and attaches them to the session. It never calls Cloudflare.
- **Agents never manage access.** They cannot create, rotate, or revoke tokens, or change Access policies.
- **Terraform state holds the secret.** State lives in an encrypted remote backend with restricted access and stays
  out of git.
- **Test accounts are separate from real users.**

## Trust

Plugins are ordinary Python with the same access as `pokepod`. The core never downloads or installs one. The README says so.

## Proving it

- **Contract tests.** Each port has a test suite that every provider must pass. The first-party providers pass them,
  and so does a fake provider in `pokepod.plugin_testing`.
- **Import lint.** Plugins may import only `pokepod.plugin_api` from `pokepod`. A test enforces it, and plugins may not import
  each other.
- **Default-behavior test.** A fresh install with the shipped plugins runs the same flows as today's `main`.
- **Example plugin.** `examples/pokepod-example`: a small plugin that uses every hook point and mechanism. It is the author
  template and an end-to-end test.

## Phases

Each phase ends with the full suite green and a PR.

0. **Contracts on paper.** The contracts as Protocols and dataclasses in `pokepod.plugin_api`, plus the snapshot test and the
   port mapping test. No behavior change. Done.
1. **Migrations.** One runner, the core namespace, `pokepod upgrade` with backup, dry run, and the newer-database guard.
   Done when a database from `main` and a fresh one migrate to the same schema, running twice changes nothing, and a
   saved database from each release migrates in the tests. Done.
2. **Core records and rename.** Generic `ItemRef`, `Event`, and the workflow id on scoped tables, with an implicit
   `default`. Ports renamed to generic names, with current adapters kept working behind them. Done: workflow scoping
   is migration step 6; the board, forge, workspace, and model port each have a contract adapter in
   `pokepod.adapters.contracts`, checked by the mapping test. Left: `AgentRunner` (needs tool grants, phase 3),
   `Workspace.release`, and `ToolLifecycle`. The core still uses its own record types internally; that changes when a
   plugin needs it.
3. **Host, part one.** Discovery, `requires` checks, `provide`, `subscribe` (after commit), the outbox, the two hook
   points, `command`, `migrations`. The contract test kit and the example plugin. Done: `pokepod.plugin_api.Host`,
   `application/plugins` (registry, loader with checks and ordering, hook runners), `adapters/plugins` (entry-point
   discovery), `transition.guard` checked in `TicketCommands.move_stage` (lowest priority first, fails closed),
   `item.transitioned` delivered after commit, `model.around` as a chain over the contract model runner, the example
   plugin in `examples/pokepod-example`, and `application/plugins/testing.py`. Left for the next slice: the CLI does not yet
   add plugin commands (needs the config's `plugins` section, phase 5); `model.around` is not on the live model path
   until phase 6 moves the model calls onto the contract; no plugin is loaded by default.
4. **Host, part two.** `screen`, `route`, `cycle_step`. The example plugin gains a screen and a step. The UI API (above)
   ships in this phase, and the built-in web app is rebuilt as its first client. Anything the built-in UI needs that
   the API lacks is added to the API, not worked around. Partly done: `route`
   and `cycle_step` are in the host, mounted by the web app and the auto loop (a plugin cannot take a core path). The UI
   API v1 is in `entrypoints/web/api.py`: version, item reads, a guarded transition behind a bearer token that is off
   until configured, and an OpenAPI document at /openapi.json. Writes act as the user actor. Left: `screen` (templates),
   the event stream, the static UI mount with its content security policy, and rebuilding the built-in web app on the
   API.
5. **Config and lock.** `schema_version` for `workflow.json`, the `plugins` and `providers` sections, `pokepod.lock`, and
   migration of an old `workflow.json`. Moved here from phase 2 so the lock and the plugin section track real plugins
   from the start. Done: config format 2 adds
   `plugins` (enabled, settings) and `providers`; a format 1 file loads unchanged and `pokepod upgrade` rewrites it with a
   backup; `pokepod.lock` is written by `pokepod lock` from the loaded plugins and refuses if any enabled plugin is refused; an
   enabled plugin that is not installed is refused; `pokepod plugins list` shows each plugin's status; a plugin's commands
   appear in the CLI once it is enabled, and cannot shadow a core command. The Container loads what the config enables.
6. **Extract the four plugins**, one PR each: `pokepod-github`, `pokepod-jira`, `pokepod-claude-code`, `pokepod-workflow`. Each moves its
   code, tests, and migrations, and passes the contract tests.
7. **Instance upgrades.** `pokepod workflow upgrade` with dry run, mappings, and the active-run guard.
8. **Publish.** Each plugin moves to its own public repository with its own version. Before publishing: remove sample
   keys and internal hostnames (for example, `gitlab.local` and `ABC`/`FKST-29` in docs and tests), keep `runs/`, the
   databases, `workflow.json`, and credential files out of every repository, and make `pokepod-plugin-api` its own
   installable package. `pokepod plugins list` and `pokepod plugins check` ship here.
9. **Later plugins**, in their own plans.

## Layout, identity, and the descriptor

- **Layout.** `plugins/<author>/<name>/`, each with its own `pyproject.toml`, `pokepod-plugin.toml`, package, and tests.
  The first-party plugins are authored by `rAlexander89`, so GitHub is `plugins/rAlexander89/github/`, with identity
  `rAlexander89/github`.
- **Identity.** A plugin is `author/name`. The config key, the lock file, and the CLI use that form.
- **No plugin dependencies.** A plugin cannot name another plugin. It depends only on `pokepod.plugin_api` and on its own
  Python libraries (declared in `pyproject.toml`). Two plugins work together through the ports the user configures and
  the events the core delivers. The `requires` field has been removed from the manifest.
- **The descriptor is `pokepod-plugin.toml`.** It holds what the install screen and the host need, and it is read without
  running plugin code:

```toml
name = "github"
version = "0.1.0"
api = ">=0.1,<0.2"            # the plugin API range it was written against
provides = ["SourceControl"]  # ports it implements
capabilities = ["network", "subprocess"]  # declared for the consent prompt; not enforced in v1
display_name = "GitHub"
description = "Pull requests, merges, CI status, and the GitHub webhook, through the gh CLI."
source = "https://github.com/rAlexander89/pokepod-plugin-github"

[author]
slug = "rAlexander89"       # the first half of the plugin's identity
name = "<your name>"
twitter = "lda_trb"
linkedin = "https://www.linkedin.com/in/ryan-acosta-1aa428198/"
source_control = "github"
source_control_username = "rAlexander89"
```

**Author details.** The `[author]` table is optional beyond the name. It is shown on the install screen and is not
used by the host to make any decision.

**Install.** A plugin is installed from a repository link or an uploaded folder. The install screen reads the
descriptor, shows the capabilities and the source, and asks for consent. The commit is pinned in `pokepod.lock`. There is
no resolver: with no dependencies between plugins, the install is one plugin at a time.

## Architecture for the agent runs, the tool server, and Jira

These are decided. They keep the public contracts generic, so no plugin needs another plugin.

- **Agent runs.** The agent-run contract carries everything a run needs: the agent's name, its system prompt, its task,
  its model, the tool operations it is granted, the item and worktree it works on, its run folder, and its timeout. The
  result carries the exit code, whether it timed out, and where the output was written. Any runner that implements the
  contract can run an agent. Claude Code is one such runner.
- **The tool server is a core transport, not workflow logic.** The core runs it. It serves the contract operations an
  agent has been granted, to whichever runner connects. It knows nothing about Jira, GitHub, or the stage set. An
  operation is provided by the plugin that implements its port, and the core enforces the grant on every call. The
  agent's prompt cannot grant a tool. The workflow plugin decides which agent gets which grant, through the agent's
  definition.
- **A plugin asks for capabilities through the contracts, never for another plugin by name.** Jira's sync needs to read
  an issue list. How it does that is Jira's business: through the Atlassian connector, through the REST API, or by asking
  an agent runner through the `AgentRunner` port, which the core fills with whichever runner the user has configured.
  If something is missing, such as the Atlassian connector not being installed, the plugin reports it, and the core
  shows the message to the user. The plugin does not decide how to recover.
- **The Jira plugin's storage.** The Jira tables belong to the Jira plugin. The core keeps a generic table of items,
  each with a workflow id, a key, a title, and a state name. The Jira plugin maps its own statuses onto the state names.

## v0 decisions (what is in, what is deferred)

- **Claude Code is the v0 agent engine.** Its plugin runs the agents and the Jira sync.
- **Jira runs through Claude Code**, asking for the Atlassian connector tools it needs (`external_tools`). The core
  reports a missing connector as a plain message. The detection of that message is a heuristic until a live run
  confirms it.
- **Agent instructions come from the agents table** when the agents plugin is enabled. The core falls back to
  `prompts/` when it is not. The fallback goes when the workflow reads the table itself.
- **The workflow stays in the core for v0**: the stage set, roles, routing, and merge gate. Moving it into a plugin is
  after v0.
- **The old gateway still serves the workflow's own tools** (approve, move, flag, run tests, commit, app control). The
  tool server serves contract operations and is not wired into runs for v0: the workflow's tools are not contract
  operations yet.
- **Jira's storage stays in the core's board tables** for v0. The webhook stays in the core.

## Phase 6 plan: moving the integrations out of the core

Each extraction is one commit, and the suite stays green after each one. Plugins are developed inside this repo under
`plugins/<name>/`, each with its own `pyproject.toml`, entry point, and tests. They move to their own repositories only
once their interfaces have settled (phase 8).

**What the core has today, by integration** (from the import trace):

| Integration | Code | Coupling to the core |
|---|---|---|
| GitHub (moved: `plugins/rAlexander89/github`) | was `adapters/forge/forge.py` (GitHub), `forge/github_status.py`, `domain/delivery/github_webhook.py` | Low. Imported by `bootstrap.py` and `github_status`. One helper from `domain/delivery/checks.py`. |
| Claude Code (moved: `plugins/rAlexander89/claude-code`) | was `adapters/model/claude_code.py`, `adapters/runner/claude_code.py`; the tool server is now the generic `adapters/tools` | Medium. The gateway calls `RunTools`, which is in the application layer. |
| Jira | `adapters/tracker/*`, `application/harness/jira.py`, `domain/tracker/jira_webhook.py`, the Jira tables and `board_sync.py` | High. Sync writes the core's board tables, and status mapping depends on the stage set. |
| Workflow | `application/harness/*`, `domain/delivery/pipeline.py`, `merge_gate.py`, `routing.py`, `domain/board/stages.py`, `domain/shared/roles.py`, `prompts/` | Very high. The board, the CLI, and the web app all import the stages and roles. |

**Steps, in order:**

1. **GitHub** (`plugins/pokepod-github`). Done in the code: the GitHub
   forge, its status reader, its check summaries, and the webhook route are in `plugins/rAlexander89/github/`
   (identity `rAlexander89/github`, entry point `rAlexander89.github`). The core no longer contains GitHub code;
   GitLab remains a core forge until its plugin exists. A repo that names `github` gets the plugin when it is
   enabled, and a clear refusal when it is not. Decisions made along the way:
   - **Identity and entry points.** The entry point name is the identity with "/" written as ".". The first dot is the
     separator, and author names cannot contain dots. Verified: the packaging tool accepts the dotted name.
   - **Waking the loop.** The host has `wake()`. The web app points it at the auto loop's signal, so a plugin's webhook
     never reaches into core internals.
   - **Imports.** A plugin imports only `pokepod.plugin_api` from `pokepod`. An import-lint test enforces this for every plugin's
     code (its tests may use the core).
   - **Install for development.** `.venv/bin/pip install -e plugins/rAlexander89/github`. Plugin tests run with
     `pytest`, which includes `plugins/`.
   - **Still to do before this step is complete:** enable the plugin in the live `workflow.json`, and restart the
     servers. Both wait on your go-ahead for the config. Prepared: the engine has no default
   source control. A repo's `forge` is the name the user chose at onboarding (`pokepod init --forge NAME` without a
   terminal). The built-in `github` and `gitlab` forges are still in the core, chosen by name only, until their
   plugins exist. `local` means plain git with no hosted remote. A repo with no choice, or a local repo, gets a forge
   whose calls say why they cannot be made. Move the GitHub forge and its status and webhook code. The core selects a
   `source-control` provider through the registry and config instead of constructing `GitHub` directly. GitLab stays in
   the core for now, since it is a separate vendor and moves in its own step.
2. **Claude Code** (`plugins/pokepod-claude-code`). Move the model adapter, the agent runner, and the gateway. The gateway
   becomes a route the plugin registers, and calls the core's `RunTools` through the contracts.
3. **Jira** (`plugins/pokepod-jira`). Needs a design decision first: whether Jira's tables are plugin-owned (with the core
   holding a generic item table), or stay in the core as the board's storage. See the questions below.
4. **Workflow** (`plugins/pokepod-workflow`). Last, because it is the most entangled. The stage set and roles become
   the workflow plugin's definition, and the core's board code refers to states by name, not by the stage enum.

**Rules that apply throughout:**

- A plugin imports only `pokepod.plugin_api`. Anything else it needs from the core is either moved into the plugin or
  added to the contracts first. An import-lint test enforces this, the same way the architecture test enforces the
  core's layers.
- The core keeps no vendor names after each step. The architecture test gets a check for the vendor names that
  must leave `src/pokepod` for each plugin.
- Each plugin's tests move with it. The core's contract adapters that the plugin replaces are deleted, and the mapping
  test is updated to point at the plugin's implementation.
- Each step is reversible until the next one starts: the commit can be reverted without touching the other steps.
- The live config (`workflow.json`) is changed only with your approval, since it holds your real repositories.

**Questions before step 1:**

1. Layout: `plugins/<name>/` inside this repo, as proposed?
2. The import rule: plugins may import `pokepod.plugin_api` only. Shared helpers, such as `pairs_state` in
   `domain/delivery/checks.py`, move into the plugin that uses them, or into `plugin_api` if more than one plugin needs
   them. Agreed?
3. The live `workflow.json` will need a `plugins` section that enables `pokepod-github` once it moves. I'll propose that
   change to you before editing your config.
4. Jira's storage (step 3) is the biggest open design question. I'll bring options to you when we get there.

## Decisions

Answered:

1. **Discovery:** pip entry points, plus a local folder for development.
2. **Workflow scoping:** in the core now, as a generic workflow id.
3. **Stages and roles:** owned by the workflow plugin. Agents and workflows are plugin-defined.
4. **Plugins, not one plugin per feature.** One distribution per integration or feature.
5. **Update check:** opt-in.
6. **Event handlers:** run after commit, not inside the transaction.
7. **Hook points:** two in v1 (`transition.guard`, `model.around`).
8. **Dependencies:** declared with version ranges. Plugins may break at a major version and must say so.
9. **Shipped plugins for v1:** `pokepod-jira`, `pokepod-github`, `pokepod-claude-code`, and `pokepod-workflow`.
10. **UI:** a versioned JSON API and event stream. Any UI stack is a client. Browser-only UIs are served as static
    folders under a strict content security policy. Theming uses design tokens.
11. **Tools are contract operations.** Agents call operations such as `item.comment` or `change.open`, so workflow
    definitions name no vendor. Plugins implement them; config picks the provider. A plugin may add its own tools under
    its own name (for example, `github.request_review`). The engine checks each call against the agent's grants at dispatch.
12. **Tool lifecycle.** A plugin may implement `setup`, `health`, and `teardown` to manage its own resources. Retries,
    timeouts, and idempotency are declared as data in the manifest. Lifecycle callbacks never change engine decisions.

Open:

- **Jira transport.** REST by default. The Claude-session transport (through the Atlassian MCP) stays as an option
  only if it still works after the MCP endpoint change scheduled for 2027-03-01.
- **Tool lifecycle, later.** `refresh_auth` (renewing tokens before they expire) is deferred until a v1 plugin needs it.
  The v1 lifecycle is `setup`, `health`, and `teardown`.

## Progress log

Newest first. Each line names the commit; the suite was green at each (937 tests at the last one).

**2026-11-20: sprints, closing a sprint, and promoting to prod**

- `b603fe5` Promote bar: only the step running now is yellow. GitHub reports steps not yet started as `pending`; those are
  waiting.
- `46bfefb`, `df8331c` Close sprint reads every ticket in the sprint from Jira, then walks each Done ticket through
  Jira's workflow to a Done status, one move at a time (the workflow has no direct move to Done). It never returns to a
  status it has been in, and stops after 12 moves. A ticket that cannot be walked keeps the sprint open and says why.
- `3972c38` Live progress panel on the Sprints page: a step per action, the request sent and the answer for each call
  (method, path, body, status, time, summary), no credentials. It refreshes itself and reloads the page once at the end.
  `Trail` and `OperationLog` in `application/harness/trail.py`; one latest operation, in memory.
- `7442263` Settings page (`/settings`). A plugin adds a box with `Host.settings_box`: fields, a save handler, current
  non-secret values, a status line. Secrets are never read back; blank means keep the saved one. The Jira connection is
  the first box.
- `bdd636d` The Jira plugin implements a new `SprintManager` port: it checks the site, email and API token with Jira and
  keeps them in an owner-only file (`~/.config/pokepod/jira.env`, or `POKEPOD_JIRA_CREDENTIALS`; environment variables win), and it
  creates, reads and closes sprints over REST, because the Atlassian connector has no tool for that. Closing creates the
  next sprint if none is upcoming (name = trailing number + 1), moves not-Done tickets into it, closes, and syncs.
- `63abc7b`, `bf52fd9`, `c50c067`, `9e9ee99` Promote main to prod from the Sprints page: one standing button that starts
  the repo's `deploy-prod.yml` for GitHub's main. It is blocked while any sprint is active. The bar shows that run's steps
  (step 1 > step 2 > ... > Deployed) in grey, yellow, green and red. It shows only a deploy pokepod started. The per-ticket prod
  button is gone.
- `ef0aa92` The GitHub plugin lists a repo's workflows with one `gh` call per workflow; these now run side by side, are
  cached for 60 seconds, and every `gh` call times out after a minute.
- `04836e2` Sprints tab (every sprint, done counts, prod state); carry-over panel for not-Done tickets left in a closed
  sprint; Pipeline board layout (a read-only top row naming every column when some are empty, and only the columns with
  tickets below it); `?sample=1` previews it with two static cards that exist only in the page.
- `018df75` Triage agent, one run per ticket at a time, QA tools, the workflow defined in one place, error notices that
  carry a ticket and a stage (migration 9), and ticket diffs taken against `origin/main` (GitHub's "Merge pull request"
  commits are recognised).

Plugin API changes, all additions, snapshot regenerated each time: `SprintManager` (`configured`, `save_credentials`,
`get_sprint`, `create_sprint`, `complete_sprint`, `sprint_issues`, `finish_issue`, `observe`), `SettingField`, and
`Host.settings_box`. The GitHub plugin gained `workflows`, `dispatch` and steps on `jobs`. The Jira plugin now provides
`ItemSource` and `SprintManager`.

Found along the way, and fixed: a sprint closed in Jira stays "active" here, and its tickets are dropped by the next
sync, because the sync reads only open sprints. Every sync now asks Jira for the state of each sprint that is not closed
(`reconcile_sprints`, needs the REST credentials), and a test pins the behaviour.

## What is left, and what to do next

Settled on 2026-11-21:

1. **Jira transport is REST.** The Jira plugin provides a new `TrackerClient` port (`sync_payload`, `observe_items`,
   `send_transitions`, `link_blocks`, `move_to_sprint`) over the same credentials the Settings box saves. The sync read
   and the outbox sends use it whenever credentials exist (`RestFirstTracker` in `bootstrap.py`); the Atlassian
   connector path remains only as a fallback for a user with no saved credentials. Checked live and read-only: the
   search, paging and field mapping work (zero tickets came back because every FKST ticket is already Deployed to prod
   and no sprint is open).
2. **The nine stale moves are gone.** Cause: a move to a stage with no Jira status queued nothing and also left the older
   pending move in place. Now such a move supersedes the ticket's older pending moves. The nine live rows were marked
   superseded.
3. **Hotfix review** is removed (a hotfix is a label). Core migration 10 is applied to the live database.

Still open: which Jira status counts as "Done" for a closed sprint. "Deployed to prod" is the only Done-category status
in FKST, so walking tickets to Done says they are deployed to prod before any promote. Options: add a "Done (on dev)"
status in Jira, walk to a configured status, or walk only after the prod deploy succeeds.

Gaps found, not yet fixed:

- Sync finds a sprint only if it holds one of your tickets, so a new, empty sprint is not listed. Read the board's
  sprints over REST (`/rest/agile/1.0/board/{id}/sprint`) in `reconcile_sprints`.
- A promote is followed only through the Done tickets it is noted on. With none Done, the deploy runs but the bar does
  not follow it.
- Not yet run live: creating the next sprint, moving not-Done tickets through the connector, and completing the sprint
  (only the walk to Done ran against the real Jira); and the bar's colouring through a whole deploy (watched mid-run once).
- Settings has one box. Add boxes for the GitHub plugin (the webhook secret is read from `POKEPOD_GITHUB_WEBHOOK_SECRET`; hook
  714127090 points at a dead tunnel) and for the Claude Code plugin.

Hygiene:

- A Jira API token was pasted into a chat on 2026-11-20. Revoke it at id.atlassian.com and create a new one in Settings.
- `workflow.json.bak-*` is now in `.gitignore`. Nothing is pushed; the branch is named `plugins`.
- `docs/TODO.md` still lists the Jira webhook steps from before; fold it into this file or update it.

Next, in order:

1. Settle items 1 and 2 above.
2. Close the next sprint for real with the panel open, and fix whatever the create and move steps show.
3. Read the board's sprints over REST in `reconcile_sprints` (sync and sends are already REST).
4. Add the GitHub and Claude Code settings boxes.
5. Continue the plan's own phases: 6 (extract `pokepod-workflow`), 7 (instance upgrades), 8 (publish: remove sample keys such
   as `FKST-29` and `gitlab.local` from docs and tests, and make `pokepod-plugin-api` its own package).

