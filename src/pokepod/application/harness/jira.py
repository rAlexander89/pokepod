"""Jira work: read it into the board, send queued moves, link blocking tickets, and move tickets into a sprint.

Jira is reached only through the Tracker port, which runs in the user's own session. Every write goes through
the outbox, which decides what to send and records what happened.
"""

from __future__ import annotations

from typing import Callable

from pokepod import plugin_api as api
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.harness import ActivityLog, Tracker
from pokepod.application.tracker.outbox import OutboxService
from pokepod.domain.board.errors import BoardError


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
    def read_step(sprint_name: str) -> str:
        return f"Read {sprint_name}'s tickets from Jira"

    @staticmethod
    def walk_step(key: str) -> str:
        return f"Walk {key} to Done"

    @staticmethod
    def finish_steps(sprint_name: str, keys) -> list[str]:
        """Read the sprint's tickets, then one step per Done ticket to walk it through Jira's workflow to Done."""
        return [JiraService.read_step(sprint_name)] + [JiraService.walk_step(k) for k in keys]

    @staticmethod
    def close_steps(plan) -> list[str]:
        """The steps closing this sprint takes, in order, as the progress panel lists them."""
        into = plan.target["name"] if plan.target else plan.create_name
        steps = JiraService.finish_steps(plan.sprint["name"], plan.done_keys) if plan.done_keys else []
        steps += [f"Create {plan.create_name}"] if plan.create_name else []
        steps += [f"Move {len(plan.keys)} ticket(s) to {into}"] if plan.keys else []
        return steps + [f"Close {plan.sprint['name']}", "Read Jira back"]

    @staticmethod
    def _dispositions(issues: list[dict]) -> str:
        """How the sprint's tickets stand in Jira, in a line: each status and how many are in it."""
        if not issues:
            return "no tickets found"
        counts: dict[str, int] = {}
        for i in issues:
            counts[i["status"]] = counts.get(i["status"], 0) + 1
        done = sum(1 for i in issues if i["category"] == "done")
        return (f"{len(issues)} ticket(s): " + ", ".join(f"{n} \u00d7 {name}" for name, n in counts.items())
                + f"; {done} already Done")

    def _walk(self, key: str, stays_open: bool = True) -> str:
        """Walk one ticket to Done in Jira and remember it. Raises, naming the ticket and why, if it cannot be."""
        result = self._sprints.finish_issue(key)
        if result["outcome"] not in ("moved", "already done"):
            raise BoardError(f"{key}: {result['outcome']}" + ("; the sprint stays open" if stays_open else ""))
        self._commands.record_note(key, "pokepod", "observe", "jira:done", once=True)
        path = " \u2192 ".join(result.get("path") or [])
        self._log.log(f"Jira: {key} {result['outcome']}: {path}")
        return path if result["outcome"] == "moved" else "already Done in Jira"

    def finish_tickets(self, sprint: dict, keys: list[str], trail=None) -> None:
        """Read a sprint's tickets from Jira, then walk each Done ticket through the workflow to Done. Used on its own for
        a sprint that has already closed. Stops at the first ticket that cannot be walked, and says why."""
        if self._sprints is None or not self._sprints.configured():
            raise BoardError("moving tickets to Done in Jira needs Jira connected: enter the site, email and API token in Settings")
        self._run_steps(self.finish_steps(sprint["name"], keys), trail,
                        lambda step: self._finish_into(step, sprint, keys, stays_open=False))

    def _finish_into(self, step, sprint: dict, keys: list[str], stays_open: bool = True) -> None:
        step(lambda: self._sprints.sprint_issues(sprint["id"]), self._dispositions)
        for key in keys:
            step(lambda key=key: self._walk(key, stays_open=stays_open), lambda path: path)

    def _run_steps(self, names, trail, body) -> None:
        """Run `body(step)`, where each call of `step(fn, note)` is the next named step, recorded on the trail."""
        it = iter(names)
        if trail:
            self._sprints.observe(trail.call)

        def step(fn, note=lambda result: ""):
            name = next(it)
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
            body(step)
        except Exception as e:
            if trail:
                trail.finish(False, str(e))
            raise
        finally:
            if trail:
                self._sprints.observe(None)
        if trail:
            trail.finish(True)

    def close_sprint(self, plan, trail=None) -> None:
        """Close a sprint in Jira: read its tickets and walk each Done one through the workflow to Done, create the next
        sprint if there is none, move the not-Done tickets into it, complete this one, then read Jira back. If anything
        before the close fails, the sprint is left open, so no ticket is stranded. `plan` is a ClosePlan. `trail`
        (optional) records each step and every request and answer for the page."""
        if self._sprints is None or not self._sprints.configured():
            error = "closing a sprint needs Jira connected: enter the site, email and API token in Settings"
            if trail:
                trail.finish(False, error)
            raise BoardError(error)

        def body(step):
            if plan.done_keys:
                self._finish_into(step, plan.sprint, plan.done_keys)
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
            step(lambda: self._sprints.complete_sprint(plan.sprint["id"]), lambda _: "Jira closed it")
            self._log.log(f"closed {plan.sprint['name']} in Jira")
            step(self.sync, lambda _: "the board now matches Jira")  # reads the sprint back as closed first

        self._run_steps(self.close_steps(plan), trail, body)

    def move_to_sprint(self, key: str, sprint: dict) -> None:
        self._tracker.move_to_sprint(key, sprint["id"])
        self._log.log(f"{key}: moved to {sprint['name']} in Jira")
        self.sync()
