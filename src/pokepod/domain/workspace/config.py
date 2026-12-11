"""Workspace config: the internal repos and the Jira boards this workflow is linked to.

The file holds identifiers only. Credentials come from the environment and are
never written here.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from pokepod.domain.shared import automation, concurrency
from pokepod.domain.shared.roles import SHELL_ROLES
from pokepod.domain.workspace.repo_path import absolute, expanded, remote_parts
from pokepod.domain.workspace.setup_record import SetupRecord

REPO_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
FORGE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
BOARD_PROVIDERS = ("jira",)

# The config file's own format. 1 is the file as it was before plugins; a file without schema_version is 1.
# 2 adds `plugins` and `providers`. Each step is applied by `pokepod upgrade`, and a newer file is refused.
CONFIG_FORMAT_VERSION = 2


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RepoLink:
    name: str  # the internal repo's name, e.g. "api"
    path: str  # where the repo lives on this machine
    remote: str = ""  # the org/repo it pushes to later, e.g. "acme/api"; empty if unknown
    forge: str = ""  # the source control this repo uses, chosen by the user; "" means not chosen yet
    host: str = ""  # the GitLab host, e.g. "git.example.com"; unused for GitHub
    commits: str = ""  # "" or "conventional": the repo's rules, key in a trailer; "key": `KEY: message`

    def __post_init__(self) -> None:
        # A link saved as `~/code/api`, or with a pasted address as its remote, reads right and is rewritten on the next save.
        object.__setattr__(self, "path", expanded(self.path))
        object.__setattr__(self, "remote", remote_parts(self.remote)[1])


def _gitlab_host(forge: str, remote: str) -> str:
    """The host of a pasted GitLab address, for the Host box left empty."""
    host = remote_parts(remote)[0]
    return host if forge == "gitlab" and host != "gitlab.com" else ""


BOARD_URL_RE = re.compile(r"/boards/(\d+)(?:[/?#]|$)")


def board_id(ref: str) -> str:
    """A Jira board's numeric id, from the id itself or from a board's address, such as
    https://team.atlassian.net/jira/software/projects/ABC/boards/12."""
    ref = ref.strip()
    found = BOARD_URL_RE.search(ref) if "/" in ref else None
    ref = found.group(1) if found else ref
    if not ref.isdigit():
        raise ConfigError(f"jira board ref must be a numeric board id or a board's address, got {ref!r}")
    return ref


@dataclass(frozen=True)
class BoardLink:
    provider: str  # "jira"
    ref: str  # the Jira agile board id, e.g. "12"
    label: str = ""


@dataclass(frozen=True)
class ModelConfig:
    provider: str = "ollama"  # "ollama", "anthropic-api", or "claude-code" (see pokepod.model)
    model: str = "qwen3.5:9b"
    base_url: str = "http://127.0.0.1:11434"  # Ollama only
    api_key_env: str = "ANTHROPIC_API_KEY"  # name of the env var holding the key; the key itself is never stored here
    # Gates both the claude-code provider and `pokepod run-claude`. A new install turns it on by itself when `claude` is
    # installed and signed in (domain/workspace/claude_access.py); a person's own choice, either way, is kept.
    claude_code_access: bool = False
    claude_code_chosen: bool = False  # a person turned it on or off: it is never turned on over that
    claude_code_auto: bool = False  # it was turned on by the default, not by a person: the setup page says so
    # The operator of a machine can say Claude Code is not to be used here. The environment variable
    # POKEPOD_DISALLOW_CLAUDE_CODE=1 does the same without touching the config.
    claude_code_disallowed: bool = False


