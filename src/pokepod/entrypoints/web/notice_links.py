"""Where a notice leads, worked out when it is shown."""

from __future__ import annotations

# these only say something is ready: opening one is reading it. An error stays listed until it is dealt with or dismissed.
READ_ON_OPEN = ("info", "success")
# a notice with no page and no ticket of its own, by who raised it: (part of the source, page, words)
BY_SOURCE = (("jira", "/links", "Check the connection"), ("claude-code", "/agents-admin", "Open agents"))


def anchor(notice: dict) -> str:
    return "" if notice["kind"] in READ_ON_OPEN else "#needs-you"


def destination(notice: dict) -> tuple[str, str]:
    """(page, words for its button) a notice is about: the one it names, else its ticket's (at the problem, for an error
    or warning), else the page that deals with its source. ("", "") when there is nowhere to go."""
    if notice.get("href"):
        return notice["href"], notice.get("link_text") or "Open"
    if notice.get("ticket"):
        return f"/sprints/ticket/{notice['ticket']}{anchor(notice)}", notice.get("link_text") or "Open ticket"
    source = (notice.get("source") or "").lower()
    return next(((page, words) for part, page, words in BY_SOURCE if part in source), ("", ""))


def with_link(notice: dict) -> dict:
    """The notice with `open` ({href, text}) when it leads somewhere, and `anchor` for its ticket links. The link goes
    through the notice, so that following it marks it seen."""
    where, words = destination(notice)
    return {**notice, "anchor": anchor(notice),
            "open": {"href": f"/notices/{notice['id']}/open", "text": words} if where else None}
