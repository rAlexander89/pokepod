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

    @staticmethod
    def close_steps(plan) -> list[str]:
        """The steps closing this sprint takes, in order, as the progress panel lists them."""
        into = plan.target["name"] if plan.target else plan.create_name
        steps = [f"Create {plan.create_name}"] if plan.create_name else []
        steps += [f"Move {len(plan.keys)} ticket(s) to {into}"] if plan.keys else []
        steps += [JiraService.finish_step(plan.done_keys)] if plan.done_keys else []
        return steps + [f"Close {plan.sprint['name']}", "Read Jira back"]

    @staticmethod
    def finish_step(keys) -> str:
        return f"Move {len(keys)} Done ticket(s) to Done in Jira"

    def finish_tickets(self, keys: list[str], trail=None) -> None:
        """Move tickets to Done in Jira, by Jira's own transition call. Each outcome is noted; if any ticket could not be
        moved, this raises and says which. Used before a sprint closes, and on its own for a sprint that already has."""
        if self._sprints is None or not self._sprints.configured():
            raise BoardError("moving tickets to Done in Jira needs Jira connected: enter the site, email and API token in Settings")
        name = self.finish_step(keys)
        if trail:
            self._sprints.observe(trail.call)
            trail.start(name)
        try:
            note = self._finish_for_close(keys, stays_open=False)
            self._log.log(f"Jira: {note}")
            if trail:
                trail.done(name, note)
        except Exception as e:
            if trail:
                trail.fail(name, str(e))
            raise
        finally:
            if trail:
                self._sprints.observe(None)

    def close_sprint(self, plan, trail=None) -> None:
        """Close a sprint in Jira: create the next sprint if there is none, move the not-Done tickets into it, complete
        this one, then read Jira back. If anything before the close fails, the sprint is left open, so no ticket is
        stranded. `plan` is a ClosePlan. `trail` (optional) records each step and every request and answer for the page."""
        if self._sprints is None or not self._sprints.configured():
            error = "closing a sprint needs Jira connected: enter the site, email and API token in Settings"
            if trail:
                trail.finish(False, error)
            raise BoardError(error)
        steps = self.close_steps(plan)
        names = iter(steps)
        if trail:
            self._sprints.observe(trail.call)

        def step(fn, note=lambda result: ""):
            name = next(names)
            if trail:
                trail.start(name)
            try:
                result = fn()
            except Exception as e:
                if trail:
                    trail.fail(name, str(e))
                raise
            if trail:
                trail.done(name, note(result))
            return result

        try:
            target = plan.target
            if plan.create_name:
                created = step(lambda: self._sprints.create_sprint(plan.create_name, plan.board_id),
                               lambda c: f"created sprint {c['id']}")
                target = {"id": created["id"], "name": created["name"] or plan.create_name}
                self._log.log(f"created {target['name']} in Jira")
            if plan.keys:
                def move():
                    moved = self._tracker.move_tickets_to_sprint(plan.keys, target["id"])
                    left = sorted(set(plan.keys) - set(moved))
                    if left:
                        raise BoardError(f"{', '.join(left)} did not move to {target['name']}; "
                                         f"{plan.sprint['name']} stays open")
                    return moved
                moved = step(move, lambda m: f"moved {', '.join(m)} through the Atlassian connector")
                self._log.log(f"moved {len(moved)} ticket(s) to {target['name']}: {', '.join(moved)}")
            if plan.done_keys:
                step(lambda: self._finish_for_close(plan.done_keys), lambda note: note)
            step(lambda: self._sprints.complete_sprint(plan.sprint["id"]), lambda _: "Jira closed it")
            self._log.log(f"closed {plan.sprint['name']} in Jira")
            step(self.sync, lambda _: "the board now matches Jira")  # reads the sprint back as closed first
        except Exception as e:
            if trail:
                trail.finish(False, str(e))
            raise
        finally:
            if trail:
                self._sprints.observe(None)
        if trail:
            trail.finish(True)

    def _finish_for_close(self, keys: list[str], stays_open: bool = True) -> str:
        """Move the tickets to Done in Jira and remember it. Raises, naming each ticket that could not be moved."""
        results = self._sprints.finish_issues(list(keys))
        bad = {k: v for k, v in results.items() if v not in ("moved", "already done")}
        if bad:
            raise BoardError("; ".join(f"{k}: {v}" for k, v in sorted(bad.items())) + ("; the sprint stays open" if stays_open else ""))
        for k in keys:
            self._commands.record_note(k, "wf", "observe", "jira:done", once=True)
        moved = sum(1 for v in results.values() if v == "moved")
        return f"{moved} moved to Done, {len(keys) - moved} already Done in Jira"

    def move_to_sprint(self, key: str, sprint: dict) -> None:
        self._tracker.move_to_sprint(key, sprint["id"])
        self._log.log(f"{key}: moved to {sprint['name']} in Jira")
        self.sync()
