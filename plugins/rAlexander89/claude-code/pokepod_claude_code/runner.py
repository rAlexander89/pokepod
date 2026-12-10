"""One agent run through Claude Code: `claude -p` started in a worktree, connected to the gateway only.

The host creates the worktree and the run directory first. This module builds the command, writes the gateway's
MCP config, starts the process with a time limit, and saves the streamed output
as it arrives, so the ticket page can follow a run in progress.

The profile is the agent's id (`request.agent`): each profile says which built-in tools and which gateway tools
the run may use. Shell access is left out, so tests run through a gateway tool that executes them.

A run takes its permissions, tools and servers from here and from nowhere else (`api.claude_lock`): no settings file of the
person's or the repo's is loaded, and the repo's own CLAUDE.md is added to the system prompt, the same for every role.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from pokepod import plugin_api as api

from .env import cli_flags, subscription_env
from .model import PROVIDER

GATEWAY_SERVER = "gateway"


def _tools(*names: str) -> list[str]:
    return [f"mcp__{GATEWAY_SERVER}__{n}" for n in names]


# Connector-only runs: no built-in tools and no gateway tools. The connector tools come from the request.
CONNECTOR_ONLY: dict[str, list[str]] = {"builtin_tools": [], "allowed_tools": []}

# Each role gets only the gateway tools its job needs. Only dev and performance may edit files. run_command is named only for
# dev, performance and qa, and refuses everything until a person allows commands for the role in settings.
PROFILES: dict[str, dict[str, list[str]]] = {
    "dev": {
        "builtin_tools": ["Read", "Edit", "Write", "Glob", "Grep"],
        "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep"] + _tools(
            "get_ticket", "move_ticket", "find_past_fixes", "flag_ticket", "run_tests", "run_command", "commit", "reword_commit",
            "squash_branch", "post_comment", "describe_app", "start_app", "fetch_local", "stop_app", "browser_check",
            "request_perf_check"),
    },
    "perf_review": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "get_diff", "find_past_fixes", "flag_ticket", "run_tests", "approve_ticket", "post_comment", "request_changes"),
    },
    "pr_review": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "get_diff", "find_past_fixes", "flag_ticket", "run_tests", "approve_ticket", "post_comment", "request_changes"),
    },
    "qa": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "get_diff", "move_ticket", "find_past_fixes", "flag_ticket", "run_tests", "run_command", "approve_ticket",
            "post_comment", "describe_app", "start_app", "fetch_local", "screenshot_page", "inspect_interaction",
            "measure_scroll", "stop_app", "browser_check"),
    },
    "product": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools("get_ticket", "move_ticket", "post_comment", "find_past_fixes", "flag_ticket"),
    },
    # Triage reads a stuck ticket, writes its diagnosis, and sends the ticket back to an earlier stage.
    "triage": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "move_ticket", "post_comment", "find_past_fixes", "flag_ticket", "clear_flag"),
    },
    "staff": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "move_ticket", "post_comment", "find_past_fixes", "flag_ticket", "link_blocking", "set_order"),
    },
    # The PR agent is the point of contact with the source control. It reads the diff and the reviewers' words and answers
    # through gateway tools only: no shell, no edits, no commits. It never pushes or merges.
    "pr_agent": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "get_diff", "get_pr_feedback", "reply_to_review", "request_rework", "draft_pull_request",
            "post_comment", "find_past_fixes", "flag_ticket"),
    },
    # The QA planner reads the change and records what to check. The work reviewer reads a merged ticket and records its
    # judgement. Neither changes anything.
    "qa_planner": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools("get_ticket", "get_diff", "describe_app", "record_qa_plan"),
    },
    "retro": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools("get_ticket", "get_diff", "record_review"),
    },
    # Intake reads a new ticket and records which planners and reviews it needs. It changes nothing else.
    "intake": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools("get_ticket", "record_intake"),
    },
    # The token prediction agent reads and records numbers. It cannot move, comment on or change anything else.
    "estimator": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "get_prediction_history", "record_prediction", "explain_outcome"),
    },
    "performance": {
        "builtin_tools": ["Read", "Edit", "Write", "Glob", "Grep"],
        "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep"] + _tools(
            "get_ticket", "get_diff", "run_tests", "run_command", "commit", "post_comment", "find_past_fixes", "flag_ticket",
            "approve_ticket", "start_app", "fetch_local", "stop_app"),
    },
}

PROFILES["dev"]["allowed_tools"] += _tools("switch_model")
for _role in ("qa", "dev", "perf_review"):
    PROFILES[_role]["allowed_tools"] += _tools("run_build")
PROFILES["staff"]["allowed_tools"] += _tools("set_performance_review")
for _role in ("staff", "product", "intake"):
    PROFILES[_role]["allowed_tools"] += _tools("record_plan")
PROFILES["dev"]["allowed_tools"] += _tools("record_work")
PROFILES["qa"]["allowed_tools"] += _tools("record_qa_results")

# Read-only git history (log, blame, show, the branch's commits) for every role but product.
for _role, _spec in PROFILES.items():
    if _role not in ("product", "estimator", "intake"):  # the prediction agent reads the plan and the code, nothing more
        _spec["allowed_tools"] += _tools("git_log", "git_blame", "git_show", "git_branch_commits")

# Every role may sign in to the local app as its own bot account and sign out again.
for _spec in PROFILES.values():
    _spec["allowed_tools"] += _tools("bot_login", "bot_logout")

# The environment scout reads the repo and its notes, starts candidate apps through scout_try (never a shell of its own: no
# curl, ssh or sudo) and records what it found. It has no git history tools, no bot login, no ticket tools and cannot push.
PROFILES["env_scout"] = {
    "builtin_tools": ["Read", "Glob", "Grep"],
    "allowed_tools": ["Read", "Glob", "Grep"] + _tools("scout_facts", "scout_try", "record_app_note"),
}

# The resolver investigates a failed step or check: it reads, runs read-only probes through resolve_probe and proposes one fix
# through resolve_propose. It has no shell, no write tool and no way to run a fix: Pokepod runs one only on a person's press.
PROFILES["resolver"] = {
    "builtin_tools": ["Read", "Glob", "Grep"],
    "allowed_tools": ["Read", "Glob", "Grep"] + _tools("resolve_facts", "resolve_probe", "resolve_propose"),
}

# Paired runs (an evaluation of the harness against plain Claude Code). Neither profile has the gateway, and neither gets the
# user's own connectors: the run is given an empty MCP config with --strict-mcp-config, so there is no tool that can push, comment
# on a tracker or reach anything outside the checkout.
#
# "naked" is Claude Code on the task with its file tools, read-only git and the one test command the host names in
# POKEPOD_ALLOW_BASH (a JSON list of exact command prefixes, set by the host and read only here). No shell otherwise.
# "judge" reads a finished checkout and writes a verdict: file reading only.
NAKED_BASH = ["Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)", "Bash(ls:*)"]
PROFILES["naked"] = {
    "builtin_tools": ["Read", "Edit", "Write", "Glob", "Grep", "Bash"],
    "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep"] + NAKED_BASH,
    "no_gateway": True,
}
PROFILES["judge"] = {
    "builtin_tools": ["Read", "Glob", "Grep"],
    "allowed_tools": ["Read", "Glob", "Grep"],
    "no_gateway": True,
}
ALLOW_BASH_ENV = "POKEPOD_ALLOW_BASH"


def _allowed_bash(env: dict) -> list[str]:
    """The test command prefixes the host allowed for a naked run, as Bash(...) rules. Anything that is not a plain list of
    plain strings is ignored, and a prefix that holds a shell operator is dropped: it could chain a second command."""
    try:
        names = json.loads(env.get(ALLOW_BASH_ENV) or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(names, list):
        return []
    return [f"Bash({n.strip()}:*)" for n in names
            if isinstance(n, str) and n.strip() and not any(c in n for c in ";&|`$<>\n()")][:3]


# (argv, cwd, timeout seconds) -> CompletedProcess. Injected so tests run offline.
Runner = Callable[[list[str], Path, float], "subprocess.CompletedProcess[str]"]
SHORT_STDERR = 8000  # the tail of stderr kept in the run folder


def default_runner(argv: list[str], cwd: Path, timeout: float,
                   stdout_path: Path | None = None, env: dict | None = None) -> "subprocess.CompletedProcess[str]":
    """With `stdout_path`, the process writes its output straight into that file, so it can be read while it runs. The
    returned stdout is the file's content."""
    kw: dict = dict(cwd=cwd, text=True, timeout=timeout, check=False,
                    env=api.claude_lock.locked_env(subscription_env()) if env is None else env)
    if stdout_path is None:
        return subprocess.run(argv, capture_output=True, **kw)
    fd = os.open(stdout_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out:
        proc = subprocess.run(argv, stdout=out, stderr=subprocess.PIPE, **kw)
    proc.stdout = stdout_path.read_text(errors="replace")
    return proc


default_runner.streams = True  # an injected runner without this returns stdout, and run() writes the file afterwards
default_runner.takes_env = True


def build_argv(
    *,
    claude_bin: str,
    prompt: str,
    system_prompt: str,
    model: str,
    mcp_config: Path | None,
    builtin_tools: list[str],
    allowed_tools: list[str],
    add_dir: Path,
    max_cost_usd: float = 0.0,
    flags: frozenset[str] = frozenset(),
    restrict: bool = False,
    plugin_dir: Path | None = None,
) -> list[str]:
    """mcp_config: the gateway only, for agent runs, and then no setting source is loaded at all. None for connector-only runs,
    which keep the user's own connectors (the Atlassian connector, for example) and so do not use --strict-mcp-config.
    restrict: also keep the file tools inside the worktree, where the CLI can."""
    argv = [claude_bin, "-p", prompt]
    if model:
        argv += ["--model", model]  # empty means the CLI's own default
    return argv + [
        "--append-system-prompt", system_prompt,
        "--output-format", "stream-json", "--verbose",
        *(["--mcp-config", str(mcp_config), "--strict-mcp-config", "--setting-sources", ""] if mcp_config
          else api.claude_lock.connector_lock(flags)),
        *(["--restricted"] if mcp_config and restrict and "--restricted" in flags else []),
        *(["--plugin-dir", str(plugin_dir)] if plugin_dir else []),
        "--tools", *(builtin_tools or [""]),  # an empty value means no built-in tools
        "--allowedTools", *allowed_tools,
        "--add-dir", str(add_dir),
        "--disallowedTools", *api.claude_lock.DENY,
        "--permission-mode", "default",
        "--no-session-persistence",
        *(["--max-budget-usd", f"{max_cost_usd:.2f}"] if max_cost_usd > 0 else []),
    ]


def write_mcp_config(run_dir: Path, gateway_command: list[str] | None, env: dict[str, str] | None = None) -> Path:
    """Write the MCP config that connects the run to the gateway only. Readable by the owner alone.

    `env` carries the run's scope into the gateway process. It arrives as the request's `env`, unread.
    """
    if gateway_command is None:  # a run with no gateway and no connectors: an empty server list, kept strict by the argv
        config: dict = {"mcpServers": {}}
    else:
        if not gateway_command:
            raise api.ContractError("gateway command is empty")
        server: dict = {"command": gateway_command[0], "args": list(gateway_command[1:])}
        if env:
            server["env"] = dict(env)
        config = {"mcpServers": {GATEWAY_SERVER: server}}
    path = run_dir / "gateway.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(config, indent=2) + "\n")
    return path


def _connector_status(stdout: str) -> dict[str, str]:
    """The status of each MCP server, as the run's start-of-session event reports it: {server: "connected", ...}."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init":
            return {str(m.get("name")): str(m.get("status")) for m in event.get("mcp_servers", []) if isinstance(m, dict)}
    return {}


def _required_servers(external_tools) -> set[str]:
    """The servers named in mcp__<server>__<tool> names."""
    servers = set()
    for name in external_tools:
        parts = name.split("__")
        if len(parts) >= 3 and parts[0] == "mcp":
            servers.add(parts[1])
    return servers


def _check_connectors(stdout: str, external_tools) -> None:
    """Refuse a run whose connectors were not connected when it started. The start-of-session event is the signal:
    not a guess from the model's words. A connector still connecting is retryable; one that failed or needs sign-in
    tells the user what to do."""
    required = _required_servers(external_tools)
    if not required:
        return
    status = _connector_status(stdout)
    for server in sorted(required):
        state = status.get(server)
        if state == "connected":
            continue
        if state is None:
            raise api.ContractError(
                f"The {server} connector is not set up in Claude Code. Add it there and try again.", retryable=False)
        if state == "pending":
            raise api.ContractError(
                f"The {server} connector was still connecting when the run started. Try again.", retryable=True)
        raise api.ContractError(
            f"The {server} connector is not connected in Claude Code (status: {state}). "
            "Connect or sign in to it there and try again.", retryable=False)


def _final_event(stdout: str) -> dict | None:
    final = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            final = event
    return final


SKILL_PLUGIN = "pokepod"


def _skill_plugin(run_dir: Path, skills: list) -> Path:
    """A plugin holding only the listed skills. With no setting source loaded the CLI finds no skill by itself, so this is
    the one way in."""
    root = run_dir / "skills-plugin"
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": SKILL_PLUGIN, "version": "1.0.0"}) + "\n")
    (root / "skills").mkdir(exist_ok=True)
    for skill in skills:
        link = root / "skills" / Path(skill.path).name
        if not link.exists():
            link.symlink_to(Path(skill.path).resolve(), target_is_directory=True)
    return root


def _is_worktree(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


class ClaudeCodeRunner:
    """AgentRunner over the Claude Code CLI: one `claude -p` process per run, connected to the gateway."""

    def __init__(self, *, gateway_command: list[str], claude_bin: str | None = None, runner: Runner | None = None,
                 notify: Callable[..., None] | None = None, flags: Callable[[], frozenset[str]] | None = None):
        self._notify = notify or (lambda kind, message, action="": None)
        self._gateway_command = list(gateway_command)
        self._claude_bin = claude_bin
        self._runner = runner or default_runner
        # what this CLI can do, asked of the real one only: an injected runner is not a CLI
        self._flags = flags or ((lambda: cli_flags(self._claude_bin)) if runner is None else frozenset)

    def _skills(self, request: api.AgentRunRequest, spec: dict, worktree: Path) -> list:
        """The requested skills that exist on this machine, in order. One that does not is left out, and the person is
        told which, so the run neither fails nor goes quietly without it."""
        if spec is CONNECTOR_ONLY or not request.skills:
            return []
        have = {s.name: s for s in api.find_skills(workdir=worktree)}
        wanted = list(dict.fromkeys(request.skills))
        missing = [s for s in wanted if s not in have]
        if missing:
            self._notify("warning", f"The {request.agent} agent lists the skill(s) {', '.join(missing)}, which are not in "
                                    "~/.claude/skills or the repo's .claude/skills. The run started without them.")
        return [have[s] for s in wanted if s in have]

    def run(self, request: api.AgentRunRequest) -> api.AgentRunResult:
        profile = request.agent
        if profile in PROFILES:
            spec = PROFILES[profile]
        elif request.external_tools:
            # A connector-only run (for example a tracker read): no built-in tools, no gateway tools, only the
            # connector tools the plugin asked for, which the install consented to.
            spec = CONNECTOR_ONLY
        else:
            raise api.ContractError(f"unknown profile {profile!r}; choose one of {sorted(PROFILES)}")
        # The granted gateway tools come from the request; the built-in tools always come from the profile. With no
        # grants the profile's own list stands, as it did before grants existed.
        no_gateway = bool(spec.get("no_gateway"))
        if no_gateway:  # the profile's own list, plus the host's allowed test command; request.tools means nothing here
            allowed = list(spec["allowed_tools"]) + (_allowed_bash(dict(request.env)) if profile == "naked" else [])
        elif spec is CONNECTOR_ONLY or not request.tools:
            allowed = list(spec["allowed_tools"])
        else:
            allowed = list(spec["builtin_tools"]) + _tools(*request.tools)
        if request.workdir is not None and not _is_worktree(Path(request.workdir)):
            raise api.ContractError(f"{request.workdir} is not a git worktree")
        if not self._claude_bin:
            raise api.ContractError("the claude CLI is not on PATH")
        if not request.run_dir:
            raise api.ContractError("a run needs a run directory")
        worktree = Path(request.workdir) if request.workdir else Path(request.run_dir)
        run_dir = Path(request.run_dir)
        builtin, system_prompt = list(spec["builtin_tools"]), request.system_prompt
        skills = self._skills(request, spec, worktree)
        if skills:  # only an agent that lists a skill gets the Skill tool
            builtin, allowed = builtin + ["Skill"], allowed + ["Skill"]
            names = [f"{SKILL_PLUGIN}:{Path(s.path).name}" for s in skills]
            system_prompt += (f"\n\nYou may use these skills with the Skill tool: {', '.join(names)}. "
                              "Use one when it fits the task.")
        if spec is not CONNECTOR_ONLY:
            memory = api.claude_lock.repo_memory(worktree)
            if memory:
                system_prompt = f"{system_prompt}\n\n{memory}".strip()

        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        mcp_config = None if spec is CONNECTOR_ONLY else write_mcp_config(
            run_dir, None if no_gateway else self._gateway_command, {} if no_gateway else dict(request.env))
        argv = build_argv(
            claude_bin=self._claude_bin,
            prompt=request.prompt,
            system_prompt=system_prompt,
            model=request.model,
            max_cost_usd=request.max_cost_usd,
            mcp_config=mcp_config,
            builtin_tools=builtin,
            allowed_tools=allowed + list(request.external_tools),
            add_dir=worktree,
            flags=self._flags(),
            restrict=no_gateway,
            plugin_dir=_skill_plugin(run_dir, skills) if skills else None,
        )
        # a run with no gateway may have a shell of its own, so it is given no way to reach a remote
        extra = {"env": api.claude_lock.locked_env(subscription_env(), no_remote=no_gateway)} \
            if getattr(self._runner, "takes_env", False) else {}

        output_path = run_dir / "output.jsonl"
        streams = getattr(self._runner, "streams", False)
        try:
            proc = self._runner(argv, worktree, request.timeout_seconds,
                                **({"stdout_path": output_path} if streams else {}), **extra)
            stdout, stderr, code, timed_out = proc.stdout or "", proc.stderr or "", proc.returncode, False
        except subprocess.TimeoutExpired as e:
            stdout = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            stderr = (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            code, timed_out = None, True
            if streams and output_path.exists():
                stdout = output_path.read_text(errors="replace")

        if not streams:
            output_path.write_text(stdout)
        (run_dir / "stderr.log").write_text(stderr[-SHORT_STDERR:])
        _check_connectors(stdout, request.external_tools)
        final = _final_event(stdout)
        usage = None
        if final is not None and isinstance(final.get("usage"), dict):
            u = final["usage"]
            usage = api.Usage(provider=PROVIDER, model=request.model,
                              input_tokens=int(u.get("input_tokens", 0)),
                              output_tokens=int(u.get("output_tokens", 0)),
                              cache_read_tokens=int(u.get("cache_read_input_tokens", 0)),
                              cache_write_tokens=int(u.get("cache_creation_input_tokens", 0)))
        if timed_out:
            status = "timed_out"
        else:
            status = "completed" if code == 0 else "failed"
        return api.AgentRunResult(
            status=status, output=str(final.get("result", "")) if final else "", usage=usage,
            exit_code=code, output_path=str(output_path))
