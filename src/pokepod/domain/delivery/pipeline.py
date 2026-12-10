"""The pipeline's decisions, as pure functions of facts.

An application service gathers the facts through ports, calls one of these, and acts on the answer.
Nothing here reads a database, a repository, or the clock.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pokepod.domain.shared.automation import BY_ID, OUTSIDE, Automation, step_for
from pokepod.domain.shared.concurrency import Limits
from pokepod.domain.delivery.plan_gate import PLAN_FIRST
from pokepod.domain.shared.sprint import SprintState
from pokepod.domain.shared.stage import Stage
from pokepod.domain.delivery.roles import (
    MAX_RUNS_PER_STAGE, PR_AGENT_ROLE, PR_AGENT_STAGES, REFINEMENT_STAGES, STAGE_ROLE, refinement_limit_reached,
    run_limit_reached,
)

# Stages whose next step the harness decides without an agent.
ADVANCE_STAGES = ("pr_open", "pr_in_review")


@dataclass(frozen=True)
class Move:
    to_stage: str
    reason: str


SPRINT_BACKLOG_MOVE = Move("in_refinement", "in the active sprint: refine it")


def paused_move(blocker: str) -> Move:
    """A prerequisite sent back to dev pauses the work that depends on it."""
    return Move("ready_for_dev", f"paused: prerequisite {blocker} was sent back to dev")


@dataclass(frozen=True)
class AdvanceFacts:
    """What the harness needs to know to move one ticket along. Sets are roles that approved."""
    stage: str
    flagged: bool = False  # a person has to clear a flag before the harness moves the ticket
    head: str | None = None  # the branch's current commit, None if the branch does not exist
    approved_at_head: frozenset[str] = frozenset()
    perf_review: bool = True


# --- whose work a ticket is ---------------------------------------------------------------------

# Before any code exists a ticket is Pokepod's to plan and build.
OWNED_STAGES = ("backlog", "in_refinement", "plan_review", "ready_for_dev")


def owned(stage: str, *, dispatched_here: bool = False, dev_worked: bool = False, plan_approved: bool = False,
          adopted: bool = False) -> bool:
    """Whether the loop may work on this ticket. Past planning, Pokepod must have done the work (its dev ran or moved
    it, or it opened the pull request) or a person adopted it. A ticket that reached development or review elsewhere,
    for example with a pull request someone opened by hand, is not the loop's to start. A branch alone proves nothing:
    any run by hand creates one."""
    if stage in OWNED_STAGES or adopted or dev_worked or dispatched_here:
        return True
    return stage == "in_dev" and plan_approved


def research_started(history) -> bool:
    """Whether a person started the round of planning the ticket is in. `history` is oldest first. Leaving refinement
    ends the round."""
    for e in reversed(history):
        if e.kind == "research_started":
            return True
        if e.kind == "stage" and e.from_value == "in_refinement":
            return False
    return False


def advance_move(f: AdvanceFacts) -> Move | None:
    """The move the harness makes for a ticket in one of ADVANCE_STAGES, or None.

    A PR review approval of the current commit sends the ticket on to the performance review. A flagged ticket is
    held, whatever it has been approved for: a later flag means a person has to look.
    """
    if f.flagged or f.head is None:
        return None
    if f.stage in ("pr_open", "pr_in_review") and "pr_review" in f.approved_at_head:
        if not f.perf_review:
            return Move("ready_for_qa", f"PR review approved at {f.head[:8]}; no performance review for this ticket")
        return Move("ready_for_perf_review", f"PR review approved at {f.head[:8]}")
    return None


# --- one pass of the loop ----------------------------------------------------------------------

@dataclass(frozen=True)
class PassTicket:
    key: str
    stage: str
    flags: tuple[str, ...]
    sort_order: int | None
    sprint_state: str | None


@dataclass(frozen=True)
class TicketFacts:
    """What a pass needs to know about a ticket that could run. Computed only for candidates."""
    refinement_role: str | None = None  # whose turn it is, when the ticket is in refinement
    finished_and_unchanged: bool = False  # the last run here succeeded and nothing has happened since
    product_rounds: int = 0
    failed_in_a_row: int = 0
    unmet_blockers: tuple[str, ...] = ()
    pr_work: bool = False  # in a PR agent stage: reviewers are waiting for an answer, or the pull request needs a draft
    awaiting_planning: bool = False  # at ready_for_dev with no plan made here: product and staff go first, not dev
    related: tuple[str, ...] = ()  # tickets on the same stack, or its prerequisites and dependents: never run together
    owned: bool = True  # the loop may work on it: see `owned`
    replanning: bool = False  # in refinement because of review feedback on its open pull request
    research_started: bool = False  # a person started this round of planning
    first_role: str | None = None  # runs before the stage's own role: the QA planner


@dataclass
class PlannedAction:
    key: str
    stage: str
    role: str
    skipped: str | None = None
    flag_needs_human: bool = False  # the pass should flag the ticket for a person
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"key": self.key, "stage": self.stage, "role": self.role, "skipped": self.skipped, **self.extra}


# The stages where a flagged ticket is stuck on work, and so is worth triage.
TRIAGE_STAGES = ("in_refinement", "ready_for_dev", "in_dev", "pr_open", "pr_in_review",
                 "ready_for_perf_review", "ready_for_qa")


@dataclass(frozen=True)
class TriageFacts:
    """What triage needs to know about a stuck ticket."""
    flagged_by_a_person: bool = False  # the user set the flag: leave it alone
    triaged_since_flag: bool = False  # triage already looked at this flag, or at this idle run
    flag_reason: str = ""
    idle_after_run: bool = False  # the stage's last run finished, nothing changed since, and no flag explains why


RUNS_FAILED = "run limit reached for this stage; needs a human"
IDLE_SECONDS = 300  # a finished run with no follow-up for this long means the ticket is stuck


def needs_triage(t: PassTicket, facts: TriageFacts) -> bool:
    """A ticket stuck at a work stage in an active sprint that triage has not looked at yet: either flagged by an
    agent or the harness, or idle after a run that ended without a verdict."""
    stuck = (bool(t.flags) and not facts.flagged_by_a_person) or (not t.flags and facts.idle_after_run)
    return stuck and t.sprint_state == SprintState.ACTIVE and t.stage in TRIAGE_STAGES and not facts.triaged_since_flag


def plan_triage(tickets: list[PassTicket], facts: dict[str, TriageFacts]) -> list[PlannedAction]:
    return [PlannedAction(t.key, t.stage, "triage",
                         extra={"reason": facts[t.key].flag_reason[:200] or "idle after a finished run"})
            for t in work_order(tickets) if t.key in facts and needs_triage(t, facts[t.key])]


def work_order(tickets: list[PassTicket]) -> list[PassTicket]:
    """A ticket already in development first, then by the sprint's order (unordered last), then by key."""
    return sorted(tickets, key=lambda t: (t.stage != "in_dev", t.sort_order is None, t.sort_order or 0, t.key))


