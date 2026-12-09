"""A problem report a person can send to the project as a GitHub issue.

Pocket Pod sends nothing itself. It builds the issue text and a link that opens GitHub's "new issue" page with that text
filled in; the person reads it, edits it and presses the button on github.com under their own account. Because that page is
public, `scrub` takes out what is easy to take out (emails, home folder names, passwords in links) before the text is shown.
It is best effort: the person is told to read the text, and everything in it is theirs to change.

Nothing about the board is added on its own: no ticket keys, titles or comments. Only what the person wrote, what they chose
to keep from the failed run, and facts about the install.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

REPO = "rAlexander89/pokepod"
NEW_ISSUE = f"https://github.com/{REPO}/issues/new"
MAX_LINK = 7000  # characters in the whole link: GitHub takes about 8,000
MAX_TITLE = 100
MAX_WHAT, MAX_EXPECTED = 2000, 1000  # what a person writes by hand
HIDDEN = "<hidden>"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_HOME = re.compile(r"(?:/Users|/home)/[^/\s\"'`:]+")
_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")
_PARAM = re.compile(r"(?i)([?&](?:token|access_token|key|api_key|apikey|secret|password|passwd|auth|sig|signature)=)[^&\s\"']+")


def scrub(text: str) -> str:
    """The text without emails, home folder names, passwords in links and secret-looking link parameters."""
    text = _CREDENTIALS.sub(lambda m: m.group(1) + HIDDEN + "@", text)
    text = _PARAM.sub(lambda m: m.group(1) + HIDDEN, text)
    text = _EMAIL.sub("<email>", text)
    return _HOME.sub("~", text)


def diagnostics(version: str, python: str, system: str, plugins: dict[str, str]) -> str:
    """Facts about the install, one per line: nothing about the person, the repo or the board."""
    lines = [f"Pocket Pod: {version}", f"Python: {python}", f"System: {system}"]
    if plugins:
        lines.append("Plugins: " + ", ".join(f"{name} {v}" for name, v in sorted(plugins.items())))
    return "\n".join(lines)


def _body(what: str, expected: str, detail: str, setup: str, note: str = "") -> str:
    parts = ["## What happened", what.strip() or "(not said)", "", "## What I expected", expected.strip() or "(not said)"]
    if detail.strip():
        parts += ["", "## Details", "```", detail.strip(), "```"]
    if note:
        parts += ["", note]
    parts += ["", "## My setup", setup.strip()]
    return "\n".join(parts) + "\n"


def _title(what: str) -> str:
    first = next((line for line in what.splitlines() if line.strip()), "").strip()
    first = " ".join(first.split())
    return first if len(first) <= MAX_TITLE else first[: MAX_TITLE - 1].rstrip() + "…"


def _link(title: str, body: str) -> str:
    return NEW_ISSUE + "?" + urlencode({"title": title, "body": body}, quote_via=quote)


def build(what: str, expected: str, detail: str, setup: str) -> dict:
    """{ready, title, body, url, cut}. Not ready until the person has said what happened.

    `body` is the whole text. When it is too long for a link, the details are cut from the front (the end of a log says
    most) and the link carries a note saying so; `body` stays whole so it can be pasted in instead."""
    what, expected, detail = scrub(what)[:MAX_WHAT], scrub(expected)[:MAX_EXPECTED], scrub(detail)
    if not what.strip():
        return {"ready": False, "title": "", "body": "", "url": "", "cut": False}
    title = _title(what)
    whole = _body(what, expected, detail, setup)
    url = _link(title, whole)
    if len(url) <= MAX_LINK:
        return {"ready": True, "title": title, "body": whole, "url": url, "cut": False}
    note = "_The details were too long for a link and are cut at the start. The full text is below if you pasted it._"
    low, high = 0, len(detail)
    while low < high:  # the most of the details' end that still fits
        mid = (low + high + 1) // 2
        fits = len(_link(title, _body(what, expected, "…" + detail[-mid:], setup, note))) <= MAX_LINK
        low, high = (mid, high) if fits else (low, mid - 1)
    kept = ("…" + detail[-low:]) if low else ""
    while len(_link(title, _body(what, expected, kept, setup, note))) > MAX_LINK and (what or expected):
        what, expected = what[: len(what) * 3 // 4], expected[: len(expected) * 3 // 4]  # all that is left to shorten
    return {"ready": True, "title": title, "body": whole, "url": _link(title, _body(what, expected, kept, setup, note)),
            "cut": True}
