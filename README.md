# pokepod (Pocket Pod)

A developer's own pocket team of agents. It takes the tickets assigned to you on your organization's board and does
the work between "in progress" and "ready for review": refinement, development, bot review and QA, on your machine.
You decide when a pull request goes to your organization.

```
org Jira (your tickets) -> your internal board -> refinement -> dev -> bot review and QA
  -> PokeRun (tried together) -> you press "Dispatch PR" -> the org reviews and merges
```

Pocket Pod never merges and never deploys. Nothing reaches your organization's repo until you dispatch it.

## How the workflow works

Each ticket moves through these stages. Agents move it forward; only you move it past the end.

| Stage | Who works it | What happens |
|---|---|---|
| `backlog` | nobody | Your assigned ticket, read from Jira. |
| `in_refinement` | product, staff | They clarify the ticket and write acceptance criteria. |
| `plan_review` | you | Product and staff agree on a plan. **You approve it before any code is written** (or send it back with what to change). |
| `ready_for_dev` / `in_dev` | dev | One dev at a time works the ticket on its own branch, `pp-<KEY>`, in a git worktree outside your checkout. |
| `pr_open` / `pr_in_review` | PR review | Reads the branch's diff and approves or sends it back with reasons. |
| `ready_for_perf_review` | performance review | Reads the diff for performance problems. |
| `ready_for_qa` | QA | Runs the app and the tests, checks the acceptance criteria, writes regression tests. |
| `qa_approved` | the harness (and you, if you turn approval on) | **PokeRun**: a test run in the Pokepod sandbox (see below). |
| `ready_to_dispatch` | PR agent, then you | It passed everything. The PR agent writes the pull request's title and description. You press **Dispatch PR**. |
| `dispatched` | PR agent, the org | The pull request is open on your org's repo. The PR agent answers its reviewers (see below). |
| `done` | the org | The org merged it. Pocket Pod notices and closes the ticket. |

The rules behind it:

- **Only your tickets.** Every Jira read asks for `assignee = currentUser()`. A teammate's ticket never reaches your
  machine. The "Only my tickets" box in Settings shows this and is fixed.
- **Linked boards scope the sync.** With Jira boards linked (`pokepod link board jira <id or board address>`, or
  Repos and boards in the app), pokepod reads only the sprints on those boards, and leaves out tickets whose open
  sprints are all on other boards. With none linked it reads every open sprint you are in. A board is checked and named
  when you link it, once Jira is connected in Settings. The Sprint field is found by name, because its id differs
  between Jira sites.
- **You approve the plan before dev starts.** When staff finishes refinement the ticket waits in `plan_review` and the
  Board says "Waiting for you: approve the plan". The ticket page shows the product and staff comments, anything an agent
  said it could not read or check, and the acceptance criteria. **Approve plan** (with an optional note for dev) sends it to
  dev; **Request changes** (a reason is required) sends it back to refinement and product and staff read the reason on
  their next run. Every new round of refinement needs a new approval. Set `agents.plan_approval` to `false` in
  `workflow.json` to let staff send plans straight to dev. Plan review has the same Jira status as refinement, so Jira
  never sees it.
