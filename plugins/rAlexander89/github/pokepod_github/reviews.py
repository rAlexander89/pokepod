"""What reviewers said on a pull request, from GitHub's answers. Pure: nothing here runs `gh`.

An item is one thing a person said that may need an answer: a review's own text, an inline comment on the diff, or a
comment in the conversation. The authenticated user's own words (the replies pokepod posts) and bots' are left out, so
an answer never starts another round.
"""

from __future__ import annotations

import json
import re

PR_URL = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/pull/(\d+)")
MAX_BODY = 4000  # one reviewer's text, as far as an agent reads it


def pr_parts(url: str) -> tuple[str, str, int] | None:
    """(owner, repo, number) from a pull request's address, or None when it is not one."""
    found = PR_URL.match(url or "")
    return (found.group(1), found.group(2), int(found.group(3))) if found else None


def decode_pages(text: str) -> list:
    """`gh api --paginate` prints one JSON array per page, one after the other. Joined into one list."""
    out, decoder, i, text = [], json.JSONDecoder(), 0, (text or "").strip()
    while i < len(text):
        value, end = decoder.raw_decode(text, i)
        out.extend(value if isinstance(value, list) else [value])
        i = end
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def _who(entry: dict) -> tuple[str, bool]:
    user = entry.get("user") or {}
    return str(user.get("login") or ""), user.get("type") == "Bot"


def _item(kind: str, entry: dict, at: str, **extra) -> dict:
    author, _ = _who(entry)
    return {"key": f"{kind}:{entry.get('id')}", "kind": kind, "id": entry.get("id"), "author": author,
            "body": str(entry.get("body") or "").strip()[:MAX_BODY], "at": at or "", **extra}


def reviewers_to_ask(reviews: list, author: str) -> list[str]:
    """The people to ask for another look: everyone who reviewed, once, except the pull request's author and bots."""
    out: list[str] = []
    for r in sorted(reviews, key=lambda r: r.get("submitted_at") or ""):
        who, bot = _who(r)
        if who and not bot and who != author and who not in out:
            out.append(who)
    return out


def feedback(view: dict, me: str, reviews: list, inline: list, comments: list) -> dict:
    """The pull request's review state and the items that may need an answer, oldest first.

    `view` is `gh pr view --json state,reviewDecision`. `approvals` counts people whose latest review is an approval.
    `decision` is GitHub's own verdict against the repo's rules (APPROVED, CHANGES_REQUESTED, REVIEW_REQUIRED, or empty
    when the repo asks for no review), so how many approvals are enough is whatever the repo says.
    """
    latest: dict[str, str] = {}
    items: list[dict] = []
    for r in sorted(reviews, key=lambda r: r.get("submitted_at") or ""):
        author, bot = _who(r)
        state = str(r.get("state") or "").upper()
        if author and state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[author] = state
        if author == me or bot or state not in ("COMMENTED", "CHANGES_REQUESTED") or not str(r.get("body") or "").strip():
            continue
        items.append(_item("review", r, r.get("submitted_at"), state=state))
    for c in inline:
        author, bot = _who(c)
        if author != me and not bot and str(c.get("body") or "").strip():
            items.append(_item("inline", c, c.get("created_at"), path=c.get("path") or "",
                               line=c.get("line") or c.get("original_line"), reply_to=c.get("in_reply_to_id")))
    for c in comments:
        author, bot = _who(c)
        if author != me and not bot and str(c.get("body") or "").strip():
            items.append(_item("comment", c, c.get("created_at")))
    items.sort(key=lambda i: (i["at"], i["key"]))
    return {"ok": True, "state": str(view.get("state") or ""), "decision": str(view.get("reviewDecision") or ""),
            "approvals": sum(1 for s in latest.values() if s == "APPROVED"),
            "changes_requested": sorted(a for a, s in latest.items() if s == "CHANGES_REQUESTED"),
            "me": me, "items": items}
