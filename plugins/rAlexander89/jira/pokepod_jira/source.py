"""Jira as an ItemSource.

A sync is one agent run through the AgentRunner the core supplies. The run is granted the Atlassian read tools as
external tools, and it answers with one JSON object. The answer is checked against SYNC_SCHEMA, then applied to the
board by the core's board sync, through the objects the core passes in.

Writes: `set_state` queues a transition in the board's outbox, and `comment` and `link` write the board. Sending a
queued transition to Jira is still the core's job (see README).
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from pokepod import plugin_api as api

from .answer import read_answer
from .prompts import READ_TOOLS, SYNC_JQL, SYSTEM_PROMPT, sync_prompt

AGENT = "jira"  # the run's agent id: the Claude Code runner looks up its tool profile by this name (see README)
DEFAULT_WORKFLOW = api.DEFAULT_WORKFLOW_ID
SYNC_TIMEOUT_SECONDS = 900.0


class BoardSync(Protocol):
    """The core's board sync: fills the board's tables from a payload. Used as the core uses it."""

    def carry_workflow_statuses(self, data: dict) -> dict: ...

    def apply(self, data: dict, clock: Callable[[], float]) -> Any: ...


class Tickets(Protocol):
    """The core's ticket repository, as the board's ItemSource uses it."""

    def get(self, key: str) -> Any: ...

    def add_comment(self, key: str, origin: str, author: str, body: str, at: int) -> int: ...

    def link_blocks(self, prerequisite: str, dependent: str) -> None: ...


class Outbox(Protocol):
    """The core's outbox: queues board moves that the core sends to Jira."""

    def enqueue_transition(self, ticket_key: str, stage: str, actor: str, now: int) -> int: ...


SYNC_ACTION = "jira.sync"  # what the Jira notices offer to try again


class JiraItemSource:
    def __init__(self, *, agent_runner: api.AgentRunner, tickets: Tickets, outbox: Outbox, sync: BoardSync,
                 scratch_dir: str, model: str = "", actor: str = "api", origin: str = "user",
                 clock: Callable[[], float] = time.time,
                 notify: Callable[..., None] = lambda kind, message, action="": None, rest: Any = None):
        self._rest = rest  # JiraRest: when it holds credentials the sync reads Jira directly, with no agent run
        self._runner = agent_runner
        self._notify = notify  # raises a notice to the user when a sync fails
        self._tickets = tickets
        self._outbox = outbox
        self._sync = sync
        self._scratch = Path(scratch_dir)
        self._model = model
        self._actor = actor
        self._origin = origin
        self._clock = clock

    # --- the ItemSource contract ---------------------------------------------------------------------

    def list_items(self, workflow_id: str, query: Mapping[str, object]) -> list[api.Item]:
        """Sync the user's Jira tickets onto the board, then list the board's items for the workflow."""
        unknown = sorted(set(query) - {"boards"})
        if unknown:
            raise api.ContractError(f"filters are not supported by the Jira source yet: {', '.join(unknown)}",
                                    retryable=False)
        if workflow_id != DEFAULT_WORKFLOW:
            return []
        boards = [str(b) for b in query.get("boards") or ()]  # the Jira boards to read sprints from; none means all
        try:
            payload = self._sync.carry_workflow_statuses(self._read(boards))
        except api.ContractError as e:
            self._notify("error", f"Jira sync: {e.message}", action=SYNC_ACTION)
            raise
        try:
            self._sync.apply(payload, self._clock)
        except Exception as e:  # the board's sync raises its own error type; the contract asks for ContractError
            message = f"the Jira sync could not be applied to the board: {e}"
            self._notify("error", f"Jira sync: {message}", action=SYNC_ACTION)
            raise api.ContractError(message, retryable=False) from e
        items = [self.get_item(api.ItemRef(workflow_id, t["key"])) for t in payload["tickets"]]
        return [item for item in items if item is not None]

    def get_item(self, ref: api.ItemRef) -> api.Item | None:
        if ref.workflow_id != DEFAULT_WORKFLOW:
            return None
        ticket = self._tickets.get(ref.key)
        if ticket is None or ticket.removed:
            return None
        return api.Item(ref=ref, title=ticket.summary, state=ticket.stage or "",
                        fields={"jira_status": ticket.jira_status, "project": ticket.project_key})

    def set_state(self, ref: api.ItemRef, state: str) -> None:
        self._known(ref)
        self._outbox.enqueue_transition(ref.key, state, self._actor, int(self._clock()))

    def comment(self, ref: api.ItemRef, body: str) -> str:
        self._known(ref)
        return str(self._tickets.add_comment(ref.key, self._origin, self._actor, body, int(self._clock())))

    def link(self, blocker: api.ItemRef, dependent: api.ItemRef) -> None:
        self._known(blocker)
        self._known(dependent)
        self._tickets.link_blocks(blocker.key, dependent.key)

    # --- the read through the agent runner -----------------------------------------------------------

    def _read(self, boards: list[str] | None = None) -> dict:
        """Read Jira: over REST when credentials are saved, otherwise one agent run through the connector. Returns the
        validated sync payload. Only the REST read can be limited to boards: the connector does not return sprints."""
        if self._rest is not None and self._rest.configured():
            return self._rest.sync_payload(boards) if boards else self._rest.sync_payload()
        self._scratch.mkdir(parents=True, exist_ok=True)
        result = self._run_with_retries(lambda: self._runner.run(api.AgentRunRequest(
            agent=AGENT,
            prompt=sync_prompt(SYNC_JQL),
            system_prompt=SYSTEM_PROMPT,
            model=self._model,
            tools=(),                              # the plugin grants no engine tools
            workdir=None,                          # a read has no worktree; the run works in its run folder
            run_dir=str(self._scratch / "runs" / uuid.uuid4().hex),
            timeout_seconds=SYNC_TIMEOUT_SECONDS,
            external_tools=tuple(READ_TOOLS),      # the Atlassian connector's read tools, and nothing else
        )))
        return read_answer(result)

    @staticmethod
    def _run_with_retries(run, attempts: int = 3, pause_seconds: float = 5.0):
        """A connector that is still connecting when a run starts is retried; anything else is raised at once."""
        for attempt in range(1, attempts + 1):
            try:
                return run()
            except api.ContractError as e:
                if not e.retryable or attempt == attempts:
                    raise
                time.sleep(pause_seconds)

    def _known(self, ref: api.ItemRef) -> None:
        if self.get_item(ref) is None:
            raise api.ContractError(f"no item {ref.key} in workflow {ref.workflow_id}", retryable=False)