- **Fixing commits stays on this machine.** The `commit` tool puts the ticket key on every commit message. The dev agent can
  `reword_commit` its last commit or `squash_branch` all of them into one, on the ticket's own local `pp-<KEY>` branch only,
  never once the branch has been pushed or has a pull request, never mid-merge. A rewrite is a new commit to the reviewers, so
  earlier approvals stop counting. If a review is refused because a commit has no ticket key, pokepod adds the key itself
  (to commits that name no ticket at all; another ticket's commit is never renamed) and notes it on the ticket. Nothing ever
  force-pushes. Neither agent has a shell.
- **Agents can read the repo's history, never change it.** Staff, dev, the reviewers, QA, performance, the PR agent and triage
  have `git_log`, `git_blame`, `git_show` and `git_branch_commits` (product does not). The gateway runs git itself from
  validated arguments (no flags from the model, only hex ids, `HEAD`, `origin/main` or `pp-*` branches, paths inside the
  worktree), with no pager, external diff, textconv or hooks, and caps and flags truncated output.
- **Planners read the comments first.** Product and staff are told, as the first thing they do, to read every comment on the
  ticket for starting points (files, packages, links, what was tried, who owns the area), to list the hints they used
  and who gave each, to check them against the code, and to say plainly when an attachment or link could not be opened.
  Their brief carries the whole comment thread, oldest first, each with author, source (Jira, agent or user) and date; a
  thread too long to fit keeps the oldest 3 and newest 10 whole and says how many were left out. A planner sees its own
  earlier comments, so a re-plan builds on them. Attachments the ticket names are listed for it.
- **Planning comes first, whatever Jira says.** Most tickets reach pokepod already marked Ready for Dev. That is the team
  being ready, not a plan made here, so a ticket that no dev run has touched and whose plan nobody here approved goes to
  refinement first: product, then staff, then plan review, then dev. If product and staff already looked (comments or
  runs), it goes straight to plan review without running them again; if only one did, the other runs. A ticket held
  back says "Waiting for planning" and the ticket page's Plan section has a **Run planning** button. Tickets already
  in dev or past it are not pulled back. Set `agents.plan_for_ready_tickets` to `false` to let dev take them as before.
- **One branch per ticket,** `pp-<KEY>`, made from a freshly fetched `main`.
- **PokeRun** is a test run in the Pokepod sandbox. Your ticket is merged with the other approved tickets on a local
  branch that is never pushed, and the tests run there. The branch is rebuilt from `main` for every run (its git name is
  still `pp-dev`). If two tickets collide, or a command fails on the combination, the ticket is flagged for you and the
  notice names the command and the tickets.
- **Every PokeRun has a plan,** shown on the ticket from QA approved on: `main`'s commit and the passed tickets merged in
  (with their commits), the commands, their time limit (an hour unless you change it), what counts as a pass, and that no
  app or data is set up. After a run, each command shows its exit code, duration and the end of its output.
- **Approving the plan is optional,** and off by default (**Settings, PokeRun**, or `agents.pokerun_approval`).
  - Off: the run starts by itself where automation allows it, or from **Run PokeRun**. It runs `agents.test_cmd` and
    nothing else. No click, but you see what ran only afterwards.
  - On: nothing runs until you press **Approve and run**. **Edit plan** changes the commands, adds some, or leaves a
    ticket out; **Send back to QA** needs a reason. If the ticket's commit, the passed tickets, `main` or the commands
    change after you approve, the approval is not used and the card says what changed. A run uses up its approval.
    You trade one click per ticket for control over what runs on your machine.
  - Only you add commands: no agent writes any part of a plan. `agents.test_cmd` runs in a shell as your user, as it
    always has. A command you add or change runs without a shell, under the rules of `run_command` (no pushes, no pipes
    or redirects, nothing outside the checkout) and, on macOS, its sandbox: no network unless you put `[network]` in
    front of it.
- **Three approvals at the current commit** (PR review, performance review, QA) before a ticket gets its PokeRun.
  A new commit makes earlier approvals stale.
- **Fetch only when it matters.** Your org's `main` is fetched when a ticket's branch is created, when you dispatch,
  and when an open pull request is behind main or conflicts with it.
  If the branch no longer applies, `main` is merged into the ticket's worktree, the ticket goes back to dev with the
  conflicted files, and review and QA run again.
- **Dispatch is a button.** It pushes `pp-<KEY>` to the repo's `origin` and opens the pull request under your name.
  Nothing else pushes. A repo linked as `local` is never pushed.
- **Stacked pull requests.** A ticket that depends on one unfinished ticket branches from that ticket's `pp-` branch.
  Its PR targets the parent's branch, and is dispatched only after the parent's PR exists. When the org merges the
  parent, a **Retarget to main** button appears on the child. Cards say "Stacked on X" or "Targets main".
- **The PR agent** is the one point of contact with your source control (GitHub only, for pull requests that point
  straight at `main`). After you dispatch, pokepod reads the pull request's reviews, comments and checks. For each thing
  a reviewer wrote, the PR agent decides:
  - **Worth acting on:** it writes the feedback on the internal ticket ("Review feedback to address: ..."), and sends
    the ticket back to `in_refinement`. Product and staff plan only those changes, dev builds them, and the ticket runs
    the usual review, QA and PokeRun again. A failing required check is handled the same way.
  - **Not worth acting on:** it replies to the reviewer with its reason, politely and specifically.
  When the ticket is back at `ready_to_dispatch`, pokepod pushes the new commits to the **same** pull request (never a
  second one), comments on it, and asks the people who reviewed to look again. If main moves and the pull request falls
  behind or conflicts, main is merged into the branch (a conflict goes back to dev).
- **No round limit.** The loop continues until the pull request meets the repo's own merge requirements, and the
  organization decides what those are: pokepod reads GitHub's verdict (`mergeStateStatus`) and the repo's rulesets or
  branch protection, so "two approvals" or "these checks must pass" means whatever the repo says. It keeps no count of
  its own. When the requirements are met the ticket says so and waits: pokepod never merges, the org does. If a
  reviewer or a check changes that, the loop picks up again. (A run that crashes three times in a row still stops for
  you, and product and staff still ask a person if they cannot agree in seven rounds of one planning pass.)
- **A merged or closed pull request stops everything.** Pokepod checks every ticket's pull request each cycle (and at
  once on a GitHub `pull_request` webhook), whatever stage the ticket is in. If the org **merged** it, the ticket is
  `done` and any agent run still going on it is stopped, along with whatever was in progress (the rework is dropped).
  If it was **closed without merging**, the runs are stopped, nothing more is started on the ticket, and the ticket is
  flagged for you with a note saying why. Reopen the pull request, clear the flag, and the loop carries on.
