"""A pass of the loop: advance the tickets the harness moves, then run the agent for each ticket that needs one."""

from __future__ import annotations

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.pipeline import PipelineService
from pokepod.application.execution.agent import AgentRunService
from pokepod.application.ports.harness import ActivityLog, RunLock
from pokepod.application.settings import Settings
from pokepod.domain.delivery import review
from pokepod.domain.execution.agent_run import AgentResult
from pokepod.application.delivery import workflow


class PassService:
    def __init__(self, *, pipeline: PipelineService, commands: TicketCommands, agents: AgentRunService,
                 settings: Settings, log: ActivityLog, runner_secret: str = "", notices=None,
                 run_lock: RunLock | None = None):
        self._pipeline = pipeline
        self._commands = commands
        self._agents = agents
        self._settings = settings
        self._log = log
        self._runner_secret = runner_secret
        self._notices = notices
        self._run_lock = run_lock

    def run_agent(self, role: str, key: str):
        """Run one agent on a ticket. Only one run per ticket at a time, across every process: a second start while a
        run is in progress does nothing, so two loops (or a loop and a Run again click) never run the same ticket twice."""
        if self._run_lock is not None and not self._run_lock.acquire(key):
            self._log.log(f"{key}: a run is already in progress, so this {role} run was not started")
            return AgentResult(key, "", role, None)
        try:
            return self._run_agent(role, key)
        finally:
            if self._run_lock is not None:
                self._run_lock.release(key)

    def _run_agent(self, role: str, key: str):
        s = self._settings
        try:
            res = self._agents.run(
                role, key, access=s.claude_code_access, model=s.model, test_cmd=s.test_cmd, app_cmd=s.app_cmd,
                app_url=s.app_url, bot_domain=s.bot_domain, bot_credentials=s.bot_credentials,
                runner_secret=self._runner_secret, commands=s.commands_for(role), command_timeout=s.command_timeout)
        except Exception as e:
            self._error(key, role, f"the {role} run could not start: {e}")
            raise
        run = res.run
        if (run is None or run.exit_code != 0 or run.timed_out) and review.ended(self._commands.last_note(key, review.ENDED)):
            self._log.log(f"{key}: the {role} run was stopped because the pull request ended")
            return res  # not a failure: it was stopped on purpose
        if run is not None and run.exit_code == 0 and not run.timed_out and self._notices is not None:
            try:  # it worked this time: what stopped an earlier run of this role on this ticket is no longer in the way
                self._notices.resolve_ticket_run(f"{role} run", key)
            except Exception:
                pass  # clearing a notice must never fail a run
        if run is None or run.exit_code != 0 or run.timed_out:
            what = "timed out" if run is not None and run.timed_out else "failed" + (
                f" (exit {run.exit_code})" if run is not None else "")
            self._error(key, role, f"the {role} run {what}")
        return res

    def _error(self, key: str, role: str, message: str) -> None:
        """An error record that says where it came from: the ticket, its stage, who runs there, where it can go."""
        if self._notices is None:
            return
        ticket = self._commands.get(key)
        stage = str(ticket.stage) if ticket is not None and ticket.stage else ""
        ctx = workflow.stage_context(stage)
        where = f" at {stage} (runs {', '.join(ctx['runs']) or 'the harness'}; can move to {', '.join(ctx['next']) or 'nowhere'})" if stage else ""
        try:
            self._notices.raise_notice("error", f"{role} run", f"{key}{where}: {message}", ticket=key, stage=stage)
        except Exception:
            pass  # recording an error must never stop the pass

    def plan(self, dry_run: bool = True) -> list[dict]:
        """One pass over the board: the role for each ticket that needs one.

        dry_run lists the work without running it. While work is paused, nothing is listed or run.
        """
        actions: list[dict] = []
        for planned in self._pipeline.plan_pass():
            action = planned.to_dict()
            if planned.flag_needs_human:
                if not dry_run:
                    self._commands.set_flag(planned.key, "needs-human", "harness", planned.skipped)
            elif planned.skipped is None and not dry_run:
                if planned.stage == "ready_for_dev":
                    self._commands.move_stage(planned.key, "in_dev", "dev", "dev pickup")
                    action["stage"] = "in_dev"
                res = self.run_agent(planned.role, planned.key)
                action["exit_code"] = res.run.exit_code if res.run else None
            actions.append(action)
        for planned in self._pipeline.plan_triage():
            action = planned.to_dict()
            if not dry_run:
                res = self.run_agent("triage", planned.key)
                action["exit_code"] = res.run.exit_code if res.run else None
            actions.append(action)
        return actions

    def ready(self) -> bool:
        """True when a pass would run an agent."""
        try:
            return any(not a.get("skipped") for a in self.plan(dry_run=True))
        except Exception:
            return False

    def advance(self) -> list[str]:
        moved = self._pipeline.advance()
        for key in moved:
            self._log.log(f"{key}: moved on by the harness")
        return moved

    def run_pass(self) -> list[dict]:
        """Advance what needs no agent, then run the agents. Logs what happened."""
        self.advance()
        actions = self.plan(dry_run=False)
        for a in actions:
            self._log.log(f"{a['key']}: {a['role']} on {a['stage']}"
                          + (f" -> {a['skipped']}" if a.get("skipped") else f" (exit {a.get('exit_code')})"))
        if not actions:
            self._log.log("nothing to run: no ticket is waiting for an agent")
        return actions
