"""The composition root: the one place that knows which adapter implements each port.

Entrypoints (the CLI, the web app, the gateway, the webhooks) ask the Container for settings and for a
Session. A Session is one board connection and the use cases built over it. Use cases receive their
ports; nothing below this module constructs an adapter.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import random
import threading
import time
from urllib.parse import urlparse
from contextlib import contextmanager
import dataclasses
import functools
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterator

from pokepod.adapters.config import workspace as workspace_config
from pokepod.adapters.config.lock import core_version, write_lock
from pokepod.adapters.config.workspace import upgrade_config
from pokepod.adapters.workspace import folders as repo_folders
from pokepod.domain.delivery import worklog
from pokepod.domain.board import flag_card, flag_cause
from pokepod.domain.workspace.config import build_commands
from pokepod.domain.workspace import commands as commands_domain
from pokepod.domain.workspace import app_alternatives, app_boot, app_candidates, app_login, app_prereqs, app_registry, app_review, credential_files
from pokepod.adapters.env import prereqs as env_prereqs
from pokepod.adapters.browser import session_store
from pokepod.adapters.env import app_build, env_files
from pokepod.adapters.env.scout_env import MachineEnvironment
from pokepod.application.workspace.claude_access import ClaudeAccess
from pokepod.application.workspace.scout import Scout
from pokepod.application.workspace.scout_agent import ScoutAgent, ROLE as SCOUT_ROLE, TOOLS as SCOUT_TOOLS
from pokepod.application.workspace.scout_desk import ScoutDesk
from pokepod.domain.workspace import scout as scout_rules
from pokepod.domain.shared import start_error
from pokepod.adapters.env.app_probe import prove as prove_app_command, prove_candidates as prove_app_candidates
from pokepod.adapters.env.app_probe import screenshot as screenshot_app
from pokepod.domain.workspace.config import CONFIG_FORMAT_VERSION, ConfigError, board_id
from pokepod import plugin_api as _plugin_api
from pokepod.plugin_api import API_VERSION as PLUGIN_API_VERSION
from pokepod.domain.shared import automation
from pokepod.domain.shared.roles import Actor
DEFAULT_WORKFLOW_ID = _plugin_api.DEFAULT_WORKFLOW_ID
Item = _plugin_api.Item
ItemRef = _plugin_api.ItemRef
from pokepod.adapters.credentials.bots import FileBotAccounts
from pokepod.adapters.env.local_app import LocalAppEnvironment
from pokepod.adapters.forge import forge as forges
from pokepod.adapters.persistence.sqlite.agent_runs import SqliteAgentRuns
from pokepod.adapters.persistence.sqlite.board import SqliteBoardUnitOfWork, SqliteOutboxQueue, SqliteTicketRepository
from pokepod.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
from pokepod.adapters.persistence.sqlite.board_sync import SqliteBoardSync
from pokepod.adapters.persistence.sqlite.changes import SqliteChangeLog
from pokepod.adapters.persistence.sqlite.lifecycle import SqliteLifecycleLog
from pokepod.adapters.persistence.sqlite.pause import SqlitePauseState
from pokepod.adapters.persistence.sqlite.runs import SqliteRunRegistry
from pokepod.adapters.persistence.sqlite.evals import SqliteEvals
from pokepod.adapters.persistence.sqlite.paired import SqlitePaired
from pokepod.application.execution.paired_runs import PairedLab
from pokepod.adapters.persistence.sqlite.fix_memory import SqliteAppNotes, SqliteFixMemory
from pokepod.adapters.persistence.sqlite.outcomes import SqliteOutcomes
from pokepod.adapters.persistence.sqlite.update_check import SqliteUpdateCheck
from pokepod.adapters.forge.github_releases import GithubReleases
from pokepod.adapters.workspace.install import SystemInstall
from pokepod.application.workspace.updates import Updates
from pokepod.domain.workspace import release as release_rules
from pokepod.adapters.workspace.blame import BlameReader
from pokepod.application.delivery.outcomes import OutcomeTracker
from pokepod.adapters.memory import embedders as memory_embedders
from pokepod.adapters.config import changes as config_changes
from pokepod.application.board.fix_memory import FixMemory
from pokepod.application.workspace.setup import CheckResult, SetupService
from pokepod.application.workspace.resolution import ResolutionService
from pokepod.domain.workspace import setup_steps
from pokepod.domain.workspace import resolution as resolution_rules, resolvers as resolution_registry
from pokepod.adapters.persistence.sqlite.predictions import SqlitePredictions
from pokepod.adapters.workspace.scratch import ScratchTrees, run_tests as run_scratch_tests
from pokepod.application.execution import eval_share
from pokepod.application.execution.eval_runs import EvalLab
from pokepod.adapters.persistence.sqlite.usage import SqliteUsageLog
from pokepod.adapters.persistence.sqlite.migrations import NewerDatabase, NotCurrent
from pokepod.adapters.contracts.items import BoardItemSource
from pokepod.application.plugins.hooks import EventDelivery
from pokepod.application.ports.notifications import NoticeQueries
from pokepod.adapters.plugins.discovery import installed_names, load_for_config
from pokepod.application.plugins.loader import LoadReport
from pokepod.application.plugins.registry import RegistrationError
from pokepod.adapters.persistence.sqlite.schema import connect, require_current, upgrade
from pokepod.adapters.config import home as install_home  # noqa: F401  (POKEPOD_HOME and the default paths; re-exported for the entrypoints)
from pokepod.adapters.workspace import reinstall as reinstall_disk  # noqa: F401  (what `pokepod reinstall` does on disk)
from pokepod.adapters.env import leftovers as started_apps  # noqa: F401  (the record of apps Pokepod started)
from pokepod.adapters import model as models
from pokepod.adapters.contracts.agents import NoAgentRunner, PluginAgentRunner
from pokepod.adapters.contracts.models import PluginModel
from pokepod.adapters.model.recording import record_call
from pokepod.domain.execution.usage import UsageRecord
from pokepod.adapters.browser.pokerun import PokeRunBrowser
from pokepod.adapters.runner.output_files import RunOutputFiles
from pokepod.adapters.runner.usage_logs import backfill
from pokepod.adapters.runner.prompts import FilePromptLibrary
from pokepod.adapters.runner.run_lock import FileRunLock
from pokepod import plugin_api as api
from pokepod.adapters.runner.shell import repo_file_names
from pokepod.adapters.workspace.onboarding import github_remote
from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession, WorktreeToolbox
from pokepod.adapters.tracker import integrations, jira_session
from pokepod.adapters.system import claude_cli
from pokepod.adapters.system.entry import running_entry
from pokepod.adapters.system.preflight import MacMachineChecks
from pokepod.adapters.system.resolve_runner import FixRunner, ReadOnlyProbe
from pokepod.adapters.workflow.engine import LangGraphEngine
from pokepod.adapters.workspace.onboarding import GitRepoFinder
from pokepod.adapters.system.telemetry import deactivate, fetch_token, post_json, register
from pokepod.adapters.workspace.git import GitWorkspace, ShellTestRunner, local_branches, main_checkout
from pokepod.application.delivery.repos import RoutedWorkspace, TicketRepos, of as repo_of_ticket
from pokepod.domain.delivery.branches import branch_for
from pokepod.domain.workspace import ticket_repo
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.events import EventBus
from pokepod.application.execution.prediction import Predictions
from pokepod.application.maintenance import Maintenance
from pokepod.application.polling import Poller, Scheduler
from pokepod.domain.board.stages import STAGES
from pokepod.application.execution.telemetry import send_pending
from pokepod.application.delivery.integration import IntegrationService
from pokepod.application.delivery.pickup import PickupService, RoleGateway
from pokepod.application.delivery.pipeline import PipelineService
from pokepod.application.delivery.publish import PublishService, PublishTarget
from pokepod.application.delivery.plan import PlanReview
from pokepod.application.delivery.review import ReviewDesk
from pokepod.adapters.runner.stop import stop_runs
from pokepod.application.execution.agent import AgentRunService
from pokepod.application.harness.cycle import BackgroundWork, HarnessCycle
from pokepod.application.harness.jira import JiraService
from pokepod.application.harness.passes import PassService
from pokepod.application.harness.run_ticket import RunTicketService
from pokepod.application.ports.delivery import PullRequests
from pokepod.application.ports.execution import AgentRunner, RunOutput
from pokepod.application.ports.forge import Forge
from pokepod.application.ports.harness import ActivityLog, TaskRunner, Tracker
from pokepod.application.ports.setup import AppEnvironment, BotAccounts, MachineChecks, RepoFinder
from pokepod.domain.shared import concurrency
from pokepod.domain.shared.concurrency import Limits
from pokepod.application.settings import RepoSettings, Settings
from pokepod.domain.board.errors import BoardError
from pokepod.domain.board.events import TicketMoved
from pokepod.domain.execution import command_policy, run_env
from pokepod.domain.execution import find_tests
from pokepod.domain.execution.model import CLAUDE_CODE_NOT_ENABLED, ProviderNotAllowed
from pokepod.application.tracker.handlers import on_ticket_moved
from pokepod.application.tracker.intake import Intake
from pokepod.application.tracker.outbox import OutboxService
from pokepod.application.tracker.supervisor import Supervisor, no_agents_wired
from pokepod.application.tracker.triggers import TriggerPipeline

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
GATEWAY_COMMAND = [sys.executable, "-m", "pokepod.entrypoints.gateway"]
UPDATE_CHECK_FRESH = 20 * 3600  # seconds: a look this recent is not repeated when the server restarts
CLAUDE_CODE = "claude-code"  # the plugin that provides the agent runner and the model of this name
JIRA = "jira"  # the plugin that provides the Jira item source
JIRA_NOT_ENABLED = ("Jira is not installed or not enabled; enable the rAlexander89/jira plugin in the config "
                    "to sync with Jira")


# Web requests run in worker threads, so two of them can be here at once. A change to the config file reads it and writes it
# back: one at a time, or one change is lost.
_CONFIG_LOCK = threading.RLock()
_UPDATE_LOCK = threading.Lock()  # two presses of "Update" start one update


def _one_at_a_time(lock):
    def wrap(fn):
        @functools.wraps(fn)
        def locked(*args, **kwargs):
            with lock:
                return fn(*args, **kwargs)
        return locked
    return wrap


class _NoRepoWorkspace:
    """The workspace when no repo is linked: every use says so, the way a missing repo always has."""

    def __getattr__(self, name: str):
        def refuse(*args, **kwargs):
            raise BoardError("no internal repo is linked; add one on the Links page")
        return refuse


def build_event_bus() -> EventBus:
    """The subscriptions: who reacts to which domain event."""
    bus = EventBus()
    bus.subscribe(TicketMoved, on_ticket_moved)  # a move on the board queues the matching move in Jira
    return bus


@dataclass
class Overrides:
    """Replacements for the adapters that reach outside the machine. Tests give fakes; production gives none."""
    agent_runner: AgentRunner | None = None  # runs an agent
    forge: Forge | None = None  # the forge a repo is hosted on, and every PR link's forge
    pull_requests: PullRequests | None = None  # reads a pull request's state
    tracker: Tracker | None = None  # Jira, through the user's session
    git_runner: Callable | None = None  # runs git and gh commands: (argv, cwd) -> CompletedProcess
    telemetry_post: Callable | None = None  # delivers a telemetry payload: (endpoint, payload, token, instance)
    telemetry_token: Callable | None = None  # asks the server for a token: (endpoint, instance) -> token
    telemetry_register: Callable | None = None  # asks the server for this copy's id: (endpoint) -> id
    telemetry_deactivate: Callable | None = None  # tells the server an id is ended: (endpoint, id)
    resolve_probe: Callable | None = None  # a read-only probe for the resolution flow: (argv) -> {code, out}
    resolve_runner: object | None = None  # runs an approved fix: .run(argv) / .start(argv) -> {code, out}
    resolve_checks: dict | None = None  # {check id: () -> [Failure]}: what a check finds now, in place of the real one
    resolve_investigator: object | None = None  # the investigator that reads more than the rules can
    update_source: object | None = None  # the list of releases: .fetch() -> GitHub's rows (raises SourceUnavailable)
    update_install: object | None = None  # the install an update would change: .detect() / .run(argv) / .changelog(root)
    update_spawn: Callable | None = None  # starts `pokepod update` for the page: (argv, env, log path) -> a process with .poll()


class NullLog:
    def log(self, message: str) -> None:
        pass


class ClaudeSessionTracker:
    """The Tracker port over the user's own Claude session, which holds the Jira connection."""

    def __init__(self, **session: object):
        self._kw = session

    def fetch_sync_payload(self) -> dict:
        return jira_session.fetch_sync_payload(**self._kw)

    def create_blocking_links(self, pairs):
        return jira_session.create_blocking_links(pairs, **self._kw)

    def move_tickets_to_sprint(self, keys, sprint_id):
        return jira_session.move_tickets_to_sprint(keys, sprint_id, **self._kw)

    def move_to_sprint(self, key, sprint_id):
        jira_session.move_to_sprint(key, sprint_id, **self._kw)

    def fetch_observations(self, keys):
        return jira_session.fetch_observations(keys, **self._kw)

    def execute_sends(self, sends):
        return jira_session.execute_sends(sends, **self._kw)


class RestFirstTracker:
    """The Tracker port over the tracker plugin's own API when it holds credentials, and over the agent connector
    (the fallback) when it does not. Each call decides again, so saving credentials takes effect at once."""

    def __init__(self, client, fallback: Tracker):
        self._client = client
        self._fallback = fallback

    def _rest(self):
        return self._client if self._client is not None and self._client.configured() else None

    def fetch_sync_payload(self) -> dict:
        c = self._rest()
        return c.sync_payload() if c else self._fallback.fetch_sync_payload()

    def create_blocking_links(self, pairs):
        c = self._rest()
        return c.link_blocks(pairs) if c else self._fallback.create_blocking_links(pairs)

    def move_tickets_to_sprint(self, keys, sprint_id):
        c = self._rest()
        return c.move_to_sprint(keys, sprint_id) if c else self._fallback.move_tickets_to_sprint(keys, sprint_id)

    def move_to_sprint(self, key, sprint_id):
        if key not in self.move_tickets_to_sprint([key], sprint_id):
            raise RuntimeError(f"Jira did not move {key} to the sprint")

    def fetch_observations(self, keys):
        c = self._rest()
        return c.observe_items(keys) if c else self._fallback.fetch_observations(keys)

    def execute_sends(self, sends):
        c = self._rest()
        return c.send_transitions(sends) if c else self._fallback.execute_sends(sends)


def plugin_namespaces(report: LoadReport) -> tuple:
    """The migration namespaces of the loaded plugins. Each one is confined to its own tables."""
    from pokepod.adapters.persistence.sqlite.migrations import Namespace, Step
    return tuple(Namespace(m.namespace, tuple(Step(v, n, f) for v, n, f in m.steps), plugin=True)
                 for m in report.registry.migrations)


class _DefinitionPrompts:
    """The domain's PromptLibrary over a plugin's AgentDefinitions. An agent that does not exist is a missing file,
    as it is for the prompts folder."""

    def __init__(self, definitions):
        self._definitions = definitions

    def role_prompt(self, role: str) -> str:
        try:
            return self._definitions.system_prompt(role)
        except api.ContractError as e:
            raise FileNotFoundError(f"no prompt for role {role!r}: {e.message}") from e

    def tool_grants(self, role: str) -> tuple[str, ...]:
        try:
            return tuple(self._definitions.tool_grants(role))
        except api.ContractError as e:
            raise FileNotFoundError(f"no prompt for role {role!r}: {e.message}") from e

    def models(self, role: str) -> tuple[str, tuple[str, ...]]:
        read = getattr(self._definitions, "models", None)
        if read is None:
            return "", ()
        try:
            default, allowed = read(role)
        except api.ContractError as e:
            raise FileNotFoundError(f"no prompt for role {role!r}: {e.message}") from e
        return str(default), tuple(allowed)

    def version(self, role: str) -> int | None:
        read = getattr(self._definitions, "version", None)
        if read is None:
            return None
        try:
            return int(read(role))
        except api.ContractError as e:
            raise FileNotFoundError(f"no prompt for role {role!r}: {e.message}") from e

    def skills(self, role: str) -> tuple[str, ...]:
        """The skills the agent lists. A definitions source with no skills gives none."""
        listed = getattr(self._definitions, "skills", None)
        if listed is None:
            return ()
        try:
            return tuple(listed(role))
        except api.ContractError as e:
            raise FileNotFoundError(f"no prompt for role {role!r}: {e.message}") from e


class NoSourceControl:
    """The forge a repo gets when it has no usable source control. Every call says why, and none is made."""

    name = ""

    def __init__(self, reason: str):
        self._reason = reason

    def __getattr__(self, method: str):
        def refuse(*args, **kwargs):
            raise BoardError(self._reason)
        return refuse


class NoItemSource:
    """The Jira item source when the Jira plugin is not enabled. Every call says why, and none is made."""

    def __init__(self, reason: str):
        self._reason = reason

    def __getattr__(self, method: str):
        def refuse(*args, **kwargs):
            raise BoardError(self._reason)
        return refuse