def is_candidate(t: PassTicket) -> bool:
    """A ticket an agent may work on: it has a role, is in an active sprint, and is not flagged. A pull request outlives
    its sprint, so the PR agent's tickets need no active sprint."""
    role = STAGE_ROLE.get(t.stage)
    if t.stage in REFINEMENT_STAGES:
        role = "product"  # the actual turn is a fact: see TicketFacts.refinement_role
    if t.stage in PR_AGENT_STAGES:
        return not t.flags
    return role is not None and t.sprint_state == SprintState.ACTIVE and not t.flags


def plan_pass(tickets: list[PassTicket], facts: dict[str, TicketFacts], limits: Limits | None = None,
              running=(), automation: Automation | None = None) -> list[PlannedAction]:
    """Which ticket gets which role this pass, and which are held back and why.

    `limits` say how many runs may be in flight (the default is one at a time) and `running` is the (role, key) pairs
    in flight already. With a total of one the actions run in turn; with more they run side by side. A ticket is held back when its run would go over the total, over its role's limit, or next to a
    related ticket (same stack, prerequisite). Dev is counted by tickets in development: a ticket in `in_dev` holds a
    dev slot, so a ready ticket starts only when a slot is free and its prerequisites are on dev. A ticket in
    refinement gets at most MAX_REFINEMENT_ROUNDS product rounds before a person is asked.

    `automation` is given when the loop plans (None: a person asked for the pass, and every step runs). Then a step
    that is not automatic, and a ticket the loop does not own, are held back with the reason.
    """
    limits = limits or Limits()
    running = list(running)
    busy: list[tuple[str, str]] = list(running)
    in_dev = [t.key for t in work_order(tickets) if t.stage == Stage.IN_DEV and t.sprint_state == SprintState.ACTIVE
              # work being done elsewhere does not hold one of the loop's dev slots
              and (automation is None or t.key not in facts or facts[t.key].owned)]
    actions: list[PlannedAction] = []
    for t in work_order(tickets):
        if not is_candidate(t):
            continue
        f = facts[t.key]
        role = (f.refinement_role if t.stage in REFINEMENT_STAGES
                else PR_AGENT_ROLE if t.stage in PR_AGENT_STAGES else f.first_role or STAGE_ROLE.get(t.stage))
        if t.stage in PR_AGENT_STAGES and not f.pr_work:
            continue  # nothing for the PR agent to do: no reviewer is waiting and no draft is missing
        if t.stage not in REFINEMENT_STAGES and f.finished_and_unchanged:
            continue  # the last run here succeeded and nothing has changed since: wait for a change
        action = PlannedAction(t.key, t.stage, role)
        if automation is not None and not f.owned:
            action.skipped, action.extra["wait"] = OUTSIDE, "outside"
            actions.append(action)
            continue
        if t.stage in REFINEMENT_STAGES:
            if refinement_limit_reached(f.product_rounds):
                action.skipped = f"{f.product_rounds} refinement rounds without agreement; needs a human"
                action.flag_needs_human = True
                actions.append(action)
                continue
            if automation is not None and run_limit_reached(f.failed_in_a_row):  # the loop does not retry for ever
                action.skipped, action.flag_needs_human = RUNS_FAILED, True
                actions.append(action)
                continue
        elif run_limit_reached(f.failed_in_a_row):
            action.skipped, action.flag_needs_human = RUNS_FAILED, True
            actions.append(action)
            continue
        if t.stage == "ready_for_dev":
            if f.awaiting_planning:
                action.skipped = PLAN_FIRST
                actions.append(action)
                continue
            if automation is not None and not automation.runs("dev"):
                action.skipped, action.extra["wait"] = BY_ID["dev"].waiting, "manual"
                actions.append(action)
                continue
            holders = list(dict.fromkeys(in_dev + [k for r, k in busy if r == "dev" and k != t.key]))
            if len(holders) >= limits.limit_for("dev"):
                action.skipped = (f"dev is busy with {holders[0]}" if limits.limit_for("dev") == 1 else
                                  f"{len(holders)} of {limits.limit_for('dev')} dev runs in flight "
                                  f"(agents.max_concurrent.dev is {limits.limit_for('dev')}): {', '.join(holders)}")
                actions.append(action)
                continue
            if f.unmet_blockers:
                action.skipped = f"waiting for {', '.join(f.unmet_blockers)} to be finished"
                actions.append(action)
                continue
        if automation is not None:
            step = step_for(t.stage, str(role), replanning=f.replanning)
            if not automation.allows(step, started=f.research_started):
                action.skipped, action.extra["wait"] = BY_ID[step].waiting, "manual"
                actions.append(action)
                continue
        if t.stage == Stage.IN_DEV and in_dev.index(t.key) >= limits.limit_for("dev"):
            action.skipped = (f"dev is busy with {in_dev[0]}" if limits.limit_for("dev") == 1 else
                              f"{len(in_dev)} tickets in development, over the dev limit of {limits.limit_for('dev')} "
                              f"(agents.max_concurrent.dev): {', '.join(in_dev)}")
            actions.append(action)
            continue
        # With one run at a time the executor runs the planned actions one after another, so only runs already in
        # flight count; with more, the actions of this pass run side by side and count against each other.
        why = limits.admit(str(role), t.key, busy if limits.total > 1 else running, f.related)
        if why is not None:
            action.skipped = why
            actions.append(action)
            continue
        busy.append((str(role), t.key))
        actions.append(action)
    return actions


