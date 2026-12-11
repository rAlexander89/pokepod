"""Running an agent: prepare the ticket's worktree, brief the role, run it, and record the run."""

from __future__ import annotations

import json
import threading
import time

from pathlib import Path
from typing import Callable

from pokepod.application.delivery import repos
from pokepod.domain.workspace import ticket_repo
from pokepod.domain.board import flag_card
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import Workspace
from pokepod.application.ports.execution import AgentRunner, PromptLibrary
from pokepod.application.delivery import workflow
from pokepod.application.ports.persistence import AgentRunRepository, UsageLog
from pokepod.domain.delivery import rerun
from pokepod.domain.execution import command_policy
from pokepod.domain.delivery import intake, worklog
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery.roles import stack_parent
from pokepod.domain.execution import agent_run
from pokepod.domain.execution.agent_run import AgentResult, AgentRunRequest
from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.domain.execution.usage import UsageRecord
from pokepod.domain.workspace import app_registry


_WORKTREES = threading.Lock()


class AgentRunService:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, runs: AgentRunRepository,
                 workspace: Workspace, runner: AgentRunner, prompts: PromptLibrary, runs_dir: Path,
                 clock: Callable[[], float], usage: UsageLog | None = None, predictions=None):
        self._predictions = predictions
        self._commands = commands
        self._queries = queries
        self._runs = runs
        self._workspace = workspace
        self._runner = runner
        self._prompts = prompts
        self._runs_dir = Path(runs_dir)
        self._clock = clock
        self._usage = usage

    def _pin_repo(self, key: str) -> None:
        """With several repos linked, write down which one the ticket's branch is in, so it stays there."""
        if isinstance(self._workspace, repos.RoutedWorkspace) and len(self._workspace.repos.names) > 1:
            self._commands.record_note(key, "harness", ticket_repo.PINNED, self._workspace.repos.name(key), once=True)

    def system_prompt(self, role: str, bot_email: str = "", credentials_path: str = "") -> str:
        return agent_run.compose_system_prompt(self._prompts.role_prompt(role), bot_email, credentials_path)

    def run(self, role: str, key: str, *, access: bool, model: str, test_cmd: str = "", app_cmd: str = "",
            app_url: str = "", bot_domain: str = "", bot_credentials: str = "",
            runner_secret: str = "", timeout: float = 3600.0, commands: tuple = (), command_timeout: float = 600,
            app_port: int = 0, auto: bool = False, browser: dict | None = None, apps: tuple = (),
            app_answers: tuple = (), app_notes: tuple = (), account_env: dict | None = None,
            apps_unset: tuple = (), app_candidates: tuple = (), app_run: dict | None = None) -> AgentResult:
        bot_email = f"{role}@{bot_domain}" if bot_domain else ""
        cred_path = bot_credentials if bot_domain else ""
        detail = self._queries.ticket_detail(key)
        if detail is None:
            raise BoardError(f"no ticket {key}")
        stage = detail["ticket"]["stage"]
        if isinstance(self._workspace, repos.RoutedWorkspace) and self._workspace.repos.choice(key).missing:
            choice = self._workspace.repos.choice(key)
            said = f"The run did not start: {choice.reason}."
            self._commands.set_flag(key, "needs-human", "harness", said, card=flag_card.of(
                "stuck", said, f"Link {choice.missing} again, or choose another repo on the ticket, then clear this flag.",
                who_fixes="repo"))
            return AgentResult(key, stage, role, None)
        parent = None
        if self._workspace.branch_head(key) is None:  # a new branch: stack it on its one unfinished prerequisite
            parent = stack_parent(self._commands.blockers(key), self._queries.stage_by_key())
            if parent and repos.of(self._workspace, key).branch_head(parent) is None:  # in the same repo only
                parent = None
        try:
            with _WORKTREES:  # git takes its own locks on the repo: two runs creating worktrees at once can collide
                worktree = self._workspace.ensure_worktree(key, parent)
            self._pin_repo(key)
            if parent:
                self._commands.record_note(key, "harness", "stack", parent)
        except RuntimeError as e:  # a new branch needs the latest main; without it the ticket waits
            self._commands.set_flag(key, "blocked", "harness", str(e), card=flag_card.of(
                "stuck", f"The run could not start: {e}", "Fix what the detail names, then clear this flag to try again.",
                who_fixes="repo"))
            return AgentResult(key, stage, role, None)
        task = agent_run.brief(detail, role)
        if isinstance(self._workspace, repos.RoutedWorkspace):
            task += ticket_repo.brief(self._workspace.repos.choice(key), self._workspace.repos.names)
        task += intake.brief(str(role), intake.route(self._commands.history(key)))
        task += worklog.brief(str(role), self._commands.history(key),
                              [(str(r.role), r.failed) for r in self._runs.runs_for(key)])
        if self._predictions is not None:  # which model this agent runs on, and what the prediction agent is to do
            try:
                chosen, extra = self._predictions.starting(role, key), self._predictions.brief(role, key)
            except Exception:
                pass  # the run goes ahead on the model it was given
            else:
                model, task = chosen, task + extra
        if str(role) == "triage":
            roles = ["product", "staff", "dev", "pr_review", "perf_review", "qa", "performance"]
            grants = {}
            for r in roles:
                try:
                    grants[r] = self._prompts.tool_grants(r)
                except Exception:
                    grants[r] = None
            stage = detail["ticket"]["stage"]
            task += "\n\n" + workflow.text(grants) + "\n\n" + agent_run.triage_report(
                detail, self._runs.runs_for(key), int(self._clock()), workflow.runners(stage) if stage else ())
        last = next((r for r in self._runs.runs_for(key) if str(r.role) == str(role)), None)
        if last is None:
            task += f"\n\nPrevious {role} run on this ticket: none."
        else:
            outcome = "timed out" if last.timed_out else ("ok" if last.exit_code == 0 else f"failed (exit {last.exit_code})")
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(last.started_at))
            task += (f"\n\nPrevious {role} run on this ticket: {outcome}, started {when} at stage {last.stage}. "
                     "Decide this run on what you check now; the outcome above is what happened last time.")
        now = int(self._clock())
        tools = tuple(self._prompts.tool_grants(role) or ())
        if commands and tools and "run_command" not in tools:
            tools += ("run_command",)  # a person allowed commands for this role in settings: that is the grant
        notes = {k: list(v) for k, v in app_notes}
        if str(role) in ("dev", "qa", "qa_planner"):  # which apps there are, and what people saved about running them
            task += app_registry.brief(list(apps), notes) or app_registry.unset_brief(list(apps_unset))
        if (app_cmd or any(a["command"] or a["url"] for a in apps)) and str(role) in ("dev", "qa") and (
                not tools or "browser_check" in tools):
            task += ("\n\nbrowser_check shows what this branch changes in the browser, before and after, with new errors. "
                     + ("Run it before approving a change that touches the front end: approve_ticket is refused without it."
                        if str(role) == "qa" else "Run it on a front-end change before you hand off."))
        asked = rerun.pending(self._commands.history(key), str(role))
        if asked:  # the person's instruction, and the commands they approved, for this one run
            task = rerun.brief(asked) + task
            commands = tuple(commands) + tuple(command_policy.Rule(c, True) for c in asked["commands"])
            if asked["commands"] and tools and "run_command" not in tools:
                tools += ("run_command",)
            self._commands.record_note(key, "harness", rerun.TAKEN, f"{role}-{now}")
        skills = tuple(self._prompts.skills(role))
        if auto:  # the history says which runs the loop started; the run's folder name ties it to the run
            self._commands.record_note(key, "harness", "auto_start", f"{role}-{now}")
        run_dir = self._runs_dir / "runs" / key / f"{role}-{now}"
        browser_scope = json.dumps({**(browser or {}), "base_root": str(self._runs_dir / "browser-base")})
        result = self._runner.run(AgentRunRequest(
            worktree=worktree, prompt=task,
            system_prompt=self.system_prompt(role, bot_email, cred_path), model=model,
            run_dir=run_dir, role=role, access=access, timeout=timeout,
            tools=tools, skills=skills,
            gateway_env=agent_run.gateway_env(
                role=role, key=key, db_path=self._queries.database_path(), worktree=worktree, test_cmd=test_cmd,
                app_cmd=app_cmd, app_url=app_url, bot_email=bot_email, credentials_path=cred_path,
                regression_url="", on_dev=False, runner_secret=runner_secret, tools=tools,
                commands=tuple(commands), command_timeout=command_timeout,
                command_home=str(self._runs_dir / "home" / key), app_port=app_port,
                run_dir=str(run_dir), browser=browser_scope,
                apps=json.dumps({"apps": list(apps), "answers": dict(app_answers), "notes": notes,
                                 "unset": list(apps_unset), "candidates": list(app_candidates),
                                 "run": dict(app_run or {})})
                if apps or apps_unset or app_candidates else "",
                extra_env=account_env)))
        self._runs.record(AgentRunRecord(key, stage, role, int(self._clock()), result.exit_code, result.timed_out,
                                         str(result.output_path)))
        u = result.usage
        if u is not None and self._usage is not None:
            # run_id is the run's log path, the same value agent_run holds: that is how the two are joined
            self._usage.record(UsageRecord(role, u.model or model, u.new_input, u.output, u.cache_read, u.cache_write,
                                           run_id=str(result.output_path), ticket=key))
        if str(role) == "dev" and result.exit_code == 0 and not result.timed_out:  # a failed run is already handled as one
            self._note_unrecorded_work(key)
        return AgentResult(key, stage, role, result)

    def _note_unrecorded_work(self, key: str) -> None:
        """A Dev run that ends well, with the ticket still in dev and its work not recorded, is noted; the next run is told. The
        second such run flags the ticket, so a Dev that never records does not pass silently or loop for ever."""
        detail = self._queries.ticket_detail(key)
        if detail is None or detail["ticket"]["stage"] != "in_dev":
            return
        round_ = worklog.since_stage(self._commands.history(key), "in_dev")
        if any(e.kind == worklog.WORK for e in round_):
            return
        self._commands.record_note(key, "harness", worklog.NO_RECORD, f"dev-{int(self._clock())}")
        if sum(e.kind == worklog.NO_RECORD for e in round_) + 1 >= 2:
            self._commands.set_flag(key, "needs-human", "harness", "Dev ended twice without recording its work", card=flag_card.make(
                "stuck", "Dev ended two runs without recording its work against the plan.",
                "Send it back to Dev, or move the ticket on yourself.", (), "Dev must call record_work before it moves the "
                "ticket to review. Its notes say it did not.", "agent"))
