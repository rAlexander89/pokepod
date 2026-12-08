"""A ticket's internal pull request: its branch, head commit, approvals, and whether it has been dispatched."""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.application.delivery import integration
from pokepod.domain.delivery.branches import branch_for
from pokepod.domain.execution import run_history
from pokepod.domain.shared.stage import WORKFLOW_ORDER, Stage
from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web.viewmodels.pipeline import review_text, stack_text


PAST_DEV = tuple(str(s) for s in WORKFLOW_ORDER[WORKFLOW_ORDER.index(Stage.IN_DEV) + 1:])  # after dev: nothing makes a branch now


@dataclass
class PrCardViewModel(ViewModel):
    template = "_pr_card.html"
    empty: str = ""  # why there is no card to show: no repo, or no branch yet
    key: str = ""
    branch: str = ""
    head: str = ""
    pr: str | None = None
    summary: str = ""
    approved: str = ""
    last_run: str = ""
    stage: str = ""
    pokerun: str = ""  # whether the commit has passed its PokeRun
    stack: str = ""
    review: str = ""  # the review state of the open pull request, and the comments waiting for an answer
    drafts: list = field(default_factory=list)  # replies the PR agent drafted, waiting for the person to post or discard

    @classmethod
    def load(cls, container, key: str) -> "PrCardViewModel | None":
        """None when there is no such ticket."""
        settings = container.settings()
        with container.session() as s:
            ticket = s.tickets.get(key)
            if ticket is None:
                return None
            drafts = s.review_desk().drafts(key)  # a drafted reply is the person's to post whether or not a repo is linked now
            if not settings.repos:
                return cls(empty="No repo linked.", key=key, drafts=drafts)
            workspace = s.workspace(settings)
            head = workspace.branch_head(key)
            if head is None:
                past_dev = str(ticket.stage) in PAST_DEV
                return cls(empty=("No internal branch: this ticket reached this stage without a dev run." if past_dev
                                  else "No branch yet. The dev run creates it."), key=key, drafts=drafts)
            stat = workspace.diff_stat(key)
            pr = s.tickets.last_note(key, "pr")
            approvals = sorted(s.tickets.approvals_at(key, head))
            tests = run_history.last_exit_code(s.agent_runs.runs_for(key), "dev")
            passed = s.tickets.last_note(key, integration.NOTE) == integration.passed_note(head)
            return cls(
                key=key, branch=branch_for(key), head=head, pr=pr,
                summary=stat[-1] if stat else "no changes against main",
                approved=", ".join(approvals) if approvals else "none at this commit",
                last_run="ok" if tests == 0 else "not ok" if tests is not None else "none",
                stage=ticket.stage, pokerun="passed at this commit" if passed else "not yet at this commit",
                stack=stack_text(s.publish(settings), key), review=review_text(s.tickets, key),
                drafts=drafts)

    @staticmethod
    def diff(container, key: str) -> str:
        """The ticket's change as a unified diff."""
        settings = container.settings()
        with container.session() as s:
            return s.workspace(settings).diff_text(key) or "no diff"