# --- why a ticket is not moving ----------------------------------------------------------------

@dataclass(frozen=True)
class IdleFacts:
    stage: str | None
    flags: tuple[str, ...]
    sprint_state: str | None
    paused: bool
    role: str | None  # the role that owns the stage now (the refinement turn when in refinement)
    product_rounds: int = 0
    failed_in_a_row: int = 0
    unmet_blockers: tuple[str, ...] = ()
    finished_and_unchanged: bool = False
    pr_work: bool = False
    awaiting_planning: bool = False
    automation: Automation | None = None  # None or nothing automatic: the loop is off, and nothing here changes
    owned: bool = True
    replanning: bool = False
    research_started: bool = False


def _loop_wait(f: IdleFacts) -> dict | None:
    """Why the loop, which is on, will not start this ticket's next run."""
    if f.automation is None or not f.automation.on:
        return None
    if f.stage in REFINEMENT_STAGES and run_limit_reached(f.failed_in_a_row):
        return {"why": f"{MAX_RUNS_PER_STAGE} runs in a row failed here. A person has to look at the last run.",
                "can_run": True}
    step = step_for(f.stage, str(f.role), replanning=f.replanning)
    if f.automation.allows(step, started=f.research_started):
        return None
    return {"why": f"{BY_ID[step].waiting}.", "can_run": True, "wait": "manual", "step": step}


