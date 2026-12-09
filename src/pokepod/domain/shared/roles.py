"""Who does things on a ticket: the agent roles, and the other actors that leave a mark on its history."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    """An agent role. Each role has a prompt, a set of tools, and the stages it owns."""
    INTAKE = "intake"  # step 0: decides which planners a new ticket needs
    PRODUCT = "product"
    STAFF = "staff"
    DEV = "dev"
    ONCALL = "oncall"
    PR_REVIEW = "pr_review"
    PERF_REVIEW = "perf_review"
    QA = "qa"
    PERFORMANCE = "performance"
    TRIAGE = "triage"
    PR_AGENT = "pr_agent"  # the point of contact with the source control: drafts the pull request, answers reviewers
    QA_PLANNER = "qa_planner"  # before QA: decides what to check and how
    RETRO = "retro"  # after the merge: judges whether the plan, the work and the test plan were the right size
    ESTIMATOR = "estimator"  # predicts a planned ticket's tokens and later says why it was off

class Actor(StrEnum):
    """A non-agent actor. A role is also an actor, so history records `actor` as plain text."""
    USER = "user"
    HARNESS = "harness"
    SYNC = "sync"
    OUTBOX = "outbox"
    JIRA_AGENT = "jira-agent"
    OBSERVER = "observer"
    MERGE_BOT = "merge_bot"


# Roles that may record an approval of a commit.
APPROVER_ROLES: tuple[Role, ...] = (Role.PR_REVIEW, Role.PERF_REVIEW, Role.QA, Role.PERFORMANCE)


# The roles that edit or run code. Only these can be given the run_command tool; every other role never has a shell.
SHELL_ROLES: tuple[str, ...] = (Role.DEV.value, Role.PERFORMANCE.value, Role.QA.value)
