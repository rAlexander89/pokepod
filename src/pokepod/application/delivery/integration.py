"""pp-dev: try each ticket that passed QA together with the others, before any of them is dispatched.

pp-dev is a local branch that is never pushed. It is rebuilt from main every time, so it holds nothing but main and
the tickets being tried. When two tickets collide, or the tests fail on the combination, the person is told; nothing
is fixed for them, because fixing one ticket on top of another would put the other's commits in its pull request.
"""

from __future__ import annotations

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import TestRunner, Workspace
from pokepod.application.ports.notifications import NoticeSink
from pokepod.domain.delivery.branches import PP_DEV
from pokepod.domain.delivery.roles import missing_approvals

HARNESS = "harness"
NOTE = "ppdev"  # the ticket history note that says which commit passed in pp-dev


def passed_note(head: str) -> str:
    return f"ok:{head}"


class IntegrationService:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, workspace: Workspace, tests: TestRunner,
                 notices: NoticeSink):
        self._commands = commands
        self._queries = queries
        self._workspace = workspace
        self._tests = tests
        self._notices = notices

    def _split(self) -> tuple[list[str], list[str]]:
        """(waiting to be tried, already passed at their current commit), among the QA-approved tickets."""
        waiting, passed = [], []
        for row in self._queries.keys_in_stages(("qa_approved", "ready_to_dispatch", "dispatched")):
            key = row["key"]
            head = self._workspace.branch_head(key)
            if head is None:
                continue
            if row["stage"] != "qa_approved":
                passed.append(key)
            elif not self._commands.get(key).flags:  # a flag means it is waiting for the person
                waiting.append(key)
        return waiting, passed

    def pending(self) -> list[str]:
        return self._split()[0]

    def try_ticket(self, key: str, test_cmd: str) -> bool:
        """Merge the ticket into pp-dev with the tickets already there and run the tests. True when it passes."""
        head = self._workspace.branch_head(key)
        missing = missing_approvals(self._commands.approvals_at(key, head))
        if missing:
            return self._tell(key, f"{key} at {head[:8]} is missing approval from {', '.join(sorted(missing))}.")
        _, passed = self._split()
        try:
            result = self._workspace.build_pp_dev(key, [k for k in passed if k != key])
        except RuntimeError as e:
            return self._tell(key, f"could not build {PP_DEV} for {key}: {e}")
        if result.files:
            other = ", ".join(result.collides_with) or "main"
            return self._tell(key, f"{key} collides with {other} in {', '.join(result.files)}.")
        under = ", ".join(result.included) or "main alone"
        if not test_cmd:
            return self._tell(key, f"{key} cannot be tried in {PP_DEV}: no test command is configured.")
        outcome = self._tests.run(PP_DEV, test_cmd)
        if not outcome.ok:
            return self._tell(key, f"Tests fail in {PP_DEV} with {key} on top of {under}: {outcome.output[-500:]}")
        self._commands.record_note(key, HARNESS, NOTE, passed_note(head), once=True)
        self._commands.move_stage(key, "ready_to_dispatch", HARNESS, f"passed in {PP_DEV} at {head[:8]}")
        return True

    def _tell(self, key: str, message: str) -> bool:
        self._commands.set_flag(key, "needs-human", HARNESS, message)
        self._commands.add_comment(key, HARNESS, message)
        self._notices.raise_notice("warning", PP_DEV, message, ticket=key, stage="qa_approved")
        return False