class Session:
    """One board connection and the use cases over it. Close it (or leave its `with` block) when done."""

    def __init__(self, container: "Container", conn: sqlite3.Connection):
        self._c = container
        self.conn = conn
        registry = container.plugins.registry
        self.tickets = TicketCommands(
            lambda: SqliteBoardUnitOfWork(conn), container.clock, container.events,
            guards=registry.transition_guards, publish_after_commit=EventDelivery(registry.subscribers).publish,
            on_flag=container.announce_flag)
        self.queries = SqliteBoardQueries(conn)
        self.pause = SqlitePauseState(conn)
        self.agent_runs = SqliteAgentRuns(conn)
        self.sync = SqliteBoardSync(conn)
        self.outbox = OutboxService(lambda: SqliteBoardUnitOfWork(conn), container.clock, container.events,
                                    on_flag=container.announce_flag)

    # --- what depends on the linked repo -----------------------------------------------------------


    def items(self, actor: str = "api") -> BoardItemSource:
        """The board as the ItemSource contract. Writes it makes go through the outbox, as the board's own do."""
        return BoardItemSource(SqliteTicketRepository(self.conn), self.queries, SqliteOutboxQueue(self.conn),
                               clock=self._c.clock, actor=actor, origin="user")
    def workspace(self, s: Settings) -> GitWorkspace:
        if not s.repos:
            return _NoRepoWorkspace()
        if len(s.repos) == 1:
            return self._repo_workspace(s, s.repos[0].name)
        return RoutedWorkspace(self.ticket_repos(s), lambda name: self._repo_workspace(s, name))

    def _repo_workspace(self, s: Settings, name: str) -> GitWorkspace:
        runner = self._c.overrides.git_runner
        path = s.repo_path(name)
        # the untracked files a person approved are the first repo's: they are never carried into another one
        carried = (lambda: dict(self._c.config().agents.worktree_files or {})) if name == s.repos[0].name else None
        return GitWorkspace(path, runs_dir=s.runs_dir, commit_style=self._c.commit_style(path), carried=carried,
                            **({"runner": runner} if runner else {}))

    def ticket_repos(self, s: Settings) -> TicketRepos:
        """Which linked repo each ticket is worked in, and why."""
        branches: dict[str, set[str]] = {}

        def has_branch(name: str, key: str) -> bool:
            if name not in branches:
                try:
                    branches[name] = local_branches(s.repo_path(name))
                except OSError:
                    branches[name] = set()
            return branch_for(key) in branches[name]

        return TicketRepos([(r.name, Path(os.path.expanduser(r.path)).name) for r in s.repos], dict(s.repo_labels),
                           detail=self.queries.ticket_detail, has_branch=has_branch)

    _workspace = workspace

    def forge(self, s: Settings, name: str | None = None) -> Forge:
        """The source control a linked repo uses, as the user chose it. There is no default: a repo with no choice,
        or a local repo, gets a forge whose calls say why they cannot be made."""
        if self._c.overrides.forge is not None:
            return self._c.overrides.forge
        link = s.link() if name is None else next(r for r in s.repos if r.name == name)
        if link is None or not link.forge:
            return NoSourceControl("this repo has no source control chosen yet; choose one when you link it")
        if link.forge == "local":
            return NoSourceControl("this repo is local only, with no hosted source control")
        runner = {"runner": self._c.overrides.git_runner} if self._c.overrides.git_runner else {}
        try:
            factory = self._c.plugins.registry.provider("SourceControl", link.forge)
        except RegistrationError:
            if link.forge in self._built_in_forges():
                return self._built_in_forges()[link.forge](link, runner)
            return NoSourceControl(f"source control {link.forge!r} is not installed; install its plugin or choose another")
        return factory(**runner)

    @staticmethod
    def _built_in_forges() -> dict:
        """Forges still in the core until their plugins are written. Only chosen by name, never by default."""
        return {"gitlab": lambda link, runner: forges.GitLab(host=link.host, **runner)}

    def prompt_library(self):
        """The role instructions. From the agents plugin's table when it is enabled; from the prompts folder until the
        workflow reads the table itself (see the plan's v0 notes)."""
        try:
            provider = self._c.plugins.registry.provider("AgentDefinitions")
        except RegistrationError:
            return FilePromptLibrary(PROMPTS_DIR)
        return _DefinitionPrompts(provider())

    def pipeline(self, s: Settings) -> PipelineService:
        return PipelineService(commands=self.tickets, queries=self.queries, pause=self.pause,
                               runs=self.agent_runs, workspace=self._workspace(s),
                               plan_for_ready_tickets=s.plan_for_ready_tickets, plan_approval=s.plan_approval,
                               intake=s.intake, qa_planner=s.qa_planner, work_review=s.work_review,
                               automation=s.automation)

    def forge_for_url(self, url: str) -> Forge:
        """A pull request link names its own forge."""
        if self._c.overrides.forge is not None:
            return self._c.overrides.forge
        host = urlparse(url).hostname or ""
        if host in ("", "github.com"):  # the link names GitHub: its plugin is the source control for it
            return self._named_forge("github", link=None)
        return forges.for_url(url, **({"runner": self._c.overrides.git_runner} if self._c.overrides.git_runner else {}))

    def _named_forge(self, name: str, link) -> Forge:
        runner = {"runner": self._c.overrides.git_runner} if self._c.overrides.git_runner else {}
        try:
            factory = self._c.plugins.registry.provider("SourceControl", name)
        except RegistrationError:
            built_in = self._built_in_forges()
            if name in built_in:
                return built_in[name](link, runner)
            return NoSourceControl(f"source control {name!r} is not installed; install its plugin or choose another")
        return factory(**runner)

    def agents(self, s: Settings) -> AgentRunService:
        return AgentRunService(
            commands=self.tickets, queries=self.queries, runs=self.agent_runs, workspace=self._workspace(s),
            runner=self._c.overrides.agent_runner or self._c.agent_runner(GATEWAY_COMMAND, self._c.claude_bin()),
            prompts=self.prompt_library(), runs_dir=s.runs_dir, clock=self._c.clock,
            usage=self._c.usage_log(), predictions=self.predictions(s))

    def fix_memory(self) -> FixMemory:
        """Fix memory over this session's connection. Records and vectors stay on this machine."""
        c = self._c
        cfg = c.config()
        return FixMemory(
            store=SqliteFixMemory(self.conn), embedder=memory_embedders.build(cfg.memory.embedder, cfg.memory.remote_endpoint),
            clock=c.clock, config=cfg.memory, history=self.tickets.history,
            runs=lambda key: [r.started_at for r in self.agent_runs.runs_for(key)], repo=cfg.repos[0].name if cfg.repos else "",
            setting_changes=lambda since: config_changes.since(c.config_path, since),
            last_changed=lambda: config_changes.last_changed(c.config_path),
            notes=SqliteAppNotes(self.conn), note_repo=os.path.expanduser(cfg.repos[0].path) if cfg.repos else "")

    @property
    def eval_store(self) -> SqliteEvals:
        return SqliteEvals(self.conn)

    @property
    def paired_store(self) -> SqlitePaired:
        return SqlitePaired(self.conn)

    def paired_lab(self, s: Settings, access: bool = False) -> PairedLab:
        """Paired runs: the harness and plain Claude Code on one task, in throwaway checkouts of the linked repo."""
        from pokepod.application.harness.inflight import RUNS
        c = self._c
        runner = c.overrides.agent_runner or c.agent_runner(GATEWAY_COMMAND, c.claude_bin())
        cfg = c.config()
        notes = SqliteAppNotes(self.conn)
        repo = cfg.repos[0].name if cfg.repos else ""

        def slot(role: str, key: str):
            run, why = RUNS.begin(role, key, _limits(c.config()), c.clock())
            return ((lambda: RUNS.end(run)), "") if run is not None else (None, why)

        def context(app: str) -> str:
            note = notes.get(repo, app) if app else None
            return "\n".join(f"{k}: {v}" for k, v in (note or {}).items() if isinstance(v, str) and v)[:4000]

        return PairedLab(store=self.paired_store, runner=runner,
                         trees=ScratchTrees(s.repo_path(), s.runs_dir / "paired" / "trees"),
                         role_prompt=self.prompt_library().role_prompt, tool_grants=lambda role: None,
                         test_runner=run_scratch_tests, runs_dir=s.runs_dir / "paired", db_path=str(s.runs_dir / "paired" / "scratch.sqlite"),
                         clock=c.clock, draw=random.random, slot=slot, sleep=time.sleep, context=context,
                         enabled=lambda: c.config().agents.paired_runs is True,
                         per_week=lambda: c.config().agents.paired_per_week, access=access)

    def paired_task(self, key: str) -> dict | None:
        """A ticket's task as a paired run takes it: its title, and its text as the person wrote it. None if there is no such ticket."""
        row = self.queries.ticket_detail(key)
        if row is None:
            return None
        t = row["ticket"]
        brief = "\n\n".join(x for x in (t.get("description"), t.get("acceptance")) if x) or t["summary"]
        return {"title": t["summary"], "brief": brief, "ref": key}

    def adopt_paired(self, s: Settings, pair_id: int, arm: str, key: str) -> dict:
        """Continue the normal flow from one arm's result, in the ticket's own checkout. The other arm is kept."""
        from pokepod.adapters.workspace.scratch import apply_patch
        workspace = self.workspace(s)
        return self.paired_lab(s).adopt(pair_id, arm, key, workspace.ensure_worktree, apply_patch)

    def eval_lab(self, s: Settings, access: bool = False) -> EvalLab:
        """Runs of dev on a person's own cases, in throwaway checkouts of the linked repo."""
        runner = self._c.overrides.agent_runner or self._c.agent_runner(GATEWAY_COMMAND, self._c.claude_bin())
        return EvalLab(store=self.eval_store, runner=runner, trees=ScratchTrees(s.repo_path(), s.runs_dir / "evals" / "trees"),
                       role_prompt=self.prompt_library().role_prompt, runs_dir=s.runs_dir,
                       db_path=str(s.runs_dir / "evals" / "scratch.sqlite"), clock=self._c.clock,
                       test_runner=run_scratch_tests, access=access)

    def outcomes_summary(self) -> dict | None:
        """What git showed of Dev's merged lines, as last checked (nothing is read from git here)."""
        store = SqliteOutcomes(self.conn)
        if not store.changes():
            return None
        return OutcomeTracker(store=store, keys=lambda: [], history=lambda k: [], reader=None, model_for=lambda k: "",
                              clock=self._c.clock).summary()

    def outcomes(self, s: Settings) -> OutcomeTracker:
        """Follows merged changes in the linked repo: sync, then check the windows that are due."""
        by_key: dict[str, str] = {}
        for r in self._c.usage_log().run_usage():
            if str(r.role) == "dev" and r.tokens is not None and r.tokens.model:
                by_key[r.key] = r.tokens.model
        return OutcomeTracker(
            store=SqliteOutcomes(self.conn), keys=lambda: self._default_repo_keys(s),
            history=self.tickets.history, reader=BlameReader(s.repo_path()), model_for=lambda key: by_key.get(key, ""),
            clock=self._c.clock)

    def _default_repo_keys(self, s: Settings) -> list[str]:
        """The tickets worked in the first repo: the one whose git history is followed."""
        keys = [r["key"] for r in self.queries.pipeline_rows()]
        if len(s.repos) < 2:
            return keys
        found = self.ticket_repos(s)
        return [k for k in keys if found.name(k) == found.default]

    def eval_preview(self) -> list[dict]:
        """What sharing the eval results and the paired runs made so far would send, exactly."""
        return eval_share.preview(self.eval_store, self.paired_store, self._c.pokepod_version())

    def paired_unshared(self) -> int:
        return eval_share.paired_count(self.paired_store, self._c.pokepod_version())

    def share_evals(self, s: Settings) -> int:
        """Send those results, once, with a one-time anonymous id. Returns how many runs went."""
        o = self._c.overrides
        self.share_report = {}
        return eval_share.share(store=self.eval_store, endpoint=s.telemetry_endpoint, now=self._c.clock,
                                post=o.telemetry_post or post_json, register=o.telemetry_register or register,
                                get_token=o.telemetry_token or fetch_token, deactivate=o.telemetry_deactivate or deactivate,
                                paired_store=self.paired_store, version=self._c.pokepod_version(), report=self.share_report)

    @property
    def prediction_store(self) -> SqlitePredictions:
        return SqlitePredictions(self.conn)

    def predictions(self, s: Settings) -> Predictions:
        """Token predictions: the model each run gets, and the grading."""
        return Predictions(store=self.prediction_store, commands=self.tickets, queries=self.queries,
                           prompts=self.prompt_library(), clock=self._c.clock, default_model=s.model,
                           enabled=s.usage_prediction, plan_approval=s.plan_approval, rotate=s.plan_model_rotation,
                           guardrails={"plan_approval": s.plan_approval, "pokerun_approval": s.pokerun_approval,
                                       "plan_for_ready_tickets": s.plan_for_ready_tickets,
                                       "plan_model_rotation": s.plan_model_rotation})

    def send_telemetry(self, s: Settings) -> int:
        return send_pending(store=self.prediction_store, consent=s.telemetry_consent,
                            consented_at=s.telemetry_consented_at, endpoint=s.telemetry_endpoint,
                            post=self._c.overrides.telemetry_post or post_json, now=self._c.clock,
                            get_token=self._c.overrides.telemetry_token or fetch_token,
                            register=self._c.overrides.telemetry_register or register,
                            deactivate=self._c.overrides.telemetry_deactivate or deactivate,
                            share=s.telemetry_share, shared_at=s.telemetry_shared_at,
                            work_for=lambda row: self._shared_work(row, s.work_review))

    def _shared_work(self, row: dict, reviewing: bool) -> dict | None:
        """The planned-against-done counts for a finished ticket; None while its work review is still expected (a day at
        most). A plan that was redone has none: the records on the ticket belong to the newer plan."""
        if row.get("outcome") == "replaced":
            return worklog.public({})
        found = worklog.latest(self.tickets.history(row["ticket_key"]))
        if (reviewing and row.get("outcome") == "merged" and (found.get(worklog.PLAN) or found.get(worklog.WORK))
                and not found.get(worklog.REVIEW) and self._c.clock() - (row.get("closed_at") or 0) < 86400):
            return None
        used: dict[str, tuple[int, int]] = {}
        for run in self._c.usage_log().run_usage():
            if run.key != row["ticket_key"]:
                continue
            name = "work_review" if str(run.role) == "retro" else str(run.role)
            runs, tokens = used.get(name, (0, 0))
            spent = run.tokens.new_input + run.tokens.output + run.tokens.cache_write if run.tokens else 0
            used[name] = (runs + 1, tokens + spent)
        return worklog.public(found, used)

    def passes(self, s: Settings, *, parallel: bool = True) -> PassService:
        @contextmanager
        def fresh() -> Iterator[PassService]:
            """A pass service on a board session of its own, for a run on another thread."""
            with self._c.session() as other:
                yield other.passes(s, parallel=False)

        return PassService(pipeline=self.pipeline(s), commands=self.tickets, agents=self.agents(s), settings=s,
                           repo_of=self.ticket_repos(s).name if len(s.repos) > 1 else None,
                           predictions=self.predictions(s),
                           log=self._c.log, runner_secret=self._c.runner_secret,
                           notices=getattr(self._c, "_notice_log", None), run_lock=FileRunLock(), clock=self._c.clock,
                           fresh=fresh if parallel else None)

    def run_ticket(self, s: Settings) -> RunTicketService:
        return RunTicketService(commands=self.tickets, pipeline=self.pipeline(s), pause=self.pause,
                                passes=self.passes(s))

    def integration(self, s: Settings) -> IntegrationService:
        protected = (str(self._c.db_path), str(self._c.config_path))
        workspace = self._workspace(s)
        own = (lambda key: s.repo_commands(workspace.repos.name(key))) if isinstance(workspace, RoutedWorkspace) \
            and s.repo_commands else (lambda key: None)
        return IntegrationService(commands=self.tickets, queries=self.queries, workspace=workspace, repo_commands=own,
                                  tests=ShellTestRunner(s.runs_dir, protected), notices=self._c._notice_log, install_cmd=s.install_cmd,
                                  build_cmd=s.build_cmd,
                                  approval=s.pokerun_approval, clock=self._c.clock, browser=self._pokerun_browser(s))

    def _pokerun_browser(self, s: Settings) -> PokeRunBrowser | None:
        if not s.app_cmd:
            return None
        # a port no agent run's slot uses (slots are 0 to the total less one)
        port = s.app_base_port + s.limits.total if s.app_base_port else 0
        return PokeRunBrowser(runs_dir=s.runs_dir, app_cmd=s.app_cmd, app_url=s.app_url, app_port=port,
                              threshold=s.browser_threshold, large=s.browser_large_change, clock=self._c.clock,
                              install_cmd=self._c.config().agents.install_cmd)

    def publish(self, s: Settings) -> PublishService:
        def target_of(link) -> PublishTarget:
            return PublishTarget(self.forge(s, link.name if link else None), link.remote if link else "",
                                 hosted=link is None or link.forge not in ("", "local"))

        return PublishService(commands=self.tickets, queries=self.queries, workspace=self._workspace(s),
                              target=target_of(s.link()), pull_requests=self.pull_requests,
                              targets={r.name: target_of(r) for r in s.repos} if len(s.repos) > 1 else None,
                              stop_runs=lambda key: stop_runs(s.runs_dir, key))

    def plan_review(self) -> PlanReview:
        """Approving or sending back the plan product and staff agreed on."""
        return PlanReview(commands=self.tickets, queries=self.queries, clock=self._c.clock)

    def review_desk(self) -> ReviewDesk:
        """Reads open pull requests and answers their reviewers. Each pull request names its own forge."""
        return ReviewDesk(commands=self.tickets, queries=self.queries, forge_for_url=self.forge_for_url,
                          auto_reply=lambda: self._c.settings().pr_replies == "auto",
                          base_branch=lambda key: repo_of_ticket(self.workspace(self._c.settings()), key).base_branch())

    @property
    def pull_requests(self) -> PullRequests:
        read = lambda url: self.forge_for_url(url).pr_status(url)  # noqa: E731
        return self._c.overrides.pull_requests or _PullRequests(_cached_status(read), read)

    def tracker(self, s: Settings) -> Tracker:
        if self._c.overrides.tracker is not None:
            return self._c.overrides.tracker
        connector = ClaudeSessionTracker(access=s.claude_code_access, workdir=s.runs_dir / "jira-session",
                                         model=s.model, claude_bin=self._c.claude_bin())
        return RestFirstTracker(self.tracker_client(), connector)

    def tracker_client(self):
        """The TrackerClient the tracker plugin provides (the tracker's own API), or None when it is not enabled."""
        try:
            return self._c.plugins.registry.provider("TrackerClient", JIRA)()
        except RegistrationError:
            return None

    def jira(self, s: Settings) -> JiraService:
        return JiraService(tracker=self.tracker(s), items=self.jira_items(s), queries=self.queries,
                           commands=self.tickets, outbox=self.outbox, log=self._c.log, clock=self._c.clock,
                           sprints=self.sprint_manager(), board_sync=self.sync, boards=self._c.linked_jira_boards)

    def sprint_manager(self):
        """The SprintManager the Jira plugin provides (reads, creates and closes sprints through Jira's REST API), or None
        when the plugin is not enabled."""
        try:
            return self._c.plugins.registry.provider("SprintManager", JIRA)()
        except RegistrationError:
            return None

    def jira_items(self, s: Settings):
        """The Jira item source the plugin provides, given what the core supplies. Without the plugin, or without
        the Claude Code runner it reads through, the source refuses with the reason."""
        registry = self._c.plugins.registry
        try:
            factory = registry.provider("ItemSource", JIRA)
        except RegistrationError:
            return NoItemSource(JIRA_NOT_ENABLED)
        try:
            runner_factory = registry.provider("AgentRunner", CLAUDE_CODE)
        except RegistrationError:
            return NoItemSource(f"the Jira sync reads through the {CLAUDE_CODE} plugin, which is not installed or "
                                "not enabled; enable it in the config")
        agent_runner = runner_factory(gateway_command=GATEWAY_COMMAND, claude_bin=self._c.claude_bin())
        return factory(agent_runner=agent_runner, tickets=SqliteTicketRepository(self.conn),
                       outbox=SqliteOutboxQueue(self.conn), sync=self.sync,
                       scratch_dir=str(s.runs_dir / "jira-items"), model=s.model,
                       actor="api", origin="user", clock=self._c.clock)

    def pickup(self) -> PickupService:
        return PickupService(commands=self.tickets, queries=self.queries,
                             dev=RoleGateway(self.tickets, self.queries, "dev"))

    def cycle(self, s: Settings, tasks: TaskRunner) -> HarnessCycle:
        return HarnessCycle(
            settings=s, pause=self.pause, queries=self.queries, passes=self.passes(s), jira=self.jira(s),
            integration=self.integration(s), publish=self.publish(s), tasks=tasks,
            work=self._c.background_work(s), log=self._c.log, reviews=self.review_desk(),
            predictions=self.predictions(s), send_telemetry=lambda: self._c.send_telemetry_in_background(s))