- **You can read before anything goes out.** By default (`agents.pr_replies` is `"ask"` in `workflow.json`) the PR agent
  *drafts* its replies, and they wait on the ticket page under "Replies waiting for you": read, edit, then **Post
  reply** or **Discard**. A branch that needs main merged in, or a new round of commits for an open pull request, waits
  for **Update branch** / **Update PR**. Set `"pr_replies": "auto"` and the PR agent posts replies, and pokepod pushes
  follow-ups, on its own, as you and through your `gh` login. Either way each reply ends with a note that it was written
  with Claude Code, you press Dispatch PR for the first pull request, and pause and the kill switch stop everything. A
  comment cannot make the PR agent do anything: what reviewers write is read as data. It has no shell, cannot edit code,
  push or merge.
- **Two worlds, named everywhere.** Everything on a ticket belongs to **Pokepod (internal)**, what happens on this machine,
  or to **Jira and GitHub (external)**, what your team and the org see. Every status is the same one-line chip. Its
  outline (and, while waiting or running, its fill) is blue for Pokepod and sand for Jira and GitHub; green means good,
  orange needs you, red failed, and a pulsing dot is running now. A chip standing alone carries a small `POD`, `JIRA` or
  `GITHUB` label; in a table whose column names the owner it shows only the state. The same chips run through the Board,
  the Sprints and Backlog rows (Pokepod and Jira are separate columns), the ticket page and its history, whose events and comments are tagged
  Pokepod, Jira or GitHub and can be filtered. "Internal review" is Pokepod's own PR review agent on the local branch;
  "With the org (GitHub review)" is the real pull request, which has its own panel (checks, review state, merge
  readiness) next to the internal one. The ticket page also shows the mapping once: the Pokepod stage and the Jira
  status it sends, and says when Jira disagrees.
- **A status line on every ticket.** Right under the title: `Running now: Dev agent, started 14:02`, `Waiting for the Dev
  agent (next pass)`, `Waiting for you: ...`, `Waiting for the org (pull request open)`, or `Nothing to do: <why>`, with a
  **Run <role> agent** button that starts the same run as the Agents page. It is disabled, with the reason beside it,
  while a run is going, work is paused, the ticket waits for you, agents are off or nothing is waiting. The Sprints page
  has a "Now" column that says the same in a few words for every ticket: `Running · PR review`, `Next · Dev`,
  `You · approve plan`, or a dash when there is nothing to do.
- **Long comments never get cut off.** Comments in History, Comments (and the backlog page) show a short preview that
  skips `agent: ...` style lines and ends in "..." with Show more / Show less, which opens the whole comment. Ticket keys
  in the Activity log, the running-job tile, toasts and Notifications are links to the ticket.
- **A readable diff.** "View the diff" opens a page in the app's layout: added lines green and removed lines red with `+` and `-` in the gutter, old and new line numbers, a sticky summary (`5 files changed, +12 -39`) with a link and a small bar for each file, collapsible per-file sections, the changed words highlighted inside paired lines, and the function text git prints as a separator between hunks. Unified or side by side (`?view=split`; your choice is remembered in the browser). Past 5,000 changed lines a file waits behind "Show this file". The raw output is still at `/sprints/ticket/<KEY>/diff?format=text` and `/sprints/ticket/<KEY>/diff.patch`, which is what scripts read. The internal and the organization pull request panels both link to it. No syntax highlighting yet.
- **Cmd+Enter sends.** In any text box with a send button (flag answer, send back, plan notes, new run, PR reply, command patterns, the agent form) Cmd+Enter (Ctrl+Enter off macOS) submits the form, with the same validation and confirm dialog as clicking the button. Plain Enter still types a newline. A hint sits beside the button.
- **Flags** (needs-human, blocked) stop a ticket until you clear them.
- **Skills.** On an agent's page under Agents you can pick Claude Code skills from `~/.claude/skills` (or name one that
  lives in your repo's `.claude/skills`). Only an agent that lists a skill gets the `Skill` tool, and its prompt names
  them. A skill that is not on the machine when the run starts is left out, and you get a notice. A skill's contents are
  your own files and are sent to Claude when the agent uses it.
