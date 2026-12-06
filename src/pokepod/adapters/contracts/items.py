"""The board as an ItemSource. An item is a ticket; its state is the internal stage. Writes to the tracker go
through the outbox, so the tracker agent sends them, as it does today."""

from __future__ import annotations

from typing import Callable, Mapping

from pokepod import plugin_api as api
from pokepod.application.ports.board import BoardQueries, OutboxQueue, TicketRepository

DEFAULT_WORKFLOW = api.DEFAULT_WORKFLOW_ID  # the only workflow until workflow scoping reaches the commands


class BoardItemSource:
    def __init__(self, tickets: TicketRepository, queries: BoardQueries, outbox: OutboxQueue,
                 clock: Callable[[], float], actor: str, origin: str = "agent"):
        self._tickets = tickets
        self._queries = queries
        self._outbox = outbox
        self._clock = clock
        self._actor = actor
        self._origin = origin

    def list_items(self, workflow_id: str, query: Mapping[str, object]) -> list[api.Item]:
        if query:
            raise api.ContractError("filters are not supported by the board yet", retryable=False)
        if workflow_id != DEFAULT_WORKFLOW:
            return []
        return [api.Item(ref=api.ItemRef(DEFAULT_WORKFLOW, row["key"]), title=row["summary"] or "",
                         state=row["stage"] or "", fields={"jira_status": row["jira_status"]})
                for row in self._queries.active_board()]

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

    def _known(self, ref: api.ItemRef) -> None:
        if self.get_item(ref) is None:
            raise api.ContractError(f"no item {ref.key} in workflow {ref.workflow_id}", retryable=False)
