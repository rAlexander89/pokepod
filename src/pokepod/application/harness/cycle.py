"""One cycle of the auto loop: read Jira if it changed, see which dispatched pull requests the org merged, write and run
PokeRuns, link, advance, and start a pass when a ticket is ready.

The loop itself (waiting, waking on a webhook) belongs to the entrypoint. This is what one wake-up does.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from pokepod.application.delivery.integration import IntegrationService
from pokepod.application.delivery.publish import PublishBlocked, PublishService
from pokepod.application.delivery.review import ReviewDesk
from pokepod.application.harness.jira import JiraService
from pokepod.application.harness.passes import PassService
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.harness import ActivityLog, TaskRunner
from pokepod.application.ports.persistence import PauseState
from pokepod.application.settings import Settings


@dataclass(frozen=True)
class BackgroundWork:
    """The long actions a cycle may start. Each opens its own board session, so it can run on another thread."""
    jira_sync: Callable[[], None]
    link_pending: Callable[[list[tuple[str, str]]], None]
    run_pass: Callable[[], None]
    pokerun: Callable[[str], None]
    auto_pass: Callable[[], None]  # a pass that starts only what the automation settings allow
    explain: Callable[[str], None] = lambda key: None  # the prediction agent says why a finished ticket was off
    intake: Callable[[str], None] = lambda key: None  # step 0: which planners and reviews a new ticket needs
    review: Callable[[str], None] = lambda key: None  # after a merge: was the plan and the work the right size


class HarnessCycle:
    def __init__(self, *, settings: Settings, pause: PauseState, queries: BoardQueries, passes: PassService,
                 jira: JiraService, integration: IntegrationService,
                 publish: PublishService, tasks: TaskRunner, work: BackgroundWork, log: ActivityLog,
                 reviews: ReviewDesk | None = None, predictions=None, send_telemetry: Callable[[], int] = lambda: 0):
        self._predictions = predictions
        self._send_telemetry = send_telemetry
        self._settings = settings
        self._pause = pause
        self._queries = queries
        self._passes = passes
        self._jira = jira
        self._integration = integration
        self._publish = publish
        self._reviews = reviews
        self._tasks = tasks
        self._work = work
        self._log = log

    def observe(self) -> None:
        """Read the tickets' pull requests: one that was merged or closed stops its ticket's work at once. Then the open ones'
        reviews. Read-only on the forge."""
        for key, outcome in self._publish.settle():
            self._log.log({"merged": f"{key}: the org merged its pull request: done",
                           "closed": f"{key}: its pull request was closed without merging: work stopped, flagged for you",
                           "reopened": f"{key}: its pull request was reopened"}[outcome])
        if self._reviews is not None:
            for key in self._reviews.observe():
                self._log.log(f"{key}: new review comments on its pull request")
            for problem in self._reviews.problems:
                self._log.log(f"could not read review feedback: {problem}")
        if self._settings.pr_replies != "auto" or not self._settings.automation.runs("pr_agent"):
            return  # pushes to an open pull request wait for the person's Update PR / Update branch button
        for key in self._publish.refreshable():  # behind main or conflicting: merge main in and push it
            try:
                self._publish.keep_current(key, confirm=True)
                self._log.log(f"{key}: brought its open pull request up to date with main")
            except PublishBlocked as e:
                self._log.log(f"{key}: not updated: {e}")
        for key in self._publish.awaiting_update():  # another round passed the internal pipeline: push it to the open PR
            try:
                self._publish.open_pull_request(key, confirm=True)
                self._log.log(f"{key}: pushed the changes to its open pull request")
            except PublishBlocked as e:
                self._log.log(f"{key}: not pushed: {e}")

    def _start_intake(self) -> None:
        try:
            key = self._passes.next_intake()
            if key and self._tasks.start(f"intake for {key}", lambda k=key: self._work.intake(k)):
                self._log.log(f"{key}: intake is deciding which planners it needs")
        except Exception as e:  # it only saves planning runs: never stop the pass for it
            self._log.log(f"intake did not start: {e}")

    def _start_review(self) -> None:
        try:
            key = self._passes.next_review()
            if key and self._tasks.start(f"work review for {key}", lambda k=key: self._work.review(k)):
                self._log.log(f"{key}: reviewing how the planned work went")
        except Exception as e:  # it only measures: never stop the pass for it
            self._log.log(f"the work review did not start: {e}")

    def _grade(self) -> None:
        """Grade the predictions of tickets that ended, have the prediction agent say why, and send what may be sent.
        This is bookkeeping: whatever goes wrong in it, the pass carries on."""
        if self._predictions is None:
            return
        try:
            self._grade_ended()
        except Exception as e:
            self._log.log(f"token predictions were not graded: {e}")
        try:
            self._send_telemetry()
        except Exception:
            pass  # sharing is a favour to us: a failure says nothing, and the record stays here for next time

    def _grade_ended(self) -> None:
        for key, outcome in self._predictions.finalize():
            self._log.log(f"{key}: token prediction graded ({outcome})")
        waiting = self._predictions.awaiting_explanation()
        if waiting and self._settings.repos and self._settings.claude_code_access and not self._tasks.busy():
            key = waiting[0]
            if self._tasks.start(f"token prediction for {key}", lambda k=key: self._work.explain(k)):
                self._predictions.note_explaining(key)  # once: a failed explanation is not retried every pass

    def run_once(self, *, jira_changed: bool) -> bool:
        """One wake-up. Returns True if a Jira change is still waiting to be read (the sync could not start)."""
        s = self._settings
        if self._pause.is_paused():
            return jira_changed  # paused: no Jira, merge, GitHub, or agent work starts
        still_changed = jira_changed
        if jira_changed and s.claude_code_access:
            still_changed = not self._tasks.start("jira sync", self._work.jira_sync)  # busy: try again next time
        if s.repos:
            try:
                self._integration.write_plans(s.test_cmd)  # written and shown whether or not anything runs by itself
            except (RuntimeError, OSError) as e:
                self._log.log(f"could not write a PokeRun plan: {e}")
        automation = s.automation
        if s.repos:
            try:  # read-only, whatever is automatic: a merge the person is not told about leaves the ticket open for good
                self.observe()
            except Exception as e:  # GitHub being down or signed out must not stop the work that stays on this machine
                self._log.log(f"could not read the pull requests: {e}")
        self._grade()
        if s.repos and s.claude_code_access and not self._tasks.busy():
            self._start_intake()  # step 0, whatever is automatic: a new ticket is sorted before anyone plans it
        if s.repos and s.claude_code_access and not self._tasks.busy():
            self._start_review()  # also whatever is automatic: it only reads a merged ticket
        if not (automation.on and s.repos and s.claude_code_access):
            return still_changed
        if self._tasks.busy():
            return still_changed
        untried = [k for k in self._integration.runnable(s.test_cmd) if self._passes.may_try(k, automation)] \
            if automation.runs("pp_dev") else []
        if untried:
            key = untried[0]  # one at a time: each is tried on top of those that already passed
            if self._tasks.start(f"PokeRun for {key}", lambda k=key: self._work.pokerun(k)):
                self._passes.note_auto_start(key, "pp-dev")
            return still_changed
        pending = self._jira.pending_links()
        if pending and s.claude_code_access:
            self._tasks.start("link tickets in Jira", lambda pairs=pending: self._work.link_pending(pairs))
        self._passes.advance(automation)
        # Nothing is pushed or merged from here: a pull request goes out only when the person dispatches it.
        if self._passes.ready(automation):
            self._tasks.start("auto pass", self._work.auto_pass)
        return still_changed