@dataclass
class AgentsConfig:
    runs_dir: str = "~/pokepod-runs"  # worktrees and run output live here, outside the repos
    test_cmd: str = "make test"  # runs in each ticket's worktree; a merge needs it to pass
    intake: bool = True  # a new ticket is sorted first: which of product and staff it needs, if either
    qa_planner: bool = True  # before QA, an agent decides what to check
    work_review: bool = True  # after a merge, an agent judges whether the plan and the work were the right size
    github_check_minutes: int = 2  # how often dispatched pull requests are read for merges
    polling: dict = field(default_factory=dict)  # poller name -> {"minutes", "on"}: what a person changed
    stale_after_hours: int = 4  # Jira or GitHub data older than this is marked on the page
    build_cmd: list = field(default_factory=list)  # commands that build the project, run in order. Empty: none
    install_cmd: str = ""  # fetches dependencies into a fresh checkout. Empty: found in the repo. "none": never
    model: str = "claude-sonnet-5-5"  # Claude model for agent runs
    app_cmd: str = ""  # starts the project's app; "{port}" is the port the agent gets (empty = no app)
    app_url: str = ""  # a local app already running (e.g. http://127.0.0.1:3002); used instead of starting one
    regression_url: str = ""  # where the final regression runs, e.g. https://dev.example.com
    # The apps in the repo (see domain/workspace/app_registry.py). Empty: app_cmd and app_url are the one app, "default".
    apps: list = field(default_factory=list)
    app_answers: dict = field(default_factory=dict)  # shared package -> the app the person chose for changes in it
    app_notes: dict = field(default_factory=dict)  # app name -> notes saved from what people did to run it
    apps_skipped: bool = False  # the person was offered "Set up your apps" and chose not to
    # the environment scout (issue 107): how many starts one run may make, the model it runs on, whether an agent helps when the
    # rules did not get the app running, and the untracked files a person approved for ticket checkouts: path -> link, copy or no
    scout_attempts: int = 6
    scout_model: str = "claude-haiku-5-5"
    scout_agent: bool = True
    scout_on_attach: bool = True  # look at the apps by itself when a repo or app is attached
    scout_max_usd: float = 0.25  # the most one run of the scout's agent may spend; 0 sets no cap
    resolver_agent: bool = True  # an investigator that reads more than the rules can, when they have no fix left or the person suggests another way
    worktree_files: dict = field(default_factory=dict)
    auto_run: bool = False  # the loop's master switch: off, nothing starts by itself
    # step -> "auto" or "manual" (see domain/shared/automation.py). Empty with auto_run on means every step, as before.
    automation: dict = field(default_factory=dict)
    plan_approval: bool = True  # a person approves the plan before dev starts; False sends it straight to dev
    plan_for_ready_tickets: bool = True  # a ticket Jira marks Ready for Dev is planned here first; False lets dev take it
    pokerun_approval: bool = False  # a person approves each PokeRun plan before it runs; False runs it as soon as it may
    pr_replies: str = "ask"  # "ask": the PR agent drafts replies and branch updates, and you post them; "auto": it sends them
    max_concurrent_runs: int = 1  # agent runs in flight across all tickets
    max_concurrent: dict = field(default_factory=dict)  # per role, e.g. {"qa": 2}; never above max_concurrent_runs
    parallel_safe_repos: list = field(default_factory=list)  # repos whose tests and app are safe to run in parallel
    app_base_port: int = 0  # 0: each app gets any free port; else the app command's {port} is this plus the run's slot
    # run_command: role -> the command patterns a person allowed it, each {"pattern": "pnpm lint", "network": false}.
    # Empty (the default) means no agent has a shell. Only dev, performance and qa can have entries.
    commands: dict = field(default_factory=dict)
    command_timeout: int = 600  # seconds one run_command may take before its whole process group is killed
    plan_model_rotation: bool = True  # staff plans on opus, sonnet and haiku in turn, to compare them (needs predictions)
    usage_prediction: bool = True  # after a plan, an agent predicts the tokens and picks dev's model
    paired_runs: bool = False  # a task may be worked down two paths at once (harness and plain Claude Code): about double the cost
    paired_per_week: int = 3  # paired runs that may start in a week
    # the browser check (README "Browser check")
    frontend_globs: list = field(default_factory=list)  # front-end paths beyond the usual extensions, e.g. "web/*"
    browser_threshold: float = 0.01  # percent of a page that must differ before it counts as changed
    browser_large_change: float = 10.0  # percent at which QA has to explain the change


BUNDLED_PLUGINS = ("rAlexander89/agents", "rAlexander89/claude-code", "rAlexander89/github", "rAlexander89/jira", "rAlexander89/pr-review")


def bundled_plugins() -> dict:
    """The plugins that ship with pokepod. They start on; a config that says `enabled: false` turns one off."""
    return {name: PluginConfig(enabled=True) for name in BUNDLED_PLUGINS}


