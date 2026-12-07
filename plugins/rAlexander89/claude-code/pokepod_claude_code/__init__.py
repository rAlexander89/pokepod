"""Claude Code, as a pokepod plugin. It imports only pokepod.plugin_api and the standard library.

What it adds, each under the name "claude-code":
- a ModelRunner: one plain completion through `claude -p`, with no tools;
- an AgentRunner: one agent run through `claude -p` in a worktree, connected to the gateway only.

The plugin is registered through the entry point `rAlexander89.claude-code`, and described by pokepod-plugin.toml.
The host passes `claude_bin`, the path of the claude CLI it found (None when it is not on PATH).
"""

from __future__ import annotations

from pokepod import plugin_api as api

from .model import PROVIDER, ClaudeCodeModel
from .runner import ClaudeCodeRunner


def _model(*, claude_bin: str | None = None) -> ClaudeCodeModel:
    """The factory the host calls for the 'claude-code' model, with the path of the claude CLI it found."""
    return ClaudeCodeModel(claude_bin=claude_bin)


def _agent_runner(*, gateway_command: list[str], claude_bin: str | None = None, notify=None) -> ClaudeCodeRunner:
    """The factory the host calls for the 'claude-code' agent runner. `notify` raises a notice to the user."""
    return ClaudeCodeRunner(gateway_command=gateway_command, claude_bin=claude_bin, notify=notify)


class Plugin:
    manifest = api.Manifest(
        name="rAlexander89/claude-code", version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/pokepod-plugin-claude-code",
        provides=("ModelRunner", "AgentRunner"), settings_version=1)

    def register(self, host: api.Host) -> None:
        host.provide("ModelRunner", PROVIDER, _model)
        host.provide("AgentRunner", PROVIDER, lambda **kwargs: _agent_runner(notify=lambda *a, **k: host.notify(*a, **k), **kwargs))


__all__ = ["ClaudeCodeModel", "ClaudeCodeRunner", "Plugin"]
