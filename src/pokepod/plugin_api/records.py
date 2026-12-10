"""Plain data that crosses the contract. Every field is a value a plugin can serialize to JSON."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


DEFAULT_WORKFLOW_ID = "default"  # the workflow every install has until a user creates another


@dataclass(frozen=True)
class WorkflowRef:
    """One workflow instance: the id a user or the config gave it, and the workflow kind it was created from."""
    id: str
    kind: str


@dataclass(frozen=True)
class SettingField:
    """One input in a plugin's box on the Settings page. `kind` is text, url, email, number, password or checkbox. A checkbox with `readonly` shows a fixed value that
    the person cannot change. A password is
    never shown back: the box starts it empty, and an empty one on save means "keep the saved value"."""
    name: str
    label: str
    kind: str = "text"
    placeholder: str = ""
    help: str = ""
    readonly: bool = False


@dataclass(frozen=True)
class ItemRef:
    """A unit of work, by its key within one workflow. `key` is stable: the provider's own id, such as an issue key."""
    workflow_id: str
    key: str


@dataclass(frozen=True)
class Item:
    """An item as a provider reports it. `state` is a name the workflow defines; the provider only reports it."""
    ref: ItemRef
    title: str
    state: str
    fields: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Change:
    """A proposed change to a repository (a pull request or merge request), by repository and number or url."""
    repo: str
    ref: str
    url: str | None = None


@dataclass(frozen=True)
class PushResult:
    """Whether a push reached the remote. On failure, `message` says why, so a failed push is never a silent success."""
    ok: bool
    message: str = ""


@dataclass(frozen=True)
class ChangeStatus:
    state: str                 # "open", "merged", "closed"
    approved: bool | None = None        # None when the provider cannot say
    checks_passed: bool | None = None   # None when no checks have run, or they are still pending


@dataclass(frozen=True)
class RunRecord:
    """One automated run on a repository (a CI pipeline or a workflow run)."""
    id: str
    name: str
    status: str                # "queued", "running", "completed"
    conclusion: str | None     # "success", "failure", ..., None until completed
    url: str | None = None


@dataclass(frozen=True)
class Health:
    status: str                # "ok", "degraded", "down"
    message: str = ""


@dataclass(frozen=True)
class Usage:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0    # tokens served from the provider's prompt cache
    cache_write_tokens: int = 0   # tokens written to the provider's prompt cache


@dataclass(frozen=True)
class Message:
    role: str                  # "user", "assistant"
    content: str


@dataclass(frozen=True)
class ModelRequest:
    system: str
    messages: tuple[Message, ...]
    model: str | None = None
    max_tokens: int | None = None


@dataclass(frozen=True)
class ModelResponse:
    text: str
    usage: Usage | None = None


@dataclass(frozen=True)
class AgentRunRequest:
    """One agent run. The system prompt says how the agent works; the prompt is the task. `tools` are the operations
    this agent is granted; the engine checks each call against them, and the prompt cannot grant more."""
    agent: str                              # the agent's id, for the record
    prompt: str                             # the task
    system_prompt: str = ""                 # how the agent works; it is added to the runner's own system prompt
    model: str = ""                         # empty means the runner's default
    tools: tuple[str, ...] = ()             # granted contract operations, e.g. "item.comment"
    item: ItemRef | None = None             # the item the run is about, if any
    workdir: str | None = None              # where the run works, e.g. the item's worktree
    run_dir: str | None = None              # where the run writes its output
    timeout_seconds: float = 3600.0         # the run is stopped after this long
    env: Mapping[str, str] = field(default_factory=dict)  # environment for the run's tool server; the runner passes
                                                          # it through without reading it, the core fills it
    skills: tuple[str, ...] = ()           # names of the Claude Code skills the agent may use; empty grants none
    max_cost_usd: float = 0.0              # stop the run when it has spent this much; 0 sets no cap
    external_tools: tuple[str, ...] = ()   # connector tools the run may use that the engine does not serve, by the
                                           # runner's full name (for Claude Code: mcp__<server>__<tool>). The plugin
                                           # declares them in its descriptor; the user's install consents to them.


@dataclass(frozen=True)
class AgentRunResult:
    status: str                             # "completed", "failed", "timed_out", "stopped"
    output: str = ""                        # the agent's final answer, if it gave one
    usage: Usage | None = None
    exit_code: int | None = None            # the runner's exit code; None when it was stopped before it exited
    output_path: str | None = None          # where the run's full output was written, if it was


@dataclass(frozen=True)
class ToolGrant:
    """The engine's record that an agent may call a tool. Enforced at dispatch, never by the prompt."""
    agent: str
    tool: str


@dataclass(frozen=True)
class Event:
    """A fact that happened. Delivered to subscribers after the change commits. `payload` is versioned by `name`."""
    name: str
    version: int
    occurred_at: int           # unix seconds
    payload: Mapping[str, Any] = field(default_factory=dict)
    workflow_id: str | None = None