@dataclass
class BotsConfig:
    enabled: bool = False  # set by `pokepod bots setup` once the user agrees
    domain: str = ""  # the bot accounts are <role>@<domain>
    roles: list = field(default_factory=list)
    credentials_file: str = ""  # outside the repos; holds the passwords, owner-only


def build_commands(given) -> list:
    """The build commands in what a person typed or a file holds: one a line, or joined with &&."""
    lines = given if isinstance(given, (list, tuple)) else re.split(r"\n|&&", str(given or ""))
    return [str(line).strip() for line in lines if str(line).strip()]


@dataclass
class PluginConfig:
    """A plugin the user has installed or not, and the settings it reads. Enabled plugins load; the rest are
    listed but not loaded."""
    enabled: bool = False
    settings: dict = field(default_factory=dict)


@dataclass
class TelemetryConfig:
    consent: str = ""  # "": not asked yet; "yes" or "no"
    consented_at: int = 0  # only tickets that finish after this are ever sent
    share: str = ""  # "public": may be listed on pokepod.ai; "private": not; "": agreed before either was asked
    shared_at: int = 0  # tickets that finish after this carry the planned-against-done counts
    endpoint: str = "https://pokepod.ai/v1/telemetry"  # where it goes, once the person says yes. Empty: never sent


@dataclass
class MemoryConfig:
    """Fix memory: what a person did to unblock a flag, kept on this machine so the next similar flag can start from it."""
    enabled: bool = True
    embedder: str = "builtin"  # "builtin" runs here; "remote" sends flag text to remote_endpoint, and only when chosen
    remote_endpoint: str = ""
    rescore_runs: int = 2  # runs a flag must stay away before its fix is called "worked" when the ticket has not moved
    stale_days: int = 90
    max_records: int = 5000
    redact: list = field(default_factory=list)  # regular expressions for text to take out before a record is stored


