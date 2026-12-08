"""Where a notice leads, worked out when it is shown."""

from __future__ import annotations

# these only say something is ready: opening one is reading it. An error stays until it is dealt with or dismissed.
READ_ON_OPEN = ("info", "success")


def anchor(notice: dict) -> str:
    return "" if notice["kind"] in READ_ON_OPEN else "#needs-you"


def destination(notice: dict) -> str:
    """The page a notice is about: the one it names, else its ticket's (at the problem, for an error or warning)."""
    if notice.get("href"):
        return notice["href"]
    return f"/sprints/ticket/{notice['ticket']}{anchor(notice)}" if notice.get("ticket") else ""


def with_link(notice: dict) -> dict:
    """The notice with `open` ({href, text}) when it leads somewhere, and `anchor` for its ticket links."""
    where = destination(notice)
    text = notice.get("link_text") or ("Open ticket" if notice.get("ticket") else "Open")
    href = f"/notices/{notice['id']}/open" if notice["kind"] in READ_ON_OPEN else where
    return {**notice, "anchor": anchor(notice), "open": {"href": href, "text": text} if where else None}
