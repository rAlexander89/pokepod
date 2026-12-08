"""The internal stages a ticket moves through, in workflow order."""

from __future__ import annotations

from enum import StrEnum


class Stage(StrEnum):
    BACKLOG = "backlog"
    IN_REFINEMENT = "in_refinement"
    PLAN_REVIEW = "plan_review"  # product and staff agree on a plan; a person approves it before any code is written
    READY_FOR_DEV = "ready_for_dev"
    IN_DEV = "in_dev"
    PR_OPEN = "pr_open"
    PR_IN_REVIEW = "pr_in_review"
    READY_FOR_PERF_REVIEW = "ready_for_perf_review"
    READY_FOR_QA = "ready_for_qa"
    QA_APPROVED = "qa_approved"
    READY_TO_DISPATCH = "ready_to_dispatch"  # passed its PokeRun; waiting for the person to open the pull request
    DISPATCHED = "dispatched"  # the pull request is open on the org's repo
    DONE = "done"  # the org merged it


WORKFLOW_ORDER: tuple[Stage, ...] = tuple(Stage)