- **A scoped shell, off by default.** No agent has `Bash`. Dev, performance and QA can be given one gateway tool,
  `run_command`, that runs only the commands you list for that role: Settings, "Agent commands (run_command)", one command a
  line (`pnpm lint`, `dotnet build *`, `make *`; a final `*` means any arguments; `[network]` in front of a command that
  needs the network, such as a dependency restore). Presets are offered from the files in your repo (`package.json`,
  `*.csproj`, `Makefile`, `pyproject.toml`). The Agents page shows which roles have it on. The command is parsed into
  arguments, never matched as text, and runs with no shell, in the ticket's worktree, with a built-from-nothing environment
  (no tokens, no `GH_TOKEN`, no `SSH_AUTH_SOCK`, no cloud credentials, its own `HOME`), a time limit that kills the whole
  process group, an output cap, and on macOS an operating-system sandbox (network off unless the entry says otherwise, no
  reading `~/.ssh`, `~/.aws`, `~/.config/gh`, the board or the config, no writing outside the worktree). Never allowed,
  whatever you list: `git push`, `remote`, `config`, `fetch`, `pull`, `worktree`, `filter-branch`, deleting branches, switching
  to any branch but the ticket's own; `curl`, `wget`, `ssh`, `scp`, `nc`; `sudo`, `chown`, `chmod -R`; `env`, `printenv`,
  shells and wrappers; paths outside the worktree (`..` or a symlink); `;`, `|`, `&`, redirection and `$(...)`. Every call
  and refusal is a note on the ticket. Read `docs/threat-model-run-command.md` before you allow a command: an allowed program
  still runs the files the agent wrote (a `Makefile`, a `package.json` script).
- **Tokens** are recorded per run, ticket, sprint, agent and stage, and shown on the Tokens page and each sprint's page.
- **Agents run through Claude Code** under your own login. What an agent reads is sent to Claude.

## Polling: what is checked in the background

**Settings, Polling** lists each check with its minutes, an on/off switch, when it last ran and any error. None of them
calls a model, and they carry on while work is paused.

- **Dispatched pull requests** (every 2 minutes) and **other tickets' pull requests** (every 5): merged ones move their
  ticket to done, closed ones are flagged, including pull requests you opened yourself. A ticket in review that Jira shows
  as Released or Done is done too.
- **Refresh from Jira** (every 30) and **Send queued moves to Jira** (off until you turn it on) need a Jira API token.
  Without one, Jira is read through Claude when you press **Sync from Jira**.
- **Pull requests to review**, from the review plugin. Plugins add their own with `Host.poller`.

## Intake: step 0

Before any planning, the **intake** agent reads each new ticket in the active sprint and decides which planners it needs:
Product (what should happen), Staff (how to build it), both, or neither. A named error in a named file needs neither; a
backend change needs no Product; a new form on an existing endpoint needs no Staff. No planner starts until it has decided.
It also says whether the ticket needs a **performance review**, which Staff can change after planning.

- With **neither** planner, intake writes a short plan and the ticket waits for your approval. No code is written before you
  say yes.
- The ticket shows what was decided. **Plan with Product and Staff** overrules intake, and so does asking for changes to a
  plan. **Skip it** / **Require it** set the performance review.
- It runs on your usual agent model, whether or not anything else is automatic. Turn it off under **Settings, Intake**.

## Token predictions

After Product and Staff agree on a plan, the **token prediction** agent predicts the tokens the ticket will take, per model
and per kind (new input, output, cache write, cache read), and picks the model Dev starts on. You see it with the plan and
can pick another model when you approve.

- **Graded when the ticket ends.** Pocket Pod adds up what the runs really used and records the difference in tokens and
  percent, then the agent writes why. The over/under counts new input, output and cache writes; cache reads are shown beside it.
- **One row per plan** in the `token_prediction` table. Planning again keeps the old row, marked as planned again.
- **Which model plans best.** With rotation on (the default), Staff plans on Opus, Sonnet and Haiku in turn, and the
  Tokens page compares them by kind of ticket. With it off, Staff uses its own model, or Opus.
- **Models per agent.** Each agent's page lists the models it may use. Dev can change to another allowed one when it is
  stuck, up to three times per plan.
- It costs tokens of its own: one run after each plan and one when the ticket ends. Turn it off under Settings.

### Sharing (optional)

