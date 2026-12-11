# Changelog

All notable changes to Pokepod. Versions follow [PEP 440](https://peps.python.org/pep-0440/): `0.1.0a1` is the first alpha of 0.1.0,
and a release tag is the same with a `v` in front (`v0.1.0a1`). Pokepod is alpha software: things move between releases, and the
database and config are upgraded for you by `pokepod upgrade` (which `pokepod update` and `pokepod serve` run).

The numbers are pull requests on [github.com/rAlexander89/pokepod](https://github.com/rAlexander89/pokepod).

## [Unreleased]
- Setup is easier to fill in. A repo folder is enough to link it (the name, source control and remote are read from it), a folder that does not exist is refused, a refused save keeps what you typed and says why beside the form, each page has one obvious next button, and an `ANTHROPIC_API_KEY` that runs already remove no longer marks your machine with a warning.
- The repo step offers the repos beside a linked one and in the same organization, with a checkbox each, so several are linked in one save (#157).
- Setup's repo step finds repos by name, has a folder browser limited to your home folder, tells clones of one repo apart, and says what a folder is before you save it. Choosing one fills the folder, name, source control and remote (#156).
- A repo folder typed with `~` or `$HOME` works and is saved as the full path; a failing repo check says whether the folder is missing, unreadable or not a git repository; a pasted GitHub or GitLab address in "Where it pushes" is saved as `org/repo` (#158).
- Linking a second repo no longer stops agent runs, PokeRun and pull requests. Each ticket is worked in one repo, shown on the board and the ticket with the reason: where its work started, your choice, a label you map, a repo the ticket names, or the first one linked. Each repo runs its own test, install and build commands. Apps and browser checks still work in the first repo only, and one ticket cannot yet span two repos (#157).
- Slow buttons say they are working: the button and its neighbours are off, a line says what is happening with a timer, a page opened again says "still running", and Cancel says that the work goes on (#154).
- Every setup step answers with what was found, what changed and what is next. Saving a step now stays on it with a Next button. Saving or testing the Jira board reads your tickets and says what is there; through the Claude connector that uses some of your tokens (#155).
- "Check again", "Run this fix" and "Look again" work instead of failing with a Playwright error, and "Try it" on an app takes its screenshot again. Buttons no longer freeze the rest of the app while they work (#152).

## [0.1.0a2] - 2026-12-10
- Agent runs take permissions, tools and memory from Pokepod only: your own Claude Code allow rules, hooks, plugins and personal memory no longer apply to them, and pushes and remote tools are denied. Runs that use your connectors, such as Jira, still read your user settings, with hooks off (#147, #149).
- `pokepod update` prints release notes as written, without expanding the commands they mention.
- A Python repository gets its install and test commands with nothing typed: a `.venv` in each checkout, then pytest (#143).
- A new install starts nothing by itself until you choose otherwise. Installs already in use keep their setting (#143).
- The setup wizard no longer calls apps saved or ready when they are not, and saving the Jira board shows its test before moving on (#143).
- The environment scout asks a model less often, shows that it did and the tokens, caps the cost, and can be turned off for newly linked repos. Duplicate app notes are merged (#143).
- `POKEPOD_*` variables no longer reach your app, install, test or build commands (#143).
- The backlog says that agents only work tickets in an active sprint (#143).

## [0.1.0a1] - 2026-12-10

The first tagged release. Before this the project had no version numbers; this entry lists what it can do, grouped by area.

### Installing, updating and starting over
- `pokepod serve` upgrades the database, turns Claude Code access on when the machine can run it, and serves the app (#134).
- `pokepod update --check` says whether a newer version is out, and `pokepod update` shows the steps, backs up, moves the checkout to the release, reinstalls, upgrades the database and runs the checks. `--to TAG` goes to a given release or back to an older one. A daily, optional look and Settings > Updates do the same from the app. Nothing installs by itself.
- `pokepod reinstall` gives a fresh install and a fresh setup, with a dry run, a backup, `--restore`, `--keep-*` options and `POKEPOD_HOME` for a throwaway data folder (#124, #126).
- `pokepod upgrade` backs up and applies database steps; `pokepod doctor` checks the machine, the apps and the agents' environment, and says when `pokepod` is not on PATH (#131, #134).
- Claude Code access is on by default where `claude` is installed and signed in, and every command Pokepod shows runs as written from a clean shell (#131).

### Setup
- A ten-step setup wizard at first start and from Settings, the same steps as `pokepod init` (#103, #104).
- Failed steps and checks investigate, say what they found and how sure they are, propose one fix with its exact command, and wait for a button; `pokepod doctor --fix` does the same in the terminal (#132).

### Agents and the board
- Agents per ticket: intake, staff (planning), dev, QA, QA planner, work reviewer, performance, PR agent and PR review (#10, #18, #28, #56, #73).
- A person approves the plan before dev starts; PokeRun shows the plan to edit and approve (#18, #52).
- Per-step automation: run everything between your decisions (#51); a limit on how many agents run at once (#46).
- Agents can read the repo's history, run a scoped shell when allowed, use Claude Code skills, and commit under the repo's own commit rules (#8, #32, #36, #38, #81).
- One scheduler for background checks, with a Polling panel (#74).
- Dev says why: its record becomes a comment on the pull request, feeds the evals, and its merged lines are followed in git (#110).
- The ticket page reads title, then what is asked of you, then the record; flags say what is being asked, and nothing is dropped or cleared unread (#83, #85, #96, #128).

### Running and testing the app
- A browser check for QA and dev: before and after screenshots, a visual diff and new console errors (#53).
- Apps are found from the repo's docs and scripts (Node, Python, Rails, Go, Procfile), ranked, tried and saved; prerequisites (login, Docker, variables, Node version, packages, builds) are checked and reported with the fix (#91, #92, #99, #106, #121).
- App start failures say why: warnings in a log do not fail a start, a slow boot gets time, a wrong port is named (#113, #115).
- QA signs in through the app's own form or JSON endpoint, or reuses a browser session you saved once for single sign-on and a second factor (#114, #119).
- An environment scout learns how each app runs and writes a note for the other agents, with names only and no values; registry logins and certificates are carried into checkouts one file at a time, with your approval (#108, #118).
- Leftover apps are stopped, waits for fixed ports say who holds them, and the environment agents need reaches them (#112, #120).

### Memory, evals and measuring
- Fix memory remembers what unblocked a flag, checks whether it worked, and lets agents look first (#97, #98).
- `pokepod eval` runs your own cases against Dev as named variants; plan-against-work records and the Evals page show where tokens went (#86).
- Paired runs work one task down two paths, the Pokepod harness and plain Claude Code, and compare them with a blind verdict (#135).
- Token predictions, with optional sharing (#57, #70).

### Reviews and reports
- Drafted pull request reviews you approve before they are posted (#56).
- Report a problem builds a GitHub issue for you to read before you submit it (#88).
- A soft sound when something needs you (#90).

### Security and privacy
- Requests from other websites are refused (#54). Secrets are redacted before anything is stored, shown or posted, and sharing is optional, previewed and limited to numbers and categories (#57, #86, #126, #135).

### Known limits
- Alpha: database and config changes between releases are applied by `pokepod upgrade`, but installs made before the project was renamed from `wf` to `pokepod` (2026-12-05) are not supported.
- Most behaviour was tested against fake repositories, runners and models; real-repository, real-cloud and real-model runs are still few.
- `pokepod update` supports a git checkout installed with pip, pipx or uv. Other installs are told to reinstall.
