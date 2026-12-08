"""The workflow, read from the code that runs it.

Nothing here is a second copy of the rules. The stage list is `Stage`, who runs a stage is `STAGE_ROLE`, and who may
move a ticket out of a stage is `ALLOWED_MOVES`. This module only joins them into one description that a person, an
error record, or the triage agent can read.
"""

from __future__ import annotations

from pokepod.domain.board.moves import ALLOWED_MOVES, TRIAGE_TARGETS
from pokepod.domain.delivery.roles import PR_AGENT_ROLE, PR_AGENT_STAGES, REFINEMENT_STAGES, STAGE_ROLE
from pokepod.domain.shared.stage import WORKFLOW_ORDER, Stage

# What each actor does. This is the one place the duties are written down.
DUTIES: dict[str, str] = {
    "product": "shapes the ticket's intent in refinement",
    "staff": "sets the technical direction in refinement and, when both agree, moves the ticket to plan review for a person to approve",
    "dev": "implements the ticket on its own branch and commits",
    "pr_review": "reviews the pull request for technical quality",
    "perf_review": "checks the change for performance problems",
    "qa": "tests the change in the running app, approves it, or sends it back to dev",
    "performance": "optimizes performance when a performance check is requested",
    "harness": "moves tickets between the automatic stages, tries finished tickets together in a PokeRun, and opens the pull request when the person dispatches it",
    "pr_agent": "drafts the pull request's description, then answers its reviewers: replies with reasons to changes it will "
                "not make, and sends feedback worth acting on back to refinement",
    "triage": "diagnoses a stuck ticket, writes a note, and sends it back to an earlier stage",
}


def runners(stage: str) -> tuple[str, ...]:
    """The roles that run at a stage. Empty when the harness moves the ticket on by itself."""
    if stage in REFINEMENT_STAGES:
        return ("product", "staff")
    if Stage(stage) in PR_AGENT_STAGES:
        return (str(PR_AGENT_ROLE),)  # when there is something for it to do: see TicketFacts.pr_work
    role = STAGE_ROLE.get(Stage(stage))
    return (str(role),) if role else ()


def moves_out(stage: str) -> list[dict]:
    """Who may move a ticket out of this stage, and to where."""
    out = [{"by": str(actor), "to": str(to)} for actor, frm, to in ALLOWED_MOVES if str(frm) == str(stage)]
    return sorted(out, key=lambda m: (m["by"], m["to"]))


def describe() -> list[dict]:
    """Every stage in order: who runs it, and the moves that leave it."""
    return [{"stage": str(s), "runs": list(runners(s)), "moves_out": moves_out(s)} for s in WORKFLOW_ORDER]


def stage_context(stage: str | None) -> dict:
    """The part of the workflow an error needs: the stage it happened at, who runs there, what comes next."""
    if not stage:
        return {"stage": None, "runs": [], "next": []}
    try:
        info = next(d for d in describe() if d["stage"] == str(stage))
    except StopIteration:
        return {"stage": str(stage), "runs": [], "next": []}
    return {"stage": info["stage"], "runs": info["runs"], "next": sorted({m["to"] for m in info["moves_out"]})}


def text(grants_by_role: dict[str, tuple[str, ...] | None] | None = None) -> str:
    """The workflow as plain text: each stage with its runners and exits, then each actor's duty and tools."""
    lines = ["The workflow, stage by stage (who runs there, and where a ticket can go from it):"]
    for d in describe():
        who = ", ".join(d["runs"]) or "the harness"
        exits = ", ".join(sorted({f"{m['to']} (by {m['by']})" for m in d["moves_out"]})) or "none"
        lines.append(f"- {d['stage']}: runs {who}; exits: {exits}")
    lines += ["", "What each actor does:"]
    for actor, duty in DUTIES.items():
        tools = (grants_by_role or {}).get(actor)
        lines.append(f"- {actor}: {duty}" + (f". Tools: {', '.join(tools)}" if tools else ""))
    lines += ["", "Triage may send a ticket back to: " + ", ".join(sorted(str(s) for s in TRIAGE_TARGETS))
              + ". It cannot dispatch a ticket."]
    return "\n".join(lines)
