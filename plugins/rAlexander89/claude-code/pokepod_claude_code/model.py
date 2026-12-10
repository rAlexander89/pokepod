"""A plain completion through `claude -p`: no tools, the operator's own login, the result read from JSON."""

from __future__ import annotations

import json
import subprocess
from typing import Callable

from pokepod import plugin_api as api

from .env import subscription_env

PROVIDER = "claude-code"
TIMEOUT_SECONDS = 600.0
SHORT = 300  # how much of an error detail to show

# (argv, timeout seconds) -> CompletedProcess. Injected so tests run offline.
Runner = Callable[[list[str], float], "subprocess.CompletedProcess[str]"]


def default_runner(argv: list[str], timeout: float) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL, env=subscription_env())  # else claude waits for input first


def _render_messages(messages: tuple[api.Message, ...]) -> str:
    if len(messages) == 1 and messages[0].role == "user":
        return messages[0].content
    return "\n\n".join(f"{m.role}: {m.content}" for m in messages)


class ClaudeCodeModel:
    """ModelRunner over the Claude Code CLI. The model name comes with each request."""

    def __init__(self, *, claude_bin: str | None, runner: Runner | None = None):
        if not claude_bin:
            raise api.ContractError("the claude CLI is not on PATH")
        self._bin = claude_bin
        self._run = runner or default_runner

    def complete(self, request: api.ModelRequest) -> api.ModelResponse:
        if not request.model:
            raise api.ContractError("a model name is required for claude-code")
        argv = [
            self._bin, "-p", _render_messages(request.messages),
            "--model", request.model,
            "--output-format", "json",
            "--tools", "",  # no built-in tools for a plain completion
            # nor anything from this machine's own setup: the prompt may hold text a stranger wrote
            "--safe-mode", "--strict-mcp-config",
            "--no-session-persistence",
        ]
        if request.system:
            argv += ["--system-prompt", request.system]

        try:
            proc = self._run(argv, TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise api.ContractError("claude timed out", retryable=True) from None

        try:
            data = json.loads(proc.stdout or "")
        except json.JSONDecodeError:
            raise api.ContractError(f"claude returned non-JSON output (exit {proc.returncode})") from None
        if proc.returncode != 0 or data.get("is_error"):
            detail = str(data.get("result") or proc.stderr or "")[:SHORT]
            raise api.ContractError(f"claude failed (exit {proc.returncode}): {detail}")

        usage = data.get("usage") or {}
        return api.ModelResponse(
            text=str(data.get("result", "")),
            usage=api.Usage(provider=PROVIDER, model=request.model,
                            input_tokens=int(usage.get("input_tokens", 0)),
                            output_tokens=int(usage.get("output_tokens", 0)),
                            cache_read_tokens=int(usage.get("cache_read_input_tokens", 0)),
                            cache_write_tokens=int(usage.get("cache_creation_input_tokens", 0))))
