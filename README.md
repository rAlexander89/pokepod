# pokepod (Pocket Pod)

A developer's own pocket team of agents. It takes the tickets assigned to you on your organization's board and does
the work between "in progress" and "ready for review": refinement, development, bot review and QA, on your machine.
You decide when a pull request goes to your organization.

```
org Jira (your tickets) -> your internal board -> refinement -> dev -> bot review and QA
  -> you dispatch a pull request to the org's repo
```

## What it does today

- **Reads your tickets from Jira**, using the Atlassian MCP connection in your Claude session.
- **Keeps its own board** in SQLite, with each Jira status mapped to an internal stage.
- **Works each ticket on its own branch**, `pp-<KEY>`, in a git worktree outside your checkout.
- **Reviews and tests it** with separate agents that read the branch's diff.
- **Tries finished tickets together** on `pp-dev`, a local branch that is never pushed, and runs your tests there. If
  two tickets collide, or the tests fail on the combination, it tells you and names them.
- **Sends nothing on its own to your org's repo.** "Dispatch PR" pushes the branch and opens a pull request under your
  name. Pocket Pod never merges it.
- **Fetches your org's `main` twice only:** when it creates a ticket's branch, and when you dispatch. If the branch no
  longer applies, the ticket goes back to dev with the conflicts to resolve.
- **Records runs and token use** per ticket, sprint, agent and stage.
- **Runs agents through Claude Code** under your own subscription login. What an agent reads is sent to Claude.

## Not built yet

An internal pull request page with line comments, moving the org
ticket to "ready for review" at dispatch, and handling your org's review comments. Some parts of the older, wider
workflow (deploy watching, prod promotion, sprint closing) are still in the code. See `docs/pocket-pod-plan.md`.

## Requirements

- Python 3.11 or newer
- git
- The Atlassian MCP connected in your Claude session (required for discovery)
- For the Claude Code provider: Claude Code, signed in with your subscription

## Getting started

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest
```

After pulling a newer version, run `pokepod upgrade` if the app says the database needs it. It backs the file up first.

New here? Run `pokepod init`. It asks you to connect the Atlassian MCP in Claude Code, then looks
at the git repos under the folders you name. It lists the ones you commit to most, with the
org/repo each pushes to, and you pick the ones to link.

```bash
pokepod init --root ~/code              # interactive
pokepod init --mcp-connected --root ~/code --pick 1,3   # scripted
```

Commands that exist now:

```bash
pokepod link repo api /srv/pokepod/api.git   # link an internal repo
pokepod link board jira 12              # link a Jira board
pokepod list                            # show linked repos and boards
pokepod check                           # verify each link resolves
pokepod doctor                          # check this machine for the Claude Code flow
pokepod model status                    # show the model provider and access
pokepod sync payload.json               # apply a sprint payload from the Claude session
pokepod board                           # the active sprint, grouped by stage
pokepod backlog                         # your backlog (tickets in no sprint), grouped by stage
pokepod sprints --state active          # list sprints
pokepod route "Ready for dev"           # which owner a Jira status routes to
pokepod status                          # when the board last synced, and what is blocked
pokepod move ABC-1 pr_open --actor dev --reason "opened PR"   # move a ticket to a mapped stage
pokepod flag ABC-1 needs-human --actor dev --reason "scope unclear"
pokepod flag ABC-1 needs-human --actor user --clear           # only the user clears a flag
```

To look at the board in a browser:

```bash
POKEPOD_DB=pokepod.sqlite POKEPOD_CONFIG=workflow.json python -m uvicorn --factory pokepod.entrypoints.web.app:create_app --port 8000
```

Then open http://127.0.0.1:8000/board. Pages: the active sprint, the backlog, each ticket,
and the Jira outbox.

`pokepod sync` takes the JSON payload that the Claude session builds from the Atlassian MCP.
See `docs/sync-format.md`.

## How it is built, and how to extend it

`pokepod` is built with four patterns, chosen so that you can change or add a part without touching the rest:

- **Hexagonal architecture (ports and adapters).** The core knows nothing about SQLite, git, GitHub, Jira, or Claude.
  It talks to the outside through *ports* (small `typing.Protocol`s in `src/pokepod/application/ports`), and each outside
  system is an *adapter* that implements one (`src/pokepod/adapters`). The CLI, the web app, and the agent gateway are
  *entrypoints* that call the core (`src/pokepod/entrypoints`).
- **Domain-driven design.** The domain is split into bounded contexts (board, delivery, execution, tracker, workspace)
  that share a small vocabulary (`Stage`, `Role`, `Actor`, `TicketKey`). Rules are pure functions and aggregates in
  `src/pokepod/domain`, with no I/O. A `Ticket` records typed domain events for every change.
- **Inversion of control.** The core never creates an adapter. Frameworks (FastAPI, the CLI parser, the MCP loop) call
  into use cases, and use cases call the ports they were given.
- **Dependency injection.** Use cases take their ports as constructor arguments. One module, `src/pokepod/bootstrap.py`,
  decides which adapter fills each port. There is no DI library; the wiring is plain code.

Dependencies point inward: `entrypoints` and `adapters` depend on `application`, which depends on `domain`.
`tests/test_architecture.py` fails if an import breaks that, so the structure stays intact as the project grows.

Where to start when you want to:

| You want to | Do this |
|---|---|
| Change a rule (who may move a ticket, when a PR is good to merge) | Edit the pure function in the right `src/pokepod/domain/<context>/` package and its unit test. |
| Add a behavior | Add a use case class in `src/pokepod/application/<context>/` that takes ports. Test it with the in-memory fakes in `tests/fakes.py`. |
| Support another system (another tracker, forge, model, or database) | Add a port in `src/pokepod/application/ports/` if none fits, write an adapter in `src/pokepod/adapters/`, add a contract test in `tests/contract/`, and wire it in `bootstrap.py`. |
| Add a screen | Add a view model in `src/pokepod/entrypoints/web/viewmodels/`, a template bound to it, and a route that renders it. |
| Add a command | Add it to `src/pokepod/entrypoints/cli.py`; it asks the container for use cases. |

Read `docs/architecture.md` for the layers, the domain model, the ports, and the testing approach.

## Configuration

`workflow.json` holds identifiers only: linked repos and boards, and model settings.
Credentials are never written to it.

- **Jira:** `JIRA_BASE_URL`, `JIRA_EMAIL`, and `JIRA_API_TOKEN` in the environment, for
  link checks.
- **Model:** the provider is set with `pokepod model set`. The Anthropic API key is read
  from the variable named in the config, never stored in it.

## Layout

| Path | What's there |
|---|---|
| `docs/architecture.md` | The layers, ports, and how to extend them. Start here. |
| `docs/pocket-pod-plan.md` | What Pocket Pod is for, its rules, and the refactor still to do. Read this first. |
| `docs/plan.md` | Earlier decisions and the history of how the flow was built. Superseded where the two differ. |
| `docs/mac-setup.md` | Setup for the Claude Code flow on Apple Silicon Macs. |
| `prompts/` | The system prompt for each agent role. Project rules come from configuration. |
| `src/pokepod/domain/` | The model and the rules: pure code, no I/O. |
| `src/pokepod/application/` | Use cases, and the ports they depend on. |
| `src/pokepod/adapters/` | SQLite, git, forges, Jira, models, runners, config files. |
| `src/pokepod/entrypoints/` | The CLI, the web app, and the MCP gateway. |
| `src/pokepod/bootstrap.py` | The composition root: wires adapters to ports. |
| `tests/` | The test suite, including the architecture rules in `test_architecture.py`. |

## License

MIT. See `LICENSE`.
