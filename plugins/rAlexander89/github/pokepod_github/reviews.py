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


READY_STATES = ("CLEAN", "HAS_HOOKS", "UNSTABLE")  # GitHub's own verdict that every merge rule is met (UNSTABLE: only checks
                                                   # the rules do not require are failing)
FAILED = ("FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR")
RUNNING = ("PENDING", "QUEUED", "IN_PROGRESS", "WAITING", "EXPECTED", "REQUESTED")


def policy(rules: list, protection: dict) -> dict:
    """What the repo requires before a pull request into its base branch can merge, as far as it can be read: rulesets
    (`/rules/branches/<base>`, readable with read access) and classic branch protection (admins only; ignored when it
    cannot be read). It describes the rules; whether they are met is GitHub's `mergeStateStatus`."""
    approvals, checks, threads = 0, [], False
    for rule in rules if isinstance(rules, list) else []:
        p = rule.get("parameters") or {}
        if rule.get("type") == "pull_request":
            approvals = max(approvals, int(p.get("required_approving_review_count") or 0))
            threads = threads or bool(p.get("required_review_thread_resolution"))
        elif rule.get("type") == "required_status_checks":
            checks += [c.get("context") for c in p.get("required_status_checks") or [] if c.get("context")]
    prot = protection if isinstance(protection, dict) else {}
    approvals = max(approvals, int((prot.get("required_pull_request_reviews") or {}).get("required_approving_review_count") or 0))
    checks += list((prot.get("required_status_checks") or {}).get("contexts") or [])
    threads = threads or bool((prot.get("required_conversation_resolution") or {}).get("enabled"))
    return {"approvals": approvals, "checks": sorted(set(checks)), "threads": threads}


def _checks(rollup: list) -> list[dict]:
    out = []
    for c in rollup or []:
        name = c.get("name") or c.get("context") or ""
        result = str(c.get("conclusion") or c.get("state") or "").upper()
        status = str(c.get("status") or "").upper()
        out.append({"name": name, "url": c.get("detailsUrl") or c.get("targetUrl") or "",
                    "failed": result in FAILED, "running": (status in RUNNING and not result) or result in RUNNING})
    return [c for c in out if c["name"]]


def merge_criteria(view: dict, rules: dict, approvals: int, changes_requested: list) -> dict:
    """Whether the pull request meets the repo's merge requirements, and if not, what is missing, in words. The verdict is
    GitHub's own `mergeStateStatus`: it is computed against the repo's branch protection and rulesets, so the org's
    policy decides, not a number kept here. `rules` is `policy(...)`, used only to say what is missing."""
    state = str(view.get("mergeStateStatus") or "").upper()
    draft = bool(view.get("isDraft")) or state == "DRAFT"
    checks = _checks(view.get("statusCheckRollup"))
    failed, running = [c["name"] for c in checks if c["failed"]], [c["name"] for c in checks if c["running"]]
    if state in READY_STATES and not draft:
        return {"ready": True, "blockers": [], "merge_state": state, "checks": checks}
    blockers: list[str] = []
    if draft:
        blockers.append("it is still a draft")
    if state == "DIRTY":
        blockers.append("it has merge conflicts with main")
    if state == "BEHIND":
        blockers.append("it is behind main")
    if state in ("", "UNKNOWN"):
        blockers.append("GitHub has not finished working out whether it can merge")
    if state == "BLOCKED":
        if changes_requested:
            blockers.append("changes requested by " + ", ".join(changes_requested))
        elif view.get("reviewDecision") in ("REVIEW_REQUIRED", "") and rules.get("approvals"):
            short = max(0, int(rules["approvals"]) - int(approvals))
            blockers.append(f"it needs {short} more approval{'s' if short != 1 else ''}" if short else "it needs a review it does not have yet")
        elif view.get("reviewDecision") == "REVIEW_REQUIRED":
            blockers.append("it needs an approving review")
        blockers += [f"the check {n} failed" for n in failed] + [f"the check {n} is still running" for n in running]
        if rules.get("threads"):
            blockers.append("review conversations may need resolving")
        if not blockers:
            blockers.append("the repo's merge rules are not met (for example a required reviewer or a conversation to resolve)")
    return {"ready": False, "blockers": blockers, "merge_state": state, "checks": checks}


def check_items(checks: list[dict], head: str) -> list[dict]:
    """A failed check as something to act on, one per check and commit, so a new push that still fails is new work."""
    return [{"key": f"check:{c['name']}:{head[:8]}", "kind": "check", "id": c["name"], "author": "CI", "at": "~",
             "body": f"The check '{c['name']}' failed on {head[:8]}. Details: {c['url'] or 'see the pull request'}"}
            for c in checks if c["failed"]]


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