def idle_reason(f: IdleFacts) -> dict | None:
    """Why a ticket is not moving, or None when the next pass will pick it up.

    Returns {"why": text, "can_run": bool}. can_run means a person can start the stage's agent now with
    the Run again button. It is False when something else has to change first.
    """
    if f.stage is None:
        return None
    if f.paused:
        return {"why": "Work is paused. It resumes when you press Resume work.", "can_run": False}
    if f.flags:
        return {"why": f"Flagged: {', '.join(f.flags)}. Clear the flag first.", "can_run": False}
    if f.role is None:
        return None  # nothing is expected to happen here (backlog, done): no notice
    outside = f.automation is not None and f.automation.on and not f.owned
    if outside and (f.stage not in PR_AGENT_STAGES and f.sprint_state == SprintState.ACTIVE or f.pr_work):
        return {"why": f"{OUTSIDE}.", "can_run": True, "wait": "outside"}
    if f.stage in PR_AGENT_STAGES:
        if run_limit_reached(f.failed_in_a_row):
            return {"why": f"{MAX_RUNS_PER_STAGE} runs in a row failed here. A person has to look at the last run.",
                    "can_run": True}
        if f.pr_work:
            return _loop_wait(f)
        return {"why": ("Waiting for reviewers. The PR agent answers when they comment." if f.stage == "dispatched"
                        else "Waiting for you to dispatch the pull request."), "can_run": False}
    if f.sprint_state != SprintState.ACTIVE:
        return {"why": "Not in an active sprint, so no agent picks it up.", "can_run": False}
    if f.stage in REFINEMENT_STAGES:
        if refinement_limit_reached(f.product_rounds):
            return {"why": f"{f.product_rounds} refinement rounds without agreement. A person has to decide.",
                    "can_run": True}
    elif run_limit_reached(f.failed_in_a_row):
        return {"why": f"{MAX_RUNS_PER_STAGE} runs in a row failed here. A person has to look at the last run.",
                "can_run": True}
    elif f.stage == "ready_for_dev":
        if f.awaiting_planning:
            return {"why": PLAN_FIRST, "can_run": False}
        if f.unmet_blockers:
            return {"why": f"Waiting for {', '.join(f.unmet_blockers)} to be finished first.", "can_run": False}
    elif f.finished_and_unchanged:
        return {"why": f"The {f.role} agent finished its last run here and nothing has changed since. "
                       "It won't run again until something changes or you run it.", "can_run": True}
    return _loop_wait(f)
