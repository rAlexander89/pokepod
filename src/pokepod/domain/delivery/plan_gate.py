"""Whether a ticket may go to the dev agent yet: a plan has to exist first, made here, not assumed from Jira.

Most tickets arrive already marked Ready for Dev in Jira, before Pokepod has seen them. That says the team is ready,
not that product and staff have planned the work or that a person has approved the plan. Pure rules: no I/O.
"""

from __future__ import annotations

PLANNERS = ("product", "staff")  # the roles whose findings make the plan
PLAN_FIRST = "Waiting for planning: product and staff have not run yet. They plan it, you approve the plan, then dev starts."


def route(*, enabled: bool, stage: str | None, has_dev_run: bool, approved: bool, plan_approval: bool,
          planners_seen: set[str] | frozenset[str]) -> str | None:
    """Where a ticket that is not ready for dev must go first, or None when dev may start.

    - Only a ticket sitting at ready_for_dev that no dev run has touched is held back: one already past dev, or one that
      came back to dev for rework, is left alone.
    - With an approval of the current plan, dev may start.
    - Product and staff have both looked: go straight to plan review (or on to dev, when plan approval is off).
    - Otherwise refinement runs first. If one of them already ran, the other takes the turn.
    """
    if not enabled or stage != "ready_for_dev" or has_dev_run or approved:
        return None
    both = set(PLANNERS) <= set(planners_seen)
    if both and not plan_approval:
        return None
    return "plan_review" if both else "in_refinement"
