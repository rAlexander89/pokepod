"""Plan review: a person looks at the plan product and staff agreed on before any code is written.

The ticket waits in `plan_review`. The person approves it (it goes to dev), or asks for changes with a reason (it goes
back to refinement, and product and staff read the reason as a ticket comment on their next run). Nothing here runs an
agent or touches the repo.
"""

from __future__ import annotations

import json
import re

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.domain.board.errors import BoardError

PLAN_APPROVED = "plan_approved"   # a note: who approved, when, and which plan (the time of its newest comment)
PLAN_ROLES = ("product", "staff")


def plan_authors(comments) -> tuple[str, ...]:
    """Whose comments make up the plan: the planners', or intake's when it skipped them both."""
    return PLAN_ROLES if any(c.get("author") in PLAN_ROLES for c in comments) else ("intake",)
# What an agent says when it could not check something. A plan with one of these is incomplete, and the person is told.
LIMITATION = re.compile(r"could not (?:open|read|access|check|verify|find|load)|couldn'?t (?:open|read|access|check)|"
                        r"cannot (?:open|read|access)|unable to (?:open|read|access)|not checked|unchecked|"
                        r"no access|did not (?:read|open)|was not able to", re.I)


class PlanBlocked(BoardError):
    pass


def limitations(text: str) -> list[str]:
    """The sentences of a comment that report something the agent could not read or check."""
    parts = re.split(r"(?<=[.;!?\n])\s+|\n+", text or "")
    return [p.strip()[:240] for p in parts if p.strip() and LIMITATION.search(p)]


class PlanReview:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, clock):
        self._commands = commands
        self._queries = queries
        self._now = clock

    def plan(self, key: str) -> dict:
        """What the person approves: the newest product and staff comments, what they could not check, and the acceptance
        criteria. `plan_at` is the time of the newest of those comments, the plan an approval is for."""
        detail = self._queries.ticket_detail(key)
        if detail is None:
            raise PlanBlocked(f"no ticket {key}")
        newest = {}
        authors = plan_authors(detail["comments"])
        for c in detail["comments"]:  # oldest first
            if c.get("author") in authors and (c.get("body") or "").strip():
                newest[c["author"]] = c
        comments = [{"role": r, "body": newest[r]["body"], "at": newest[r].get("created_at") or newest[r].get("at") or 0,
                     "limitations": limitations(newest[r]["body"])} for r in authors if r in newest]
        return {"key": key, "comments": comments, "acceptance": detail["ticket"].get("acceptance") or "",
                "limitations": [(c["role"], s) for c in comments for s in c["limitations"]],
                "plan_at": max((c["at"] for c in comments), default=0)}

    def _in_review(self, key: str):
        ticket = self._commands.get(key)
        if ticket is None:
            raise PlanBlocked(f"no ticket {key}")
        if ticket.stage != "plan_review":
            raise PlanBlocked(f"{key} is in {ticket.stage}, not waiting for a plan to be approved")
        return ticket

    def approve(self, key: str, *, confirm: bool, note: str = "", by: str = "user") -> None:
        """Send the plan to dev. A note, if given, becomes a comment the dev agent reads."""
        self._in_review(key)
        if not confirm:
            raise PlanBlocked("approving the plan needs an explicit confirm")
        plan_at = self.plan(key)["plan_at"]
        if note.strip():
            self._commands.add_comment(key, by, f"Note on the approved plan: {note.strip()}", origin="user")
        self._commands.record_note(key, by, PLAN_APPROVED, json.dumps({"by": by, "at": int(self._now()), "plan_at": plan_at}))
        self._commands.move_stage(key, "ready_for_dev", by, "plan approved")

    def request_changes(self, key: str, text: str, *, by: str = "user") -> None:
        """Send the plan back to refinement with what to change. The text is required."""
        self._in_review(key)
        if not text.strip():
            raise PlanBlocked("say what should change: product and staff read it on their next run")
        self._commands.add_comment(key, by, f"Plan changes requested: {text.strip()}", origin="user")
        self._commands.move_stage(key, "in_refinement", by, "plan changes requested")
        if by == "user":  # asking for changes starts the next round of planning
            self._commands.record_note(key, by, "research_started", "planning started by you")

    def approval(self, key: str) -> dict | None:
        """The last approval, or None."""
        note = self._commands.last_note(key, PLAN_APPROVED)
        try:
            return json.loads(note) if note else None
        except ValueError:
            return None
