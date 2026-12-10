# What stops Pokepod from detecting, running and QA-ing an app

Tracking issue: #117.

An audit of the path from "a repo is attached" to "QA has looked at the app in a browser", read for a pnpm monorepo with an
`sst bind astro dev` app, an AWS SSO login, Docker, an untracked `.env.local` and several apps. Every item below was
confirmed in the code (file and line at the time of the audit) or reproduced with a fake runner; none is a guess. Items
already fixed by earlier rounds (#89, #92, #94 to #108, #111) are not repeated.

Severity: **blocks-run** (the app cannot start, or cannot be known to start), **blocks-qa** (it starts but QA cannot use
it), **misleading** (the cause shown to the person or an agent is wrong), **minor**.

## Fixed

| id | severity | symptom | cause | fixed in |
|---|---|---|---|---|
| R1 | blocks-run | A failed install reached the agent as a bare error and the person was never asked | `toolbox.py` `start_app` called `deps.ensure` outside the code that turns a failed start into a flag (`InstallFailed` escaped) | #112: an `AppStartFailure` with state `install`, the cause and the fix, and a flag |
| R2 | blocks-run | An install could stop to ask a question or edit `package.json` | `deps.py` ran the install with the server's stdin; Corepack asks before it downloads a package manager and adds `packageManager` to the file an agent then commits | #112: stdin closed, Corepack told not to ask or pin |
| R3 | blocks-run | A Yarn 2+ repo never installed | `find_tests.py` `_LOCKED` used `--frozen-lockfile`, which Yarn 2 and later do not have | #112: `yarn install --immutable` when `.yarnrc.yml` is there (written from Yarn's documented flags, not run against Yarn) |
| R4 | blocks-run | Wrong Node version looked like a script or package error | Nothing read `.nvmrc`, `.node-version`, `.tool-versions`, `volta.node` or `engines.node` | #112: a Node prerequisite with the exact fix (Apps page, flag ask, doctor); an unreadable spec such as `lts/*` says nothing |
| R5 | blocks-run | "command not found" for a repo whose packages were never installed, with no earlier warning | No prerequisite for installed packages | #112 and #116: a packages prerequisite; Yarn Plug'n'Play and a package with no dependencies are not called uninstalled |
| R6 | blocks-run | A failed start left the dev server running and holding the port | `local_app.py` `up` killed only the first process of the group (`proc.kill()`), and the app runs in its own session | #112: the whole group is stopped |
| R7 | misleading | `Address already in use` for a run's slot port when something left behind held it | `toolbox.py` `start_app` bound the slot port with no fallback | #112: a free port is taken instead |
| R8 | misleading | A second `start_app` on a fixed-address app answered `http://127.0.0.1:None` | `toolbox.py` returned `self._port`, which is `None` for a fixed address | #112 |
| R9 | blocks-qa | The "before" side of a browser check never started for an app that needs `.env.local`, so there was no comparison | `check.py` made the base checkout with a bare `git worktree add`; approved env files were carried into ticket worktrees only | #112: the base gets the env files the branch already has |
| R10 | blocks-run | No app found for a repo whose script is `develop`, `dev:local` or `start:dev` | `app_candidates.py` looked for `dev`, `start`, `serve` only | #112: those names are found after the usual three; build, test, prod and similar names never |
| R11 | blocks-qa | QA could not sign in to an app whose form is not `POST /login` with `email` and `password` answering 303, and a refused sign-in that answered 200 counted as signed in | `toolbox.py` `bot_login` and `_login_with` | #114: the app's own form is read (where a signed-out visit ends up, else the usual paths), hidden fields such as a CSRF token are sent back, a form shown again is a refusal, and a form that posts to another site is reported |
| R12 | misleading, blocks-run | The right command was ranked last for good | `start_error.py` read `command not found` as `wrong_script`; `scout.py` `failed_before` then kept that command last on every later run | #115: a missing tool, a missing package and the wrong Node are told apart; old notes are read again |
| R13 | misleading | `Cannot find module 'vite'` and engine errors were an unnamed "error" | no rule for them | #115, with a build-output hint for `Cannot find module '/repo/dist/...'` |
| R14 | blocks-run | The scout hid why a start failed | `scout_env.py` `tree()` swallowed the install error | #115: kept, recorded as `install_failed` with its fix, and the person is asked |
| R15 | blocks-run | `PORT=3000 npm run dev`, `cd apps/link && pnpm dev` and pipes could not run | `app_start.launch` was given `shlex.split(command)`, so `PORT=3000` was looked for as a program; also the test, build and install commands | #115: such commands run through `sh -c`; a plain command is split as before |
| R16 | misleading | A command whose program is missing raised a bare `FileNotFoundError` and no flag | `launch` had no error handling | #115: a start failure naming the program, with a flag |
| R17 | minor | Corepack could pause or edit `package.json` when an app started | start environment did not set its switches | #115 |
| R18 | minor | A missing build output looked like a missing file | no hint | #115: "run the repo's build step first" on a `dist`/`build`/`.next` path |
| R19 | blocks-run | Untracked files other than `.env*` (an `.npmrc` with a registry token, certificates) were not carried into worktrees, so an install against a private registry got a 401 and nothing said why (was D5) | `env_files` only knew `.env*` | One approval flow for every kind, per file, link by default: `.npmrc`, `.yarnrc(.yml)`, `.pnpmrc`, `*.pem`/`*.crt`/`*.cer`. Names only, never a value. A private key and anything that says production is never carried. Shown in a "Files ticket checkouts do not have" panel on the Apps page; an install 401 asks "Registry login needed: carry `.npmrc`?" in the flag and the scout's ask (`credential_files.py`, `env_files.py`) |

Fixed by #111 and #113 (not repeated here): a `WARNING: ... is not set` line read as the fatal error, a slow boot cut off by
a fixed wait, an app that ignores `--port` or listens on the IPv6 loopback only.
| R20 | blocks-qa | QA could not sign in to a JSON sign-in endpoint, a single sign-on redirect, a second factor, or an app whose sign-in answers with a token (was D6) | R11 read HTML forms only | A JSON endpoint is read from the app's own scripts or recorded on the Apps page (path and field names). Single sign-on, a second factor and a token QA cannot carry are the person's: `pokepod app signin NAME` opens a real browser, the person signs in, and Pokepod keeps only the cookies in a 0600 file next to the database. QA reuses them, and when they are missing, expired or refused its flag says exactly what to run. Pokepod never types a password it was not given or any code; nothing is in a note or a message (`sign_in.py`, `session_store.py`, `toolbox.py`). Limits: cookies only (a session kept only in local storage is not carried), and a visible browser is needed once |

## Open or deferred

| id | severity | what | why it is not fixed |
|---|---|---|---|
| D1 | minor | An app left running after its gateway was killed with SIGKILL keeps its port | The normal ends (end of input, SIGTERM) stop the app (`entrypoints/gateway.py`). A pid registry needs the process start time stored with the pid, or a reused pid could be killed. R7 means a held port no longer blocks a start |
| D2 | blocks-run for non-Node repos | Python (ASGI/WSGI other than `manage.py`), Rails `bin/dev`, Go and `Procfile` apps are not found | Candidates are built only from fixed shapes; supporting these means deciding whether a repo file such as `Procfile` may supply a command |
| D3 | misleading | A repo whose app needs its build run first is only given a hint after it fails | A build-before-start prerequisite needs a way to tell which script produces the output |
| D4 | misleading | Seed and migration steps ("seed the database first") are read only by the scout agent | No code detection; docs wording varies |
| D7 | blocks-run | Pokepod cannot switch Node versions itself | `nvm` is a shell function; Pokepod reports the mismatch and asks for a restart from the right terminal |
| D8 | unverified | Whether `PATH`, `AWS_PROFILE` and `HOME` reach the gateway process through Claude Code's MCP server environment | It cannot be shown from this repository |
| D9 | by design | Agents' `run_command` runs with a scrubbed environment and its own `HOME` (`shell.py`), so a command that needs the person's login or `~/.npmrc` fails there | It is the command policy; the app start and the install do not run there |
| D10 | misleading | QA's own in-run browser check does not retry another candidate on a 5xx (the Apps page does) | Needs a decision on how much a run may change a saved command |
| D11 | minor | Concurrent tickets on a fixed-address app (`make go`) wait for each other, up to 15 minutes (`toolbox.py` file lock) | The ports are fixed by the command; waiting is the safe behaviour |

## Headline

20 fixed (11 block a run, 3 block QA, 4 are misleading, 2 minor), 9 open or deferred, 1 of them unverified. The
three that cost the most time in practice were R12 (a good command blamed and ranked last for good), R4 and R5 (the machine,
not the repo, was wrong, and nothing said so) and R11 (QA could not sign in to anything but one form shape).
