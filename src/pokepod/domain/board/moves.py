"""Who may move a ticket from one internal stage to another."""

from __future__ import annotations

from pokepod.domain.shared.roles import Actor, Role
from pokepod.domain.shared.stage import Stage

from enum import StrEnum


class Flag(StrEnum):
    NEEDS_HUMAN = "needs-human"
    BLOCKED = "blocked"


FLAGS = tuple(Flag)

# Who may move a ticket from one internal stage to another. Derived from the agent
# prompts. The user may move anything. This list is not complete: add a row when a
# prompt gains a new allowed move. Anything not listed is refused.
ALLOWED_MOVES: frozenset[tuple[str, str | None, str]] = frozenset({
    (Actor.HARNESS, Stage.READY_FOR_DEV, Stage.IN_REFINEMENT),  # a ticket Jira marked ready has no plan: plan it first
    (Actor.HARNESS, Stage.READY_FOR_DEV, Stage.PLAN_REVIEW),  # product and staff already looked: a person approves the plan
    (Role.STAFF, Stage.IN_REFINEMENT, Stage.PLAN_REVIEW),  # product and staff agree: a person approves the plan
    (Role.STAFF, Stage.IN_REFINEMENT, Stage.READY_FOR_DEV),  # only when plan approval is switched off (see RunTools)
    (Role.PRODUCT, Stage.IN_REFINEMENT, Stage.PLAN_REVIEW),  # only when intake skipped staff (see RunTools)
    (Role.PRODUCT, Stage.IN_REFINEMENT, Stage.READY_FOR_DEV),  # the same, with plan approval off
    (Role.PR_REVIEW, Stage.PR_OPEN, Stage.READY_FOR_QA),  # no performance review on this ticket
    (Role.PR_REVIEW, Stage.PR_IN_REVIEW, Stage.READY_FOR_QA),
    (Actor.HARNESS, Stage.PR_OPEN, Stage.READY_FOR_QA),
    (Role.QA, Stage.QA_APPROVED, Stage.IN_DEV),  # a QA re-run the person asked for failed
    (Role.QA, Stage.READY_TO_DISPATCH, Stage.IN_DEV),
    (Actor.HARNESS, Stage.IN_REFINEMENT, Stage.PLAN_REVIEW),  # intake skipped both planners: its note is the plan
    (Actor.HARNESS, Stage.IN_REFINEMENT, Stage.READY_FOR_DEV),  # the same, with plan approval off
    (Actor.HARNESS, Stage.BACKLOG, Stage.IN_REFINEMENT),
    (Actor.HARNESS, Stage.IN_DEV, Stage.READY_FOR_DEV),
    (Actor.HARNESS, Stage.PR_OPEN, Stage.READY_FOR_DEV),
    (Actor.HARNESS, Stage.PR_IN_REVIEW, Stage.READY_FOR_DEV),
    (Role.DEV, Stage.READY_FOR_DEV, Stage.IN_DEV),
    (Role.DEV, Stage.READY_FOR_DEV, Stage.PR_OPEN),
    (Role.DEV, Stage.IN_DEV, Stage.PR_OPEN),
    (Role.DEV, Stage.PR_IN_REVIEW, Stage.IN_DEV),
    (Role.PR_REVIEW, Stage.PR_OPEN, Stage.IN_DEV),
    (Role.PR_REVIEW, Stage.PR_IN_REVIEW, Stage.IN_DEV),
    (Role.QA, Stage.READY_FOR_QA, Stage.QA_APPROVED),
    (Role.QA, Stage.READY_FOR_QA, Stage.IN_DEV),
    (Actor.HARNESS, Stage.PR_IN_REVIEW, Stage.READY_FOR_QA),
    (Role.PR_REVIEW, Stage.PR_OPEN, Stage.READY_FOR_PERF_REVIEW),
    (Role.PR_REVIEW, Stage.PR_IN_REVIEW, Stage.READY_FOR_PERF_REVIEW),
    (Actor.HARNESS, Stage.PR_OPEN, Stage.READY_FOR_PERF_REVIEW),
    (Actor.HARNESS, Stage.PR_IN_REVIEW, Stage.READY_FOR_PERF_REVIEW),
    (Actor.HARNESS, Stage.READY_FOR_PERF_REVIEW, Stage.READY_FOR_QA),
    (Role.PERF_REVIEW, Stage.READY_FOR_PERF_REVIEW, Stage.READY_FOR_QA),
    (Role.PERF_REVIEW, Stage.READY_FOR_PERF_REVIEW, Stage.IN_DEV),
    (Actor.HARNESS, Stage.QA_APPROVED, Stage.READY_TO_DISPATCH),  # it passed its PokeRun
    (Actor.HARNESS, Stage.READY_TO_DISPATCH, Stage.DISPATCHED),  # the person dispatched it
    (Actor.HARNESS, Stage.READY_TO_DISPATCH, Stage.IN_DEV),  # main moved on and the branch no longer applies
    (Actor.HARNESS, Stage.DISPATCHED, Stage.DONE),  # the org merged the pull request
    (Actor.HARNESS, Stage.DISPATCHED, Stage.IN_DEV),  # main moved on and the open pull request now conflicts with it
    (Role.PR_AGENT, Stage.DISPATCHED, Stage.IN_REFINEMENT),  # a reviewer asked for a change worth making
})

# The org merged the pull request, so the ticket is done wherever the pod had got to with a further round: work in
# progress on it is dropped. (From dispatched this is listed above.)
ALLOWED_MOVES = ALLOWED_MOVES | frozenset(
    (Actor.HARNESS, stage, Stage.DONE) for stage in Stage if stage not in (Stage.DONE, Stage.BACKLOG))


# Where triage may send a ticket to get it going again. Never forward to dispatch.
TRIAGE_TARGETS = frozenset({
    Stage.IN_REFINEMENT, Stage.READY_FOR_DEV, Stage.IN_DEV, Stage.PR_OPEN,
    Stage.READY_FOR_PERF_REVIEW, Stage.READY_FOR_QA,
})


def may_move(actor: str, from_stage: str | None, to_stage: str) -> bool:
    if actor == Actor.USER:
        return True
    if actor == Role.TRIAGE:
        if from_stage == Stage.PLAN_REVIEW or (from_stage == Stage.IN_REFINEMENT and to_stage == Stage.READY_FOR_DEV):
            return False  # triage never approves a plan: that is the person's, or staff's through plan review
        return to_stage in TRIAGE_TARGETS and from_stage != to_stage
    return (actor, from_stage, to_stage) in ALLOWED_MOVES
