"""Which planners a new ticket needs, as the intake agent decided. Pure.

A simple, well described ticket does not need both Product and Staff, or either. Intake records its answer as a note; the
turns of planning follow it. A person can overrule it, and asking for changes to a plan brings both planners back.
"""

from __future__ import annotations

import json

NOTE = "intake"
STAGES = ("backlog", "in_refinement", "ready_for_dev")  # where a ticket nobody has worked on yet can be
BOTH = {"product": True, "staff": True}


def encode(product: bool, staff: bool, why: str, by: str = "intake") -> str:
    return json.dumps({"product": bool(product), "staff": bool(staff), "why": why.strip()[:2000], "by": by})


def route(history) -> dict | None:
    """{product, staff, why, by}: the planners this ticket needs, or None when intake has not decided. `history` is the
    ticket's events, oldest first. Once a person sends a plan back, both plan it."""
    found = None
    for e in history:
        if e.kind == NOTE:
            try:
                data = json.loads(e.detail or "")
                found = {"product": bool(data["product"]), "staff": bool(data["staff"]), "why": str(data.get("why", "")),
                         "by": str(data.get("by", "intake"))}
            except (ValueError, KeyError, TypeError):
                found = None
        elif found and e.kind == "stage" and e.from_value == "plan_review" and e.to_value == "in_refinement":
            found = {**found, **BOTH}
    return found


def turn(planned: dict | None, next_role: str) -> str:
    """Whose turn it is, given the usual answer: a planner intake skipped gives its turn to the other."""
    if planned and not planned.get(next_role, True):
        other = "staff" if next_role == "product" else "product"
        if planned.get(other):
            return other
    return next_role


def brief(role: str, planned: dict | None) -> str:
    """What a planner is told when the other one was skipped."""
    if not planned:
        return ""
    if role == "staff" and not planned["product"]:
        return ("\n\nIntake decided this ticket needs no Product refinement. Do not wait for Product: take the behavior and "
                "acceptance criteria from the ticket itself, and write the plan.")
    if role == "product" and not planned["staff"]:
        return ("\n\nIntake decided this ticket needs no Staff review. Do not wait for Staff: after your criteria, add the "
                "short technical approach (the files to change and the tests), then move the ticket to plan_review yourself.")
    return ""
