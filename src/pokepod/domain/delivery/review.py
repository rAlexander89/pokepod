"""A pull request's review rounds, as the ticket's notes hold them. Pure: no I/O.

The harness reads the pull request and writes what it finds as notes on the ticket. The PR agent works from those
notes and writes back what it handled. Nothing here talks to a forge.
"""

from __future__ import annotations

import json

ITEMS = "review_items"      # the reviewers' items not answered yet, as the harness last read them
HANDLED = "review_handled"  # keys of the items the PR agent answered or turned into rework
STATE = "review_state"      # the pull request's state, decision and approvals, as last read
DRAFT = "pr_draft"          # the title and body the PR agent wrote for the pull request, for one commit
ENDED = "pr_ended"          # "merged" or "closed" once the pull request ended, "open" if it was reopened; work stops on both
READY = "review_ready"      # "yes" while the pull request meets the repo's merge requirements, "no" after it stops
REPLIES = "review_replies"  # replies the PR agent drafted that wait for the person to post them

MAX_TITLE = 200
MAX_BODY = 6000
MAX_REPLY = 3000


def ended(note: str | None) -> bool:
    """The pull request was merged or closed, so no more work is done on its ticket."""
    return note in ("merged", "closed")


def encode(value) -> str:
    """The note text for a value. The same value always gives the same text, so a repeat is recognised as one."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _load(text: str | None, empty):
    try:
        value = json.loads(text) if text else empty
    except ValueError:
        return empty
    return value if isinstance(value, type(empty)) else empty


def handled_keys(note: str | None) -> set[str]:
    return set(_load(note, []))


def with_handled(note: str | None, keys) -> str:
    return encode(sorted(handled_keys(note) | set(keys)))


def unanswered(items: list[dict], handled_note: str | None) -> list[dict]:
    """The items no one has answered yet."""
    done = handled_keys(handled_note)
    return [i for i in items if i.get("key") not in done]


def pending(items_note: str | None, handled_note: str | None) -> list[dict]:
    """What the PR agent still has to answer: the items last read, less those it handled since."""
    return unanswered(_load(items_note, []), handled_note)


def state(note: str | None) -> dict:
    return _load(note, {})


def draft_for(note: str | None, head: str | None) -> tuple[str, str] | None:
    """The drafted (title, body) when it was written for this commit, else None."""
    d = _load(note, {})
    if head and d.get("head") == head and str(d.get("title", "")).strip() and str(d.get("body", "")).strip():
        return str(d["title"]), str(d["body"])
    return None


def draft_note(head: str, title: str, body: str) -> str:
    return encode({"head": head, "title": title.strip()[:MAX_TITLE], "body": body.strip()[:MAX_BODY]})


def quote(item: dict, limit: int = 140) -> str:
    """One item as a line for a ticket comment: who, where, and the start of what they said."""
    where = f" on {item['path']}" + (f":{item['line']}" if item.get("line") else "") if item.get("path") else ""
    text = " ".join(str(item.get("body", "")).split())
    return f"{item.get('author', '?')}{where}: {text[:limit]}" + ("..." if len(text) > limit else "")


def drafts(note: str | None) -> list[dict]:
    """The drafted replies waiting for the person: [{"item": key, "to": author, "about": quote, "body": text}]."""
    return _load(note, [])


def with_draft(note: str | None, draft: dict) -> str:
    return encode([d for d in drafts(note) if d.get("item") != draft["item"]] + [draft])


def without_draft(note: str | None, item: str) -> str:
    return encode([d for d in drafts(note) if d.get("item") != item])


def status_line(s: dict) -> str:
    """The pull request's review state in a few words, for a card."""
    if not s:
        return ""
    if s.get("state") == "MERGED":
        return "merged"
    if s.get("state") == "CLOSED":
        return "closed without merging"
    if "ready" in s:  # read with the repo's merge rules: GitHub's own verdict
        if s["ready"]:
            return "ready to merge: waiting for the org"
        blockers = [str(b) for b in s.get("blockers") or []]
        return "not mergeable yet: " + "; ".join(blockers[:3]) if blockers else "not mergeable yet"
    decision = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes requested",
                "REVIEW_REQUIRED": "waiting for review"}.get(s.get("decision") or "", "")
    n = int(s.get("approvals") or 0)
    parts = [decision] if decision else []
    if n:
        parts.append(f"{n} approval{'s' if n != 1 else ''}")
    return ", ".join(parts) or "open"
