"""One agent run through Claude Code: `claude -p` started in a worktree, connected to the gateway only.

The host creates the worktree and the run directory first. This module builds the command, writes the gateway's
MCP config, starts the process with a time limit, and saves the streamed output.

The profile is the agent's id (`request.agent`): each profile says which built-in tools and which gateway tools
the run may use. Shell access is left out, so tests run through a gateway tool that executes them.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from wf import plugin_api as api

from .env import subscription_env
from .model import PROVIDER

GATEWAY_SERVER = "gateway"


def _tools(*names: str) -> list[str]:
    return [f"mcp__{GATEWAY_SERVER}__{n}" for n in names]


# Connector-only runs: no built-in tools and no gateway tools. The connector tools come from the request.
CONNECTOR_ONLY: dict[str, list[str]] = {"builtin_tools": [], "allowed_tools": []}

# Each role gets only the gateway tools its job needs. Only dev and performance may edit files.
PROFILES: dict[str, dict[str, list[str]]] = {
    "dev": {
        "builtin_tools": ["Read", "Edit", "Write", "Glob", "Grep"],
        "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep"] + _tools(
            "get_ticket", "move_ticket", "flag_ticket", "run_tests", "commit", "post_comment",
            "start_app", "fetch_local", "stop_app", "request_perf_check"),
    },
    "perf_review": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "flag_ticket", "run_tests", "approve_ticket", "post_comment", "request_changes"),
    },
    "pr_review": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "flag_ticket", "run_tests", "approve_ticket", "post_comment", "request_changes"),
    },
    "qa": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "move_ticket", "flag_ticket", "run_tests", "approve_ticket", "post_comment",
            "start_app", "fetch_local", "stop_app"),
    },
    "product": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools("get_ticket", "move_ticket", "post_comment", "flag_ticket"),
    },
    "staff": {
        "builtin_tools": ["Read", "Glob", "Grep"],
        "allowed_tools": ["Read", "Glob", "Grep"] + _tools(
            "get_ticket", "move_ticket", "post_comment", "flag_ticket", "link_blocking", "set_order"),
    },
    "performance": {
        "builtin_tools": ["Read", "Edit", "Write", "Glob", "Grep"],
        "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep"] + _tools(
            "get_ticket", "run_tests", "commit", "post_comment", "flag_ticket", "approve_ticket",
            "start_app", "fetch_local", "stop_app"),
    },
}

# Every role may sign in to the local app as its own bot account and sign out again.
for _spec in PROFILES.values():
    _spec["allowed_tools"] += _tools("bot_login", "bot_logout")

# (argv, cwd, timeout seconds) -> CompletedProcess. Injected so tests run offline.
Runner = Callable[[list[str], Path, float], "subprocess.CompletedProcess[str]"]
SHORT_STDERR = 8000  # the tail of stderr kept in the run folder


def default_runner(argv: list[str], cwd: Path, timeout: float) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False,
                          env=subscription_env())


def build_argv(
    *,
    claude_bin: str,
    prompt: str,
    system_prompt: str,
    model: str,
    mcp_config: Path,
    builtin_tools: list[str],
    allowed_tools: list[str],
    add_dir: Path,
) -> list[str]:
    argv = [claude_bin, "-p", prompt]
    if model:
        argv += ["--model", model]  # empty means the CLI's own default
    return argv + [
        "--append-system-prompt", system_prompt,
        "--output-format", "stream-json", "--verbose",
        "--mcp-config", str(mcp_config), "--strict-mcp-config",
        "--tools", *(builtin_tools or [""]),  # an empty value means no built-in tools
        "--allowedTools", *allowed_tools,
        "--add-dir", str(add_dir),
        "--permission-mode", "default",
        "--no-session-persistence",
    ]


def write_mcp_config(run_dir: Path, gateway_command: list[str], env: dict[str, str] | None = None) -> Path:
    """Write the MCP config that connects the run to the gateway only. Readable by the owner alone.

    `env` carries the run's scope into the gateway process. It arrives as the request's `env`, unread.
    """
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


def _is_worktree(path: Path) -> bool:
    return path.is_dir() and (path / ".git").exists()


class ClaudeCodeRunner:
    """AgentRunner over the Claude Code CLI: one `claude -p` process per run, connected to the gateway."""

    def __init__(self, *, gateway_command: list[str], claude_bin: str | None = None, runner: Runner | None = None):
        self._gateway_command = list(gateway_command)
        self._claude_bin = claude_bin
        self._runner = runner or default_runner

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
        if request.workdir is not None and not _is_worktree(Path(request.workdir)):
            raise api.ContractError(f"{request.workdir} is not a git worktree")
        if not self._claude_bin:
            raise api.ContractError("the claude CLI is not on PATH")
        if not request.run_dir:
            raise api.ContractError("a run needs a run directory")
        worktree = Path(request.workdir) if request.workdir else Path(request.run_dir)
        run_dir = Path(request.run_dir)

        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        mcp_config = write_mcp_config(run_dir, self._gateway_command, dict(request.env))
        argv = build_argv(
            claude_bin=self._claude_bin,
            prompt=request.prompt,
            system_prompt=request.system_prompt,
            model=request.model,
            mcp_config=mcp_config,
            builtin_tools=spec["builtin_tools"],
            allowed_tools=spec["allowed_tools"] + list(request.external_tools),
            add_dir=worktree,
        )

        output_path = run_dir / "output.jsonl"
        try:
            proc = self._runner(argv, worktree, request.timeout_seconds)
            stdout, stderr, code, timed_out = proc.stdout or "", proc.stderr or "", proc.returncode, False
        except subprocess.TimeoutExpired as e:
            stdout = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            stderr = (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
            code, timed_out = None, True

        output_path.write_text(stdout)
        (run_dir / "stderr.log").write_text(stderr[-SHORT_STDERR:])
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
