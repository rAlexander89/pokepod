"""The registry of everything that can fail, and what each failure is answered with. Pure.

Every setup step, every `pokepod doctor` check, every app prerequisite and every way an app can fail to start is an `Entry`
here, with a resolver for each kind of failure it can report. An entry cannot be registered without one: `Entry` refuses to
be built with a failure kind that has none, and the coverage test walks this list, so a new step or check with no way to
heal itself fails the build.

A resolver is a plain function of the failure and what was read about it (`facts`). It returns candidates, best first: a
fix Pokepod can run on the person's press, or, where only a person can do it, the exact instruction, who can do it and a
message to send them. Resolvers only read; nothing here runs anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

CLAUDE_CODE_ACCESS_ALLOWS = ("Agents run Claude Code on this machine, under this machine's Claude login. Some of them can "
                             "edit and write files, inside their own git worktrees. What an agent reads is sent to Claude.")
from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace.resolution import Action, Candidate, Diagnosis, Failure
from pokepod.domain.workspace.setup_steps import IDS as STEP_IDS

Resolver = Callable[[Failure, dict], list[Candidate]]
STEP, DOCTOR, PREREQ, START = "step", "doctor", "prereq", "start"
GROUPS = (STEP, DOCTOR, PREREQ, START)
_TICKS = re.compile(r"`([^`]{2,200})`")
_NAME = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
_PROFILE = re.compile(r"--profile[ =]([\w.@-]+)")


@dataclass(frozen=True)
class Entry:
    id: str
    title: str
    group: str
    kinds: dict[str, Resolver] = field(default_factory=dict)
    delegates: tuple[str, ...] = ()  # entries whose failures this one shows and heals (the Apps step shows prerequisites)

    def __post_init__(self):
        if self.group not in GROUPS:
            raise ValueError(f"{self.id}: group must be one of {', '.join(GROUPS)}")
        if not (self.kinds or self.delegates):
            raise ValueError(f"{self.id}: an entry with no way to fail would hide a check; give it kinds with resolvers, or "
                             "the entries it delegates to")
        for kind, resolver in self.kinds.items():
            if not callable(resolver):
                raise ValueError(f"{self.id}/{kind}: no resolver. A check cannot be registered without a way to heal it.")


REGISTRY: dict[str, Entry] = {}


def register(entry: Entry) -> Entry:
    if entry.id in REGISTRY:
        raise ValueError(f"{entry.id} is registered twice")
    REGISTRY[entry.id] = entry
    return entry


# --- the words of an action --------------------------------------------------------------------------------------------

def _d(summary: str, cause: str, why: str, conf: str = res.LIKELY, evidence=()) -> Diagnosis:
    return Diagnosis(summary, cause, why, conf, tuple(evidence))


def run(label: str, *argv: str, touches: str = "", confirm: str = "") -> Action:
    return Action(res.RUN, label, argv=tuple(argv), touches=touches or "runs this command on this machine", confirm=confirm)


def starts(label: str, *argv: str, then: tuple[str, ...], touches: str = "") -> Action:
    """A command that opens something the person finishes (a browser sign-in, an app): it starts, and the page says what is next."""
    return Action(res.START, label, argv=tuple(argv), steps=then, touches=touches or "starts this on this machine")


def setting(label: str, *pairs: tuple[str, str], touches: str = "changes this setting only") -> Action:
    return Action(res.SETTING, label, setting=tuple(pairs), touches=touches)


def person(label: str, *steps: str, who: str = "you", link: str = "") -> Action:
    return Action(res.PERSON, label, steps=tuple(steps), who=who, link=link)


def operator(label: str, who: str, request: str, *steps: str) -> Action:
    return Action(res.OPERATOR, label, steps=steps or (f"Ask {who}.",), who=who, request=request)


def _one(diagnosis: Diagnosis, action: Action) -> list[Candidate]:
    return [Candidate(diagnosis, action)]


def _fact(facts: dict, name: str) -> dict:
    return facts.get(name) or {}


def _ok(facts: dict, name: str) -> bool | None:
    got = _fact(facts, name)
    return None if not got else got.get("code") == 0


def _ticked(text: str) -> str:
    m = _TICKS.search(text or "")
    return m.group(1).strip() if m else ""


def _argv_of(command: str) -> tuple[str, ...]:
    import shlex
    try:
        return tuple(shlex.split(command))
    except ValueError:
        return ()


def _profile(f: Failure, facts: dict) -> str:
    m = _PROFILE.search(f.text or "")
    return m.group(1) if m else (facts.get("profile") or "")


def _names(f: Failure) -> list[str]:
    return sorted(set(_NAME.findall(f.text or "")))[:6]


def _app(f: Failure) -> str:
    return f.subject or "the app"


# --- doctor checks -----------------------------------------------------------------------------------------------------

def _not_mac_arm(f, facts):
    return _one(_d("This machine is not an Apple Silicon Mac.", "Pokepod's first flow is built for Apple Silicon Macs.",
                   f"The machine reports {f.text or 'another system'}.", res.SURE),
                person("Use an Apple Silicon Mac", "Pokepod's agents and checks are written for macOS on Apple Silicon.",
                       "Install and run Pokepod on that machine; this one can still read the board.", who="you"))


def _python_old(f, facts):
    out = []
    if _ok(facts, "brew") is True:
        out.append(Candidate(_d("Python is older than 3.11.", "Pokepod needs Python 3.11 or newer.",
                                f"This machine reports {f.text}; Homebrew is installed.", res.SURE),
                             run("Install Python 3.12 with Homebrew", "brew", "install", "python@3.12",
                                 touches="installs a package with Homebrew")))
    out.append(Candidate(_d("Python is older than 3.11.", "Pokepod needs Python 3.11 or newer.", f"This machine reports {f.text}.", res.SURE),
                         person("Install Python 3.11 or newer", "Install it from https://www.python.org/downloads/.",
                                "Open a new terminal and start Pokepod from it.")))
    return out


def _git_missing(f, facts):
    return [Candidate(_d("git is not installed.", "Pokepod reads and writes your repos through git.", "git is not on PATH.", res.SURE),
                      starts("Install the Apple command line tools", "xcode-select", "--install",
                             then=("A window opens: press Install and wait for it to finish.", "Then press Check again."),
                             touches="opens Apple's installer, which installs git")),
            Candidate(_d("git is not installed.", "Pokepod reads and writes your repos through git.", "git is not on PATH.", res.SURE),
                      person("Install git", "Install it with `brew install git`, or from https://git-scm.com/downloads."))]


def _claude_cli_missing(f, facts):
    return [Candidate(_d("The Claude Code program is not installed.", "Agents run through the `claude` program.",
                         "`claude` is not on PATH.", res.SURE),
                      person("Install Claude Code", "Install it from https://claude.com/claude-code and sign in.",
                             "Open a new terminal so it is on PATH, then press Check again."))]


def _api_key_vars(f, facts):
    names = _names(f) or ["ANTHROPIC_API_KEY"]
    return _one(_d(f"{', '.join(names)} is set in your environment.", "A key in the environment can make Claude Code bill the API instead of your subscription.",
                   "Pokepod's own runs remove these, so runs use the login; other programs you start may not.", res.SURE),
                person("Remove the key from your shell", f"Delete the line that sets {', '.join(names)} from your shell profile (for example ~/.zshrc).",
                       "Open a new terminal. Pokepod never reads the value."))


def _login_missing(f, facts):
    return _one(_d("Claude Code is not signed in.", "Agents need your Claude login.", "`claude auth status` says it is not logged in.",
                   res.SURE if _ok(facts, "claude_auth") is not None else res.LIKELY),
                person("Sign in to Claude Code", "In a terminal, run `claude auth login`.",
                       "In the browser window that opens, sign in with your Claude subscription (not an API key).",
                       "Come back here and press Check again.", link=""))


def _login_api_key(f, facts):
    return _one(_d("Claude Code is signed in with an API key.", "Runs would bill the API, not your subscription.",
                   "`claude auth status` reports an API-key login.", res.SURE),
                person("Sign in with your subscription", "In a terminal, run `claude auth login`.",
                       "In the browser window that opens, choose your Claude subscription.", "Then press Check again."))


def _no_browser(f, facts):
    return _one(_d("The page-check browser is not installed.", "QA's screenshots and the browser check need Playwright's Chromium.",
                   f.text or "Chromium did not start.", res.LIKELY),
                run("Install the browser", "python", "-m", "playwright", "install", "chromium",
                    touches="downloads Chromium (about 150 MB) into Playwright's own folder"))


def _claude_code_access(f, facts):
    d = _d("Claude Code access is not turned on.", "Nobody has allowed agents to run Claude Code on this machine.",
           "The setting `claude code access` is off. " + CLAUDE_CODE_ACCESS_ALLOWS, res.SURE)
    if facts.get("locked"):
        return _one(d, operator("Ask the operator to turn it on", "whoever manages this machine",
                                "Please turn on Claude Code access for Pokepod on my machine "
                                "(`pokepod model set --enable-claude-code`). It lets agents run Claude Code under my Claude login, "
                                "inside their own git worktrees.",
                                "You cannot write the Pokepod config on this machine, so the operator has to turn it on.",
                                "Copy the request below and send it."))
    return _one(d, Action(res.RUN, "Turn on Claude Code access", argv=("pokepod", "model", "set", "--enable-claude-code"),
                          touches="changes `workflow.json` only: it turns on Claude Code access for agents.",
                          confirm=""))


def _access_not_installed(f, facts):
    return _one(_d("Claude Code is not installed.", "Agents run Claude Code, and this machine does not have it.",
                   f.text or "`claude` was not found on PATH.", res.SURE),
                person("Install Claude Code", "Install Claude Code by following Anthropic's instructions for your system (code.claude.com).",
                       "Open a new terminal and run `claude --version` to see that it answers.", "Then press Check again."))


def _access_not_signed_in(f, facts):
    return _one(_d("Claude Code is not signed in.", "Access cannot be turned on until Claude Code has a login.",
                   f.text or "`claude auth status` says not logged in.", res.SURE),
                person("Sign in to Claude Code", "In a terminal, run `claude auth login`.",
                       "Choose your Claude subscription in the browser window, not an API key.", "Then press Check again."))


def _access_disallowed(f, facts):
    return _one(_d("Whoever runs this machine has turned Claude Code access off.", "A switch only the operator can change forbids it.",
                   f.text or "POKEPOD_DISALLOW_CLAUDE_CODE or model.claude_code_disallowed is set.", res.SURE),
                operator("Ask the operator to allow it", "whoever manages this machine",
                         "Please allow Claude Code for Pokepod on my machine (clear POKEPOD_DISALLOW_CLAUDE_CODE or "
                         "model.claude_code_disallowed). It lets agents run Claude Code under my Claude login, inside their own git worktrees.",
                         "This switch is the operator's: Pokepod will not change it.", "Copy the request below and send it."))


def _apps_unset(f, facts):
    return [Candidate(_d("This repo holds several apps and none is set up.", "QA would have to guess which one to open, so it opens none.",
                         "Several apps were found and none is saved.", res.SURE),
                      run("Find the apps and their commands", "pokepod", "app", "find", touches="reads the repo; saves nothing")),
            Candidate(_d("This repo holds several apps and none is set up.", "QA opens none until one is saved.", "None is saved.", res.SURE),
                      person("Save the apps to test", "Open Apps, try each, and save at least one.", link="/settings/apps#set-up"))]


def _app_start(f, facts):
    return [Candidate(_d("The saved app command does not start.", "The command saved for this repo no longer starts the app.",
                         f.text or "It was started and did not answer.", res.LIKELY),
                      run("Look for a command that works", "pokepod", "scout", "run", touches="starts the environment scout (a small model run), which writes a note and changes no setting")),
            Candidate(_d("The saved app command does not start.", "You may not want browser checks for this repo.", "Nothing else started it.", res.GUESS),
                      setting("Turn browser checks off for this repo", ("agents.app_cmd", "none"), touches="changes `workflow.json` only; QA stops opening the app")),
            Candidate(_d("The saved app command does not start.", "Only you can pick the right command.", "The finder found nothing better.", res.GUESS),
                      person("Pick a command", "Open the Apps page, press Try it on each candidate, and save one that renders.", link="/settings/apps"))]


def _leftovers(f, facts):
    return _one(_d("An app a killed run left is still running.", "A previous run was stopped without closing the app, so it still holds its port.",
                   "Pokepod's own record lists it with no run behind it.", res.SURE),
                run("Stop the leftovers", "pokepod", "app", "leftovers", touches="stops only apps Pokepod itself started"))


def _env_dropped(f, facts):
    return _one(_d("Some of your environment does not reach agents.", "The gateway is started with a scrubbed environment, and these names were dropped.",
                   f"Names that did not arrive: {', '.join(_names(f)) or f.text}.", res.LIKELY),
                person("Start Pokepod from a terminal that has them", "Open a terminal where the tools work (`which node`, `aws sts get-caller-identity`).",
                       "Start `pokepod` from there so the names reach the gateway.", "Run `pokepod doctor` again."))


def _scout_failed(f, facts):
    return _one(_d("The environment scout could not get an app running.", "Something this machine or the repo lacks stops it.",
                   f.text or "It recorded what it found in the app's note.", res.LIKELY),
                run("Run the scout again", "pokepod", "scout", "run", touches="starts the environment scout (a small model run); it writes a note only"))


def _scout_stale(f, facts):
    return _one(_d("The scout's note about an app is out of date.", "The repo's run instructions changed after the note was written.",
                   "A file the note was written from changed.", res.SURE),
                run("Run the scout again", "pokepod", "scout", "run", touches="starts the environment scout (a small model run); it writes a note only"))


# --- the setup steps ---------------------------------------------------------------------------------------------------

def _jira(kind):
    def go(f, facts):
        said = {"no_credentials": ("Jira did not accept the sign-in.", "The Atlassian connection in your Claude session is missing or expired."),
                "unreachable": ("Jira could not be reached.", "There is no network, or the Atlassian connector is not connected."),
                "board_not_found": ("That Jira board was not found.", "The id or address is wrong, or your account cannot see the board."),
                "other": ("The Jira check failed.", "Pokepod could not tell why from what Jira said.")}[kind]
        action = operator("Ask for access to the board", "the Jira admin of that board",
                          "Please give my Atlassian account access to the Jira board I linked in Pokepod, so it can read my tickets.",
                          "Your account cannot see this board.", "Copy the request and send it.") if kind == "board_not_found" and facts.get("denied") else \
            person("Connect Jira", "In Claude Code, connect the Atlassian (Jira) MCP and sign in.", "Check the board id: it is in the board's address.",
                   "Press Test it again.", link="/setup/jira")
        return _one(_d(said[0], said[1], f.text or "The check said so.", res.LIKELY if kind != "other" else res.GUESS), action)
    return go


def _repos(kind):
    def go(f, facts):
        if kind == "no_source_control":
            return _one(_d("A repo has no source control chosen.", "A repo is never saved as \"local\" by default.", f.text, res.SURE),
                        person("Choose where its code is hosted", "Pick GitHub, GitLab or local for each repo, then Save.", link="/setup/repos"))
        if kind == "folder_missing":
            return _one(_d("A linked repo's folder is gone.", "It was moved or deleted.", f.text, res.SURE),
                        person("Point at its new folder", "If you moved it, link it again with its new folder.",
                               "If it is gone for good, remove it in Settings.", link="/setup/repos"))
        if kind == "not_a_repo":
            return _one(_d("That folder is not a git repo.", "Pokepod works through git worktrees.", f.text, res.LIKELY),
                        person("Choose a folder that holds a git repo", "Run `git init` there yourself if it should be one, or pick another folder.", link="/setup/repos"))
        return _one(_d("The repo check failed.", "Pokepod could not tell why.", f.text, res.GUESS),
                    person("Look at the repo", "Open the folder and run `git status` in it.", "Fix what it reports, then press Test it again.", link="/setup/repos"))
    return go


def _commands(kind):
    def go(f, facts):
        if facts.get("found_test"):
            return [Candidate(_d("The saved command cannot run." if kind == "command_missing" else "No test command is saved.",
                                 "Pokepod found a test command in the repo.", f"Found: {facts['found_test']}.", res.LIKELY),
                              setting("Use the command found in the repo", ("agents.test_cmd", facts["found_test"]),
                                      touches="changes `workflow.json` only"))]
        return _one(_d("The saved command's program is not on this machine." if kind == "command_missing" else "No test command was found.",
                       "Pokepod runs your tests, and it cannot run what is not installed.", f.text or "Nothing in the repo names one.", res.LIKELY),
                    person("Type the command that runs your tests", "Save it in the Commands step, or install the program it uses.", link="/setup/commands"))
    return go


def _agent_commands(kind):
    def go(f, facts):
        if kind == "commands_off":
            return _one(_d("A role was refused a command.", "No command is allowed for that role yet. It is off until you turn it on.", f.text, res.SURE),
                        person("Allow the commands you want", "Open Agent commands, pick the role, and add only the patterns you want it to run.",
                               link="/settings#agent-commands"))
        return _one(_d("A saved command pattern is not a plain command.", "A pattern must be one command with no shell syntax.", f.text, res.SURE),
                    person("Fix the pattern", "Open Agent commands and rewrite the pattern as one plain command.", link="/settings#agent-commands"))
    return go


def _automation(f, facts):
    return _one(_d("The number of runs at once is not usable.", "It must be a whole number from 1 to 32.", f.text, res.SURE),
                setting("Go back to one run at a time", ("agents.max_concurrent_runs", "1"), touches="changes `workflow.json` only; one run goes at a time"))


def _plugin_failed(f, facts):
    return [Candidate(_d("A plugin you turned on did not load.", "Its tables or its package are missing.", f.text or "It is enabled but not loaded.", res.LIKELY),
                      run("Upgrade the database and plugins", "pokepod", "upgrade", touches="creates the tables the enabled plugins need; changes no saved setting")),
            Candidate(_d("A plugin you turned on did not load.", "It may not be installed.", f.text, res.GUESS),
                      person("Turn it off, or install it", "Run `pokepod plugins disable NAME`, or install the plugin's package.", link="/setup/integrations"))]


def _sharing(f, facts):
    return [Candidate(_d("Sharing could not reach pokepod.ai.", "There is no network, or the site is down.", f.text or "The last send failed.", res.LIKELY),
                      person("Try again later", "Nothing is lost: records wait on this machine and go when it can be reached.", "Press Check again.")),
            Candidate(_d("Sharing could not reach pokepod.ai.", "You may prefer to share nothing.", "It is optional.", res.GUESS),
                      setting("Share nothing", ("telemetry.consent", "no"), touches="changes `workflow.json` only; nothing is sent"))]


def _steps_left(f, facts):
    where = facts.get("first_open") or "machine"
    return _one(_d("Some steps are not finished.", "Each unfinished step costs something later, listed above.", f.text or "Steps are open.", res.SURE),
                person("Finish the first open step", f"Open step {where} and finish it, or skip it by choice.", link=f"/setup/{where}"))


# --- app prerequisites -------------------------------------------------------------------------------------------------

def _aws(kind):
    def go(f, facts):
        profile = _profile(f, facts)
        if kind == "expired_login":
            if profile:
                return _one(_d(f"Your AWS login for {profile} has expired.", "The single sign-on session behind the profile ran out.",
                               "`aws sts get-caller-identity` for that profile was refused.", res.SURE if _ok(facts, "aws_identity") is False else res.LIKELY),
                            starts(f"Sign in to AWS as {profile}", "aws", "sso", "login", "--profile", profile,
                                   then=("A browser window opens: finish the sign-in there.", "Then press Check again."),
                                   touches="opens your own AWS sign-in in a browser; Pokepod never sees the password"))
            return _one(_d("Your AWS login has expired.", "The single sign-on session ran out, and no profile is named.", f.text, res.GUESS),
                        person("Sign in to AWS", "Run `aws sso login --profile <name>` with the profile this app uses.", "Then press Check again."))
        if kind == "no_access":
            return _one(_d("Your AWS account has no access for this app.", "The role this app needs is not assigned to you.", f.text, res.LIKELY),
                        operator("Ask for the role", "your AWS administrator",
                                 f"Please assign me the AWS role the {_app(f)} app needs in the non-production account"
                                 + (f" (profile {profile})" if profile else "") + " so I can run it locally.",
                                 "No command here can give you a role.", "Copy the request and send it."))
        if kind == "production_profile":
            return _one(_d("The profile looks like production.", "A name with prd or prod is treated as production, and Pokepod does not start an app with one without your explicit confirm.",
                           f"The profile is {profile or 'named in the command'}.", res.SURE),
                        person("Use a non-production profile", "Set AWS_PROFILE to a non-production profile, or open the Apps page and confirm production on purpose.",
                               link="/settings/apps"))
        return _one(_d("No AWS profile is named.", "The app binds cloud resources and needs a profile.", f.text, res.LIKELY),
                    person("Say which profile to use", "Set AWS_PROFILE in the shell you start Pokepod from, or put --profile in the app's command.", link="/settings/apps"))
    return go


def _docker(f, facts):
    return _one(_d("Docker is not running.", "The app, or a service it needs, runs in a container.",
                   "`docker info` could not reach the Docker daemon." if _ok(facts, "docker") is False else "The check could not reach Docker.",
                   res.SURE if _ok(facts, "docker") is False else res.LIKELY),
                starts("Start Docker Desktop", "open", "-a", "Docker",
                       then=("Wait until the whale icon says Docker is running.", "Then press Check again."),
                       touches="opens the Docker Desktop app"))


def _container(f, facts):
    return _one(_d("A container the app needs is not up.", "The README names a service (for example a local Postgres) that must run first.", f.text, res.LIKELY),
                run("Start the containers", "docker", "compose", "up", "-d", touches="starts the containers named in this repo's compose file"))


def _node(f, facts):
    fix = _ticked(f.text)
    argv = _argv_of(fix)
    if argv and argv[0] in ("fnm", "volta", "mise", "asdf") and "install" in argv:
        return _one(_d("The Node version the repo asks for is not installed.", "The repo's files name a version this machine does not have.", f.text, res.SURE),
                    run(f"Install it with {argv[0]}", *argv, touches=f"installs Node with {argv[0]}"))
    return _one(_d("The Node version is not the one the repo asks for.", "The repo names a version; this shell runs another.", f.text, res.SURE),
                person("Switch Node", "Run `nvm use`, `fnm use` or `volta pin` in the terminal you start Pokepod from.", "Start Pokepod from that terminal."))


def _tool(f, facts):
    name = (_NAME.findall(f.text) or [""])[0]
    low = f.text.lower()
    if "pnpm" in low or "yarn" in low:
        return _one(_d("A package manager is not available.", "The repo uses it, and Corepack can provide it.", f.text, res.LIKELY),
                    run("Turn on Corepack", "corepack", "enable", touches="makes pnpm and yarn available; installs nothing else"))
    return _one(_d("A program the app needs is not installed.", "The prerequisite check could not find it on PATH.", f.text, res.LIKELY),
                person("Install it", _ticked(f.text) or "Install the program named above, then open a new terminal.", "Press Check again."))


def _deps(f, facts):
    argv = _argv_of(_ticked(f.text))
    if argv and argv[0] in ("pnpm", "npm", "yarn", "bun") and "install" in argv:
        return _one(_d("The app's packages are not installed.", "node_modules is missing, so the app cannot import them.", f.text, res.SURE),
                    run("Install the packages", *argv, touches="downloads packages into this repo's node_modules"))
    return _one(_d("The app's packages are not installed.", "A dependency folder is missing.", f.text, res.LIKELY),
                person("Install them", "Run the repo's install command (`pnpm install`, `npm install`, `bundle install`).", "Press Check again."))


def _build(f, facts):
    argv = _argv_of(_ticked(f.text))
    if argv and argv[0] in ("pnpm", "npm", "yarn", "bun", "make") and len(argv) > 1:
        return _one(_d("A build the app needs has not been done.", "A package the app imports has no build output.", f.text, res.LIKELY),
                    run("Run the build", *argv, touches="writes build output into this repo, normally in git-ignored folders"))
    return _one(_d("A build the app needs has not been done.", "A package the app imports has no build output.", f.text, res.LIKELY),
                person("Build it", "Run the package's `build` script, then press Check again."))


def _env_var(f, facts):
    names = _names(f)
    return _one(_d(f"{', '.join(names) or 'A variable'} is not set.", "The app reads it, and it is not in the environment or `.env.local`.",
                   "The prerequisite check looked by name only.", res.SURE),
                person("Set the variable", f"Set {', '.join(names) or 'the variable'} in your environment or `.env.local`.",
                       "Pokepod never asks for, reads or stores the value.", "Press Check again.", link="/settings/apps#files"))


def _database(f, facts):
    return _one(_d("The database needs a step the repo describes.", "A seed or migration has to run before the app is useful.", f.text, res.LIKELY),
                person("Run the step", _ticked(f.text) or "Run the seed or migration the README names.", "Pokepod never runs it for you: it changes data."))


# --- app start failures ------------------------------------------------------------------------------------------------

def _scout_then_person(summary, cause, why="Its start command ended or never answered.", conf=res.LIKELY):
    def go(f, facts):
        return [Candidate(_d(summary, cause, f.text or why, conf),
                          run("Let the scout try the other commands", "pokepod", "scout", "run",
                              touches="starts the environment scout (a small model run), which writes a note and changes no setting")),
                Candidate(_d(summary, cause, f.text or why, conf),
                          person("Pick a command yourself", "Open the Apps page, press Try it on each candidate, and save one that renders.", link="/settings/apps"))]
    return go


def _asks(f, facts):
    return _one(_d("The app's start command asks a question.", "It waits for an answer nobody can give in a run.", f.text, res.SURE),
                person("Pick a command that does not ask", "Open the Apps page and try another candidate, or answer the question once yourself in a terminal.", link="/settings/apps"))


def _other_port(f, facts):
    return [Candidate(_d("The app listens on a different port than the one it was given.", "The script ignores --port.", f.text, res.SURE),
                      run("Look for a command that honours the port", "pokepod", "scout", "run", touches="starts the environment scout; it writes a note only")),
            Candidate(_d("The app listens on a different port than the one it was given.", "With `sst bind`, the port goes inside the quoted command.", f.text, res.LIKELY),
                      person("Put the port inside the quoted command", "Use `sst bind --stage dev \"astro dev --port {port} --host 127.0.0.1\"` as the shape.", link="/settings/apps"))]


def _install_failed(f, facts):
    return _one(_d("Installing the dependencies failed.", "The install command exited with an error.", f.text, res.LIKELY),
                person("Fix the install", "Read the error above: a registry login, the Node version, a lockfile or a missing tool are the usual causes.",
                       "Run the install command yourself in the repo, then press Check again.", link="/settings/apps"))


def _build_failed(f, facts):
    return _one(_d("A build the app needs failed.", "The build command exited with an error.", f.text, res.LIKELY),
                person("Fix the build", "Run the build command in the repo and read its error.", "Press Check again when it passes.", link="/settings/apps"))


def _missing_var(f, facts):
    return _env_var(f, facts)


def _missing_file(f, facts):
    return _one(_d("A file the app needs is not in this checkout.", "It is untracked, so a ticket's checkout does not have it.", f.text, res.LIKELY),
                person("Decide whether to carry the file", "Open Apps > Files ticket checkouts do not have, and say yes (a link) or no for that file.",
                       "Pokepod shows only the file's name, never its contents.", link="/settings/apps#files"))


def _expired_login(f, facts):
    return _aws("expired_login")(f, facts)


def _service_down(f, facts):
    return _container(f, facts)


def _port_in_use(f, facts):
    return [Candidate(_d("The port is in use.", "Something is already listening there; it may be an app a previous run left.", f.text, res.LIKELY),
                      run("Stop the leftovers", "pokepod", "app", "leftovers", touches="stops only apps Pokepod itself started")),
            Candidate(_d("The port is in use.", "Another program of yours holds it.", f.text, res.GUESS),
                      person("Stop what holds the port", "Find it with `lsof -i :PORT` and close that program, or choose another port.", "Pokepod never stops a program it did not start."))]


def _wrong_script(f, facts):
    return [Candidate(_d("This script is not the one that runs the app.", "Its own output says it is the wrong command.", f.text, res.LIKELY),
                      run("Look for the right command", "pokepod", "app", "find", touches="reads the repo; saves nothing"))]


def _missing_tool_start(f, facts):
    return _tool(f, facts)


def _missing_deps_start(f, facts):
    return _deps(f, facts)


def _wrong_node(f, facts):
    return _node(f, facts)


def _signin(kind):
    def go(f, facts):
        app = _app(f)
        said = {"missing": "QA has no signed-in session for this app.", "expired": "The saved sign-in session has expired.",
                "sso": "The app signs in through another site, which only you can sign in to.",
                "mfa": "The app asks for a second factor, and Pokepod never enters a code.",
                "token_only": "The app answers a sign-in with a token QA cannot carry yet."}[kind]
        return _one(_d(said, "QA cannot sign in by itself.", f.text or "The sign-in needs you.", res.SURE),
                    person(f"Sign in to {app} once", f"In a terminal, run `pokepod app signin {app}`.",
                           "A browser window opens on the app: sign in there, including any second factor. Pokepod never types it.",
                           "Press Enter in the terminal when you are signed in, then press Check again here."))
    return go


def _login_account(f, facts):
    names = _names(f)
    return _one(_d("The test account for the app is not set.", "The variables that name its sign-in are not in the environment.",
                   f"Missing: {', '.join(names) or 'the names set on the Apps page'}.", res.SURE),
                person("Set the account variables", f"Set {', '.join(names) or 'the two variables'} (names only are saved), or change the names on the Apps page.",
                       link="/settings/apps"))


def _selection(kind):
    def go(f, facts):
        if kind == "busy":
            return _one(_d("The app's fixed ports are in use by another run.", "Nothing is wrong with the app.", f.text, res.SURE),
                        person("Wait for the other run", "Try again when it finishes. The Apps page says who holds the ports."))
        if kind == "no_app":
            return _one(_d("There is no app to look at.", "No changed file reaches an app, or the app is marked untestable.", f.text, res.LIKELY),
                        person("Check the app list", "Open Apps and make sure the app QA should open is saved and not marked untestable.", link="/settings/apps"))
        return _one(_d("Pokepod cannot tell which app to open.", "The changes reach several apps and none was chosen.", f.text, res.SURE),
                    person("Choose the app", "Open Apps and pick which app QA should open for this repo.", link="/settings/apps"))
    return go


# --- the registry ------------------------------------------------------------------------------------------------------

DOCTOR_IDS = ("apple_silicon", "python", "git", "claude_cli", "api_key_vars", "claude_login", "playwright_browser", "claude_code_access")
DOCTOR_NAMES = {"apple silicon mac": ("apple_silicon", "not_mac_arm"), "python 3.11+": ("python", "too_old"), "git": ("git", "missing"),
                "claude cli": ("claude_cli", "missing"), "api key variables": ("api_key_vars", "set"),
                "claude login": ("claude_login", "not_logged_in"), "playwright browser": ("playwright_browser", "no_browser"),
                "claude code access": ("claude_code_access", "not_enabled")}
PREREQ_IDS = ("prereq_aws", "prereq_docker", "prereq_container", "prereq_node", "prereq_tool", "prereq_deps", "prereq_build",
              "prereq_env", "prereq_database")
START_IDS = ("app_start_failure", "start_error", "app_signin", "app_selection")
APP_DELEGATES = ("apps_unset", "app_start", "apps_leftover", "scout") + PREREQ_IDS + START_IDS

for _e in (
    Entry("apple_silicon", "Apple Silicon Mac", DOCTOR, {"not_mac_arm": _not_mac_arm}),
    Entry("python", "Python 3.11+", DOCTOR, {"too_old": _python_old}),
    Entry("git", "git", DOCTOR, {"missing": _git_missing}),
    Entry("claude_cli", "Claude Code program", DOCTOR, {"missing": _claude_cli_missing}),
    Entry("api_key_vars", "API key variables", DOCTOR, {"set": _api_key_vars}),
    Entry("claude_login", "Claude login", DOCTOR, {"not_logged_in": _login_missing, "api_key_login": _login_api_key}),
    Entry("playwright_browser", "Page-check browser", DOCTOR, {"no_browser": _no_browser}),
    Entry("claude_code_access", "Claude Code access", DOCTOR, {"not_enabled": _claude_code_access, "not_installed": _access_not_installed,
                                                                       "not_signed_in": _access_not_signed_in, "disallowed": _access_disallowed}),
    Entry("apps_unset", "Apps set up", DOCTOR, {"none_saved": _apps_unset}),
    Entry("app_start", "Saved app starts", DOCTOR, {"saved_command_fails": _app_start}),
    Entry("apps_leftover", "Apps left running", DOCTOR, {"running": _leftovers}),
    Entry("agent_environment", "Agent environment", DOCTOR, {"dropped": _env_dropped}),
    Entry("scout", "Environment scout", DOCTOR, {"failed": _scout_failed, "stale": _scout_stale}),

    Entry("machine", "This machine", STEP, delegates=DOCTOR_IDS),
    Entry("jira", "Jira", STEP, {k: _jira(k) for k in ("no_credentials", "unreachable", "board_not_found", "other")}),
    Entry("repos", "Repos and source control", STEP, {k: _repos(k) for k in ("no_source_control", "folder_missing", "not_a_repo", "other")}),
    Entry("commands", "Commands", STEP, {k: _commands(k) for k in ("command_missing", "test_not_found")}),
    Entry("apps", "Apps", STEP, delegates=APP_DELEGATES),
    Entry("agent_commands", "What agents may run", STEP, {k: _agent_commands(k) for k in ("commands_off", "invalid_pattern")}),
    Entry("automation", "How automatic", STEP, {"bad_concurrency": _automation}),
    Entry("integrations", "PR reviews and integrations", STEP, {"plugin_failed": _plugin_failed}),
    Entry("sharing", "Sharing", STEP, {"endpoint_unreachable": _sharing}),
    Entry("summary", "Summary", STEP, {"steps_left": _steps_left}),

    Entry("prereq_aws", "AWS login", PREREQ, {k: _aws(k) for k in ("expired_login", "no_access", "production_profile", "no_profile")}),
    Entry("prereq_docker", "Docker", PREREQ, {"not_running": _docker}),
    Entry("prereq_container", "Containers", PREREQ, {"not_up": _container}),
    Entry("prereq_node", "Node version", PREREQ, {"mismatch": _node}),
    Entry("prereq_tool", "Tools", PREREQ, {"missing": _tool}),
    Entry("prereq_deps", "Packages", PREREQ, {"not_installed": _deps}),
    Entry("prereq_build", "Builds", PREREQ, {"missing_output": _build}),
    Entry("prereq_env", "Variables", PREREQ, {"not_set": _env_var}),
    Entry("prereq_database", "Database steps", PREREQ, {"seed": _database, "migrate": _database}),

    Entry("app_start_failure", "App start", START, {
        "exited": _scout_then_person("The app's start command exited.", "It stopped before it listened."),
        "asking": _asks,
        "silent": _scout_then_person("The app's start command printed nothing and never listened.", "It may be waiting on something."),
        "slow": _scout_then_person("The app's start command never answered in time.", "It may need longer, or be the wrong command."),
        "reported": _scout_then_person("The app's start command printed the error that stops it.", "Its own log names the problem."),
        "other_port": _other_port,
        "broken": _scout_then_person("The app starts, but its pages do not render.", "It may need a login, a container or a variable."),
        "install": _install_failed, "build": _build_failed}),
    Entry("start_error", "What the log says", START, {
        "missing_variable": _missing_var, "missing_file": _missing_file, "expired_login": _expired_login,
        "service_down": _service_down, "port_in_use": _port_in_use, "wrong_script": _wrong_script,
        "missing_tool": _missing_tool_start, "missing_deps": _missing_deps_start, "wrong_node": _wrong_node,
        "other": _scout_then_person("The app's log shows an error.", "Pokepod could not tell what kind.", conf=res.GUESS)}),
    Entry("app_signin", "QA sign-in", START, {**{k: _signin(k) for k in ("missing", "expired", "sso", "mfa", "token_only")},
                                              "account_missing": _login_account}),
    Entry("app_selection", "Which app", START, {k: _selection(k) for k in ("not_set_up", "busy", "choose", "no_app")}),
):
    register(_e)


# --- using it ----------------------------------------------------------------------------------------------------------

def known(check: str, kind: str = "") -> bool:
    e = REGISTRY.get(check)
    return bool(e and (not kind or kind in e.kinds))


def candidates(failure: Failure, facts: dict | None = None) -> list[Candidate]:
    """What can be done about this failure, best first. Never empty: a failure the registry does not know, or a resolver that
    cannot say, still gets the exact instruction for a person."""
    facts = facts or {}
    entry = REGISTRY.get(failure.check)
    resolver = entry.kinds.get(failure.kind) if entry else None
    if resolver is None and entry and entry.delegates:  # a step shows its delegates' failures: find the entry that owns the kind
        for owner in entry.delegates:
            e = REGISTRY.get(owner)
            if e and failure.kind in e.kinds:
                resolver = e.kinds[failure.kind]
                break
    try:
        found = list(resolver(failure, facts)) if resolver else []
    except Exception:  # a resolver that fails must not leave the person with a blank
        found = []
    return found or [Candidate(
        _d(failure.text or "Something failed.", "Pokepod has no rule for this one.", "Nothing matched it.", res.GUESS),
        person("Look into it", "Read the message above and fix what it names.", "Use \"Suggest a different way\" to ask the investigator.",
               "Press Check again when done."))]


def coverage() -> dict:
    """How many of the setup steps can resolve their own failures, from this registry: a step counts when every kind it can
    report has a resolver, directly or through the entries it shows."""
    ok = []
    for step_id in STEP_IDS:
        e = REGISTRY.get(step_id)
        if e and all(callable(r) for r in e.kinds.values()) and all(d in REGISTRY for d in e.delegates):
            ok.append(step_id)
    return {"steps": len(STEP_IDS), "healing": len(ok), "missing": [s for s in STEP_IDS if s not in ok]}


def coverage_line() -> str:
    c = coverage()
    return f"{c['healing']} of {c['steps']} steps can resolve their own failures"


def all_failures_kinds() -> list[tuple[str, str]]:
    """Every (entry, kind) a failure can have, for the coverage test and the walk-through."""
    return [(e.id, k) for e in REGISTRY.values() for k in e.kinds]


# --- turning what a check said into a failure ----------------------------------------------------------------------------

_PREREQ_OF_ROW = {"aws": "prereq_aws", "docker": "prereq_docker", "container": "prereq_container", "node": "prereq_node",
                  "tool": "prereq_tool", "deps": "prereq_deps", "build": "prereq_build", "env": "prereq_env",
                  "seed": "prereq_database", "migrate": "prereq_database"}
_PREREQ_KIND = {"aws": "expired_login", "docker": "not_running", "container": "not_up", "node": "mismatch", "tool": "missing",
                "deps": "not_installed", "build": "missing_output", "env": "not_set", "seed": "seed", "migrate": "migrate"}


def from_prereq_row(app: str, row: dict) -> Failure | None:
    """A prerequisite row that is missing or needs confirming, as a failure. A met row or a note is not one."""
    if row.get("state") in ("met", "note"):
        return None
    kind = row.get("kind", "")
    check = _PREREQ_OF_ROW.get(kind)
    if not check:
        return None
    what = _PREREQ_KIND[kind]
    text = f"{row.get('label', '')} {row.get('fix', '')}".strip()
    if kind == "aws":
        low = text.lower()
        if row.get("state") == "confirm" or "production" in low or "prd" in low or "prod" in low and "profile" in low:
            what = "production_profile"
        elif "no profile" in low or "which profile" in low:
            what = "no_profile"
        elif "access denied" in low or "not authorized" in low or "no access" in low:
            what = "no_access"
    return Failure(check, what, text, subject=app)


def from_doctor_check(name: str, status: str, detail: str) -> Failure | None:
    """A `pokepod doctor` machine check that failed or warned, as a failure."""
    if status == "ok":
        return None
    found = DOCTOR_NAMES.get(name)
    if not found:
        return None
    check, kind = found
    if check == "claude_login" and "api key" in detail.lower():
        kind = "api_key_login"
    if check == "claude_code_access":
        low = detail.lower()
        kind = ("not_installed" if "not installed" in low else "not_signed_in" if "not signed in" in low
                else "disallowed" if "turned off by whoever" in low else "not_enabled")
    return Failure(check, kind, detail)


_KIND_WORDS = (("missing_variable", r"missing (?:required )?env|is not set|variable"), ("expired_login", r"expired|sso|login"),
               ("service_down", r"docker|container|connection refused|econnrefused"), ("port_in_use", r"eaddrinuse|port .* in use"),
               ("wrong_node", r"node version|engine"), ("missing_deps", r"cannot find module|not installed|node_modules"),
               ("missing_tool", r"command not found|not on path|enoent"))


def from_start_text(text: str, subject: str = "", state: str = "") -> Failure:
    """An app start failure as a failure: by the start state when there is one, else by what the log says."""
    if state in REGISTRY["app_start_failure"].kinds:
        return Failure("app_start_failure", state, text, subject)
    low = (text or "").lower()
    for kind, pattern in _KIND_WORDS:
        if re.search(pattern, low):
            return Failure("start_error", kind, text, subject)
    return Failure("start_error", "other", text, subject)


def from_step_message(step: str, message: str) -> Failure:
    """What a setup step's own check said, as a failure of that step."""
    low = (message or "").lower()
    if step == "jira":
        kind = ("no_credentials" if re.search(r"401|403|credential|auth|sign|unauthori", low) else
                "unreachable" if re.search(r"timed? ?out|unreachable|connect|network|dns", low) else
                "board_not_found" if re.search(r"not found|404|no such|unknown board", low) else "other")
        return Failure("jira", kind, message)
    if step == "repos":
        kind = ("no_source_control" if "source control" in low else "folder_missing" if re.search(r"folder|path|gone|no such", low) else
                "not_a_repo" if "not a git" in low or "git repo" in low else "other")
        return Failure("repos", kind, message)
    if step == "apps":
        return from_start_text(message, state="")
    return Failure(step, next(iter(REGISTRY[step].kinds), "other"), message) if step in REGISTRY and REGISTRY[step].kinds else Failure(step, "other", message)