Pocket Pod asks once whether to share these records, and shows an example ticket, its plan and the exact payload. Only
numbers and words from fixed lists are sent: never code, file names, ticket keys or text, plans, or repository names. You
can turn it off or on under Settings. The payload is built in one function, `telemetry_payload` in
`src/pokepod/domain/execution/prediction.py`. Once you say yes, records go to `https://pokepod.ai/v1/telemetry`, whose
code is in `site/`; `telemetry.endpoint` in `workflow.json` changes the address, and an empty one sends nothing.

## Reviewing your team's pull requests

The `pr-review` plugin drafts reviews of other people's pull requests in your linked GitHub repos, so you can review
faster. It is on from the start; turn it off in **Settings, Pull request reviews**.

While the app is running, it checks for open pull requests during the hours you set. It starts at every 7 minutes
between 7:00 and 18:00 (this machine's time, every day); change the hours and the minutes in the same settings box. It
looks for pull requests where:

- your review was requested, directly or through a team;
- your review was requested again after you reviewed; or
- nobody has reviewed yet.

Drafts of pull requests you opened, and draft pull requests, are skipped. Each draft waits on the **Reviews** tab, which shows
how many are waiting, with its comments shown on the lines of the diff. Edit or drop any comment, choose **Approve**, **Request changes** or
**Comment, without blocking**, and press **Post review**. Nothing is posted any other way. If new commits arrived in
the meantime, nothing is posted and a fresh draft is written.

What to know:

- Each draft spends your tokens and sends the diff to Claude. At 10 drafts waiting it stops until you clear some.
- The reviewer sees the diff, title and description only, not the rest of the code, and it does not run anything.
- It has no tools, so text in a pull request cannot make it act on your machine. Still read each comment before posting.
- Very large diffs are partly skipped, and the draft says which files.
- **Pause work** stops it.

## Browser check

When a change touches the browser, the **dev** and **QA** agents (no other role) can run `browser_check`. It starts your
app twice, one after the other and on the same port, with `agents.app_cmd`: on the base (where the branch left main, or
the commit QA last approved, in a throwaway worktree under the runs folder) and on the ticket's worktree. The same pages
and short flows (`goto`, `click`, `fill`, `press`, `wait_for`, `screenshot`) run headless against both at desktop, tablet,
mobile and narrow widths, with motion off and the clock fixed. The base worktree and both apps are removed afterwards.

The ticket page's **Browser check** section shows before and after side by side, under a slider, and as a difference image
with the changed percentage ("No visual change" where there is none), then console errors and warnings, uncaught
exceptions, failed requests and app log errors, each marked **new**, **fixed** or **unchanged**, with a zip to download.
A QA run on a front-end change cannot approve without a check, and not over new errors or a large visual change unless its
comment explains them. With `agents.pokerun_approval` on, the PokeRun plan lists the pages QA checked; you can edit or
remove them, and the PokeRun then fails on errors main does not show. With approval off, no browser check runs in a PokeRun.

What to know:

- **The browser reaches your app only.** Everything else is refused, including scripts, styles and fonts from a CDN, so a
  page that loads them looks unstyled in both images and lists them as blocked requests. An app with a fixed address
  (`agents.app_url`) may use other ports on the same host.
- **Your app command runs the branch's code**, as `start_app` does. The base is a fresh checkout; dependencies are installed in
  it first, and the result says so if the base could not run.
- **Screenshots stay on this machine** under the run's folder. Nothing is uploaded to Jira or GitHub. Tokens, cookies and
  `Authorization` values are removed from the report and logs; a screenshot shows whatever your page shows.
- **Settings** (in `workflow.json`, under `agents`): `frontend_globs` adds front-end paths beyond the usual extensions;
  `browser_threshold` (default `0.01`) is the percentage of a page that must differ to count as changed;
  `browser_large_change` (default `10`) is the percentage QA has to explain.
- Without the browser, the check says how to install it (`python -m playwright install chromium`) and `pokepod doctor`
  warns.

## Requirements

- A Mac (what it is built and tested on). Linux should work. Windows is not supported yet: some of the code uses Unix-only calls, so try WSL.
- Python 3.11 or newer
- git 2.38 or newer (updating a branch from main uses `git merge-tree --write-tree`)
- [Claude Code](https://claude.com/claude-code), signed in. The agents run through it.
- The Atlassian MCP connected in your Claude session, to read your tickets
- Optional: the `gh` CLI signed in (to open GitHub pull requests), or a GitLab token

Pokepod's own clone and the repo it works on are two different folders. Link your work repo, never the pokepod folder.

## Install

```bash
git clone https://github.com/rAlexander89/pokepod
cd pokepod
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"     # pokepod and its five plugins (Jira, GitHub, Claude Code, agents, PR review), all on
python -m playwright install chromium   # the browser check and QA's screenshots need this
python -m pytest                        # optional: check your machine
```

Then set up this machine and link your work repo:

```bash
pokepod init --root ~/code      # connects the Atlassian MCP, finds your repos, and asks which to link
pokepod doctor                  # checks Claude Code and the rest
```

## Run it

```bash
pokepod serve --open            # upgrades the database, turns Claude Code access on if it can run, serves on port 8000 (--port to change)
```

`pokepod` must be on your PATH in a new terminal. `pipx install .` or `uv tool install .` does that for good; with the venv install above, link it once: `mkdir -p ~/.local/bin && ln -sf "$PWD/.venv/bin/pokepod" ~/.local/bin/pokepod`. `pokepod doctor` checks it. Commands Pokepod shows are spelled with the full path, so they run either way. The longer form still works: `pokepod upgrade`, then `python -m uvicorn --factory pokepod.entrypoints.web.app:create_app --port 8000` with `POKEPOD_DB` and `POKEPOD_CONFIG` set.

Only the app's own pages can change anything; requests from other websites are refused. If you open it under a domain name of your own, set `POKEPOD_ALLOWED_HOSTS=your.name`.

Open http://127.0.0.1:8000. **Claude Code access** is on by itself on a new install when the `claude` command is installed and signed in
(agents run Claude Code on this machine, some of them edit files inside their own worktrees, and what they read is sent to
Claude; the setup page says so and has a **Turn it off** button). If it is off, setup shows an **Enable Claude Code on this
machine** button; the same switch is in Settings and `pokepod model set --enable-claude-code`. Someone who runs a machine
can forbid it there with `POKEPOD_DISALLOW_CLAUDE_CODE=1` (or `model.claude_code_disallowed` in the config); setup then says
who can allow it and gives a request to send. An install already in use is never switched on for you: it gets one notice
offering the button. Check the test command under **Tests and app**, then connect Jira. Pokepod finds it in your first linked repo (a `test` target in a Makefile, a `test` script in `package.json`, pytest, Go, Rust, Elixir, Gradle, Maven or RSpec); type your own there, or run `pokepod config set agents.test_cmd "npm test"`, if it should be something else. Then use **Sync from Jira** and **Run a pass** on the Board.

The Board shows what needs you first. A ticket's page shows its stages, runs, comments and history. Sprints open to
a summary with the tickets and what they cost. Agents, under Agents, are editable: each save is a new version.

## What an agent's copy of your repo gets

Each agent works in a fresh copy, which has nothing git does not track. Pokepod sets it up from the files in your repo:

- **Dependencies** are installed before tests, the app or an allowed command, from your lock file (pnpm, yarn, bun, npm,
  Poetry, Bundler, Mix). With npm, pnpm or yarn, `node_modules` must be in `.gitignore`.
- **The app** is started with your `dev` or `start` script (or Django's `runserver`) on a free port, also passed as `PORT`.

Type your own command under **Tests and app**, or `none` to turn one off. You can also set **build** commands there
(`pokepod config set agents.build_cmd "pnpm build && dotnet build"`): QA builds when a change calls for it, and the
PokeRun always does. Two things are not set up for you: untracked
files such as `.env`, and services your app needs, such as a database. A plain `pip` project needs an install command typed.

## Update

Releases are tagged on GitHub (`v0.1.0a1` and on; see [CHANGELOG.md](CHANGELOG.md)). For an install that is a git checkout
(installed with pip, pipx or uv):

```bash
pokepod update --check          # is a newer version out? (one request to GitHub's public release list; installs nothing)
pokepod update                  # shows the steps, asks, then: backs up, moves to the release, reinstalls, upgrades the database, runs doctor
pokepod update --to v0.1.0a1    # a given release, also to go back to an older one
```

The same is under **Settings > Updates**, and Pokepod looks once a day and says in Needs you when a newer version is out
(turn that off in Settings > Updates or Polling). Nothing installs by itself. `pokepod update` refuses when the checkout has
changes that are not committed, and if a step fails it prints how to go back. Restart Pokepod afterwards. The release
procedure for maintainers is in [docs/releasing.md](docs/releasing.md).

By hand, the same thing is:

```bash
git pull
pip install -e ".[dev]"         # only if dependencies changed
pokepod upgrade                 # applies any new database steps
```

`pokepod upgrade` takes a consistent backup of your database first (`pokepod.sqlite.bak-<time>` next to it), then
applies each waiting step in its own transaction. A step that fails rolls back and stops, and the backup is untouched.
The app refuses to start on a database that is behind, and refuses one that is newer than the code, so a `git pull`
can never leave it half-migrated. To undo an upgrade, stop the app and copy the backup over the database.

Your data (`pokepod.sqlite`, `workflow.json`) is not tracked by git, so a pull never touches it.

## Reinstall, and trying the setup wizard again

`pokepod reinstall` gives you a fresh install and a fresh setup. By default it only **shows** what it would remove and
what it would keep, with sizes; nothing is removed until you type `reinstall` (or pass `--yes`, for scripts).

```bash
pokepod reinstall                      # the dry run, then asks you to type the word
pokepod reinstall --yes                # back up, remove, start over
pokepod reinstall --yes --no-backup    # the quick loop for a throwaway install
pokepod reinstall --keep-settings --keep-sessions --keep-memory   # a partial reset
pokepod reinstall --worktrees          # also remove ticket checkouts (refused if one has unsaved work; --force overrides)
pokepod reinstall --restore ~/.../reinstall-backups/pokepod-<time>.tar.gz --yes
```

It removes only what Pokepod made: the database (with fix memory, app notes and outcomes), the config and its lock, saved
browser sign-ins, the run folders, and the record of apps it started. It never touches your repositories, any file it
did not make, the branches in your repositories, or the Claude Code connection `pokepod init` made. It refuses while an
app, a run or a server of Pokepod's is running, and says how to stop it. A backup of the database and config comes first
(a private `.tar.gz` in `reinstall-backups/` next to the database, which a reinstall never removes; sessions are not in
it). Afterwards the app starts at step one of setup and the first page clears what Pokepod keeps in that browser (its
own local keys and unsent reply drafts). The same thing is in **Settings > Reinstall**.

To try the wizard **without touching your real install**, give it a throwaway data folder. `POKEPOD_HOME` makes the
database, config, run folders and the started-app record live under one folder (`POKEPOD_DB`, `POKEPOD_CONFIG` and
`POKEPOD_STARTED_DIR` still win when set):

```bash
pokepod reinstall --scratch /tmp/wizard                       # an empty private folder with a current database
POKEPOD_HOME=/tmp/wizard pokepod init                         # the terminal wizard
POKEPOD_HOME=/tmp/wizard python -m uvicorn --factory pokepod.entrypoints.web.app:create_app --port 8001   # /setup
POKEPOD_HOME=/tmp/wizard pokepod reinstall --yes --no-backup  # start the wizard over, in a second
rm -rf /tmp/wizard                                            # when you are done
```

## Commands

```bash
pokepod init --root ~/code               # set up this machine and link repos
pokepod link repo api /path/to/clone     # link a work repo
pokepod link board jira 12               # link a Jira board
pokepod list                             # show linked repos and boards
pokepod check                            # verify each link resolves
pokepod doctor                           # check this machine
pokepod plugins list                     # which plugins are loaded
pokepod plugins enable <name>            # turn a plugin back on (they all start on)
pokepod upgrade [--dry-run]              # back up, then apply pending database steps
pokepod update [--check] [--to TAG]      # see whether a newer version is out, and move this install to it
pokepod --version                        # the installed version
pokepod reinstall [--yes]                # a fresh install and setup: shows what goes, backs up, starts over
pokepod board                            # the active sprint, grouped by stage
pokepod backlog                          # tickets in no sprint
pokepod sprints --state active           # list sprints
pokepod status                           # last sync, what is in scope, what is blocked
pokepod workflow                         # the stages, who runs each, and the moves between them
pokepod agents tick [--apply]            # run the role for each ticket that needs one (dry run without --apply)
pokepod agents publish ABC-1 --confirm   # dispatch: push pp-ABC-1 and open the pull request
pokepod move ABC-1 pr_open --actor user --reason "why"
pokepod flag ABC-1 needs-human --actor user --clear   # only you clear a flag
pokepod config set agents.max_concurrent_runs 3   # how many agent runs at once (see Running agents in parallel)
pokepod usage                            # token use per agent
pokepod kill                             # stop all agent dispatch
pokepod --help                           # everything else
```

## Not built yet

- An install script, so the install above becomes one command (`pokepod serve` and `pokepod update` are done)
- Keeping your data in `~/.pokepod` instead of the folder you run from
- An internal pull request page with line comments from the bots
- Moving your org ticket to "ready for review" at dispatch
- Review comments on GitLab merge requests (the PR agent reads GitHub only so far)
- A native Windows port

See `docs/pocket-pod-plan.md`.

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

`workflow.json` holds identifiers only: linked repos (path, `org/repo`, and GitHub or GitLab), boards, model settings
and which plugins are on. Credentials are never written to it.

- **Jira:** the Settings page saves your site, email and API token to an owner-only file on this machine. The token
  is checked against Jira and never shown again.
- **GitHub:** pull requests are opened with your `gh` login.
- **Model:** agents run through Claude Code under your own login. An Anthropic API key, if you use one, is read from
  the variable the config names and never stored.
- **Where things live:** worktrees and run output go under `~/pokepod-runs`, outside your repos.

## Automation: what runs by itself

A new install starts on **Autopilot between my decisions**. **Settings, Automation** chooses, per step, what the loop may
start on its own. Every automatic run spends your tokens.

- **Manual**: nothing starts by itself; you press **Run** or **Run a pass**. An install from before autopilot was the
  default stays on what it had.
- **Autopilot between my decisions** (the default): you start research, approve the plan and press Dispatch. Dev, the PR and performance
  reviews, QA, the PokeRun, the PR agent and re-planning after review feedback run in order, with no clicks. Once you
  start research, product and staff take their turns until the plan is ready. Triage stays manual, so a flag stays yours.
- **Custom**: tick each step.

**Plan approval** and **Dispatch** are always yours; no setting makes them automatic. (`agents.plan_approval: false`, if you
set it yourself, still sends a finished plan straight to dev.) With `agents.pokerun_approval` on, **you approve the PokeRun
plan** is a third step that is yours; it is off by default, so autopilot runs the PokeRun without a click.

The loop only works on tickets in the active sprint that Pokepod planned or built (the PR agent also follows a pull request
Pokepod opened after its sprint ends). A ticket that reached development or review some other way, such as with a pull
request opened by hand, says **Opened outside Pokepod: not automated** until you press **Adopt** on it (running the Dev
agent on it yourself does the same). A flag, three failed
runs in a row, the concurrency limit and **Pause work** stop the loop, and the ticket or the dashboard says why. Runs the loop
started are marked **started automatically** in the ticket's history. There is no token budget cap: watch the Tokens page.

The choice is saved in `workflow.json` as `agents.automation` (`"auto"` or `"manual"` per step), with `agents.auto_run` as
the master switch: `false` stops all of it. A config from before this with `auto_run: true` and no `automation` still runs
every step that can be automatic, except on tickets started outside Pokepod.

## Running agents in parallel

By default one agent runs at a time. You can let several run at once, in **Settings, Concurrency**, or with
`pokepod config set`. The values are saved in `workflow.json` and the next pass uses them, with no restart.

| Setting | Meaning | Default |
| --- | --- | --- |
| `agents.max_concurrent_runs` | agent runs in flight across all tickets | 1 |
| `agents.max_concurrent.<role>` | the most runs of one role (for example `dev`, `qa`); never above the total, a higher number is lowered to the total and you are told | 1 for `dev`, `perf_review` and `performance`; the total for the other roles |
| `agents.parallel_safe_repos` | repos whose tests and app are safe to run side by side | none |
| `agents.app_base_port` | `0`: each app gets any free port. Otherwise the app command's `{port}` is this port plus the run's slot number (0, 1, 2, ...) | 0 |

```bash
pokepod config set agents.max_concurrent_runs 3
pokepod config set agents.max_concurrent.dev 2
pokepod config set agents.parallel_safe_repos app      # comma separated
pokepod config set agents.app_base_port 4100
```

Things to know before you raise a limit:

- Runs share your machine: ports an app binds, a test database the tests share, the CPU, and your token budget.
  **Every run in flight spends tokens at the same time**, so a limit above 1 multiplies token use.
- Each run still has its own worktree and board session. A run that fails does not stop the others; each records its
  own outcome.
- Tickets on the same stack, and tickets that depend on one another, never run together, whatever the limits say.
- While a repo is not in `parallel_safe_repos` and a test command, app command or allowed agent command is set, only one run at a time may
  run the tests or start the app (the dev, perf_review, qa and performance roles), whatever the total says. Turn the
  switch on only when your tests use no fixed port or shared database.
- A pass starts up to the limits at once, and waits for them all; tickets that did not fit wait for the next pass with a
  message that names the limit. A run you start by hand while others are going is refused with "N of M runs in flight"
  when the limit is reached. Jira syncs, publishing and other whole-board actions run alone.

## Forking

MIT licensed: fork it, change it, ship your own. A fork's `origin` is your fork; add this repo as `upstream` to keep
pulling updates:

```bash
git remote add upstream https://github.com/rAlexander89/pokepod
git pull upstream main
```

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
