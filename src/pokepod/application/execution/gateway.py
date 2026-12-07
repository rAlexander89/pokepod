"""What an agent run may do: the tools its gateway offers, with the role and ticket fixed by its scope.

An agent can't change its role or ticket per call. Board changes go through the ticket commands, the
worktree through the Toolbox, and the app through the AppSession.
"""

from __future__ import annotations

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.execution import AppSession, Toolbox
from pokepod.domain.board.errors import BoardError
from pokepod.domain.execution import agent_run, gateway_rules


class RunTools:
    def __init__(self, *, role: str, key: str, commands: TicketCommands, queries: BoardQueries,
                 toolbox: Toolbox, app: AppSession, desk=None, plan_approval: bool = True, notify=None):
        self._plan_approval = plan_approval  # a person approves the plan before dev: staff's finish waits in plan_review
        self._notify = notify or (lambda message, stage: None)  # tells the person something needs them
        self._desk_factory = desk  # builds the review desk when the PR agent first needs it
        self.role = role
        self.key = key
        self._commands = commands
        self._queries = queries
        self._toolbox = toolbox
        self._app = app

    # --- the board --------------------------------------------------------------------------

    MAX_HISTORY = 12  # the most recent entries of each history list; a long ticket must still fit an agent's context

    def get_ticket(self) -> dict:
        detail = self._queries.ticket_detail(self.key)
        if detail is None:
            raise BoardError(f"no ticket {self.key}")
        for name, items in list(detail.items()):
            if isinstance(items, list) and len(items) > self.MAX_HISTORY:
                # comments are oldest-first; the other history lists are newest-first
                detail[name] = items[-self.MAX_HISTORY:] if name == "comments" else items[:self.MAX_HISTORY]
                detail[f"{name}_omitted"] = len(items) - self.MAX_HISTORY
        return detail

    def move_ticket(self, stage: str, reason: str) -> dict:
        if str(self.role) == "triage":
            detail = self._queries.ticket_detail(self.key)
            used = sum(1 for e in (detail["events"] if detail else [])
                       if e.get("actor") == "triage" and e.get("kind") == "stage")
            if used >= agent_run.MAX_TRIAGE_MOVES:
                raise ValueError(f"triage has already sent this ticket back {used} times (the limit is "
                                 f"{agent_run.MAX_TRIAGE_MOVES}); leave your diagnosis and flag it needs-human")
        out = {}
        if str(self.role) == "staff" and stage == "ready_for_dev" and self._plan_approval:
            # Staff's plan is not final: a person approves it first. An old prompt that says ready_for_dev lands here too.
            stage, out = "plan_review", {"note": "plan approval is on: the ticket waits in plan_review for a person to "
                                                 "approve the plan before dev starts"}
        self._commands.move_stage(self.key, stage, self.role, reason)
        if stage == "plan_review":
            self._notify(f"{self.key}: the plan is ready for you to approve", "plan_review")
        return {"moved_to": stage, **out}

    def link_blocking(self, prerequisite: str, reason: str) -> dict:
        self._commands.add_block(prerequisite, self.key, self.role, reason)
        return {"linked": prerequisite}

    def set_order(self, position: int) -> dict:
        self._commands.set_order(self.key, int(position), self.role)
        return {"position": int(position)}

    def flag_ticket(self, flag: str, reason: str) -> dict:
        self._commands.set_flag(self.key, flag, self.role, reason)
        return {"flagged": flag}

    def clear_flag(self, flag: str, reason: str) -> dict:
        if str(self.role) != "triage":
            raise ValueError("only the triage agent clears flags")
        self._commands.clear_flag(self.key, flag, self.role)
        self._commands.add_comment(self.key, self.role, f"Cleared the {flag} flag. {reason}")
        return {"cleared": flag}

    def post_comment(self, body: str) -> dict:
        gateway_rules.check_comment_length(body)
        return {"comment_id": self._commands.add_comment(self.key, self.role, body)}

    def request_perf_check(self, reason: str) -> dict:
        self._commands.request_perf_check(self.key, self.role, reason)
        return {"requested": True}

    def approve_ticket(self) -> dict:
        head = self._toolbox.head()
        if self.role == "pr_review":
            ok, stray = self._toolbox.stray_commits()
            if not ok:
                raise PermissionError(
                    f"not approving: the branch would also add commits that are not {self.key}, "
                    f"starting with {stray[0][:70]!r}. Use request_changes and say which commits to remove.")
        self._commands.record_approval(self.key, self.role, head)
        stage = self._commands.get(self.key).stage
        if self.role == "pr_review" and stage in ("pr_open", "pr_in_review"):
            self._commands.move_stage(self.key, "ready_for_perf_review", self.role,
                                      f"PR review approved at {head[:8]}")
        if self.role == "perf_review" and stage == "ready_for_perf_review":
            self._commands.move_stage(self.key, "ready_for_qa", self.role,
                                      f"code performance review approved at {head[:8]}")
        return {"approved": head}

    def request_changes(self, reason: str) -> dict:
        self._commands.move_stage(self.key, "in_dev", self.role, reason)
        self._commands.add_comment(self.key, self.role, reason)
        return {"moved_to": "in_dev"}

    # --- the pull request (PR agent only) -----------------------------------------------------

    def _desk(self):
        if str(self.role) != "pr_agent":
            raise PermissionError("only the PR agent works with the pull request")
        if self._desk_factory is None:
            raise BoardError("the pull request desk is not available in this run")
        return self._desk_factory()

    def get_pr_feedback(self) -> dict:
        return self._desk().feedback(self.key)

    def reply_to_review(self, item: str, body: str) -> dict:
        return self._desk().reply(self.key, item, body)

    def request_rework(self, summary: str, items: list[str]) -> dict:
        return self._desk().request_rework(self.key, summary, list(items or []))

    def draft_pull_request(self, title: str, body: str) -> dict:
        return self._desk().draft(self.key, self._toolbox.head(), title, body)

    # --- the worktree ----------------------------------------------------------------------

    MAX_DIFF_CHARS = 40_000  # one call's worth of diff; the rest is read with next_offset

    def get_diff(self, path: str = "", offset: int = 0) -> dict:
        summary, diff = self._toolbox.diff(path)
        start = max(int(offset), 0)
        end = start + self.MAX_DIFF_CHARS
        if end < len(diff):
            end = diff.rfind("\n", start, end) + 1 or end  # end on a whole line
        return {"head": self._toolbox.head(), "files": summary, "diff": diff[start:end],
                "next_offset": end if end < len(diff) else None}

    def run_tests(self) -> dict:
        return self._toolbox.run_tests()

    def commit(self, message: str) -> dict:
        return {"commit": self._toolbox.commit(message)}

    # --- the running app --------------------------------------------------------------------

    def start_app(self) -> dict:
        return self._app.start_app()

    def fetch_local(self, path: str) -> dict:
        path = path if path.startswith("/") else "/" + path
        if gateway_rules.is_signup_path(path):
            raise ValueError("sign-up pages are not part of QA; the bot only signs in with bot_login")
        return self._app.fetch_local(path)

    def measure_scroll(self, path: str, selector: str, viewport: str = "desktop") -> dict:
        path = path if path.startswith("/") else "/" + path
        if gateway_rules.is_signup_path(path):
            raise ValueError("sign-up pages are not part of QA; the bot only signs in with bot_login")
        return self._app.measure_scroll(path, selector, viewport)

    def inspect_interaction(self, path: str, selector: str, viewport: str = "desktop") -> dict:
        path = path if path.startswith("/") else "/" + path
        if gateway_rules.is_signup_path(path):
            raise ValueError("sign-up pages are not part of QA; the bot only signs in with bot_login")
        return self._app.inspect_interaction(path, selector, viewport)

    def screenshot_page(self, path: str, viewports: list[str] | None = None) -> dict:
        path = path if path.startswith("/") else "/" + path
        if gateway_rules.is_signup_path(path):
            raise ValueError("sign-up pages are not part of QA; the bot only signs in with bot_login")
        return self._app.screenshot_page(path, viewports)

    def stop_app(self) -> dict:
        return self._app.stop_app()

    def bot_login(self) -> dict:
        return self._app.bot_login()

    def bot_logout(self) -> dict:
        return self._app.bot_logout()
