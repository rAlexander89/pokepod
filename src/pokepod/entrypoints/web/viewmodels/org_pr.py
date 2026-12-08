"""The organization's pull request for a ticket: the real one on GitHub, as distinct from the internal pp-<KEY> branch."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pokepod.domain.delivery import review
from pokepod.domain.delivery.branches import branch_for
from pokepod.entrypoints.web.pipeline import pr_state
from pokepod.entrypoints.web.viewmodels.base import ViewModel


@dataclass
class OrgPrViewModel(ViewModel):
    template = "_org_pr_card.html"
    key: str = ""
    url: str = ""
    number: str = ""
    state: str = ""            # open, merged or closed
    tone: str = "neutral"      # the chip's state for it
    checks: str = ""           # passed, failed, pending, none
    review: str = ""           # the review state in words
    ready: bool | None = None  # meets the repo's merge requirements (GitHub's verdict); None when not read yet
    blockers: list = field(default_factory=list)
    policy: str = ""           # what the repo requires, as far as it could be read
    waiting: int = 0           # reviewer comments the PR agent has not answered
    drafts: int = 0            # replies drafted for you to post
    branch: str = ""          # the internal branch the pull request was made from
    head: str = ""            # that branch's commit on this machine; empty when there is none to show a diff of

    @classmethod
    def load(cls, container, key: str) -> "OrgPrViewModel | None":
        """None when the ticket has no pull request on the org's repo."""
        settings = container.settings()
        with container.session() as s:
            url = s.tickets.last_note(key, "pr")
            if not url:
                return None
            gh = s.pull_requests.status(url)
            state = review.state(s.tickets.last_note(key, review.STATE))
            ended = s.tickets.last_note(key, review.ENDED)
            word = ("merged" if ended == "merged" or gh.get("merged") else "closed" if ended == "closed" or gh.get("state") == "CLOSED"
                    else "open")
            pol = state.get("policy") or {}
            rules = [f"{pol['approvals']} approval{'s' if pol['approvals'] != 1 else ''}"] if pol.get("approvals") else []
            rules += [f"checks: {', '.join(pol['checks'])}"] if pol.get("checks") else []
            rules += ["conversations resolved"] if pol.get("threads") else []
            head = s.workspace(settings).branch_head(key) if settings.repos else None
            number = re.search(r"/pull/(\d+)", url)
            return cls(
                key=key, branch=branch_for(key), head=head or "", url=url, number=number.group(1) if number else "", state=word, tone=pr_state(word if word != "open" else review.status_line(state), state.get("decision")), checks=gh.get("checks", "") or "none",
                review=review.status_line(state), ready=state.get("ready"), blockers=list(state.get("blockers") or []),
                policy=", ".join(rules),
                waiting=len(review.pending(s.tickets.last_note(key, review.ITEMS), s.tickets.last_note(key, review.HANDLED))),
                drafts=len(review.drafts(s.tickets.last_note(key, review.REPLIES))))
