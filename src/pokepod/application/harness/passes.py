"""A pass of the loop: advance the tickets the harness moves, then run the agent for each ticket that needs one."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Callable

from pokepod.domain.board import flag_card
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.pipeline import PipelineService
from pokepod.application.execution.agent import AgentRunService
from pokepod.application.harness.inflight import RUNS, InFlight
from pokepod.application.ports.harness import ActivityLog, RunLock
from pokepod.application.settings import Settings
from pokepod.domain.delivery import review
from pokepod.domain.shared.automation import Automation
from pokepod.domain.shared.concurrency import Limits
from pokepod.domain.execution.agent_run import AgentResult
from pokepod.application.delivery import workflow


class PassService:
    def __init__(self, *, predictions=None, pipeline: PipelineService, commands: TicketCommands, agents: AgentRunService,
                 settings: Settings, log: ActivityLog, runner_secret: str = "", notices=None,
                 run_lock: RunLock | None = None, clock: Callable[[], float] = lambda: 0.0, inflight: InFlight = RUNS,
                 fresh: Callable[[], AbstractContextManager["PassService"]] | None = None,
                 repo_of: Callable[[str], str] | None = None):
        self._repo_of = repo_of  # the repo a ticket is worked in, when several are linked
        self._pipeline = pipeline
        self._commands = commands
        self._agents = agents
        self._settings = settings
        self._log = log
        self._runner_secret = runner_secret
        self._notices = notices
        self._run_lock = run_lock
        self._clock = clock
        self._inflight = inflight
        self._predictions = predictions
        self._fresh = fresh  # a pass service on its own board session: what a run on another thread uses

    def _limits(self) -> Limits:
        return getattr(self._settings, "limits", None) or Limits()

    def run_agent(self, role: str, key: str, *, auto: bool = False):
        """Run one agent, then what its run calls for straight away: the token prediction for a plan it finished, or dev
        again on the model it changed to."""
        switched = self._switch_count(key) if str(role) == "dev" else 0
        result = self._run_alone(role, key, auto=auto)
        run = result.run
        if self._predictions is None or run is None or run.exit_code != 0 or run.timed_out or self._pipeline.paused():
            return result
        if str(role) == "dev":
            ticket = self._commands.get(key)
            if self._switch_count(key) > switched and ticket is not None and ticket.stage in ("ready_for_dev", "in_dev"):
                return self.run_agent(role, key, auto=auto)  # bounded: a ticket allows only a few changes
        elif str(role) != "estimator":
            try:
                if self._predictions.needs_prediction(key):
                    self._run_alone("estimator", key, auto=auto)
            except Exception as e:  # a prediction that could not run never fails the plan; the ticket offers another try
                self._log.log(f"{key}: the token prediction did not run: {e}")
        return result

    def _switch_count(self, key: str) -> int:
        try:
            return len(self._predictions.switches(key)) if self._predictions else 0
        except Exception as e:
            self._log.log(f"{key}: could not read the model switches: {e}")
            return 0

    def _run_alone(self, role: str, key: str, *, auto: bool = False):
        """Run one agent on a ticket. Only one run per ticket at a time, across every process: a second start while a
        run is in progress does nothing, so two loops (or a loop and a Run again click) never run the same ticket twice."""
        if self._run_lock is not None and not self._run_lock.acquire(key):
            self._log.log(f"{key}: a run is already in progress, so this {role} run was not started")
            return AgentResult(key, "", role, None)
        try:
            slot, why = self._inflight.begin(str(role), key, self._limits(), self._clock())
            if slot is None:
                self._log.log(f"{key}: the {role} run was not started: {why}")
                return AgentResult(key, "", role, None)
            try:
                if not auto:
                    self._note_research(role, key)
                return self._run_agent(role, key, slot.slot, auto)
            finally:
                self._inflight.end(slot)
        finally:
            if self._run_lock is not None:
                self._run_lock.release(key)

    def _note_research(self, role: str, key: str) -> None:
        """A person started planning: the loop may finish the round they started."""
        if str(role) not in ("product", "staff"):
            return
        ticket = self._commands.get(key)
        if ticket is not None and ticket.stage == "in_refinement" and not self._pipeline.research_started(key):
            self._commands.record_note(key, "user", "research_started", "planning started by you")

    def next_intake(self) -> str | None:
        return self._pipeline.next_intake()

    def next_review(self) -> str | None:
        return self._pipeline.next_review()

    def note_auto_start(self, key: str, what: str) -> None:
        self._commands.record_note(key, "harness", "auto_start", what)

    def may_try(self, key: str, automation: Automation) -> bool:
        return self._pipeline.may_try(key, automation)

    def _run_agent(self, role: str, key: str, slot: int = 0, auto: bool = False):
        s = self._settings if self._repo_of is None else self._settings.for_repo(self._repo_of(key))
        try:
            res = self._agents.run(
                role, key, auto=auto, access=s.claude_code_access, model=s.model, test_cmd=s.test_cmd, app_cmd=s.app_cmd,
                app_url=s.app_url, bot_domain=s.bot_domain, bot_credentials=s.bot_credentials,
                runner_secret=self._runner_secret, commands=s.commands_for(role), command_timeout=s.command_timeout,
                browser={"globs": list(s.frontend_globs), "threshold": s.browser_threshold, "large": s.browser_large_change},
                app_port=getattr(s, "app_base_port", 0) + slot if getattr(s, "app_base_port", 0) else 0,
                apps=getattr(s, "apps", ()), apps_unset=getattr(s, "apps_unset", ()),
                app_candidates=getattr(s, "app_candidates", ()), app_answers=getattr(s, "app_answers", ()), app_notes=getattr(s, "app_notes", ()),
                account_env=s.app_accounts() if getattr(s, "app_accounts", None) else None,
                app_run=s.app_run() if getattr(s, "app_run", None) else None)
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

    def plan(self, dry_run: bool = True, automation: Automation | None = None) -> list[dict]:
        """One pass over the board: the role for each ticket that needs one.

        dry_run lists the work without running it. While work is paused, nothing is listed or run. The runs go side by
        side up to the limits in Settings (one at a time by default), each on its own board session and worktree; a
        run that fails does not stop the others. With `automation` (the loop's pass) only the automatic steps run, on
        the tickets the loop owns; without it a person asked, and every step runs.
        """
        limits = self._limits()
        running = self._inflight.pairs()
        actions: list[dict] = []
        batch: list[dict] = []
        for planned in self._pipeline.plan_pass(limits, running, automation):
            action = planned.to_dict()
            if planned.flag_needs_human:
                if not dry_run:
                    self._commands.set_flag(planned.key, "needs-human", "harness", planned.skipped, card=flag_card.of(
                        "question", planned.skipped,
                        "Tell the agent what to do differently, or send the ticket back. Either way it gets fresh tries."))
            elif planned.skipped is None and not dry_run:
                if planned.stage == "ready_for_dev":
                    self._commands.move_stage(planned.key, "in_dev", "dev", "dev pickup")
                    action["stage"] = "in_dev"
                batch.append(action)
            actions.append(action)
        self._execute(batch, auto=automation is not None)
        # a dry run has not run the first batch, so it counts as in flight; a real one has finished it
        seen = running + ([(a["role"], a["key"]) for a in actions if not a.get("skipped")] if dry_run else [])
        batch = []
        for planned in self._pipeline.plan_triage(automation=automation):
            action = planned.to_dict()
            action["skipped"] = limits.admit("triage", planned.key, seen if limits.total > 1 else running)
            if action["skipped"] is None:
                seen.append(("triage", planned.key))
                if not dry_run:
                    batch.append(action)
            actions.append(action)
        self._execute(batch, auto=automation is not None)
        return actions

    def _execute(self, batch: list[dict], auto: bool = False) -> None:
        """Run the agents for these actions, side by side up to the total limit. Each action gets its exit code, or the
        error that kept its run from starting."""
        total = self._limits().total
        if total <= 1 or self._fresh is None or len(batch) <= 1:
            for action in batch:
                self._run_into(action, self, auto)
            return

        def one(action):
            with self._fresh() as svc:  # its own board session: a sqlite connection stays on its thread
                self._run_into(action, svc, auto)

        with ThreadPoolExecutor(max_workers=min(total, len(batch)), thread_name_prefix="pokepod-run") as pool:
            list(pool.map(one, batch))

    def _run_into(self, action: dict, svc: "PassService", auto: bool = False) -> None:
        if svc._pipeline.paused():  # paused while the pass was going: nothing further starts
            action["skipped"] = "work is paused"
            return
        try:
            res = svc.run_agent(action["role"], action["key"], auto=auto)
            action["exit_code"] = res.run.exit_code if res.run else None
        except Exception as e:  # this run failed; the others go on, and its outcome is recorded on its own action
            action["exit_code"] = None
            action["error"] = str(e)
            self._log.log(f"{action['key']}: the {action['role']} run failed: {e}")

    def ready(self, automation: Automation | None = None) -> bool:
        """True when a pass would run an agent."""
        try:
            return any(not a.get("skipped") for a in self.plan(dry_run=True, automation=automation))
        except Exception:
            return False

    def advance(self, automation: Automation | None = None) -> list[str]:
        moved = self._pipeline.advance(automation)
        for key in moved:
            self._log.log(f"{key}: moved on by the harness")
        return moved

    def run_pass(self, automation: Automation | None = None) -> list[dict]:
        """Advance what needs no agent, then run the agents. Logs what happened."""
        self.advance(automation)
        actions = self.plan(dry_run=False, automation=automation)
        for a in actions:
            self._log.log(f"{a['key']}: {a['role']} on {a['stage']}"
                          + (f" -> {a['skipped']}" if a.get("skipped") else f" (exit {a.get('exit_code')})"))
        if not actions:
            self._log.log("nothing to run: no ticket is waiting for an agent")
        return actions
