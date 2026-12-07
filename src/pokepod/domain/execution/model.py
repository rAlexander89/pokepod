"""The language-model vocabulary: requests, responses, and the errors a call can raise."""

from __future__ import annotations

from dataclasses import dataclass


class ModelError(RuntimeError):
    """A model call failed. The message never contains credentials."""


class ProviderNotAllowed(ModelError):
    """The configured provider is not enabled for this workflow."""


# The refusal when agents are asked to run before the person has turned Claude Code access on. It names both ways to do it.
CLAUDE_CODE_NOT_ENABLED = ("Claude Code access is not turned on, so agents cannot run. Turn it on in Settings (the Claude "
                           "Code access box), or run `pokepod model set --enable-claude-code`.")

# What turning it on allows, said wherever a person is asked.
CLAUDE_CODE_ACCESS_ALLOWS = ("Agents run Claude Code on this machine, under this machine's Claude login. Some of them can "
                             "edit and write files, inside their own git worktrees. What an agent reads is sent to Claude.")


@dataclass(frozen=True)
class Message:
    role: str  # "user" or "assistant"
    content: str


@dataclass(frozen=True)
class ModelRequest:
    system: str
    messages: tuple[Message, ...]
    max_tokens: int = 1024


@dataclass(frozen=True)
class ModelResponse:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    duration_ms: int | None = None
