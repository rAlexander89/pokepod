"""Jira work: read it into the board, send queued moves, link blocking tickets, and move tickets into a sprint.

Jira is reached only through the Tracker port, which runs in the user's own session. Every write goes through
the outbox, which decides what to send and records what happened.
"""

from __future__ import annotations

from typing import Callable

from wf import plugin_api as api
from wf.application.board.tickets import TicketCommands
from wf.application.ports.board import BoardQueries
from wf.application.ports.harness import ActivityLog, Tracker
from wf.application.tracker.outbox import OutboxService
from wf.domain.board.errors import BoardError


class JiraService:
    def __init__(self, *, tracker: Tracker, items: api.ItemSource, queries: BoardQueries, commands: TicketCommands,
                 outbox: OutboxService, log: ActivityLog, clock: Callable[[], float], sprints=None, board_sync=None):
        self._tracker = tracker
        self._sprints = sprints  # the SprintManager: reads, creates and closes sprints in Jira
        self._board_sync = board_sync  # applies a sync payload to the board: apply(data, clock)
        self._items = items
        self._queries = queries
        self._commands = commands
        self._outbox = outbox
        self._log = log
        self._clock = clock

    def sync(self) -> None:
        """Read the user's tickets from Jira and apply them to the board, through the Jira item source.

        Without the Jira plugin the source refuses with the reason. A contract error is raised as a board error, so
        the web app and the CLI show it the way they show every other board refusal.
        """
        self.reconcile_sprints()
        try:
            items = self._items.list_items(api.DEFAULT_WORKFLOW_ID, {})
        except api.ContractError as e:
            raise BoardError(e.message) from e
        self._log.log(f"synced {len(items)} ticket(s) from Jira")

    def reconcile_sprints(self) -> None:
        """Record sprints that Jira has started or closed since the last sync. The ticket read only sees open sprints,
        so without this a closed sprint stays "active" here and its tickets are dropped as having left it. It needs
        the Jira REST credentials; without them it does nothing."""
        if self._sprints is None or self._board_sync is None or not self._sprints.configured():
            return
        for row in self._queries.sprint_rows():
            if row["state"] == "closed":
                continue
            try:
                fresh = self._sprints.get_sprint(row["id"])
            except Exception as e:  # one sprint that cannot be read must not stop the sync
                self._log.log(f"could not read {row['name']} from Jira: {e}")
                continue
            if fresh["state"] and fresh["state"] != row["state"]:
                self._board_sync.apply({"kind": "past", "sprints": [fresh]}, self._clock)
                self._log.log(f"{row['name']} is {fresh['state']} in Jira")

    def send_queued(self) -> None:
        """Send the moves waiting in the outbox: read Jira's state, plan, send, and record the results."""
        items = self._outbox.pending()
        if not items:
            self._log.log("nothing queued for Jira")
            return
        observed = self._tracker.fetch_observations(sorted({i["ticket_key"] for i in items}))
        plan = self._outbox.plan(observed)
        for skipped in plan.get("need", []):
            self._log.log(f"{skipped}: Jira state not read; not sent")
        sends = [{"id": i["id"], "key": i["key"], "transition_id": i["transition_id"], "to_status": i["to_status"]}
                 for i in plan["send"]]
        for s in sends:
            self._log.log(f"will move {s['key']} to {s['to_status']}")
        results = self._tracker.execute_sends(sends)
        if results:
            self._log.log(f"Jira: {self._outbox.ack(results)}")

    def pending_links(self) -> list[tuple[str, str]]:
        return self._commands.pending_links()

    def link_pending(self, pairs: list[tuple[str, str]]) -> None:
        """Create the blocking links in Jira, then mark them as sent."""
        linked = self._tracker.create_blocking_links(pairs)
        self._commands.mark_linked(linked)
        self._log.log(f"linked in Jira: {', '.join(f'{p} blocks {d}' for p, d in linked)}")

    def active_sprint(self) -> dict | None:
        return self._queries.active_sprint()

    def move_tickets_to_sprint(self, keys: list[str], sprint: dict) -> None:
        moved = self._tracker.move_tickets_to_sprint(keys, sprint["id"])
        self._log.log(f"moved {len(moved)} ticket(s) to {sprint['name']} in Jira: {', '.join(moved)}")
        self.sync()

    def close_sprint(self, plan) -> None:
        """Close a sprint in Jira: create the next sprint if there is none, move the not-Done tickets into it, complete
        this one, then read Jira back. If anything before the close fails, the sprint is left open, so no ticket is
        stranded. `plan` is a ClosePlan."""
        if self._sprints is None or not self._sprints.configured():
            raise BoardError("closing a sprint needs Jira connected: enter the site, email and API token on the Sprints page")
        target = plan.target
        if plan.create_name:
            created = self._sprints.create_sprint(plan.create_name, plan.board_id)
            target = {"id": created["id"], "name": created["name"] or plan.create_name}
            self._log.log(f"created {target['name']} in Jira")
        if plan.keys:
            moved = self._tracker.move_tickets_to_sprint(plan.keys, target["id"])
            left = sorted(set(plan.keys) - set(moved))
            if left:
                raise BoardError(f"{', '.join(left)} did not move to {target['name']}; "
                                 f"{plan.sprint['name']} stays open")
            self._log.log(f"moved {len(moved)} ticket(s) to {target['name']}: {', '.join(moved)}")
        self._sprints.complete_sprint(plan.sprint["id"])
        self._log.log(f"closed {plan.sprint['name']} in Jira")
        self.sync()  # reads the sprint back as closed first, so its tickets are not dropped

    def move_to_sprint(self, key: str, sprint: dict) -> None:
        self._tracker.move_to_sprint(key, sprint["id"])
        self._log.log(f"{key}: moved to {sprint['name']} in Jira")
        self.sync()