def _repo_for_plugins(r) -> dict:
    """A linked repo as a plugin sees it. If the person can push to it and open a pull request, a plugin can work with it:
    where the link does not say it is GitHub and as owner/name (the Links page and `pokepod link repo` save neither), both
    are read from the repo's own origin. A choice the person made, such as local only, stands."""
    remote, forge = r.remote, r.forge
    recorded = forge == "github" and re.fullmatch(r"[\w.-]+/[\w.-]+", remote)
    if forge in ("", "github") and not recorded and (found := github_remote(r.path)):
        remote, forge = found, "github"
    return {"name": r.name, "remote": remote, "forge": forge}


def _ago(now: float, then: float | None) -> str:
    if not then:
        return ""
    minutes = max(0, int((now - then) // 60))
    return "just now" if not minutes else f"{minutes} min ago" if minutes < 60 else f"{minutes // 60} h ago"


def _root_text(repo: str) -> Callable[[str], str]:
    """Reads a file at the repo's root, for finding its test command: "" when it cannot, and never more than 200 KB."""
    root = os.path.realpath(repo)

    def read(name: str) -> str:
        path = os.path.realpath(os.path.join(root, name))
        if not path.startswith(root + os.sep):
            return ""  # never a file outside the repo, by `..` or by a link
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return f.read(200_000)
        except OSError:
            return ""
    return read


def _test_command(c) -> str:
    """The command that runs the tests: the person's, or the one found in the repo agents work on (the first linked)."""
    if c.agents.test_cmd.strip() not in find_tests.UNSET:
        return c.agents.test_cmd
    return _found_test_command(c) or c.agents.test_cmd


def _found_test_command(c) -> str:
    if not c.repos:
        return ""
    repo = os.path.expanduser(c.repos[0].path)
    found = find_tests.find(repo_file_names(repo), _root_text(repo))
    # a typed install step ("none" too) means no .venv is made here, so the found command cannot count on one
    return "python3 -m pytest" if found == find_tests.VENV_TEST and c.agents.install_cmd.strip() else found


def _commands_of(c, name: str) -> dict | None:
    """The test, install and build commands of a linked repo other than the first: the person's, or found in that repo.
    None for the first repo, which uses the project commands."""
    link = next((r for r in c.repos[1:] if r.name == name), None)
    if link is None:
        return None
    own = c.repo_commands.get(name) or {}
    repo = os.path.expanduser(link.path)
    names, read = repo_file_names(repo), _root_text(repo)
    typed_install = str(own.get("install_cmd") or "").strip()
    install = "" if typed_install == find_tests.OFF else typed_install or find_tests.install(names, read)
    test = str(own.get("test_cmd") or "").strip()
    if not test:
        test = find_tests.find(names, read)
        test = "python3 -m pytest" if test == find_tests.VENV_TEST and typed_install else test
    return {"test_cmd": "" if test == find_tests.OFF else test, "install_cmd": install,
            "build_cmd": build_commands(own.get("build_cmd") or [])}


def _folder_names(repo: str) -> Callable[[str], list[str]]:
    """The names in a folder of the repo, for finding workspace apps: [] for anything outside the repo or unreadable."""
    root = os.path.realpath(repo)

    def names(folder: str) -> list[str]:
        path = os.path.realpath(os.path.join(root, folder))
        if path != root and not path.startswith(root + os.sep):
            return []
        try:
            return sorted(os.listdir(path))
        except OSError:
            return []
    return names


def _found(c, finder) -> str:
    """What `finder` reads from the repo agents work on (the first linked), or "" with none."""
    if not c.repos:
        return ""
    repo = os.path.expanduser(c.repos[0].path)
    return finder(repo_file_names(repo), _root_text(repo))


def _candidate_apps(c) -> list[dict]:
    """The apps found in the first linked repo, one for each workspace folder with a plain start command: guesses."""
    if not c.repos:
        return []
    repo = os.path.expanduser(c.repos[0].path)
    names, read, listdir = repo_file_names(repo), _root_text(repo), _folder_names(repo)
    return app_registry.candidates_by_app(app_candidates.candidates(names, read, listdir),
                                          app_registry.packages(names, read, listdir))


def _unset_apps(c) -> list[dict]:
    """The candidate apps when the repo holds several and nobody has set up the apps or typed one command or address: then
    one guessed command for the whole repo would test whatever app comes first. [] in every other case."""
    if app_registry.parse(c.agents.apps) or c.agents.app_cmd.strip() or c.agents.app_url.strip():
        return []
    found = _candidate_apps(c)
    return found if len(found) >= 2 else []


def _app_command(c) -> str:
    """The command that starts the app: the person's, or the repo's own. "none" turns it off, and with the address of
    an app they keep running there is nothing to start. In a repo with several apps and none set up there is no command:
    the first plain script is a guess, not the app a ticket needs."""
    typed = c.agents.app_cmd.strip()
    if typed:
        return "" if typed == find_tests.OFF else c.agents.app_cmd
    return "" if c.agents.app_url or _unset_apps(c) else _guessed_app(c)


def _account_variables(apps) -> dict[str, str]:
    """The variables the apps' settings name for their test accounts, with the values the person has set, so the gateway
    process can read them. Only those names; the values go to the gateway's environment and nowhere else."""
    names = {n for a in apps for n in (a.get("email_env"), a.get("password_env")) if n}
    return {n: os.environ[n] for n in sorted(names) if os.environ.get(n)}


def _apps(c) -> list[dict]:
    """The apps agents may start: the registry, or what one typed command and address (or the guess) always meant."""
    saved = app_registry.parse(c.agents.apps)
    if saved:
        return saved
    typed = c.agents.app_cmd.strip()
    if typed == find_tests.OFF:
        return app_registry.legacy(typed, "")
    command = _app_command(c)
    return [app_registry.app(app_registry.DEFAULT, command=command, url=c.agents.app_url)] if command or c.agents.app_url else []


def _best_for(raw: list[dict], root: str) -> dict | None:
    """The command to prefer for the app in `root`: what the docs name, else the first plain one."""
    mine = [x for x in raw if app_candidates.root_of(x) == root]
    return app_candidates.pick(mine) or (mine[0] if mine else None)


def _guessed_app(c) -> str:
    """The command Pokepod would start the app with when nobody typed one: the likeliest plain local web server found in
    the repo. Never a script that needs credentials or starts a whole stack: that is the person's to choose."""
    if not c.repos:
        return ""
    repo = os.path.expanduser(c.repos[0].path)
    found = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
    best = app_candidates.pick(found)
    return best["command"] if best else ""


def _install_command(c) -> str:
    typed = c.agents.install_cmd.strip()
    if typed:
        return "" if typed == find_tests.OFF else typed
    return _found(c, find_tests.install)


def _usd(given, before: float) -> float:
    """A spending cap a person typed: from 0 (no cap) to 10 dollars; anything unreadable keeps what was there."""
    try:
        return round(max(0.0, min(10.0, float(given))), 2)
    except (TypeError, ValueError):
        return before


def _limits(c) -> Limits:
    """How many runs may be in flight, from the config. A hand-edited number that cannot work is made usable here too."""
    total, per_role, _ = concurrency.vet(c.agents.max_concurrent_runs, c.agents.max_concurrent)
    marked = bool(c.repos) and all(r.name in set(c.agents.parallel_safe_repos) for r in c.repos)
    # no test command, no app to start and no allowed commands (run_command can run tests too): nothing to collide on
    nothing_shared = not (_test_command(c) or c.agents.build_cmd or _app_command(c) or c.agents.commands)
    return Limits(total=total, per_role=per_role, tests_safe=marked or nothing_shared)


class _ResolutionsOnDisk:
    """What was tried for each failure, in the database, one short connection for each call: the pages and the terminal share it."""

    def __init__(self, db_path: Path):
        self._path = Path(db_path)

    def _do(self, call):
        from pokepod.adapters.persistence.sqlite.resolutions import SqliteResolutions
        conn = sqlite3.connect(str(self._path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            return call(SqliteResolutions(conn))
        finally:
            conn.close()

    def get(self, rid: str):
        return self._do(lambda s: s.get(rid))

    def put(self, row: dict) -> None:
        self._do(lambda s: s.put(row))

    def rows(self) -> list[dict]:
        return self._do(lambda s: s.rows())


class _ResolveMemory:
    """The fix memory, for the fixes Pokepod ran on a person's press: kept on this machine, and nothing at all with memory off."""

    def __init__(self, container: "Container"):
        self._c = container

    def _do(self, call):
        from pokepod.adapters.persistence.sqlite.fix_memory import SqliteFixMemory
        cfg = self._c.config()
        conn = sqlite3.connect(str(self._c.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            memory = FixMemory(store=SqliteFixMemory(conn), embedder=memory_embedders.build(cfg.memory.embedder, cfg.memory.remote_endpoint),
                               clock=self._c.clock, config=cfg.memory, history=lambda key: [], runs=lambda key: [])
            return call(memory)
        finally:
            conn.close()

    def resolutions(self, check: str, text: str) -> list[dict]:
        return self._do(lambda m: m.resolutions(check, text))

    def record_resolution(self, record: dict) -> int:
        return self._do(lambda m: m.record_resolution(record))


class _NotesOnDisk:
    """The scout's notes over the fix memory's database, one short connection for each call: the scout runs on threads."""

    def __init__(self, db_path: Path):
        self._path = Path(db_path)

    def _do(self, call):
        from pokepod.adapters.persistence.sqlite.fix_memory import SqliteAppNotes
        conn = sqlite3.connect(str(self._path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            return call(SqliteAppNotes(conn))
        finally:
            conn.close()

    def get(self, repo: str, app: str):
        return self._do(lambda n: n.get(repo, app))

    def put(self, repo: str, app: str, note: dict) -> None:
        self._do(lambda n: n.put(repo, app, note))

    def all(self, repo: str) -> list[dict]:
        return self._do(lambda n: n.all(repo))

    def adopt(self, repo: str) -> int:
        return self._do(lambda n: n.adopt(repo))

    def delete(self, repo: str, app: str) -> bool:
        return self._do(lambda n: n.delete(repo, app))

    def clear(self) -> int:
        return self._do(lambda n: n.clear())


class _PullRequests:
    def __init__(self, status: Callable[[str], dict], status_now: Callable[[str], dict] | None = None):
        self.status = status  # may be up to a few seconds old: a page load does not call the forge every time
        self.status_now = status_now or status  # read from the forge now: used where a stale answer would cost work


def _cached_status(read: Callable[[str], dict], seconds: float = 30.0,
                   now: Callable[[], float] = time.time) -> Callable[[str], dict]:
    """A pull request's status, read from its forge at most once per `seconds`. A page load does not call the forge
    every time."""
    cache: dict[str, tuple[float, dict]] = {}

    def status(url: str) -> dict:
        hit = cache.get(url)
        if hit and now() - hit[0] < seconds:
            return hit[1]
        result = read(url)
        cache[url] = (now(), result)
        return result

    return status


def _score_fixes(session: "Session") -> None:
    """After a pass, score what fix memory has not settled. Never fails the pass."""
    try:
        session.fix_memory().rescore()
    except Exception:
        pass



def _dropped_text(dropped: list[str], long: bool = False) -> str:
    """What the agent-environment check found. A row named `gateway` means the gateway itself could not be started the way
    an agent run starts it, so nothing about the environment could be checked: say that, not 'gateway do not reach the gateway'."""
    if dropped == ["gateway"]:
        return ("the gateway did not start the way an agent run starts it, so what reaches it could not be checked "
                "(is this install complete? `pip install -e .` makes the gateway command available)." if long
                else "the gateway did not start the way an agent run starts it.")
    names = ", ".join(dropped)
    return f"{names} do not reach the gateway" + (" the way an agent run starts it." if long else ".")


class Container:
    def __init__(self, db_path: Path, config_path: Path, *, clock: Callable[[], float] = time.time,
                 log: ActivityLog | None = None, runner_secret: str | None = None,
                 claude_bin: Callable[[], str | None] | None = None, overrides: "Overrides | None" = None,
                 plugins: "LoadReport | None" = None):
        self.db_path = Path(db_path)
        self.prereq_probe = env_prereqs.Probe  # (repo, root) -> what answers the prerequisite checks; replaced in tests
        self._checks_seen: dict[tuple, tuple[float, list]] = {}
        self._scout_desk: ScoutDesk | None = None
        self._scout_run: Scout | None = None
        self._scout_run_repo = ""
        self._resolution: ResolutionService | None = None
        self.app_attempts: dict[str, list[dict]] = {}  # a ticket's app commands that did not start: {command, message}
        self._app_proven: set[tuple[str, str]] = set()  # app commands that answered when tried, and may now be saved
        self.config_path = Path(config_path)
        self.clock = clock
        self.log: ActivityLog = log or NullLog()
        self.runner_secret = os.environ.get("POKEPOD_RUNNER_SECRET", "") if runner_secret is None else runner_secret
        self.claude_bin = claude_bin or (lambda: shutil.which(claude_cli.CLAUDE_BIN))
        self.overrides = overrides or Overrides()
        if plugins is None:  # the plugins the config enables; none until the user enables some
            plugins = load_for_config(workspace_config.load(self.config_path))
        self.plugins: LoadReport = plugins
        from pokepod.adapters.persistence.sqlite.schema import open_plugin_store
        self.plugins.registry.store_factory = lambda identity: open_plugin_store(self.db_path, identity)
        from pokepod.adapters.persistence.sqlite.notifications import NotificationLog
        self._notice_log = NotificationLog(self.db_path, clock=self.clock)
        self.merge_check: dict = {}  # when pull requests were last read, and why not if it failed
        self._scheduler: Scheduler | None = None
        self.maintenance = Maintenance()  # held while the database is rebuilt: the loop and the pollers wait
        self.plugins.registry.notifier = self._notice_log.raise_notice  # the port, wired to its adapter here
        self.plugins.registry.command_reader = self.command_grants
        self.plugins.registry.repo_reader = lambda: [_repo_for_plugins(r) for r in self.config().repos]
        self.plugins.registry.pause_reader = self._work_paused
        self.plugins.registry.completer = self._plugin_completion
        self.plugins.registry.model_ready = lambda: self.config().model.claude_code_access and not self._work_paused()
        # refuses an out-of-date or newer database, including the enabled plugins' tables; never changes it
        require_current(self.db_path, plugin_namespaces(self.plugins))
        self.events = build_event_bus()
        self._telemetry_thread: threading.Thread | None = None
        self.deploy_cache: dict = {}  # shared by every request: the deploy graph is cached briefly

    def run_output(self) -> RunOutput:
        return RunOutputFiles(self.settings().runs_dir)

    @staticmethod
    def default_config_path() -> Path:
        return workspace_config.default_path()

    def config(self) -> workspace_config.Config:
        return workspace_config.load(self.config_path)

    def linked_jira_boards(self) -> list[str]:
        """The ids of the Jira boards the user linked. The sync reads sprints from these boards only; with none linked it
        reads every open sprint the user is in."""
        return [b.ref for b in self.config().boards if b.provider == "jira"]

    def vet_board(self, ref: str, label: str = "") -> tuple[str, str]:
        """(id, label) for a board the user is linking. Accepts the board's address as well as its id. When Jira is
        connected the board is read, so one the account cannot see is refused (ConfigError) and its name is kept as the
        label; when it is not connected the board is linked as given and checked later."""
        ref = board_id(ref)
        name = ""
        try:
            client = self.plugins.registry.provider("TrackerClient", JIRA)()
        except RegistrationError:
            client = None
        if client is not None and callable(getattr(client, "board", None)) and client.configured():
            try:
                name = client.board(ref).get("name", "")
            except api.ContractError as e:
                raise ConfigError(f"Jira board {ref} could not be read, so it was not linked: {e.message}") from e
        return ref, (label.strip() or name)

    def save_config(self, cfg: workspace_config.Config) -> None:
        workspace_config.save(cfg, self.config_path)

    def set_claude_code_access(self, enabled: bool) -> None:
        """Turn Claude Code access on or off in the config. The next run reads it, so no restart is needed. Raises
        `claude_access.NotAllowed` where the operator disallowed it."""
        self.claude_access().set(enabled)

    def announce_claude_access(self) -> bool:
        """After an upgrade: one notice, on an install in use whose Claude Code access is off while Claude Code is installed
        and signed in. It offers the button and changes nothing. Raised once."""
        if self._notice_log.has_raised("claude_access") or not self.claude_access().offer_to_existing():
            return False
        self._notice_log.raise_notice("warning", "claude_access",
                                      "Claude Code is installed and signed in, but Claude Code access is off, so agents cannot "
                                      "run. Nothing was turned on for you.",
                                      href="/setup/machine", link_text="Turn it on")
        return True

    @_one_at_a_time(_CONFIG_LOCK)
    def set_memory(self, *, enabled: bool, embedder: str, remote_endpoint: str, rescore_runs: str, stale_days: str,
                   max_records: str, redact: str, confirm_remote: bool) -> str:
        """Save the fix memory settings. Returns what to tell the person. A remote embedder sends the text of flags to the
        address typed, so it needs that address and a yes."""
        c = self.config()
        m = c.memory
        if embedder not in ("builtin", "remote"):
            raise ConfigError("embedder must be builtin or remote")
        endpoint = remote_endpoint.strip()
        if embedder == "remote":
            if not endpoint.startswith(("http://", "https://")):
                raise ConfigError("a remote embedder needs the address it sends to, starting with http:// or https://")
            if not confirm_remote and not (m.embedder == "remote" and m.remote_endpoint == endpoint):
                raise ConfigError("tick the box to confirm: a remote embedder sends the text of your flags to that address")
        try:
            runs, days, cap = int(rescore_runs), int(stale_days), int(max_records)
        except ValueError as e:
            raise ConfigError("runs, days and the record limit must be whole numbers") from e
        if not (1 <= runs <= 20 and 1 <= days <= 3650 and 100 <= cap <= 100000):
            raise ConfigError("runs must be 1 to 20, days 1 to 3650, and the limit 100 to 100000")
        patterns = [p.strip() for p in redact.splitlines() if p.strip()][:50]
        c.memory = dataclasses.replace(m, enabled=enabled, embedder=embedder, remote_endpoint=endpoint if embedder == "remote" else "",
                                       rescore_runs=runs, stale_days=days, max_records=cap, redact=patterns)
        self.save_config(c)
        return "Saved."

    def forget_setting_changes(self) -> None:
        """Delete the log of settings changes fix memory reads (it goes with the memory)."""
        config_changes.clear(self.config_path)

    def apply_fix(self, record_id: int) -> str:
        """Apply the setting a past fix changed, through the same call Settings makes. Only project commands and the app
        address can be applied this way: never a permission and never a secret."""
        with self.session() as s:
            record = s.fix_memory().record(record_id)
        if record is None:
            return "That record is gone."
        todo = record["apply"]
        if not todo:
            return "Nothing in that fix can be applied here. Do it by hand in Settings."
        self.set_project_commands(**{c["key"].removeprefix("agents."): c["new"] for c in todo})
        return "Applied: " + ", ".join(f"{c['key']} is now {c['new']!r}" for c in todo) + "."

    @_one_at_a_time(_CONFIG_LOCK)
    def set_project_commands(self, test_cmd: str | None = None, app_cmd: str | None = None, app_url: str | None = None,
                             install_cmd: str | None = None, build_cmd: str | list | None = None) -> None:
        """Save the test and app commands. The next run reads them, so no restart is needed."""
        c = self.config()
        c.set_project_commands(test_cmd, app_cmd, app_url, install_cmd, build_cmd)
        self.save_config(c)

    def app_choices(self) -> dict:
        """For choosing the app command: the candidates found in the repo agents work on (best first, each with why it
        ranks where it does), what is saved now, and whether browser checks are switched off."""
        c = self.config()
        saved = c.agents.app_cmd.strip()
        base = {"repo": "", "candidates": [], "saved": "" if saved == find_tests.OFF else saved, "url": c.agents.app_url,
                "off": saved == find_tests.OFF}
        if not c.repos:
            return base
        repo = os.path.expanduser(c.repos[0].path)
        found = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        return {**base, "repo": repo, "candidates": [{**x, "checks": self.checks_for(x, repo)} for x in found]}

    # --- the repo's apps (issue 94) ---------------------------------------------------------

    def apps_view(self) -> dict:
        """For the Apps page: the apps agents may start, apps found in the repo that are not registered yet, and whether
        the person should be asked to set them up."""
        c = self.config()
        have = _apps(c)
        view = {"apps": have, "registered": bool(app_registry.parse(c.agents.apps)), "found": [], "repo": "",
                "skipped": c.agents.apps_skipped, "needs_setup": self.apps_to_set_up(), "unset": bool(_unset_apps(c))}
        if c.repos:
            repo = os.path.expanduser(c.repos[0].path)
            names, read, listdir = repo_file_names(repo), _root_text(repo), _folder_names(repo)
            suggested = app_registry.candidates_by_app(app_candidates.candidates(names, read, listdir),
                                                       app_registry.packages(names, read, listdir))
            known = {(a["root"], a["command"]) for a in have}
            raw = app_candidates.candidates(names, read, listdir)
            by = {(app_candidates.root_of(x), x["command"]): x for x in raw}
            view["found"] = [self._with_run(a, by.get((a["root"], a["command"])), repo) for a in suggested
                             if (a["root"], a["command"]) not in known and a["name"] not in {x["name"] for x in have}]
            view["apps"] = [self._with_run(a, by.get((a["root"], a["command"])) or _best_for(raw, a["root"]), repo) for a in have]
            view["review"] = self.app_review()
            view["repo"] = repo
        return view

    def _with_run(self, a: dict, cand: dict | None, repo: str) -> dict:
        """An app with how the repo says to run it (`run`: the command, where that came from, the sentence) and each
        prerequisite with its state (`checks`)."""
        if not cand:
            return {**a, "run": None, "checks": [], "broken": None, "session": self.session_view(a["name"])}
        run = {"command": cand["command"], "source": (cand["docs"] or {}).get("source", ""),
               "sentence": (cand["docs"] or {}).get("sentence", "")}
        return {**a, "run": run if run["source"] else None, "broken": cand["docs_broken"],
                "checks": self.checks_for(cand, repo, a.get("profile_ok", "")), "session": self.session_view(a["name"])}

    def checks_for(self, cand: dict, repo: str, confirmed: str = "") -> list[dict]:
        """Each prerequisite of a candidate command with its state, from this machine: a live cloud login, Docker, the
        containers and variables the docs name. Remembered for half a minute so a page load does not call `aws` every time."""
        if not cand.get("prereqs"):
            return []
        key = (repo, cand["command"], confirmed)
        now = self.clock()
        seen = self._checks_seen.get(key)
        if seen and now - seen[0] < 30:
            return seen[1]
        rows = app_prereqs.evaluate(cand["prereqs"], self.prereq_probe(repo, app_candidates.root_of(cand)), cand["command"],
                                    confirmed)
        for r in rows:  # a row that is not met says which failure of the registry it is, so a page can offer its fix
            f = resolution_registry.from_prereq_row(cand.get("name", ""), r)
            if f:
                r["failure"] = {"check": f.check, "kind": f.kind, "text": f.text, "subject": f.subject}
        self._checks_seen[key] = (now, rows)
        return rows

    def prereq_rows(self, repo: str, root: str, command: str, profile_ok: str, prereqs: list) -> list[dict]:
        """The state of prerequisites that were listed earlier, checked now on this machine (for an agent's describe_app)."""
        c = self.config()
        main = os.path.expanduser(c.repos[0].path) if c.repos else repo  # untracked files such as .env.local live here
        return app_prereqs.evaluate(prereqs, self.prereq_probe(main, root), command, profile_ok)

    def app_run_facts(self) -> dict:
        """For agents: {folder: {command, from, sentence, broken, prereqs}} for each app's best command by the repo's own
        instructions. The prerequisites are the list to check, not their state: the gateway checks when it is asked."""
        c = self.config()
        if not c.repos:
            return {}
        repo = os.path.expanduser(c.repos[0].path)
        raw = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        out: dict[str, dict] = {}
        for x in raw:
            root = app_candidates.root_of(x)
            if root in out and not x["docs_broken"]:
                continue
            best = _best_for(raw, root)
            out[root] = {"command": best["command"] if best else "", "from": ((best or {}).get("docs") or {}).get("source", ""),
                         "sentence": ((best or {}).get("docs") or {}).get("sentence", ""),
                         "broken": [{"command": b["command"], "from": b["docs_broken"]["source"],
                                     "sentence": b["docs_broken"]["sentence"]} for b in raw
                                    if app_candidates.root_of(b) == root and b["docs_broken"]],
                         "prereqs": (best or {}).get("prereqs", [])}
        return out

    def app_review(self) -> list[dict]:
        """The saved apps whose command is not the one the repo's instructions name: [{app, old, new, why, source}]. Nothing
        is changed here."""
        c = self.config()
        if not c.repos:
            return []
        saved = [a for a in _apps(c) if a["command"] and not a["untestable"]]
        repo = os.path.expanduser(c.repos[0].path)
        raw = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        return app_review.review(saved, raw)

    def app_prereq_report(self) -> list[dict]:
        """For doctor: each saved app's prerequisites with their state, [{app, command, rows}]. Apps with none are left out."""
        c = self.config()
        if not c.repos:
            return []
        repo = os.path.expanduser(c.repos[0].path)
        raw = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        out = []
        for a in _apps(c):
            cand = next((x for x in raw if x["command"] == a["command"]), None)
            if cand and not a["untestable"] and cand["prereqs"]:
                out.append({"app": a["name"], "command": a["command"], "rows": self.checks_for(cand, repo, a.get("profile_ok", ""))})
        return out

    def announce_app_review(self) -> bool:
        """After an upgrade: one notice in Needs you when a saved command is not the one the docs name. Raised once."""
        found = self.app_review()
        if not found or self._notice_log.has_raised("app_review"):
            return False
        names = ", ".join(r["app"] for r in found)
        self._notice_log.raise_notice("warning", "app_review",
                                      f"Apps may be started the wrong way: {names}. The repo's own instructions name a "
                                      "different command than the one saved. Nothing is changed until you confirm.",
                                      href="/settings/apps#review", link_text="Review")
        return True

    # --- the environment scout (issue 107) --------------------------------------------------------

    def scout_desk(self) -> ScoutDesk:
        """The scout and what drives it, one for the process: a run for a repo at a time, with its progress and last results."""
        scout = self._scout()  # first: a newly linked repo replaces the scout, and the desk with it
        if self._scout_desk is None:
            self._scout_desk = ScoutDesk(
                scout=scout, apps=self.scout_apps, spawn=lambda work: self._spawn_scout(work), raise_notice=self._notice_log.raise_notice,
                has_raised=self._notice_log.has_raised, set_file=self._set_worktree_file,
                enabled=lambda: bool(self.config().repos), attach_on=lambda: bool(self.config().agents.scout_on_attach))
        return self._scout_desk

    def _spawn_scout(self, work) -> None:
        threading.Thread(target=work, name="scout", daemon=True).start()

    @_one_at_a_time(_CONFIG_LOCK)
    def _set_worktree_file(self, path: str, decision: str) -> None:
        c = self.config()
        c.agents = replace(c.agents, worktree_files={**dict(c.agents.worktree_files or {}), path: decision})
        self.save_config(c)

    def _main_repo(self) -> str:
        c = self.config()
        return os.path.expanduser(c.repos[0].path) if c.repos else ""

    def registry_files_to_decide(self) -> list[str]:
        """The untracked registry login files (`.npmrc`) nobody has decided about: what an install that gets a 401 asks to carry."""
        repo = self._main_repo()
        if not repo:
            return []
        decided = dict(self.config().agents.worktree_files or {})
        return [p for p in env_files.untracked(repo) if env_files.kind(p) == "registry" and p not in decided]

    def worktree_files_view(self) -> dict:
        """For the Apps page: each untracked file a ticket checkout lacks and may be given (env files, registry logins,
        certificates) with the setting NAMES in it, the person's decision, and the files that are never carried. No values."""
        repo = self._main_repo()
        if not repo:
            return {"files": [], "refused": []}
        decided = dict(self.config().agents.worktree_files or {})
        files = []
        for p in env_files.untracked(repo):
            held = env_files.names(repo, p)
            files.append({"path": p, "kind": env_files.kind(p), "holds": held[:60], "decision": decided.get(p, "ask"),
                          "words": credential_files.describe(p, held)})
        return {"files": files, "refused": env_files.refused(repo)}

    def decide_worktree_file(self, path: str, decision: str) -> bool:
        """The person's yes (link or copy) or no on carrying one untracked file. Only a file the main checkout has untracked and
        that is not refused; recorded in settings and in each app's note."""
        repo = self._main_repo()
        if decision not in ("link", "copy", "no") or not repo or path not in env_files.untracked(repo):
            return False
        self._set_worktree_file(path, decision)
        for a in self.scout_apps():
            try:
                self._scout().decide_file(a["name"], path, decision)
            except Exception:
                continue
        return True

    def scout_apps(self) -> list[dict]:
        """[{name, root}] the scout looks at: each saved app, else each app found in the repo, else the repo itself when it
        has something to start."""
        c = self.config()
        if not c.repos:
            return []
        saved = [a for a in app_registry.parse(c.agents.apps) if not a.get("untestable")]
        if saved:
            return [{"name": a["name"], "root": a["root"]} for a in saved]
        repo = os.path.expanduser(c.repos[0].path)
        raw = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        found = app_registry.candidates_by_app(raw, app_registry.packages(repo_file_names(repo), _root_text(repo), _folder_names(repo)))
        if found:
            return [{"name": a["name"], "root": a["root"]} for a in found]
        return [{"name": c.repos[0].name, "root": ""}] if raw else []

    def _scout(self) -> Scout:
        repo = self._scout_repo()
        if self._scout_run is not None and self._scout_run_repo != repo and not self._scout_run.busy:
            self._scout_run = self._scout_desk = None  # built for another repo, or before one was linked
        if self._scout_run is None:
            notes = _NotesOnDisk(self.db_path)
            if repo and Path(self.db_path).exists():
                try:
                    notes.adopt(repo)
                except sqlite3.OperationalError:
                    pass  # no notes table yet
            self._scout_run_repo = repo
            self._scout_run = Scout(
                notes=notes, env=self._scout_env(), repo=repo, clock=self.clock,
                attempts=lambda: scout_rules.attempts(self.config().agents.scout_attempts),
                carried=lambda: dict(self.config().agents.worktree_files or {}),
                profile_ok=lambda app: next((a.get("profile_ok", "") for a in _apps(self.config()) if a["name"] == app), ""),
                advise=self._scout_agent(), lease=self._scout_lease, slot=self._scout_slot)
        return self._scout_run

    def _scout_repo(self) -> str:
        c = self.config()
        return os.path.expanduser(c.repos[0].path) if c.repos else ""

    def _scout_env(self) -> MachineEnvironment:
        c = self.config()
        repo = self._scout_repo()
        read, listdir = _root_text(repo), _folder_names(repo)

        def candidates(root: str) -> list[dict]:
            raw = app_candidates.candidates(repo_file_names(repo), read, listdir)
            return [x for x in raw if app_candidates.root_of(x) == root.strip("/")] or ([] if root else raw)

        return MachineEnvironment(repo=repo, parent=Path(os.path.expanduser(c.agents.runs_dir)) / "scout" / "trees",
                                  candidates=candidates, probe=lambda r, root: self.prereq_probe(r, root), read=read,
                                  listdir=listdir, install_cmd=_install_command(c))

    def _scout_slot(self):
        """The scout is one of the agent runs in flight: it takes a place under the same limits, or says why there is none."""
        from pokepod.application.harness.inflight import RUNS
        run, why = RUNS.begin("scout", f"scout:{self._scout_repo()}", _limits(self.config()), self.clock())
        return ((lambda: RUNS.end(run)), "") if run is not None else (None, why)

    def _scout_lease(self):
        """The repo's scout slot across processes: a lock file in the runs folder. Returns what releases it, or None."""
        import fcntl
        folder = Path(os.path.expanduser(self.config().agents.runs_dir)) / "scout"
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(folder / "scout.lock", "w")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None

        def release() -> None:
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            finally:
                handle.close()
        return release

    def _scout_agent(self):
        c = self.config()

        def role_prompt(role: str) -> str:
            with self.session() as s:
                return s.prompt_library().role_prompt(role)

        def tools() -> tuple[str, ...]:
            with self.session() as s:
                return tuple(s.prompt_library().tool_grants(SCOUT_ROLE) or ())

        runner = self.overrides.agent_runner or self.agent_runner(GATEWAY_COMMAND, self.claude_bin())
        env = self._scout_env()
        return ScoutAgent(
            runner=runner, role_prompt=role_prompt, trees=env.tree, runs_dir=Path(os.path.expanduser(c.agents.runs_dir)),
            db_path=str(self.db_path), clock=self.clock, usage=self.usage_log(),
            model=lambda: self.config().agents.scout_model or self.config().agents.model,
            access=lambda: bool(self.config().model.claude_code_access),
            attempts=lambda: scout_rules.attempts(self.config().agents.scout_attempts),
            brief=lambda app: self._scout().brief(app), tools=tools,
            carried=lambda: dict(self.config().agents.worktree_files or {}),
            on=lambda: bool(self.config().agents.scout_agent), max_cost=lambda: float(self.config().agents.scout_max_usd or 0))

    @_one_at_a_time(_CONFIG_LOCK)
    def set_scout_settings(self, attempts, model: str, agent: bool, on_attach: bool = True, max_usd=None) -> None:
        c = self.config()
        c.agents = replace(c.agents, scout_attempts=scout_rules.attempts(attempts), scout_agent=bool(agent),
                           scout_model=model[:80] or c.agents.scout_model, scout_on_attach=bool(on_attach),
                           scout_max_usd=_usd(max_usd, c.agents.scout_max_usd))
        self.save_config(c)

    def scout_settings(self) -> dict:
        a = self.config().agents
        return {"attempts": scout_rules.attempts(a.scout_attempts), "model": a.scout_model, "agent": bool(a.scout_agent),
                "on_attach": bool(a.scout_on_attach), "max_usd": a.scout_max_usd}

    def runtime_view(self) -> dict:
        """For the Apps page: apps an earlier run left running, who holds the fixed ports and who waits, and the rule for
        what agents get of your environment."""
        from pokepod.adapters.env import leftovers
        from pokepod.adapters.runner import app_lock
        left = [{"pid": r.pid, "command": r.command, "key": r.key, "port": r.port} for r in leftovers.orphans()]
        return {"leftovers": left, "lock": app_lock.status(), "rule": run_env.RULE}

    def stop_leftovers(self) -> int:
        """Stop the apps an earlier, killed run left behind: only ones Pokepod started, checked again just before."""
        from pokepod.adapters.env import leftovers
        return len(leftovers.stop(leftovers.orphans()))

    def env_diagnostic(self) -> list[dict]:
        """Start the gateway as an agent run does and say which names of your environment reach it. Names only."""
        from pokepod.adapters.env import env_check
        return env_check.check(GATEWAY_COMMAND)

    def scout_view(self) -> list[dict]:
        """For the Apps page: each app with the scout's note and what it asks."""
        try:
            return self.scout_desk().view()
        except Exception:
            return []

    def scout_notice_pass(self) -> None:
        """On the first page load or CLI call after an upgrade: scout each saved app that has no note, and say when the
        repo's run instructions changed since a note was written. Quiet when there is nothing to do."""
        if not self.config().repos:
            return
        desk = self.scout_desk()
        desk.after_upgrade()
        desk.announce_stale()

    def scout_for_failure(self, app: str) -> bool:
        """An app did not start or render: run the scout for it in a process of its own, so the run outlives the agent run that
        saw the failure. The agent's flag does not wait for it."""
        if not self.config().repos or not self.config().agents.scout_attempts:
            return False
        try:
            subprocess.Popen([sys.executable, "-c", "import sys; from pokepod.entrypoints.cli import main; sys.exit(main())",
                              "--config", str(self.config_path), "scout", "run", app, "--trigger", "failed"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                             env={**os.environ, "POKEPOD_DB": str(self.db_path)})
            return True
        except OSError:
            return False

    # the scout agent's three tools (the gateway calls these; each is guarded by role there)

    def scout_facts(self, app: dict) -> dict:
        """The candidates, what the repo's own documents say about each, the untracked env files (variable NAMES only) and what
        the person decided about carrying them. Nothing here holds a value."""
        env, decisions = self._scout_env(), dict(self.config().agents.worktree_files or {})
        cands = env.candidates(app.get("root", ""))
        held = {p: env.names_in(p) for p in env.untracked()}
        out = []
        for i, c in enumerate(cands):
            rows = env.checks(c, "")
            out.append({"index": i, "command": c["command"], "source": c["source"],
                        "docs": (c.get("docs") or {}).get("sentence", ""), "docs_source": (c.get("docs") or {}).get("source", ""),
                        "does_not_work_alone": (c.get("docs_broken") or {}).get("sentence", ""),
                        "prerequisites": [{k: r[k] for k in ("label", "state", "fix") if k in r} for r in rows]})
        return {"app": app["name"], "candidates": out,
                "untracked_env_files": [{"path": p, "variables": names, "decision": decisions.get(p, "ask")}
                                        for p, names in held.items()],
                "note": self._scout().brief(app["name"], app.get("root", "")) or "(none yet)"}

    def scout_try(self, app: dict, index: int) -> dict:
        """Start one candidate in a scratch checkout holding only the approved files, and say what it printed that matters.
        A candidate with an unmet prerequisite is not started: the person fixes that."""
        env = self._scout_env()
        cands = env.candidates(app.get("root", ""))
        if not isinstance(index, int) or not 0 <= index < len(cands):
            raise ValueError(f"index must be 0 to {len(cands) - 1}: it names one of the candidates scout_facts lists")
        cand = cands[index]
        rows = env.checks(cand, next((a.get("profile_ok", "") for a in _apps(self.config()) if a["name"] == app["name"]), ""))
        blocked = [r for r in rows if r["state"] != app_prereqs.MET and r["kind"] in ("aws", "docker", "container") and not r.get("unknown")]
        if blocked:
            return {"started": False, "command": cand["command"], "person_fixes": app_prereqs.ask(blocked)}
        untracked = env.untracked()
        secrets = env.secrets(untracked)
        decisions = scout_rules.carry_decisions([], dict(self.config().agents.worktree_files or {}))
        with env.tree(decisions) as tree:
            res = env.start(cand["command"], tree)
        found = start_error.find((res.get("tail") or "") + "\n" + (res.get("message") or ""), secrets)
        said = {"started": True, "ok": bool(res.get("ok")), "command": cand["command"],
                "finding": found.as_dict() if found else None, "fix": start_error.fix_for(found) if found else ""}
        outcome = "runs" if res.get("ok") else (found.kind if found else "other")
        note = self._scout().note(app["name"])
        entry = {"command": cand["command"], "outcome": outcome, "line": found.line if found else ""}
        self._notes_put(app, scout_rules.merge(note, {"app": app["name"], "root": app.get("root", ""), "tried": [entry],
                                                      "written_at": int(self.clock())}, secrets))
        return said

    def scout_record(self, app: dict, fields: dict) -> dict:
        """Record what the agent learned. Only these fields, only names and paths: values are cleaned out, a variable must be a
        name, a file must be one the scout found untracked, a command is one of the candidates. A decision about carrying a file
        is the person's and cannot be set here."""
        env = self._scout_env()
        untracked = env.untracked()
        secrets = env.secrets(untracked)
        cands = env.candidates(app.get("root", ""))
        run: dict = {"app": app["name"], "root": app.get("root", ""), "written_at": int(self.clock()),
                     "commit": env.commit(), "signature": env.signature(app.get("root", ""))}
        pick = fields.get("candidate")
        if isinstance(pick, int) and 0 <= pick < len(cands):
            run["command"] = cands[pick]["command"]
            run["source"] = (cands[pick].get("docs") or {}).get("source") or cands[pick]["source"]
        if fields.get("outcome") in scout_rules.OUTCOMES:
            run["outcome"] = fields["outcome"]
        for key in ("where_feature", "sign_in"):
            if isinstance(fields.get(key), str):
                run[key] = fields[key][:300]
        run["prerequisites"] = [{"kind": str(p.get("kind", ""))[:20], "label": str(p.get("label", ""))[:200],
                                 "how": str(p.get("how", ""))[:200], "state": str(p.get("state", "unknown"))[:20]}
                                for p in (fields.get("prerequisites") or []) if isinstance(p, dict)][:12]
        run["variables"] = [{"name": v["name"], "file": v.get("file", "") if v.get("file", "") in untracked else ""}
                            for v in (fields.get("variables") or []) if isinstance(v, dict)
                            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(v.get("name", "")))][:40]
        run["known_errors"] = [{"kind": str(e.get("kind", "other"))[:30], "name": str(e.get("name", ""))[:80],
                                "line": str(e.get("line", ""))[:220], "fix": str(e.get("fix", ""))[:220], "at": int(self.clock())}
                               for e in (fields.get("known_errors") or []) if isinstance(e, dict)][:10]
        run["carry_files"] = [{"path": p, "holds": env.names_in(p)[:60], "decision": "ask"}
                              for p in (fields.get("needs_files") or []) if p in untracked][:10]
        run["asks"] = [str(a)[:300] for a in (fields.get("asks") or [])][:8]
        note = scout_rules.merge(self._scout().note(app["name"]), run, secrets)
        self._notes_put(app, note)
        return {"recorded": True, "summary": scout_rules.summary(note)}

    def _notes_put(self, app: dict, note: dict) -> None:
        _NotesOnDisk(self.db_path).put(self._scout_repo(), app["name"], note)

    def app_fixes(self, app: str) -> list[str]:
        """What the scout recorded for the person to do about this app (a login, a file, a variable), for a flag's ask."""
        try:
            return [a for a in (self._scout().note(app) or {}).get("asks", []) if a]
        except Exception:
            return []

    def app_note(self, app: str) -> str:
        """The scout's note for an app as text for an agent (names and paths only), marked stale when it is. "" with none."""
        try:
            return self._scout().brief(app, next((a["root"] for a in self.scout_apps() if a["name"] == app), ""))
        except Exception:
            return ""

    def try_other_ways(self, root: str, route: str = "", url: str = "") -> dict:
        """Start each candidate for the app in `root` in turn, best first, until one renders; say which worked and what the
        others lacked. "cannot be tested locally" is offered only when every one was looked at."""
        c = self.config()
        repo = os.path.expanduser(c.repos[0].path) if c.repos else "."
        raw = [x for x in app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
               if app_candidates.root_of(x) == root.strip("/")]
        return prove_app_candidates(raw, repo=repo, checks=lambda x: self.checks_for(x, repo), route=route, url=url,
                                    root=root.strip("/"), prepare=lambda checkout: app_build.ensure(checkout, self.builds_for(root, "")))

    def builds_for(self, root: str, command: str) -> list[dict]:
        """The builds an app needs before it starts (a workspace package it imports, built into `dist`): from the candidate
        for this command, else any candidate of the app in `root`."""
        c = self.config()
        if not c.repos:
            return []
        repo = os.path.expanduser(c.repos[0].path)
        raw = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        mine = next((x for x in raw if x["command"] == command.strip()), None) or next(
            (x for x in raw if app_candidates.root_of(x) == root.strip("/") and root.strip("/")), None)
        return [p for p in (mine or {}).get("prereqs", []) if p.get("kind") == "build"]

    def app_prepare(self, checkout, root: str, command: str) -> None:
        """Run the builds an app needs in this checkout before it starts. Raises an AppStartFailure when one fails."""
        app_build.ensure(checkout, self.builds_for(root, command))

    def app_alternatives(self, checkout, root: str, command: str) -> list[str]:
        """The other commands for this app that could be tried when the saved one starts but its pages do not render: the
        repo's other candidates for the same folder, best first, leaving out one whose prerequisite is not met (a login, a
        container): that is not started, and says what to fix elsewhere."""
        c = self.config()
        if not c.repos:
            return []
        repo = os.path.expanduser(c.repos[0].path)
        raw = app_candidates.candidates(repo_file_names(repo), _root_text(repo), _folder_names(repo))
        here = next((x for x in raw if x["command"] == command.strip()), None)
        folder = app_candidates.root_of(here) if here else root.strip("/")
        found = []
        for x in raw:
            if app_candidates.root_of(x) != folder or x["command"] == command.strip():
                continue
            try:
                if app_prereqs.unmet(self.checks_for(x, repo)):
                    continue
            except Exception:
                continue
            found.append(x["command"])
        return found

    @staticmethod
    def workspace_packages(path) -> dict:
        """The workspace packages of the checkout at `path` and what each depends on, for choosing an app by what changed."""
        repo = os.path.expanduser(str(path))
        return app_registry.packages(repo_file_names(repo), _root_text(repo), _folder_names(repo))

    def apps_to_set_up(self) -> bool:
        """True when the repo holds several plain apps and nobody has set up the apps or typed one command: the case where
        guessing one command for the whole repo picks the wrong app."""
        c = self.config()
        return not c.agents.apps_skipped and bool(_unset_apps(c))

    def apps_waiting(self) -> int:
        """How many tickets have an open flag that is waiting on the apps being set up."""
        if not self.apps_unset():
            return 0
        waiting = 0
        with self.session() as s:
            for row in s.queries.counts()["flagged"]:
                for q in s.tickets.open_questions(row["key"]):
                    if q.get("card") and flag_cause.APPS in flag_cause.causes(q["card"], apps_unset=True):
                        waiting += 1
                        break
        return waiting

    def announce_apps_setup(self) -> bool:
        """Tell the person once, in Needs you, that the repo's apps are not set up: for an install that already works and
        will not have saved any. Dismissing the notice does not set anything up, so the Settings checklist stays. Returns
        whether a notice was raised."""
        unset = self.apps_unset()
        if not unset or self._notice_log.has_raised("apps"):
            return False
        waiting = self.apps_waiting()
        said = (f"{len(unset)} apps found in this repo and none is set up, so QA does not open any of them: a guess could be "
                f"the wrong app." + (f" {waiting} ticket{'s' if waiting != 1 else ''} already wait{'s' if waiting == 1 else ''} on it."
                                     if waiting else ""))
        self._notice_log.raise_notice("warning", "apps", said, href="/settings/apps#set-up", link_text="Set up your apps")
        return True

    def app_candidates(self) -> list[dict]:
        """The apps found in the linked repo, for naming the one a flag is about."""
        return _candidate_apps(self.config())

    def apps_unset(self) -> list[dict]:
        """The candidate apps while the repo holds several and none is set up, whether or not the person said "not now":
        until then agents do not test a guess, and the Settings checklist says so."""
        return _unset_apps(self.config())

    @_one_at_a_time(_CONFIG_LOCK)
    def upsert_app(self, entry: dict, replacing: str = "") -> None:
        """Add or replace one app in the registry. The first save starts the registry from what runs today, so nothing that
        worked stops working."""
        checked = app_registry.app(**{k: entry.get(k, "" if k not in ("needs",) else ()) for k in
                                      ("name", "root", "command", "url", "needs", "email_env", "password_env", "route",
                                       "notes", "reason", "profile_ok", "timeout", "login")}, untestable=bool(entry.get("untestable")))
        c = self.config()
        before = next((a for a in _apps(c) if a["name"] in (checked["name"], replacing)), None)
        if before and before.get("command") == checked["command"]:  # the same command: what its start took is still true
            checked["boot_seconds"] = app_boot.seconds(before.get("boot_seconds", 0))
        current = [a for a in _apps(c) if a["name"] not in (checked["name"], replacing)]
        c.agents = replace(c.agents, apps=[*current, checked], apps_skipped=False)
        self.save_config(c)
        try:  # an app was attached: the scout looks at it, in the background
            self.scout_desk().start(checked["name"], "attach")
        except Exception:
            pass

    @_one_at_a_time(_CONFIG_LOCK)
    def remove_app(self, name: str) -> None:
        c = self.config()
        kept = [a for a in _apps(c) if a["name"] != name]
        c.agents = replace(c.agents, apps=kept)
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def skip_apps_setup(self) -> None:
        c = self.config()
        c.agents = replace(c.agents, apps_skipped=True)
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def add_app_note(self, app: str, text: str) -> None:
        """Save what a person said about running an app, so the next run starts with it. Short, and never a secret."""
        text = " ".join(str(text).split())[:400]
        if not text or app not in {a["name"] for a in _apps(self.config())}:
            return
        c = self.config()
        notes = {k: list(v) for k, v in dict(c.agents.app_notes).items()}
        if text not in notes.get(app, []):
            notes[app] = [*notes.get(app, []), text][-8:]
        c.agents = replace(c.agents, app_notes=notes)
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def remember_app_choice(self, package: str, app: str) -> None:
        """Keep the person's answer to "which app for changes in this package", so it is asked once."""
        if app not in {a["name"] for a in _apps(self.config())} or not package:
            return
        c = self.config()
        c.agents = replace(c.agents, app_answers={**dict(c.agents.app_answers), package: app})
        self.save_config(c)

    def _held_by_prerequisite(self, command: str, repo: str, profile_ok: str = "") -> dict | None:
        """A command whose cloud login or Docker is not in place, or whose AWS profile looks like production and has not been
        confirmed, is not started: the answer is what to fix. None when nothing holds it."""
        path = os.path.expanduser(repo)
        raw = app_candidates.candidates(repo_file_names(path), _root_text(path), _folder_names(path))
        cand = next((x for x in raw if x["command"] == command.strip()), None)
        if not cand:
            return None
        rows = self.checks_for(cand, path, profile_ok)
        hard = [r for r in rows if r["kind"] in ("aws", "docker") and r["state"] != app_prereqs.MET and not r.get("unknown")]
        if not hard:
            return None
        confirm = next((r for r in hard if r["state"] == app_prereqs.CONFIRM), None)
        return {"ok": False, "url": "", "command": command, "state": "prerequisite", "tail": "", "screenshot": "",
                "cause": "", "needs": "", "checks": rows, "confirm_profile": confirm.get("profile", "") if confirm else "",
                "message": "Not started yet. " + app_prereqs.ask(hard)}

    def prove_app(self, command: str, url: str = "", route: str = "", profile_ok: str = "") -> dict:
        """Start the command once, the way agents will, and say whether the app answered. A command that answered may then
        be saved with save_app; nothing is saved here."""
        c = self.config()
        repo = c.repos[0].path if c.repos else "."
        held = self._held_by_prerequisite(command, repo, profile_ok)
        if held:
            return held
        saved = next((a for a in _apps(c) if a["command"].strip() == command.strip()), None) or {}
        folder = saved.get("root", "")
        result = prove_app_command(command, repo=repo, url=url, route=route, saved=saved.get("timeout", 0),
                                   recorded=saved.get("boot_seconds", 0), root=folder,
                                   prepare=lambda checkout: app_build.ensure(checkout, self.builds_for(folder, command)))
        if result["ok"]:
            self._app_proven.add((command.strip(), url.strip()))
            if saved:
                self.record_boot(saved["name"], result.get("seconds", 0))
        return result

    # --- a browser session the person saved, for apps QA cannot sign in to by itself ---------------------------------------

    def session_file(self, name: str) -> str:
        """Where the saved browser session for this app lives (next to the board's database, outside the repo)."""
        try:
            return str(session_store.path_for(Path(self.db_path).parent, name))
        except ValueError:
            return ""

    def session_view(self, name: str) -> dict:
        path = self.session_file(name)
        return session_store.summary(session_store.load(Path(path)) if path else None)

    def forget_session(self, name: str) -> bool:
        path = self.session_file(name)
        return bool(path) and session_store.forget(Path(path))

    def signin_app(self, name: str, url: str = "", browse=None) -> dict:
        """The person signs in once, in a real browser, and Pokepod keeps the cookies for QA. Starts the app when no address
        is given and the app has none saved. Pokepod never sees the password or a code; the cookies are written to a file only
        the person can read and are never printed. Records in the app's note how QA signs in."""
        c = self.config()
        found = next((a for a in _apps(c) if a["name"] == name), None)
        if found is None:
            raise ValueError(f"no app named {name}: see `pokepod app find`")
        session = None
        address = url.strip() or found.get("url", "")
        try:
            if not address:
                if not found.get("command") or not c.repos:
                    raise ValueError("this app has no address and no start command: pass --url http://127.0.0.1:PORT")
                session = self.app_session(role="qa", worktree=Path(os.path.expanduser(c.repos[0].path)), app_cmd=found["command"],
                                           app_url=found.get("url", ""), app_port=0, install_cmd=c.agents.install_cmd, app_name=name)
                address = session.start_app()["url"]
            state = session_store.sign_in_once(address, browse)
        finally:
            if session is not None:
                session.stop_app()
        path = Path(self.session_file(name))
        count = session_store.save(path, state)
        if not (found.get("login") or {}).get("how"):  # the person made a session: that is how QA signs in from now on
            self._set_app_login(name, {"how": "session"})
        self._note_sign_in(found, app_login.words({"how": "session"}, name, False))
        return {"saved": count, "address": address}

    @_one_at_a_time(_CONFIG_LOCK)
    def _set_app_login(self, name: str, login: dict) -> None:
        c = self.config()
        apps = app_registry.parse(c.agents.apps)
        if not any(a["name"] == name for a in apps):
            return
        c.agents = replace(c.agents, apps=[app_registry.app(**{**a, "login": login}) if a["name"] == name else a for a in apps])
        self.save_config(c)

    def _note_sign_in(self, app: dict, text: str) -> None:
        try:
            mine = {"name": app["name"], "root": app.get("root", "")}
            self._notes_put(mine, scout_rules.merge(self._scout().note(app["name"]), {
                "app": app["name"], "root": app.get("root", ""), "sign_in": text, "written_at": int(self.clock())}, set()))
        except Exception:
            pass

    @_one_at_a_time(_CONFIG_LOCK)
    def record_boot(self, name: str, took) -> None:
        """How long this app's start took, so the next wait follows it. The first start is kept; a slower one replaces it."""
        try:
            c = self.config()
            apps = app_registry.parse(c.agents.apps)  # only apps the person saved: a guess is not written into the config
            mine = next((a for a in apps if a["name"] == name), None)
            if mine is None:
                return
            kept = app_boot.remembered(mine.get("boot_seconds", 0), took)
            if kept and kept != app_boot.seconds(mine.get("boot_seconds", 0)):
                c.agents = replace(c.agents, apps=[{**a, "boot_seconds": kept} if a["name"] == name else a for a in apps])
                self.save_config(c)
        except Exception:
            pass  # a start that worked is not undone because its time could not be written down

    def save_app(self, command: str, url: str = "") -> None:
        """Save an app command that answered when tried, and only one that did."""
        key = (command.strip(), url.strip())
        if key not in self._app_proven:
            raise ValueError("start the app once first: a command is saved only after the app answered")
        self._app_proven.discard(key)
        self.set_project_commands(app_cmd=key[0], app_url=key[1])

    def skip_browser_checks(self) -> None:
        """This repo has no app Pokepod can start: remember it as a choice, so QA does not flag UI tickets over it."""
        self.set_project_commands(app_cmd=find_tests.OFF, app_url="")

    def browser_checks_off(self) -> bool:
        return self.config().agents.app_cmd.strip() == find_tests.OFF

    # --- setup (issue 101) ------------------------------------------------------------------

    def source_control_options(self) -> list[str]:
        """Every source control a person can choose for a repo: the installed ones, the core's built-in ones still in use,
        then local git. Nothing is preselected."""
        installed = sorted(self.plugins.registry.providers.get("SourceControl", {}))
        return installed + [n for n in ("gitlab",) if n not in installed] + ["local"]

    # --- Claude Code access, and commands that run as written (issue 130) --------------------------

    def claude_probe(self) -> tuple[bool, bool]:
        """(installed, signed in): the cheap question behind Claude Code access. Tests replace this."""
        return self.machine_checks.claude_probe()

    def claude_access(self) -> ClaudeAccess:
        return ClaudeAccess(load=self.config, save=self.save_config, probe=lambda: self.claude_probe(), environ=lambda: os.environ)

    def pokepod_entry(self) -> commands_domain.Entry:
        """How this install is started, so a command shown to a person runs from any shell. Tests replace this."""
        if getattr(self, "_entry_held", None) is None:  # every page and fragment asks, and the answer does not change while running
            self._entry_held = running_entry()
        return self._entry_held

    def shown(self, text: str) -> str:
        """The text with every `pokepod ...` command spelled to run as written (domain/workspace/commands.py)."""
        return commands_domain.shown(text, self.pokepod_entry())

    def setup_service(self) -> SetupService:
        """The setup steps' states and checks. Saving a step still goes through the methods Settings uses."""
        return SetupService(load=self.config, save=self.save_config, facts=self._setup_facts,
                            tests={"machine": self._check_machine, "jira": self._check_boards, "repos": self._check_repos,
                                   "apps": self._check_apps})

    def _setup_facts(self, c) -> setup_steps.Facts:
        missing = tuple(r.name for r in c.repos if not os.path.isdir(os.path.expanduser(r.path)))
        found_test = bool(_found_test_command(c))
        needs = candidates = False
        problem = ""
        if c.repos and not missing:
            needs, candidates = bool(self.apps_unset()), bool(self.app_choices()["candidates"])
            if not needs:
                problem = self._app_problem()
        return setup_steps.Facts(missing_paths=missing, test_found=found_test, apps_to_set_up=needs, app_candidates=candidates,
                                 app_problem=problem)

    def _app_problem(self) -> str:
        """What stops a saved or found app from starting on this machine, by the prerequisite checks (remembered for half a
        minute), or "" when nothing does. A row that could not be checked is not a problem."""
        try:
            apps = self.apps_view()["apps"]
        except Exception:
            return ""
        missing = [f"{a['name']}: {r['label']} is not met" for a in apps for r in a.get("checks", [])
                   if r["state"] != app_prereqs.MET and not r.get("unknown") and r.get("kind") not in ("seed", "migrate", "build")]
        return "; ".join(missing[:3])

    def _check_machine(self) -> CheckResult:
        access = self.claude_access()
        access.apply_default()  # a new install that can run Claude Code turns it on, then the checks read the config
        c = self.config()
        checks = self.machine_checks.run_checks(claude_code_access=c.model.claude_code_access,
                                                access_disallowed=access.disallowed(c))
        failed = [ch for ch in checks if ch.failed]
        return CheckResult(not failed, "; ".join(f"{ch.name}: {getattr(ch, 'detail', '') or 'failed'}" for ch in failed),
                           tuple((ch.status, ch.name, ch.detail) for ch in checks))

    def _check_boards(self) -> CheckResult:
        boards = self.config().boards
        if not boards:
            return CheckResult(True, "no board linked yet")
        bad = []
        for b in boards:
            r = self.check_board(b, self.issue_reader())
            if not r.ok:
                bad.append(f"board {b.ref}: {r.detail}")
        return CheckResult(not bad, "; ".join(bad))

    # --- the setup page's folder picker: read only, inside the home folder ---

    def list_folders(self, path: str) -> dict:
        return repo_folders.listing(path)

    def find_repo_folders(self, query: str) -> dict:
        c = self.config()
        return repo_folders.search(query, linked=[r.path for r in c.repos], excluded=[c.agents.runs_dir])  # never its own worktrees

    def nearby_repos(self) -> list[dict]:
        """Other repos to offer on the repo step, with the source control their remote points at ("" when it does not say)."""
        c = self.config()
        options = self.source_control_options()
        out = []
        for r in repo_folders.nearby([r.path for r in c.repos], excluded=[c.agents.runs_dir]):
            forge = "github" if r["host"] == "github.com" else "gitlab" if "gitlab" in r["host"] else ""
            out.append({**r, "forge": forge if forge in options else ""})
        return out

    def check_folder(self, path: str) -> dict:
        return repo_folders.check(path)

    def _check_repos(self) -> CheckResult:
        bad, lines = [], []
        for r in self.config().repos:
            result = self.check_repo(r)
            if not result.ok:
                bad.append(f"{r.name}: {result.detail}")
            branch = integrations.branch_of(r.path) if result.ok else ""
            said = [result.detail, f"on branch {branch}" if branch else "", r.forge or "no source control chosen",
                    f"pushes to {r.remote}" if r.remote else ""]
            state = "ok" if result.ok else "fail"
            if result.ok and r.forge and r.forge != "local" and not r.remote and not integrations.origin_of(r.path):
                state, said = "warn", [*said, "no remote to push to, so a pull request would have nowhere to go"]
            lines.append((state, r.name, "; ".join(x for x in said if x)))
        return CheckResult(not bad, "; ".join(bad), tuple(lines))

    def _check_apps(self) -> CheckResult:
        shot = Path(tempfile.gettempdir()) / f"pokepod-setup-{os.getpid()}.png"  # one file, written over each time
        app = self.check_saved_app(shoot=lambda url, *_: screenshot_app(url, shot))
        if app is None:
            return CheckResult(True, "no app command is saved")
        line = ("ok" if app["ok"] else "fail", app.get("command") or "app", app["message"])
        return CheckResult(bool(app["ok"]), app["message"], (line,), app.get("screenshot", ""))

    def read_jira_now(self) -> dict:
        """Read the person's tickets once and say what came back, for the setup step that links the board (#155). Reading
        through the Claude connector is a model session. Returns {name, site, sprint, active, backlog, seconds} or {error}."""
        board = self.config().boards[-1] if self.config().boards else None
        out = {"name": "", "site": urlparse(os.environ.get("JIRA_BASE_URL", "")).netloc}
        if board is None:
            return {**out, "error": "no board is linked"}
        started = self.clock()
        try:
            reader = self.issue_reader()
            if reader.configured():
                named = reader.check_board(board)
                out["name"] = named.detail if named.ok else ""
            with self.session() as s:
                s.jira(self.settings()).sync()
            with self.session() as s:
                sprint, counts = s.queries.active_sprint(), s.queries.counts()
        except Exception as e:
            return {**out, "error": str(e)}
        return {**out, "sprint": sprint["name"] if sprint else "", "active": counts["active_tickets"],
                "backlog": counts["backlog_tickets"], "seconds": int(self.clock() - started)}

    def check_saved_app(self, shoot=lambda *_: "") -> dict | None:
        """Start the saved app command again, or None when none is saved (or checks are off). For `pokepod doctor`."""
        c = self.config()
        registered = [a for a in app_registry.parse(c.agents.apps) if a["command"] and not a["untestable"]]
        if registered and c.repos:  # each saved app has to start and render, and the first that does not is reported
            last = None
            for a in registered:
                last = prove_app_command(a["command"], repo=c.repos[0].path, url=a["url"], shoot=shoot, route=a["route"])
                if not last["ok"]:
                    return {**last, "message": f"{a['name']}: {last['message']}"}
            return last
        typed = c.agents.app_cmd.strip()
        if not typed or typed == find_tests.OFF or not c.repos:
            return None
        return prove_app_command(typed, repo=c.repos[0].path, url=c.agents.app_url, shoot=shoot)

    # --- failed steps and checks: investigate, diagnose, propose, run on a press (issue 129) ---------------------

    def resolution(self) -> ResolutionService:
        """The one place a failure is investigated and a fix is run, for the wizard, the Apps page, a flag card and `doctor --fix`."""
        if self._resolution is None:
            ov = self.overrides
            self._resolution = ResolutionService(
                store=_ResolutionsOnDisk(self.db_path), probe=ov.resolve_probe or ReadOnlyProbe(cwd=self._scout_repo, timeout=8.0),
                runner=ov.resolve_runner or FixRunner(cwd=self._scout_repo), recheck=self.recheck_failure, clock=self.clock,
                memory=_ResolveMemory(self), investigator=ov.resolve_investigator or self._investigator(),
                extra_facts=self._resolution_facts, apply_setting=self._apply_fix_setting)
        return self._resolution

    def _investigator(self):
        """The resolver agent, for when the rules have no fix left or the person suggests another way. Read-only tools only. It
        starts a model run, so it is built only when agents may run and the setting is on."""
        from pokepod.application.workspace.resolver_agent import ResolverAgent, ROLE as RESOLVER_ROLE

        def role_prompt(role: str) -> str:
            with self.session() as s:
                return s.prompt_library().role_prompt(role)

        def tools() -> tuple[str, ...]:
            with self.session() as s:
                return tuple(s.prompt_library().tool_grants(RESOLVER_ROLE) or ())

        def scratch():
            import contextlib
            import tempfile

            @contextlib.contextmanager
            def folder():
                with tempfile.TemporaryDirectory(prefix="pokepod-resolve-") as d:
                    yield d
            return folder()

        def read(path) -> str:
            try:
                return Path(path).read_text()
            except OSError:
                return ""

        c = self.config()
        return ResolverAgent(
            runner=self.overrides.agent_runner or self.agent_runner(GATEWAY_COMMAND, self.claude_bin()), role_prompt=role_prompt,
            scratch=scratch, runs_dir=Path(os.path.expanduser(c.agents.runs_dir)), db_path=str(self.db_path), clock=self.clock,
            usage=self.usage_log(), model=lambda: self.config().agents.scout_model or self.config().agents.model,
            access=lambda: bool(self.config().model.claude_code_access), tools=tools,
            on=lambda: bool(self.config().agents.resolver_agent), read_file=read)

    def resolve_facts(self, failure: dict) -> dict:
        """For the resolver agent: what is known about a failure, read-only."""
        return self.resolution().briefing(resolution_rules.Failure(
            str(failure.get("check", "")), str(failure.get("kind", "")), str(failure.get("text", "")), str(failure.get("subject", ""))))

    def resolve_probe_run(self, argv: tuple[str, ...]) -> dict:
        """For the resolver agent: one read-only command from the allow-list; anything else is refused before a process starts."""
        probe = self.overrides.resolve_probe or ReadOnlyProbe(cwd=self._scout_repo, timeout=8.0)
        return probe(tuple(argv))

    def _resolution_facts(self, failure) -> dict:
        facts: dict = {}
        if failure.check == "claude_code_access":  # a person who cannot write the config cannot turn it on: the operator must
            facts["locked"] = bool(os.environ.get("POKEPOD_OPERATOR_LOCKED")) or not os.access(self.config_path, os.W_OK)
        if failure.check == "commands":
            facts["found_test"] = _found_test_command(self.config()) or ""
        if failure.check == "summary":
            left = setup_steps.remaining(self.setup_service().statuses())
            facts["first_open"] = left[0].step.id if left else ""
        return facts

    def _apply_fix_setting(self, pairs) -> None:
        """The few saved settings a fix may change, each through the method Settings uses. Anything else is refused."""
        for key, value in pairs:
            c = self.config()
            if key == "agents.app_cmd":
                self.set_project_commands(app_cmd=value)
            elif key == "agents.test_cmd":
                self.set_project_commands(test_cmd=value)
            elif key == "agents.max_concurrent_runs":
                self.set_concurrency(int(value), c.agents.max_concurrent)
            elif key == "telemetry.consent":
                self.set_telemetry_consent(value == "yes")
            else:
                raise ValueError(f"no fix may change {key}")

    # where failures come from: what each check finds now, as failures of the registry

    def _machine_checks_now(self) -> list:
        c = self.config()
        return self.machine_checks.run_checks(claude_code_access=c.model.claude_code_access,
                                              access_disallowed=self.claude_access().disallowed(c))

    def machine_failures(self) -> list:
        checks = self._machine_checks_now()
        return [f for ch in checks if (f := resolution_registry.from_doctor_check(ch.name, ch.status, getattr(ch, "detail", "")))]

    def config_failures(self, step_id: str) -> list:
        """The failures the saved settings alone show, with nothing started and nothing slow: they can be read on every page."""
        c = self.config()
        F = resolution_rules.Failure
        if step_id == "commands":
            out = []
            for name, cmd in (("test", c.agents.test_cmd), ("install", c.agents.install_cmd)):
                word = (cmd or "").split()[:1]
                if word and word[0].startswith(".venv/"):
                    continue  # made in each checkout by the install step, so it is not looked for from here
                if word and cmd.strip() not in setup_steps.UNSET_TEST_COMMANDS and not shutil.which(word[0]):
                    out.append(F("commands", "command_missing", f"The {name} command starts with `{word[0]}`, which is not on this machine."))
            return out
        if step_id == "agent_commands":
            bad = []
            for role, entries in c.agents.commands.items():
                for e in entries:
                    try:
                        command_policy.parse_pattern(e["pattern"])
                    except (ValueError, KeyError) as e2:
                        bad.append(f"{role}: {e2}")
            return [F("agent_commands", "invalid_pattern", "; ".join(bad))] if bad else []
        if step_id == "automation":
            n = c.agents.max_concurrent_runs
            return [F("automation", "bad_concurrency", f"{n} runs at once is not usable: use a whole number from 1 to 32.")] if not 1 <= n <= 32 else []
        if step_id == "integrations":
            lost = [n for n in c.enabled_plugins() if n not in self.plugins.manifests]
            return [F("integrations", "plugin_failed", f"{', '.join(lost)} is turned on but did not load.")] if lost else []
        if step_id == "summary":
            left = setup_steps.remaining(self.setup_service().statuses())
            return [F("summary", "steps_left", f"{len(left)} step{'s' if len(left) != 1 else ''} not finished: " +
                      ", ".join(x.step.title for x in left))] if left and c.setup.finished else []
        return []

    def step_failures(self, step_id: str, result: dict | None = None) -> list:
        """What is wrong with a setup step, to show beside it: from the check just run, else from what the last check noted, plus
        what the saved settings show. Reads only, so any page may call it."""
        F, reg = resolution_rules.Failure, resolution_registry
        out: list = []
        c = self.config()
        if result is not None and not result.get("ok", True):
            if step_id == "machine":
                out = [f for st, name, detail in result.get("lines", []) if (f := reg.from_doctor_check(name, st, detail))]
            else:
                out = [reg.from_step_message(step_id, result.get("message", ""))]
        elif (note := c.setup.broken.get(step_id, "")):
            if step_id == "machine":
                names = "|".join(re.escape(n) for n in resolution_registry.DOCTOR_NAMES)  # a detail may hold "; " itself
                for part in re.split(rf"; (?=(?:{names}): )", note):
                    name, _, detail = part.partition(": ")
                    f = reg.from_doctor_check(name, "fail", detail)
                    if f:
                        out.append(f)
            else:
                out = [reg.from_step_message(step_id, note)]
        out += self.config_failures(step_id)
        if step_id == "apps" and c.repos and self.apps_unset():
            out.append(F("apps_unset", "none_saved", "This repo holds several apps and none is set up."))
        seen, unique = set(), []
        for f in out:
            if f.id not in seen:
                seen.add(f.id)
                unique.append(f)
        return unique

    def prereq_failures(self) -> list:
        out = []
        for entry in self.app_prereq_report():
            for row in entry["rows"]:
                f = resolution_registry.from_prereq_row(entry["app"], row)
                if f:
                    out.append(f)
        return out

    def flag_failure(self, card: dict):
        """The failure a Needs-you flag is about, when Pokepod raised it for a cause of its own (an app that will not start, an
        account, a command that is off). A decision an agent asks of the person is not a failure and has no resolution."""
        from pokepod.domain.board import flag_cause
        from pokepod.domain.execution.app_failure import SUMMARIES
        F, reg = resolution_rules.Failure, resolution_registry
        text = " ".join(str(card.get(k, "")) for k in ("summary", "detail"))
        app = card.get("app", "")
        if card.get("action") == "set_apps":
            return F("apps_unset", "none_saved", card.get("summary", ""))
        if card.get("action") == "set_app_login":
            return F("app_signin", "account_missing", card.get("summary", ""), app)
        if card.get("action") == "choose_app":
            return F("app_selection", "choose", card.get("summary", ""), app)
        if card.get("action") == "set_app":
            state = next((k for k, v in SUMMARIES.items() if v in text), "")
            return reg.from_start_text(text, app, state)
        found = flag_cause.causes(card)
        if flag_cause.COMMANDS in found:
            return F("agent_commands", "commands_off", card.get("summary", ""))
        if flag_cause.PREREQS in found:
            return reg.from_start_text(text, app, "broken")
        return None

    def recheck_failure(self, failure) -> list:
        """Run the check behind this failure again, and say what it finds now. Never changes anything."""
        ov = self.overrides.resolve_checks or {}
        if failure.check in ov:
            return list(ov[failure.check]())
        F, reg, c = resolution_rules.Failure, resolution_registry, failure.check
        if c in reg.DOCTOR_IDS or c == "machine":
            return [f for f in self.machine_failures() if c == "machine" or f.check == c]
        if c in ("jira", "repos"):
            r = self.setup_service().check(c)
            return [] if r is None or r.ok else [reg.from_step_message(c, r.message)]
        if c in ("app_start", "apps", "app_start_failure", "start_error", "app_signin"):
            app = self.check_saved_app()
            return [] if app is None or app["ok"] else [F(failure.check, failure.kind, app["message"], failure.subject)]
        if c in ("apps_unset", "app_selection"):
            return [F(c, failure.kind, "This repo holds several apps and none is set up.", failure.subject)] if self.apps_unset() else []
        if c == "apps_leftover":
            return [F(c, "running", "An app a killed run left is still running.")] if self.runtime_view()["leftovers"] else []
        if c == "agent_environment":
            dropped = [r["name"] for r in self.env_diagnostic() if r["state"] == "dropped"]
            return [F(c, "dropped", _dropped_text(dropped))] if dropped else []
        if c == "scout":
            bad = [r for r in self.scout_view() if r["note"] and (r["stale"] or r["note"]["outcome"] != "runs")]
            return [F(c, "stale" if r["stale"] else "failed", r["summary"], r["name"]) for r in bad]
        if c in reg.PREREQ_IDS:
            return [f for f in self.prereq_failures() if f.check == c and f.subject == failure.subject]
        return self.config_failures(c)

    def doctor_report(self) -> dict:
        """Everything `pokepod doctor` checks, once: the lines to print in order, how many failed beyond the machine checks, and
        each failure as the registry knows it. The terminal and the Health page both read this."""
        checks = self._machine_checks_now()
        F, reg = resolution_rules.Failure, resolution_registry
        failures = [f for ch in checks if (f := reg.from_doctor_check(ch.name, ch.status, getattr(ch, "detail", "")))]
        lines: list[str] = []
        extra = 0
        unset = self.apps_unset()
        if unset:  # a failing check, not a note: until an app is saved QA opens none of them
            lines += [f"FAILED apps: this repo holds {len(unset)} apps ({', '.join(a['name'] for a in unset)}) and none is set up, "
                      "so QA does not open any of them.",
                      "       Open Settings > Apps (/settings/apps#set-up) and save at least one, or run `pokepod app find`."]
            extra += 1
            failures.append(F("apps_unset", "none_saved", f"This repo holds {len(unset)} apps and none is set up."))
        app = self.check_saved_app()
        if app is not None:  # the saved app command still has to start, or QA cannot open the app
            lines.append(("ok     app start: " if app["ok"] else "FAILED app start: ") + app["message"])
            if not app["ok"]:
                lines.append("       Run `pokepod app find` to pick a command that works, or `pokepod app skip` to turn browser checks off.")
                extra += 1
                failures.append(F("app_start", "saved_command_fails", app["message"]))
        lacking = 0
        left = self.runtime_view()["leftovers"]
        if left:  # an app a killed run left holds its port; it is stopped before the next start, or now with `pokepod app leftovers`
            lacking += 1
            lines += [f"FAILED apps left running: {len(left)} app(s) Pokepod started are still running with no run behind them "
                      f"(pid {', '.join(str(r['pid']) for r in left)}).",
                      "       Run `pokepod app leftovers` to stop them. They are stopped before the next start anyway."]
            failures.append(F("apps_leftover", "running", f"{len(left)} app(s) left running."))
        dropped = [r["name"] for r in self.env_diagnostic() if r["state"] == "dropped"]
        if dropped:  # a tool an agent runs would not find these, and fails without saying why
            lacking += 1
            lines.append(f"FAILED agent environment: {_dropped_text(dropped, long=True)}")
            failures.append(F("agent_environment", "dropped", _dropped_text(dropped)))
        else:
            lines.append("ok     agent environment: PATH, HOME and the rest of the list reach the gateway (names only checked)")
        for entry in self.app_prereq_report():  # what each saved app takes, and whether it is there
            for r in entry["rows"]:
                if r["state"] == "met":
                    lines.append(f"ok     app {entry['app']}: {r['label']}")
                elif r["state"] == "note":  # a build Pokepod runs, or a seed or migration to know about: not a failure
                    lines.append(f"note   app {entry['app']}: {r['label']}")
                    if r["fix"]:
                        lines.append(f"       {r['fix']}")
                else:
                    lacking += 1
                    lines.append(f"FAILED app {entry['app']}: {r['label']}")
                    if r["fix"]:
                        lines.append(f"       {r['fix']}")
                    f = reg.from_prereq_row(entry["app"], r)
                    if f:
                        failures.append(f)
        for row in self.scout_view():  # what the scout wrote about each app, and whether it is out of date
            if row["note"] and row["note"]["written_at"]:
                tag = "ok    " if row["note"]["outcome"] == "runs" else "FAILED"
                lacking += tag == "FAILED"
                lines.append(f"{tag} scout {row['name']}: {row['summary']}" + (" (stale: the repo's run instructions changed; `pokepod scout run`)" if row["stale"] else ""))
                if tag == "FAILED":
                    failures.append(F("scout", "failed", row["summary"], row["name"]))
                elif row["stale"]:
                    failures.append(F("scout", "stale", row["summary"], row["name"]))
        return {"checks": checks, "lines": lines, "extra": extra + lacking, "failures": failures}

    def resolution_coverage(self) -> str:
        return resolution_registry.coverage_line()


    def project_commands(self) -> dict:
        """For Settings: the test command the person typed, the one found in the repo, and the one that runs."""
        c = self.config()
        a = c.agents
        typed = "" if a.test_cmd.strip() in find_tests.UNSET else a.test_cmd
        return {"test_cmd": typed, "found": _found_test_command(c), "runs": _test_command(c), "install_cmd": a.install_cmd,
                "build_cmd": "\n".join(build_commands(a.build_cmd)),
                "install_found": _found(c, find_tests.install),
                "app_found": "" if _unset_apps(c) else _guessed_app(c), "app_cmd": a.app_cmd, "app_url": a.app_url}

    @_one_at_a_time(_CONFIG_LOCK)
    def set_intake(self, enabled: bool) -> None:
        c = self.config()
        c.set_intake(enabled)
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def set_work_checks(self, qa_planner: bool, work_review: bool) -> None:
        c = self.config()
        c.set_work_checks(qa_planner, work_review)
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def set_paired_runs(self, enabled: bool, per_week: int | None = None) -> None:
        c = self.config()
        c.set_paired_runs(enabled, per_week)
        self.save_config(c)

    def create_paired(self, *, key: str = "", title: str = "", brief: str = "", start: str = "", test_cmd: str = "", nature: str = "other",
                      app: str = "", source: str = "") -> int:
        """Record a paired run, from a ticket on the board (by its key) or from typed task text, and start it in the background.
        Raises PairedError, saying why, when paired runs are off, the weekly cap is used, or the task is not usable."""
        from pokepod.domain.execution import paired
        s = self.settings()
        with self.session() as session:
            if key:
                task = session.paired_task(key)
                if task is None:
                    raise paired.PairedError(f"no ticket {key[:40]}")
                title, brief, source = task["title"], task["brief"], source or "ticket"
                if len(s.repos) > 1 and session.ticket_repos(s).name(key) != s.repos[0].name:
                    raise paired.PairedError(f"paired runs work in {s.repos[0].name}, the first linked repo, only; "
                                             f"{key} is worked in {session.ticket_repos(s).name(key)}")
                start = start or session.workspace(s).base_branch()
            pair_id = session.paired_lab(s).create(
                source=source or "typed", ref=key or "", title=title, brief=brief, start=start, nature=nature, app=app,
                test_cmd=test_cmd or _test_command(self.config()))
        self.start_paired(pair_id)
        return pair_id

    def paired_verdict(self, pair_id: int, choice: str, reason: str = "", scores: dict | None = None) -> dict:
        with self.session() as session:
            return session.paired_lab(self.settings()).give_verdict(pair_id, choice, reason, scores)

    def paired_adopt(self, pair_id: int, arm: str, key: str) -> dict:
        with self.session() as session:
            return session.adopt_paired(self.settings(), pair_id, arm, key)

    def start_paired(self, pair_id: int, parallel: bool = True) -> None:
        """Run a recorded paired run in the background, on a thread with its own session. Its progress is in the table."""
        s = self.settings()
        access = self.config().model.claude_code_access

        def work() -> None:
            try:
                with self.session() as session:
                    session.paired_lab(s, access).run(pair_id, model=s.model, parallel=parallel)
            except Exception as e:  # the run says why in its own record
                with self.session() as session:
                    session.paired_store.set_status(pair_id, "failed", note=str(e)[:300], now=int(self.clock()))

        threading.Thread(target=work, name=f"paired-{pair_id}", daemon=True).start()

    @_one_at_a_time(_CONFIG_LOCK)
    def set_token_prediction(self, enabled: bool, rotate_planning: bool | None = None) -> None:
        c = self.config()
        c.set_token_prediction(enabled, rotate_planning)
        self.save_config(c)

    def telemetry_unanswered(self) -> bool:
        asked = self.config().telemetry
        return not asked.consent or (asked.consent == "yes" and not asked.share)

    @_one_at_a_time(_CONFIG_LOCK)
    def set_telemetry_consent(self, yes: bool, public: bool = False) -> None:
        c = self.config()
        c.set_telemetry_consent(yes, int(self.clock()), public)
        self.save_config(c)  # the person's answer first: nothing after it may stop "off" from being off
        if not yes:
            try:
                with self.session() as s:
                    s.prediction_store.retire_instance()
            except Exception:
                pass  # silent, as all of sharing is; with sharing off the id is not used

    def install_facts(self) -> tuple[str, dict[str, str]]:
        """This install's version and its loaded plugins' versions, for a problem report. Nothing about the person."""
        from pokepod.adapters.config.lock import core_version
        return core_version(), {name: str(getattr(m, "version", "")) for name, m in self.plugins.manifests.items()}

    def share_evals(self) -> int:
        """Share the eval results not yet shared, because the person asked just now. Raises EvalError, saying why, if it fails."""
        s = self.settings()
        with self.session() as session:
            sent = session.share_evals(s)
            self.last_share_report = dict(getattr(session, "share_report", {}))  # e.g. the server has no address for paired runs yet
            return sent

    @_one_at_a_time(_CONFIG_LOCK)
    def set_pokerun_approval(self, enabled: bool) -> None:
        """Whether each PokeRun plan waits for a person. The next cycle reads it, so no restart is needed."""
        c = self.config()
        c.set_pokerun_approval(enabled)
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def set_automation(self, preset: str, steps: list | tuple = ()):
        """Save which steps the loop starts by itself. The next cycle reads it, so no restart is needed."""
        c = self.config()
        chosen = c.set_automation(preset, steps)
        self.save_config(c)
        return chosen

    @_one_at_a_time(_CONFIG_LOCK)
    def set_concurrency(self, total, per_role: dict | None = None, safe_repos: list | None = None,
                        base_port=None) -> list[str]:
        """Save how many agent runs may be in flight. The next pass reads it, so no restart is needed. Returns what was
        lowered or ignored, in words."""
        c = self.config()
        messages = c.set_concurrency(total, per_role, safe_repos, base_port)
        self.save_config(c)
        return messages
    # --- run_command: which commands a person allowed each role ------------------------------------------------------

    def command_grants(self) -> dict:
        """For each role that can have run_command: its allowed entries, [{pattern, network}]. Empty means off."""
        commands = self.config().agents.commands
        return {role: [dict(e) for e in commands.get(role, ())] for role in command_policy.ELIGIBLE_ROLES}

    def set_agent_commands(self, role: str, text: str) -> None:
        """Replace one role's allowed commands with the lines of `text`. Refuses (ConfigError) a role that may never have a
        shell and a line the policy would never run; nothing is saved then. The next run reads it."""
        self._set_commands(role, command_policy.entries_from_text(text))

    @_one_at_a_time(_CONFIG_LOCK)
    def _set_commands(self, role: str, entries: list[dict]) -> None:
        clean = []
        for e in entries:
            try:
                pattern = command_policy.validate_pattern(str(e.get("pattern", "")))
            except ValueError as err:
                raise ConfigError(f"{e.get('pattern')!r} was not added: {err}") from None
            clean.append({"pattern": pattern, "network": e.get("network") is True})
        c = self.config()
        c.set_commands(role, clean)
        self.save_config(c)

    def command_presets(self) -> list[dict]:
        """Ready-made entries for the first linked repo, from the files at its root."""
        repos = self.config().repos
        return command_policy.presets_for(repo_file_names(repos[0].path)) if repos else []

    def add_command_preset(self, role: str, preset_id: str) -> int:
        """Add a preset's entries to a role's, keeping the ones it has. Returns how many were new."""
        preset = next((p for p in self.command_presets() if p["id"] == preset_id), None)
        if preset is None:
            raise ConfigError(f"no preset {preset_id!r} fits this repo")
        have = list(self.config().agents.commands.get(role, ()))
        known = {e["pattern"] for e in have}
        new = [r for r in preset["rules"] if r["pattern"] not in known]
        self._set_commands(role, have + new)
        return len(new)

    def announce_flag(self, key: str, flag: str, actor: str, reason: str) -> None:
        """Tell the person a ticket needs them; take the alert away once it no longer does. A flag they set themselves
        is no news to them."""
        try:
            if not reason:
                self._notice_log.resolve_ticket_run("needs you", key)
                self._notice_log.resolve_ticket_run("PokeRun", key, kind="warning")  # it said the same as the flag
            elif actor != "user":
                labelled = reason.startswith(tuple(f"{label}: " for label in flag_card.LABELS.values()))
                said = f"{key} · {reason}" if labelled else f"{key} needs your input: {reason}"
                self._notice_log.raise_notice("error", "needs you", said.strip()[:300], ticket=key)
        except Exception:
            pass  # an alert never stops the work that raised it

    def check_merges(self, tier: str = "") -> list[tuple[str, str]]:
        """Read the tickets' pull requests and settle the merged and closed ones. `tier` is "dispatched" (pull requests
        pokepod opened and is waiting on), "others", or "" for both. Bookkeeping: no model is called, and it runs whether
        or not work is paused. What happened, and when it was last looked at, is kept for the pages."""
        s_ = self.settings()
        if not s_.repos:
            return []
        try:
            with self.session() as s:
                publish = s.publish(s_)
                listing, found = publish.listing(), []
                if tier in ("", "dispatched"):
                    found += publish.settle(("dispatched",), listing)
                    for key in s.review_desk().observe():  # new reviewer comments wake the PR agent
                        self.log.log(f"{key}: new review comments on its pull request")
                if tier in ("", "others"):
                    others = tuple(stage for stage in STAGES if stage not in ("dispatched", "done", "backlog"))
                    found += publish.settle(others, listing) + publish.discover(listing) + publish.settle_released()
        except (RuntimeError, OSError, ValueError) as e:
            self.merge_check = {"at": self.merge_check.get("at"), "error": str(e)[:200]}
            raise
        self.merge_check = {"at": self.clock(), "error": ""}
        for key, outcome in found:
            self.log.log({"merged": f"{key}: its pull request was merged: done",
                          "closed": f"{key}: its pull request was closed without merging: flagged for you",
                          "surprise": f"{key}: merged outside Pokepod: flagged for you",
                          "released": f"{key}: Jira shows it released: done",
                          "reopened": f"{key}: its pull request was reopened"}[outcome])
        return found

    # --- updates: what is newer, and the steps to get it. Nothing installs by itself. --------------------------------------------

    def updates(self) -> Updates:
        return Updates(source=self.overrides.update_source or GithubReleases(), install=self.overrides.update_install or SystemInstall(),
                       store=SqliteUpdateCheck(self.db_path), current=core_version, clock=self.clock,
                       backup=lambda: str(reinstall_disk.backup(db=self.db_path, config=self.config_path, clock=self.clock)),
                       raise_notice=self._notice_log.raise_notice)

    def check_for_update(self) -> str:
        """The daily look. Asks GitHub's public releases list (nothing about this machine is sent), says once in Needs you when
        a newer version is out, and installs nothing. A look made within the day is not repeated: a restart is not a new day."""
        svc = self.updates()
        seen = svc.last()
        if seen and not seen["error"] and self.clock() - seen["checked_at"] < UPDATE_CHECK_FRESH and seen["current"] == core_version():
            return f"checked recently: {seen['latest_tag'] or 'no release yet'}"
        mine = release_rules.parse(core_version())
        found = svc.check(pre=bool(mine and mine.is_pre))  # on an alpha you follow the alphas
        if found.error:
            raise RuntimeError(found.error)
        svc.announce(found)
        return f"{found.latest.version} is available" if found.newer and found.latest else "up to date" if found.latest else "no release yet"

    def update_found(self):
        """What the last look in this process found (a Check), or None. The page reads it; it makes no request."""
        return getattr(self, "_update_found", None)

    def look_for_update(self):
        """Ask now, from the page's button. The result is kept for the page, and remembered like the daily look."""
        mine = release_rules.parse(core_version())
        self._update_found = self.updates().check(pre=bool(mine and mine.is_pre))
        if not self._update_found.error:
            self.updates().announce(self._update_found)
        return self._update_found

    def update_run_state(self) -> dict:
        """{"running", "code", "log", "to"} of the update this process started, or {} when none."""
        run = getattr(self, "_update_run", None)
        if not run:
            return {}
        code = run["proc"].poll()
        try:
            text = Path(run["log"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        return {"running": code is None, "code": code, "to": run["to"], "log": text[-6000:]}

    @_one_at_a_time(_UPDATE_LOCK)
    def start_update(self, to: str) -> tuple[bool, str]:
        """Run `pokepod update --yes --to TAG` in a process of its own, after the person saw the steps and typed the word. Background
        work is stopped first and stays stopped (the code is about to change under this server): restart Pokepod afterwards."""
        from pokepod.application.maintenance import Busy
        prepared = self.updates().prepare(to=to, online=False)
        if not prepared.plan.ok or not prepared.plan.steps:
            return False, prepared.said or "; ".join(prepared.plan.refusals) or "There is nothing to update."
        if (self.update_run_state() or {}).get("running"):
            return False, "An update is already running."
        try:
            self.maintenance.freeze(wait=30.0)
        except Busy:
            return False, "Background work is still running. Try again in a minute."
        folder = Path(os.path.expanduser(self.config().agents.runs_dir)) / "updates"
        folder.mkdir(parents=True, exist_ok=True)
        log = folder / f"update-{int(self.clock())}.log"
        argv = [sys.executable, "-m", "pokepod", "--config", str(self.config_path), "update", "--to", prepared.plan.target, "--yes"]
        env = {**os.environ, "POKEPOD_DB": str(self.db_path), "POKEPOD_CONFIG": str(self.config_path)}
        if self.overrides.update_spawn is not None:
            proc = self.overrides.update_spawn(argv, env, str(log))
        else:
            with open(log, "wb") as out:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        self._update_run = {"proc": proc, "log": str(log), "to": prepared.plan.target}
        return True, f"Updating to {prepared.plan.target}. Restart Pokepod when it is done."

    def version_facts(self) -> dict:
        """The installed version, and the version the source says, so a checkout that moved without a reinstall shows."""
        from pokepod.adapters.config.lock import source_version
        installed, source = core_version(), source_version()
        return {"installed": installed, "source": source, "stale": bool(source) and installed != source and installed != "0+unknown"}

    def scheduler(self) -> Scheduler:
        """Everything checked in the background, built once: the core's checks and what plugins registered."""
        if self._scheduler is None:
            built = Scheduler(clock=self.clock, maintenance=self.maintenance)
            for poller in self._core_pollers():
                built.add(poller)
            for p in self.plugins.registry.pollers:
                built.add(Poller(priority=5, group="github" if "pr-review" in p["name"] else "", **p))
            self._scheduler = built
        return self._scheduler

    def _core_pollers(self) -> list[Poller]:
        def poller(name, label, run, minutes, priority, group="", on=True, unavailable=lambda: ""):
            def kept(field, otherwise):
                return (self.config().agents.polling.get(name) or {}).get(field, otherwise)

            @_one_at_a_time(_CONFIG_LOCK)
            def change(**what):
                c = self.config()
                c.set_poller(name, **what)
                self.save_config(c)

            return Poller(name=name, label=label, run=run, priority=priority, group=group, unavailable=unavailable,
                          minutes=lambda: kept("minutes", minutes() if callable(minutes) else minutes),
                          set_minutes=lambda value: change(minutes=value),
                          enabled=lambda: kept("on", on), set_enabled=lambda value: change(on=value))

        def merges(tier):
            def run() -> str:
                found = self.check_merges(tier)
                return f"{len(found)} ticket(s) settled" if found else "nothing new"
            return run

        def no_repo() -> str:
            return "" if self.config().repos else "no repo is linked"

        def no_token() -> str:
            with self.session() as s:
                client = s.tracker_client()
            if self.overrides.tracker is not None or (client is not None and client.configured()):
                return ""
            return "needs a Jira API token (Settings); without one, Jira is read through Claude when you press Sync"

        def jira_sync() -> str:
            with self.session() as s:
                s.jira(self.settings()).sync()
                released = s.publish(self.settings()).settle_released() if self.config().repos else []
            return f"synced, {len(released)} released" if released else "synced"

        def jira_send() -> str:
            with self.session() as s:
                waiting = len(s.outbox.pending())
                if waiting:
                    s.jira(self.settings()).send_queued()
            return f"sent {waiting} move(s)" if waiting else "nothing waiting"

        def outcomes_check() -> str:
            """Look at git for the windows (7, 30, 90 days) that are due on Dev's merged changes: read-only and local."""
            with self.session() as s:
                made = s.outcomes(self.settings()).check()
            return f"{made} check(s) made" if made else "nothing due"

        return [
            poller("pr-dispatched", "Dispatched pull requests", merges("dispatched"),
                   lambda: self.config().agents.github_check_minutes, 0, group="github", unavailable=no_repo),
            poller("pr-others", "Other tickets' pull requests", merges("others"), 5, 1, group="github", unavailable=no_repo),
            # writing to the team's Jira on a timer is the person's call: off until they turn it on
            poller("jira-outbox", "Send queued moves to Jira", jira_send, 5, 2, on=False, unavailable=no_token),
            poller("jira-sync", "Refresh from Jira", jira_sync, 30, 3, unavailable=no_token),
            # reads only this machine's git, and only the windows that have come due: once a day is plenty, and it can be turned off
            poller("outcomes", "Follow Dev's merged lines in git", outcomes_check, 1440, 6, unavailable=no_repo),
            # one request a day to GitHub's public releases list: nothing is sent about you, nothing is installed; turn it off here
            poller("updates", "Look for a newer Pokepod", self.check_for_update, 1440, 7),
        ]

    @_one_at_a_time(_CONFIG_LOCK)
    def set_repo_labels(self, text: str) -> None:
        """`label = repo` lines. Raises ConfigError, saving nothing, when a line cannot be used."""
        c = self.config()
        try:
            c.set_repo_labels(ticket_repo.parse_label_map(text, [r.name for r in c.repos]))
        except ValueError as e:
            raise ConfigError(str(e)) from None
        self.save_config(c)

    @_one_at_a_time(_CONFIG_LOCK)
    def set_repo_commands(self, name: str, test_cmd: str = "", install_cmd: str = "", build_cmd: str = "") -> None:
        c = self.config()
        c.set_repo_commands(name, test_cmd, install_cmd, build_cmd)
        self.save_config(c)

    def repo_settings_view(self) -> dict:
        """For the page: the label mapping as typed, and each repo after the first with what it runs."""
        c = self.config()
        rows = []
        for r in c.repos[1:]:
            rows.append({"name": r.name, "typed": c.repo_commands.get(r.name) or {}, "runs": _commands_of(c, r.name)})
        return {"names": [r.name for r in c.repos], "labels": "\n".join(f"{k} = {v}" for k, v in c.repo_labels.items()),
                "others": rows}

    def choose_ticket_repo(self, key: str, name: str) -> str:
        """The person's pick of a repo for one ticket ("" takes it back). Refused once work has started, saying why."""
        s = self.settings()
        with self.session() as session:
            found = session.ticket_repos(s).choice(key)
            if session.queries.ticket_detail(key) is None:
                raise ConfigError(f"no ticket {key}")
            if name and name not in [r.name for r in s.repos]:
                raise ConfigError(f"no linked repo is called {name!r}")
            if found.how == "started":
                raise ConfigError(f"work on {key} has started in {found.name}, so it stays there")
            session.tickets.record_note(key, "user", ticket_repo.CHOSEN, name)
            return session.ticket_repos(s).choice(key).name

    def ticket_repo_view(self, key: str) -> dict | None:
        """{name, reason, locked, missing, names} for a ticket, or None with fewer than two repos linked."""
        s = self.settings()
        if len(s.repos) < 2:
            return None
        with self.session() as session:
            found = session.ticket_repos(s).choice(key)
        return {"name": found.name, "reason": found.reason, "locked": found.locked, "missing": found.missing,
                "chosen": found.how == "chosen", "names": [r.name for r in s.repos]}

    def checkout_commands(self, worktree) -> tuple[str, tuple[str, ...]]:
        """(install, build) for a ticket checkout: the project's, or its own repo's when it is not the first one."""
        c = self.config()
        if len(c.repos) > 1 and worktree is not None:
            owner = main_checkout(worktree)
            for r in c.repos[1:]:
                if owner == Path(os.path.expanduser(r.path)).resolve():
                    own = _commands_of(c, r.name)
                    return own["install_cmd"], tuple(own["build_cmd"])
        return c.agents.install_cmd, tuple(build_commands(c.agents.build_cmd))

    @_one_at_a_time(_CONFIG_LOCK)
    def set_stale_after(self, hours: int) -> None:
        c = self.config()
        c.set_stale_after(hours)
        self.save_config(c)

    def refresh_stale_jira(self) -> bool:
        """Someone is looking at old Jira data: read it again, if that needs no model."""
        return self.freshness()["jira_stale"] and self.scheduler().run_now("jira-sync")

    def freshness(self) -> dict:
        """How old the Jira and GitHub data on the pages is, in words, and whether that is too old."""
        c, now = self.config(), self.clock()
        with self.session() as s:
            last = s.queries.last_sync()
        synced = (last or {}).get("finished_at") or (last or {}).get("started_at")
        limit = max(1, c.agents.stale_after_hours) * 3600
        return {"jira": _ago(now, synced), "jira_stale": bool(synced) and now - synced > limit,
                "github": _ago(now, self.merge_check.get("at")), "github_error": self.merge_check.get("error", "")}

    def settings(self) -> Settings:
        c = self.config()
        return Settings(
            repos=tuple(RepoSettings(r.name, r.path, r.remote, r.forge, r.host) for r in c.repos),
            repo_labels=tuple(sorted(c.repo_labels.items())), repo_commands=lambda name: _commands_of(self.config(), name),
            runs_dir=Path(os.path.expanduser(c.agents.runs_dir)).resolve(), test_cmd=_test_command(c), install_cmd=_install_command(c), build_cmd=tuple(build_commands(c.agents.build_cmd)),
            app_cmd=_app_command(c), app_url=c.agents.app_url, regression_url=c.agents.regression_url,
            apps=tuple(_apps(c)), apps_unset=tuple(_unset_apps(c)), app_candidates=tuple(_candidate_apps(c)),
            app_answers=tuple(sorted(dict(c.agents.app_answers).items())),
            app_notes=tuple((k, tuple(map(str, v))) for k, v in sorted(dict(c.agents.app_notes).items())),
            app_accounts=lambda apps=tuple(_apps(c)): _account_variables(apps),
            app_run=lambda: self.app_run_facts(),
            model=c.agents.model, claude_code_access=c.model.claude_code_access, automation=automation.from_config(c.agents.auto_run, c.agents.automation),
            plan_approval=c.agents.plan_approval, plan_for_ready_tickets=c.agents.plan_for_ready_tickets,
            intake=c.agents.intake is True,
            qa_planner=c.agents.qa_planner is True,
            work_review=c.agents.work_review is True,
            pr_replies="auto" if c.agents.pr_replies == "auto" else "ask",
            pokerun_approval=c.agents.pokerun_approval is True,
            usage_prediction=c.agents.usage_prediction is True, paired_runs=c.agents.paired_runs is True,
            paired_per_week=c.agents.paired_per_week if isinstance(c.agents.paired_per_week, int) else 3, plan_model_rotation=c.agents.plan_model_rotation is True, telemetry_consent=c.telemetry.consent,
            telemetry_consented_at=c.telemetry.consented_at, telemetry_endpoint=c.telemetry.endpoint,
            telemetry_share=c.telemetry.share, telemetry_shared_at=c.telemetry.shared_at,
            bot_domain=c.bots.domain if c.bots.enabled else "", bot_credentials=c.bots.credentials_file,
            limits=_limits(c), app_base_port=c.agents.app_base_port,
            commands=dict(c.agents.commands), command_timeout=max(int(c.agents.command_timeout), 1),
            frontend_globs=tuple(str(g) for g in c.agents.frontend_globs),
            browser_threshold=float(c.agents.browser_threshold), browser_large_change=float(c.agents.browser_large_change))

    # --- what is not tied to one board connection ----------------------------------------------------

    @property
    def bots(self) -> BotAccounts:
        return FileBotAccounts()

    @property
    def local_app(self) -> AppEnvironment:
        return LocalAppEnvironment()

    @property
    def machine_checks(self) -> MachineChecks:
        return MacMachineChecks()

    @property
    def repo_finder(self) -> RepoFinder:
        return GitRepoFinder()

    def usage_log(self) -> SqliteUsageLog:
        return SqliteUsageLog(self.db_path, clock=self.clock)

    def backfill_usage(self) -> tuple[int, int]:
        """Record tokens for past runs from their logs: (recorded, left without a count)."""
        return backfill(self.usage_log())

    def lifecycle(self) -> SqliteLifecycleLog:
        return SqliteLifecycleLog(self.db_path, clock=self.clock)

    def model(self, cfg, env: dict):
        """The language-model adapter the config names: one of the core's, or a plugin's from the registry."""
        if cfg.provider in models.known_providers():
            return models.build_model(cfg, env=env)
        if cfg.provider == CLAUDE_CODE and not cfg.claude_code_access:
            raise ProviderNotAllowed(CLAUDE_CODE_NOT_ENABLED)
        try:
            factory = self.plugins.registry.provider("ModelRunner", cfg.provider)
        except RegistrationError:
            raise ProviderNotAllowed(
                f"model provider {cfg.provider!r} is not installed or not enabled; "
                f"choose one of {models.known_providers()}, or enable its plugin in the config") from None
        try:
            runner = factory(claude_bin=self.claude_bin())
        except _plugin_api.ContractError as e:  # e.g. the claude CLI is not on PATH
            raise ProviderNotAllowed(e.message) from e
        return PluginModel(runner, name=cfg.provider, model=cfg.model)

    def record_model_call(self, agent: str, response, *, ticket: str | None = None, provider: str | None = None) -> None:
        record_call(self.usage_log(), agent, response, ticket=ticket, provider=provider)

    @staticmethod
    def run_toolbox(*, worktree, key: str, test_cmd: str = "", home=None, protected: tuple[str, ...] = (),
                    install_cmd: str = "", build_cmd: tuple = (), commit_style: str = "conventional") -> WorktreeToolbox:
        return WorktreeToolbox(worktree=worktree, key=key, test_cmd=test_cmd, home=home, protected=protected,
                               install_cmd=install_cmd, build_cmd=build_cmd, commit_style=commit_style)

    def commit_style(self, checkout) -> str:
        """How the linked repo this checkout belongs to wants its commit messages."""
        main = main_checkout(checkout) if checkout else None
        for repo in self.config().repos:
            if main and Path(os.path.expanduser(repo.path)).resolve() == main:
                return repo.commits or "conventional"
        return "conventional"

    @_one_at_a_time(_CONFIG_LOCK)
    def set_commit_style(self, name: str, style: str) -> None:
        c = self.config()
        c.set_commit_style(name, style)
        self.save_config(c)

    @staticmethod
    def app_session(**settings) -> LocalAppSession:
        return LocalAppSession(AppSettings(**settings))

    def pokepod_version(self) -> str:
        """The installed version of Pokepod, as x.y.z; 0.0.0 when it cannot be told."""
        try:
            from importlib.metadata import version
            return version("pokepod")
        except Exception:
            return "0.0.0"

    def agent_runner(self, gateway_command: list[str], claude_bin: str | None):
        """The agent runner, as the domain's AgentRunner: the plugin's, or one that refuses when no plugin is enabled."""
        try:
            factory = self.plugins.registry.provider("AgentRunner", CLAUDE_CODE)
        except RegistrationError:
            return NoAgentRunner(f"agent runs need the {CLAUDE_CODE} plugin, which is not installed or not enabled; "
                                 "enable it in the config")
        try:
            runner = factory(gateway_command=gateway_command, claude_bin=claude_bin)
        except _plugin_api.ContractError as e:  # e.g. the claude CLI is not on PATH
            return NoAgentRunner(e.message)
        return PluginAgentRunner(runner, not_enabled=CLAUDE_CODE_NOT_ENABLED,
                                 host_env=lambda: run_env.pick(dict(os.environ)))  # PATH, HOME, the cloud profile, toolchain, proxy: never secrets

    def send_telemetry_in_background(self, s: Settings) -> None:
        """Send on a thread of its own, one at a time, so a slow or dead server never holds up the loop. Failures are
        silent: what was not delivered is still marked unsent, and goes on a later pass."""
        if self._telemetry_thread is not None and self._telemetry_thread.is_alive():
            return

        def send() -> None:
            try:
                with self.session() as session:
                    session.send_telemetry(s)
            except Exception:
                pass

        self._telemetry_thread = threading.Thread(target=send, name="telemetry", daemon=True)
        self._telemetry_thread.start()

    def _work_paused(self) -> bool:
        with self.session() as s:
            return s.pause.is_paused()

    def _plugin_completion(self, agent: str, request: "_plugin_api.ModelRequest") -> "_plugin_api.ModelResponse":
        """A plugin's model call: no tools, only with the user's Claude Code access, never while paused, and counted."""
        if not self.config().model.claude_code_access:
            raise _plugin_api.ContractError(CLAUDE_CODE_NOT_ENABLED)
        if self._work_paused():
            raise _plugin_api.ContractError("work is paused", retryable=True)
        try:
            factory = self.plugins.registry.provider("ModelRunner", CLAUDE_CODE)
        except RegistrationError:
            raise _plugin_api.ContractError(f"the {CLAUDE_CODE} plugin is not installed or not enabled") from None
        response = factory(claude_bin=self.claude_bin()).complete(request)
        if response.usage is not None:
            u = response.usage
            self.usage_log().record(UsageRecord(agent, u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens,
                                                u.cache_write_tokens))
        return response

    def runs(self) -> SqliteRunRegistry:
        return SqliteRunRegistry(self.db_path)

    def workflows(self) -> LangGraphEngine:
        return LangGraphEngine(self.db_path)

    @staticmethod
    def issue_reader() -> integrations.JiraClient:
        return integrations.JiraClient()

    @staticmethod
    def check_repo(link):
        return integrations.check_repo(link)

    def check_board(self, link, reader):
        """The one board check: `pokepod check` and the Links page both ask here."""
        return integrations.check_board_link(link, reader,
                                             lambda: integrations.atlassian_connection(self.claude_bin()))

    def trigger_pipeline(self, fetch_changelog: Callable[[str], dict],
                         search_keys: Callable[[], list[str]]) -> TriggerPipeline:
        """Jira webhook and poll triggers, routed to the supervisor. It has its own stores in the database file."""
        changes = SqliteChangeLog(self.db_path, clock=self.clock)
        log = SqliteLifecycleLog(self.db_path, clock=self.clock)

        def status_to_stage() -> dict[str, str]:
            with self.session() as s:
                return s.queries.status_to_stage()

        return TriggerPipeline(
            changes=changes, intake=Intake(changes, fetch_changelog, self.clock),
            supervisor=Supervisor(log, status_to_stage, no_agents_wired), search_keys=search_keys, clock=self.clock)

    def retry_actions(self) -> dict:
        """What a notice can try again, by name. Each is a plain call; it raises on failure."""
        return {"jira.sync": self._sync_jira_now}

    def _sync_jira_now(self) -> None:
        with self.session() as s:
            s.jira(self.settings()).sync()

    def notices(self) -> "NoticeQueries":
        """The notices the user has not acknowledged, through the port."""
        return self._notice_log

    @contextmanager
    def session(self) -> Iterator[Session]:
        conn = connect(self.db_path)
        try:
            yield Session(self, conn)
        finally:
            conn.close()

    def background_work(self, s: Settings) -> BackgroundWork:
        """Long actions that each open their own session, so they can run on a worker thread."""

        def jira_sync() -> None:
            with self.session() as session:
                session.jira(s).sync()

        def link_pending(pairs: list[tuple[str, str]]) -> None:
            with self.session() as session:
                session.jira(s).link_pending(pairs)

        def run_pass() -> None:
            with self.session() as session:
                session.passes(s).run_pass()
                _score_fixes(session)

        def auto_pass() -> None:
            with self.session() as session:
                session.passes(s).run_pass(automation=s.automation)
                _score_fixes(session)

        def pokerun(key: str) -> None:
            with self.session() as session:
                passed = session.integration(s).try_ticket(key, s.test_cmd)
            self.log.log(f"{key}: PokeRun {'passed' if passed else 'did not pass: see the ticket'}")

        def explain(key: str) -> None:
            with self.session() as session:
                session.passes(s).run_agent("estimator", key)

        def work_review(key: str) -> None:
            with self.session() as session:
                session.passes(s).run_agent("retro", key)

        def intake(key: str) -> None:
            with self.session() as session:
                session.passes(s).run_agent("intake", key)

        return BackgroundWork(jira_sync=jira_sync, link_pending=link_pending, run_pass=run_pass,
                              auto_pass=auto_pass, pokerun=pokerun, explain=explain, intake=intake, review=work_review)
