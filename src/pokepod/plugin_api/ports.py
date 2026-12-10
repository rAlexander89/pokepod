"""The ports a provider implements. The engine asks for a port by name; config picks the provider."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Mapping, Protocol, runtime_checkable

from .records import (
    AgentRunRequest, AgentRunResult, Change, ChangeStatus, Health, Item, ItemRef, ModelRequest, ModelResponse,
    PushResult, RunRecord,
)


@runtime_checkable
class ItemSource(Protocol):
    """Where items live: a tracker, an issue list, a board."""

    def list_items(self, workflow_id: str, query: Mapping[str, object]) -> list[Item]: ...

    def get_item(self, ref: ItemRef) -> Item | None: ...

    def set_state(self, ref: ItemRef, state: str) -> None: ...

    def comment(self, ref: ItemRef, body: str) -> str:
        """Add a comment; returns the provider's id for it."""
        ...

    def link(self, blocker: ItemRef, dependent: ItemRef) -> None: ...


@runtime_checkable
class SprintManager(Protocol):
    """Sprints in the tracker, which a connector cannot change: read one, create one, and close one. It holds the
    credentials it needs and asks the user for them; they are never returned or logged."""

    def configured(self) -> bool:
        """Whether it has credentials to act with."""
        ...

    def save_credentials(self, site_url: str, email: str, token: str) -> None:
        """Check the credentials against the tracker and keep them. Raises ContractError, keeping nothing, if the
        tracker refuses them."""
        ...

    def get_sprint(self, sprint_id: str) -> dict:
        """The sprint as the tracker has it: id, board_id, name, state, goal, start_date, end_date, complete_date
        (dates in Unix seconds)."""
        ...

    def create_sprint(self, name: str, board_id: str, goal: str = "") -> dict:
        """Create a future sprint on a board. Returns it in get_sprint's shape."""
        ...

    def complete_sprint(self, sprint_id: str) -> None:
        """Close an active sprint."""
        ...

    def sprint_issues(self, sprint_id: str) -> list[dict]:
        """Every issue in the sprint as the tracker has it now: key, summary, status, category (new, indeterminate or
        done)."""
        ...

    def finish_issue(self, key: str) -> dict:
        """Walk one issue through the tracker's workflow, transition by transition, until it is Done. Returns
        {"outcome": "moved" | "already done" | the reason it could not be finished, "path": [the statuses it passed
        through]}."""
        ...

    def observe(self, listener: "Callable[[dict], None] | None") -> None:
        """Report every request it makes, and the answer, to `listener` (None stops). Each report is a dict: method,
        path, request (the body, as shown to the user), status, reason, ms, summary, error. It never includes a
        credential."""
        ...


@runtime_checkable
class TrackerClient(Protocol):
    """The tracker's day-to-day reads and writes over its own API, with credentials it holds (see SprintManager). The
    core uses it when `configured()` is true, and falls back to the agent connector when it is not."""

    def configured(self) -> bool:
        """Whether it has credentials to act with."""
        ...

    def sync_payload(self) -> dict:
        """The user's tickets in the sync shape the board applies: kind, projects, sprints, tickets, comments."""
        ...

    def observe_items(self, keys: list[str]) -> dict:
        """{key: {"status": current status name, "transitions": [{"id", "to"}]}}; a key it cannot read is left out."""
        ...

    def send_transitions(self, sends: list[dict]) -> list[dict]:
        """Apply queued moves (each: id, key, transition_id, to_status). One entry per send: id, ok, jira_status, error."""
        ...

    def link_blocks(self, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """Create "blocks" links, the first item blocking the second. Returns the pairs it linked."""
        ...

    def move_to_sprint(self, keys: list[str], sprint_id: str) -> list[str]:
        """Put items into a sprint and change nothing else. Returns the keys moved."""
        ...


@runtime_checkable
class SourceControl(Protocol):
    """Where code lives and changes are proposed: a forge."""

    def open_change(self, repo: str, head: str, base: str, title: str, body: str) -> Change: ...

    def change_status(self, change: Change) -> ChangeStatus: ...

    def merge(self, change: Change) -> bool: ...

    def runs(self, repo: str, ref: str) -> list[RunRecord]: ...


@runtime_checkable
class Workspace(Protocol):
    """Where an item's work happens on disk: one isolated checkout per item."""

    def prepare(self, ref: ItemRef) -> Path: ...

    def release(self, ref: ItemRef) -> None: ...

    def head(self, ref: ItemRef) -> str: ...

    def diff(self, ref: ItemRef) -> str: ...

    def push(self, ref: ItemRef) -> PushResult: ...


@runtime_checkable
class ModelRunner(Protocol):
    """A language model, used for one completion at a time."""

    def complete(self, request: ModelRequest) -> ModelResponse: ...


@runtime_checkable
class AgentRunner(Protocol):
    """Runs one agent that may call granted tools until it finishes."""

    def run(self, request: AgentRunRequest) -> AgentRunResult: ...


@runtime_checkable
class AgentDefinitions(Protocol):
    """Where an agent's instructions come from: its system prompt, with its personality, as the runs use it, and the
    tools it is granted."""

    def system_prompt(self, agent_id: str) -> str:
        """The agent's system prompt. Raises ContractError if there is no such agent."""
        ...

    def tool_grants(self, agent_id: str) -> tuple[str, ...]:
        """The names of the tools the agent is granted, from its current version. Raises ContractError if there is no
        such agent."""
        ...

    def skills(self, agent_id: str) -> tuple[str, ...]:
        """The names of the skills the agent may use, from its current version. Optional: a source that has no skills
        need not provide it. Raises ContractError if there is no such agent."""
        ...

    def models(self, agent_id: str) -> tuple[str, tuple[str, ...]]:
        """(the model the agent starts on, the models it may use), from its current version. "" and () mean no choice was
        made. Optional. Raises ContractError if there is no such agent."""
        ...

    def version(self, agent_id: str) -> int:
        """The number of the agent's current version. Optional. Raises ContractError if there is no such agent."""
        ...


@runtime_checkable
class ToolLifecycle(Protocol):
    """Optional. A plugin that provides tools may implement these to manage its own resources. Nothing else."""

    def setup(self, settings: Mapping[str, object]) -> None:
        """Runs once when the engine loads the plugin. Raise ContractError to disable it, with the reason shown."""
        ...

    def health(self) -> Health: ...

    def teardown(self) -> None: ...