@dataclass
class Config:
    schema_version: int = CONFIG_FORMAT_VERSION
    repos: list[RepoLink] = field(default_factory=list)
    boards: list[BoardLink] = field(default_factory=list)
    model: ModelConfig = field(default_factory=ModelConfig)
    agents: AgentsConfig = field(default_factory=AgentsConfig)
    bots: BotsConfig = field(default_factory=BotsConfig)
    plugins: dict[str, PluginConfig] = field(default_factory=dict)  # plugin name -> its config
    providers: dict[str, str] = field(default_factory=dict)         # port -> provider name, where more than one exists
    telemetry: TelemetryConfig = field(default_factory=TelemetryConfig)
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    setup: SetupRecord = field(default_factory=SetupRecord)
    repo_labels: dict = field(default_factory=dict)  # a ticket label -> the repo its tickets are worked in
    repo_commands: dict = field(default_factory=dict)  # a repo other than the first -> its own test, install and build

    def enabled_plugins(self) -> list[str]:
        return [name for name, b in self.plugins.items() if b.enabled]

    # --- repos -------------------------------------------------------------

    def add_repo(self, name: str, path: str, remote: str = "", forge: str = "", host: str = "") -> bool:
        """Returns False if a repo with this name is already linked.

        forge: the name of the source control the user chose ("local" for plain git with no hosted remote).
        Empty means not chosen yet. The engine has no default: onboarding asks the user, and the name must be
        one of the installed source-control plugins, or "local".
        """
        if forge and not FORGE_NAME_RE.match(forge):
            raise ConfigError(f"the source control name must be lowercase letters, digits, - or _, got {forge!r}")
        name = name.strip()
        path = absolute(path)
        if not REPO_NAME_RE.match(name):
            raise ConfigError(f"repo name must be lowercase letters, digits, '.', '_' or '-', got {name!r}")
        if not path:
            raise ConfigError("repo path must not be empty")
        if any(r.name == name for r in self.repos):
            return False
        self.repos.append(RepoLink(name, path, remote, forge, host.strip() or _gitlab_host(forge, remote)))
        return True

    def set_commit_style(self, name: str, style: str) -> None:
        if style not in ("conventional", "key"):
            raise ConfigError(f'the commit style is "conventional" or "key", not {style!r}')
        if not any(r.name == name for r in self.repos):
            raise ConfigError(f"no linked repo is called {name!r}")
        self.repos = [replace(r, commits="" if style == "conventional" else style) if r.name == name else r for r in self.repos]

    def remove_repo(self, name: str) -> bool:
        before = len(self.repos)
        self.repos = [r for r in self.repos if r.name != name.strip()]
        return len(self.repos) != before

    def set_repo_labels(self, labels: dict) -> None:
        self.repo_labels = dict(labels)

    def set_repo_commands(self, name: str, test_cmd: str = "", install_cmd: str = "", build_cmd: str | list = "") -> None:
        """What one repo other than the first runs. All empty: found in that repo again."""
        if not any(r.name == name for r in self.repos[1:]):
            raise ConfigError(f"{name!r} is not a linked repo with commands of its own")
        own = {"test_cmd": test_cmd.strip(), "install_cmd": install_cmd.strip(), "build_cmd": build_commands(build_cmd)}
        self.repo_commands = {**self.repo_commands, name: own} if any(own.values()) else {
            k: v for k, v in self.repo_commands.items() if k != name}

    def set_claude_code_access(self, enabled: bool) -> None:
        """A person turns Claude Code access on or off: the CLI, the Settings page and the Enable button come through here.
        It is their choice, so the default never turns it on again over an off."""
        self.model = replace(self.model, claude_code_access=bool(enabled), claude_code_chosen=True, claude_code_auto=False)

    def enable_claude_code_by_default(self) -> None:
        """A new install that can run Claude Code turns it on. Not a person's choice, so a later off still counts as one.
        An untouched model setting (the local Ollama one every new config starts with) follows: agents run on Claude Code,
        so direct model calls use it too. A provider or model a person set is left alone."""
        m = self.model
        fresh = ModelConfig()
        follows = m.provider == fresh.provider and m.model == fresh.model
        self.model = replace(m, claude_code_access=True, claude_code_auto=True,
                             **({"provider": "claude-code", "model": self.agents.model} if follows else {}))

    def set_project_commands(self, test_cmd: str | None = None, app_cmd: str | None = None, app_url: str | None = None,
                             install_cmd: str | None = None, build_cmd: str | list | None = None) -> None:
        """How to test and start the repo being worked on. None leaves a value as it is; an empty text clears it."""
        given = {"test_cmd": test_cmd, "app_cmd": app_cmd, "app_url": app_url, "install_cmd": install_cmd}
        self.agents = replace(self.agents, **{k: v.strip() for k, v in given.items() if v is not None})
        if build_cmd is not None:
            self.agents = replace(self.agents, build_cmd=build_commands(build_cmd))

    def set_poller(self, name: str, *, minutes: int | None = None, on: bool | None = None) -> None:
        kept = dict(self.agents.polling.get(name) or {})
        if minutes is not None:
            kept["minutes"] = max(1, min(1440, int(minutes)))
        if on is not None:
            kept["on"] = bool(on)
        self.agents = replace(self.agents, polling={**self.agents.polling, name: kept})

    def set_stale_after(self, hours: int) -> None:
        self.agents = replace(self.agents, stale_after_hours=max(1, min(168, int(hours))))

    def set_intake(self, enabled: bool) -> None:
        self.agents = replace(self.agents, intake=bool(enabled))

    def set_work_checks(self, qa_planner: bool, work_review: bool) -> None:
        self.agents = replace(self.agents, qa_planner=bool(qa_planner), work_review=bool(work_review))

    def set_token_prediction(self, enabled: bool, rotate_planning: bool | None = None) -> None:
        self.agents = replace(self.agents, usage_prediction=bool(enabled))
        if rotate_planning is not None:
            self.agents = replace(self.agents, plan_model_rotation=bool(rotate_planning))

    def set_paired_runs(self, enabled: bool, per_week: int | None = None) -> None:
        self.agents = replace(self.agents, paired_runs=bool(enabled))
        if per_week is not None:
            self.agents = replace(self.agents, paired_per_week=max(1, min(int(per_week), 50)))

    def set_telemetry_consent(self, yes: bool, at: int, public: bool = False) -> None:
        """The person's answer. Saying yes again keeps the first time: what was already agreed to stays agreed. Changing
        between public and private counts only for tickets that finish from now on."""
        if not yes:
            self.telemetry = replace(self.telemetry, consent="no", consented_at=0, share="", shared_at=0)
            return
        share = "public" if public else "private"
        first = self.telemetry.consented_at if self.telemetry.consent == "yes" else at
        since = self.telemetry.shared_at if self.telemetry.share == share else at
        self.telemetry = replace(self.telemetry, consent="yes", consented_at=first, share=share, shared_at=since)

    def set_pokerun_approval(self, enabled: bool) -> None:
        self.agents = replace(self.agents, pokerun_approval=bool(enabled))

    def set_automation(self, preset: str, steps: list | tuple = ()) -> automation.Automation:
        """Choose which steps the loop starts by itself. Refuses (ConfigError) to make plan approval or dispatch
        automatic; nothing is changed then."""
        try:
            chosen = automation.choose(preset, steps)
        except ValueError as e:
            raise ConfigError(str(e)) from None
        self.agents.automation = {s.id: "auto" if chosen.runs(s.id) else "manual"
                                  for s in automation.STEPS if not s.locked}
        self.agents.auto_run = chosen.on
        return chosen

    def set_concurrency(self, total, per_role: dict | None = None, safe_repos: list | None = None,
                        base_port=None) -> list[str]:
        """Set how many agent runs may be in flight. A per-role limit above the total is lowered to it. Returns what was
        changed on the way, in words, for the person who typed it."""
        total, clean, messages = concurrency.vet(total, per_role)
        known = {r.name for r in self.repos}
        if safe_repos is not None:
            unknown = [n for n in safe_repos if n not in known]
            if unknown:
                raise ConfigError(f"no linked repo named {', '.join(unknown)}")
            self.agents.parallel_safe_repos = sorted(set(safe_repos))
        if base_port is not None:
            try:
                port = int(base_port or 0)
            except (TypeError, ValueError):
                raise ConfigError(f"the base port must be a whole number, got {base_port!r}") from None
            if port != 0 and not 1024 <= port <= 65000:
                raise ConfigError(f"the base port must be 0 (any free port) or between 1024 and 65000, got {port}")
            self.agents.app_base_port = port
        self.agents.max_concurrent_runs = total
        self.agents.max_concurrent = clean
        return messages
    def set_commands(self, role: str, entries: list[dict]) -> None:
        """Replace the command patterns allowed for one role (already checked by the caller: see Container.set_agent_commands).
        Refuses a role that may never have a shell. An empty list turns run_command off for the role."""
        role = str(role).strip()
        if role not in SHELL_ROLES:
            raise ConfigError(f"run_command cannot be given to the {role!r} role; only {', '.join(SHELL_ROLES)} can have it")
        clean: list[dict] = []
        for e in entries:
            pattern = str(e.get("pattern", "")).strip()
            if pattern and not any(c["pattern"] == pattern for c in clean):
                clean.append({"pattern": pattern, "network": e.get("network") is True})
        commands = {r: list(v) for r, v in self.agents.commands.items()}
        if clean:
            commands[role] = clean
        else:
            commands.pop(role, None)
        self.agents = replace(self.agents, commands=commands)

    # --- setup -------------------------------------------------------------

    def skip_setup_step(self, step: str) -> None:
        if step not in self.setup.skipped:
            self.setup.skipped = [*self.setup.skipped, step]

    def confirm_setup_step(self, step: str) -> None:
        """The person looked at the step and accepted it as it is. Also ends a skip, and clears a failed check."""
        if step not in self.setup.confirmed:
            self.setup.confirmed = [*self.setup.confirmed, step]
        self.setup.skipped = [x for x in self.setup.skipped if x != step]
        self.setup.broken = {k: v for k, v in self.setup.broken.items() if k != step}

    def set_setup_broken(self, step: str, reason: str) -> None:
        self.setup.broken = {**{k: v for k, v in self.setup.broken.items() if k != step}, **({step: reason} if reason else {})}

    def set_repo_forge(self, name: str, forge: str, host: str = "", remote: str = "") -> None:
        """Say where an already linked repo's code is hosted. Refuses an empty choice: nothing is picked for the person."""
        if not forge or not FORGE_NAME_RE.match(forge):
            raise ConfigError("choose a source control for this repo")
        if not any(r.name == name for r in self.repos):
            raise ConfigError(f"no linked repo is called {name!r}")
        self.repos = [replace(r, forge=forge, host=host.strip() or _gitlab_host(forge, remote), remote=remote.strip() or r.remote)
                      if r.name == name else r
                      for r in self.repos]

    # --- boards ------------------------------------------------------------

    def add_board(self, provider: str, ref: str, label: str = "") -> bool:
        """Returns False if the same board was already linked."""
        if provider not in BOARD_PROVIDERS:
            raise ConfigError(f"board provider must be one of {BOARD_PROVIDERS}, got {provider!r}")
        ref = board_id(ref)
        if any(b.provider == provider and b.ref == ref for b in self.boards):
            return False
        self.boards.append(BoardLink(provider, ref, label))
        return True

    def remove_board(self, provider: str, ref: str) -> bool:
        before = len(self.boards)
        self.boards = [b for b in self.boards if not (b.provider == provider and b.ref == ref.strip())]
        return len(self.boards) != before

    # --- persistence -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "repos": [{"name": r.name, "path": r.path, "remote": r.remote, "forge": r.forge, "host": r.host, "commits": r.commits}
                      for r in self.repos],
            "boards": [{"provider": b.provider, "ref": b.ref, "label": b.label} for b in self.boards],
            "model": asdict(self.model),
            "agents": asdict(self.agents),
            "bots": asdict(self.bots),
            "plugins": {name: asdict(b) for name, b in self.plugins.items()},
            "providers": dict(self.providers),
            "telemetry": asdict(self.telemetry),
            "memory": asdict(self.memory),
            **({"setup": asdict(self.setup)} if not self.setup.is_empty() else {}),  # an untouched config stays as it was
            **({"repo_labels": dict(self.repo_labels)} if self.repo_labels else {}),
            **({"repo_commands": dict(self.repo_commands)} if self.repo_commands else {}),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        version = data.get("schema_version", 1)
        if not isinstance(version, int) or version < 1:
            raise ConfigError(f"schema_version must be a positive whole number, got {version!r}")
        if version > CONFIG_FORMAT_VERSION:
            raise ConfigError(f"the config is format {version}; this pokepod reads up to {CONFIG_FORMAT_VERSION}. "
                              "Use the newer pokepod.")
        cfg = cls(schema_version=version)
        for r in data.get("repos", []):
            cfg.add_repo(r["name"], r["path"], r.get("remote", ""), forge=r.get("forge", ""),
                         host=r.get("host", ""))
            if r.get("commits") == "key":
                cfg.set_commit_style(r["name"], "key")
        cfg.repo_labels = dict(data.get("repo_labels") or {})
        cfg.repo_commands = dict(data.get("repo_commands") or {})
        for b in data.get("boards", []):
            cfg.add_board(b["provider"], b["ref"], b.get("label", ""))
        if "model" in data:
            cfg.model = ModelConfig(**data["model"])
        if "agents" in data:
            cfg.agents = AgentsConfig(**data["agents"])
        if "bots" in data:
            cfg.bots = BotsConfig(**data["bots"])
        if "telemetry" in data:
            cfg.telemetry = TelemetryConfig(**data["telemetry"])
        if "memory" in data:
            cfg.memory = MemoryConfig(**{k: v for k, v in data["memory"].items() if k in MemoryConfig.__dataclass_fields__})
        if "setup" in data:
            raw = data["setup"] or {}
            cfg.setup = SetupRecord(skipped=[str(x) for x in raw.get("skipped", [])],
                                    confirmed=[str(x) for x in raw.get("confirmed", [])],
                                    broken={str(k): str(v) for k, v in (raw.get("broken") or {}).items()},
                                    finished=bool(raw.get("finished", False)), dismissed=bool(raw.get("dismissed", False)),
                                    started=bool(raw.get("started", False)))
        for name, raw in (data.get("plugins") or {}).items():
            cfg.plugins[name] = PluginConfig(enabled=bool(raw.get("enabled", False)),
                                             settings=dict(raw.get("settings") or {}))
        cfg.providers = {str(port): str(name) for port, name in (data.get("providers") or {}).items()}
        return cfg
