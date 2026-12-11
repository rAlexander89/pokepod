"""What the harness is configured with, as the use cases see it. Built from the workspace config."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from pokepod.domain.board.errors import BoardError
from pokepod.domain.shared.automation import Automation
from pokepod.domain.shared.concurrency import Limits
from pokepod.domain.execution.command_policy import DEFAULT_TIMEOUT, Rule, can_have_run_command


@dataclass(frozen=True)
class RepoSettings:
    name: str
    path: str
    remote: str = ""  # org/repo it pushes to
    forge: str = ""  # the source control the user chose; "local" for plain git; "" means not chosen yet
    host: str = ""  # the GitLab host


@dataclass(frozen=True)
class Settings:
    repos: tuple[RepoSettings, ...] = ()
    repo_commands: object = None  # reads the commands of a repo other than the first, by name, when called
    repo_labels: tuple = ()  # (label, repo) pairs the person set
    runs_dir: Path = Path("pokepod-runs")
    test_cmd: str = ""
    build_cmd: tuple[str, ...] = ()  # run in order by the build tool and the PokeRun
    install_cmd: str = ""  # for the PokeRun's checkout; "" when there is nothing to install
    app_cmd: str = ""
    app_url: str = ""
    apps: tuple = ()  # the repo's apps (dicts, see domain/workspace/app_registry.py); () means app_cmd and app_url are the one
    apps_unset: tuple = ()  # several candidate apps and none set up: guesses, never started (see domain/workspace/app_registry.py)
    app_candidates: tuple = ()  # the apps found in the repo, to tell whether a browser check was of the right one
    app_answers: tuple = ()  # (package, app) pairs: which app the person chose for changes in a shared package
    app_notes: tuple = ()  # (app, notes) pairs saved from what people did to run it
    app_accounts: object = None  # reads the variables the apps name for their test accounts, when called; never shown
    app_run: object = None  # reads how the repo says to run each app and what that takes, when called
    regression_url: str = ""
    model: str = ""
    claude_code_access: bool = False
    automation: Automation = Automation()  # which steps the loop starts by itself; nothing, unless a person chose
    plan_approval: bool = True  # staff's finished plan waits for a person; False sends it straight to dev
    intake: bool = True  # step 0: an agent decides which planners each new ticket needs
    qa_planner: bool = True  # before QA, an agent decides what to check
    work_review: bool = True  # after a merge, an agent judges the plan, the work and the test plan
    plan_for_ready_tickets: bool = True  # a ticket synced as Ready for Dev is planned here first
    pokerun_approval: bool = False  # a person approves each PokeRun plan before it runs
    plan_model_rotation: bool = True  # staff's planning model changes from ticket to ticket
    usage_prediction: bool = True  # a prediction agent runs after each plan
    paired_runs: bool = False  # a task may be worked down two paths at once, at about double the cost
    paired_per_week: int = 3
    telemetry_consent: str = ""  # "": not asked; "yes" or "no"
    telemetry_consented_at: int = 0
    telemetry_share: str = ""  # "public" or "private" once the newer question is answered
    telemetry_shared_at: int = 0
    telemetry_endpoint: str = ""  # empty: nothing is sent
    pr_replies: str = "ask"  # "ask": replies and branch updates wait for the person; "auto": the PR agent sends them
    bot_domain: str = ""  # empty when bots are off
    bot_credentials: str = ""
    limits: Limits = Limits()  # how many agent runs may be in flight at once
    app_base_port: int = 0  # 0: any free port; else the app command's {port} is this plus the run's slot number
    commands: dict = field(default_factory=dict)  # role -> the Rules a person allowed run_command; see commands_for
    command_timeout: int = DEFAULT_TIMEOUT
    frontend_globs: tuple[str, ...] = ()  # the repo's own front-end paths: a change to one asks for a browser check
    browser_threshold: float = 0.01  # percent of a page that must differ before a browser check calls it changed
    browser_large_change: float = 10.0  # percent at which QA has to explain the change

    @property
    def auto_run(self) -> bool:
        """The loop starts something by itself."""
        return self.automation.on

    def commands_for(self, role: str) -> tuple[Rule, ...]:
        """What run_command may run for this role. Empty for every role that may never have it, whatever the config says."""
        if not can_have_run_command(role):
            return ()
        return tuple(Rule(str(e["pattern"]), e.get("network") is True) for e in self.commands.get(str(role), ()) if e.get("pattern"))

    def for_repo(self, name: str) -> "Settings":
        """These settings for work in the linked repo `name`. The default repo keeps them as they are. Another repo gets
        its own test, install and build commands, and none of the default repo's apps."""
        own = self.repo_commands(name) if self.repo_commands and self.repos and name != self.repos[0].name else None
        if own is None:
            return self
        return replace(self, test_cmd=own["test_cmd"], install_cmd=own["install_cmd"], build_cmd=tuple(own["build_cmd"]),
                       app_cmd="", app_url="", apps=(), apps_unset=(), app_candidates=(), app_answers=(), app_notes=(),
                       app_accounts=None, app_run=None)

    def repo_path(self, name: str | None = None) -> Path:
        repos = {r.name: r for r in self.repos}
        if not repos:
            raise BoardError("no internal repo is linked; add one on the Links page")
        if name is None:
            name = next(iter(repos))  # the default: the first linked
        return Path(repos[name].path)

    def link(self) -> RepoSettings | None:
        return self.repos[0] if self.repos else None

    def repo_slug(self) -> str:
        if not self.repos or not self.repos[0].remote:
            raise BoardError("the linked repo has no GitHub remote (org/repo) set")
        return self.repos[0].remote
