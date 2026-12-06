"""Whether a ticket has passed regression on its current commit. Prod is deployed per sprint: see release.py."""

from __future__ import annotations

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.observer import DeployObserverService
from pokepod.application.ports.delivery import Workspace
from pokepod.domain.delivery.pipeline import prod_ready


class DeployService:
    def __init__(self, *, commands: TicketCommands, workspace: Workspace, observer: DeployObserverService):
        self._commands = commands
        self._workspace = workspace
        self._observer = observer

    def prod_ready(self, key: str) -> bool:
        head = self._workspace.branch_head(key)
        if head is None:
            return False
        return prod_ready(
            head, self._commands.approvals_since_stage(key, head, "regression"),
            self._commands.perf_requested(key), self._commands.approvals_since_stage(key, head, "performance"))
