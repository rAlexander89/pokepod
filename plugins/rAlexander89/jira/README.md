# Jira plugin (rAlexander89/jira)

Jira items for pokepod, provided as an `ItemSource` under the name `jira`.

## How it works

- **Reads go through Claude Code.** A sync is one agent run through the `AgentRunner` the core supplies. The run
  is granted the Atlassian connector's read tools as `external_tools`, with no engine tools, and it answers with one
  JSON object. The plugin does not build a Claude command.
- **Answers are untrusted.** The answer is parsed and checked against the schema in `pokepod_jira/schema.py` (the same
  schema is written into the prompt). A refusal, a malformed answer, and a missing connector each raise
  `ContractError`, with `retryable` set as described in `pokepod_jira/answer.py`.
- **Writes.** `set_state` queues a transition in the board's outbox. `comment` and `link` write the board.
- **Imports.** The plugin imports only `pokepod.plugin_api` and the standard library.

### External tools requested

The sync asks for these, by Claude Code's name for them:

- `mcp__atlassian__getAccessibleAtlassianResources`
- `mcp__atlassian__searchJiraIssuesUsingJql`
- `mcp__atlassian__getJiraIssue`
- `mcp__atlassian__getTransitionsForJiraIssue`

The plugin requests no write tool. Sending transitions to Jira is still the core's job (see debt).

### Errors the user sees

If the Atlassian connector is not connected in Claude Code, the sync stops with:
`The Atlassian connector is not connected in Claude Code. Connect it there and try again.`

## Wiring (the core's side)

The core asks the registry for the `jira` ItemSource and calls it with `agent_runner` (the `claude-code`
`AgentRunner` provider), `tickets` and `outbox` (the board's repository and outbox), `sync` (the board's sync), a
scratch folder, the model, and the actor and origin its own board writes use. If the plugin is not enabled, the
sync refuses with `Jira is not installed or not enabled; ...`. No ItemSource is wired in that case.

## Known gaps

These need a decision or a change outside this plugin before the plugin works against a real Claude Code install.

- **The Claude Code runner has no profile for this plugin.** `ClaudeCodeRunner` looks up `request.agent` in its
  `PROFILES` table and refuses an unknown name. The plugin uses the agent id `jira` (`pokepod_jira/source.py`, `AGENT`).
  A `jira` profile needs a built-in tool list that is not empty (`--tools` with no value would consume the
  following arguments), and no gateway tools.
- **The runner requires a git worktree as the run's directory.** `ClaudeCodeRunner.run` refuses a `workdir` that
  has no `.git`. A Jira read has no repository, so the plugin passes a scratch folder that is not a worktree. The
  runner needs a way to run a connector-only agent without a worktree. The plugin does not fake a `.git` marker.
- **The connector-missing signals are unverified.** The brief said the core already detects a missing connector,
  but `src/pokepod/adapters/tracker/jira_session.py` has no such detection. `pokepod_jira/connector.py` defines the signals,
  as a heuristic: the word "atlassian" together with a phrase such as "no such tool" or "don't have access". They
  have not been checked against a real run with the connector disconnected.
- **The live config does not enable this plugin.** Until it does, the Jira sync refuses (see Wiring).

## Debt

These are deliberate for v0, and each one is a later change.

1. **Storage.** The plugin writes through the core's board tables (`ticket`, `project`, `sprint`, `sprint_event`,
   `ticket_event`, `stage_mapping`, `project_status`, the outbox, and the sync run log), using the same calls as the
   core's sync (`SqliteBoardSync.apply`, `SqliteTicketRepository`, `SqliteOutboxQueue`). Moving Jira's tables into the
   plugin is a later change, and it needs the core to keep a generic item table, as `docs/plugins-plan.md` describes.
   No table moved in this change.
2. **Webhook.** The Jira webhook receiver (`/webhooks/jira/{token}` in `src/pokepod/entrypoints/web/agents_views.py`) and
   `src/pokepod/domain/tracker/jira_webhook.py` stay in the core. The receiver only wakes the loop (`host.wake()`). It moves
   to this plugin later, through `host.route`.
3. **Sending queued moves, linking blockers, and sprint moves.** The core still sends these through its own
   `ClaudeSessionTracker` (`src/pokepod/adapters/tracker/jira_session.py`). Only the sync reads through this plugin.
4. **Sync log detail.** The core's sync used to log the mapping problems and the counts of each kind. The plugin
   returns the items only, so the core logs the count of tickets and not the problems.
5. **The factory's arguments.** `sync`, `tickets` and `outbox` are the core's objects, passed in by keyword. The
   plugin types them by protocol and does not import the core.
