"""Running an agent: prepare the ticket's worktree, brief the role, run it, and record the run."""

from __future__ import annotations

import time

from pathlib import Path
from typing import Callable

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import Workspace
from pokepod.application.ports.execution import AgentRunner, PromptLibrary
from pokepod.application.delivery import workflow
from pokepod.application.ports.persistence import AgentRunRepository, UsageLog
from pokepod.domain.board.errors import BoardError
from pokepod.domain.execution import agent_run
from pokepod.domain.execution.agent_run import AgentResult, AgentRunRequest
from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.domain.execution.usage import UsageRecord


class AgentRunService:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, runs: AgentRunRepository,
                 workspace: Workspace, runner: AgentRunner, prompts: PromptLibrary, runs_dir: Path,
                 clock: Callable[[], float], usage: UsageLog | None = None):
        self._commands = commands
        self._queries = queries
        self._runs = runs
        self._workspace = workspace
        self._runner = runner
        self._prompts = prompts
        self._runs_dir = Path(runs_dir)
        self._clock = clock
        self._usage = usage

    def system_prompt(self, role: str, bot_email: str = "", credentials_path: str = "") -> str:
        return agent_run.compose_system_prompt(self._prompts.role_prompt(role), bot_email, credentials_path)

    def run(self, role: str, key: str, *, access: bool, model: str, test_cmd: str = "", app_cmd: str = "",
            app_url: str = "", bot_domain: str = "", bot_credentials: str = "", regression_url: str = "",
            runner_secret: str = "", timeout: float = 3600.0) -> AgentResult:
        ticket = self._commands.get(key)
        on_dev = bool(regression_url) and ticket is not None and ticket.stage == "regression"
        if on_dev:
            app_url = regression_url  # the final regression runs against the deployed dev app
            app_cmd = ""  # nothing is started locally: QA checks the deployed app only
        bot_email = f"{role}@{bot_domain}" if bot_domain else ""
        cred_path = bot_credentials if bot_domain else ""
        detail = self._queries.ticket_detail(key)
        if detail is None:
            raise BoardError(f"no ticket {key}")
        stage = detail["ticket"]["stage"]
        worktree = self._workspace.ensure_worktree(key)
        if role == "dev":
            try:
                self._workspace.sync_with_main(key)
            except RuntimeError as e:
                self._commands.set_flag(key, "blocked", "harness", str(e))
                return AgentResult(key, stage, role, None)
        task = agent_run.brief(detail, role)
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
        if on_dev:
            notes = self._commands.notes(key, "observe")
            merge = next((n.split(":", 1)[1] for n in notes if n.startswith("merge:")), "")
            dev = next((n.split(":", 2)[2] for n in notes if n.startswith("dev:success:")), "")
            task += (f"\n\nDeployed to dev at main commit {dev or 'unknown'}. This ticket's merge commit is "
                     f"{merge or 'unknown'}; the change is on dev when that commit is in main's history.")
        now = int(self._clock())
        tools = tuple(self._prompts.tool_grants(role) or ())
        result = self._runner.run(AgentRunRequest(
            worktree=worktree, prompt=task,
            system_prompt=self.system_prompt(role, bot_email, cred_path), model=model,
            run_dir=self._runs_dir / "runs" / key / f"{role}-{now}", role=role, access=access, timeout=timeout,
            tools=tools,
            gateway_env=agent_run.gateway_env(
                role=role, key=key, db_path=self._queries.database_path(), worktree=worktree, test_cmd=test_cmd,
                app_cmd=app_cmd, app_url=app_url, bot_email=bot_email, credentials_path=cred_path,
                regression_url=regression_url, on_dev=on_dev, runner_secret=runner_secret, tools=tools)))
        self._runs.record(AgentRunRecord(key, stage, role, int(self._clock()), result.exit_code, result.timed_out,
                                         str(result.output_path)))
        u = result.usage
        if u is not None and self._usage is not None:
            # run_id is the run's log path, the same value agent_run holds: that is how the two are joined
            self._usage.record(UsageRecord(role, u.model or model, u.new_input, u.output, u.cache_read, u.cache_write,
                                           run_id=str(result.output_path), ticket=key))
        return AgentResult(key, stage, role, result)
