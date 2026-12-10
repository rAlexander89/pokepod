"""Small pure text helpers for the templates: ticket keys in a line, and a comment's preview."""

from __future__ import annotations

import re

from pokepod.entrypoints.web.pipeline import ROLE_NAMES

# A Jira key on its own: not inside another word (abcABC-1, ABC-1x) and not glued to more digits.
TICKET_KEY = re.compile(r"(?<![A-Za-z0-9_-])[A-Z][A-Z0-9]+-\d+(?![A-Za-z0-9_])")
METADATA_LINE = re.compile(r"^[a-z][a-z0-9_]*:(\s|$)")  # `agent: pr_review`, `outcome: approved`
PREVIEW_LIMIT = 160


def key_parts(text: str | None) -> list[tuple[str, bool]]:
    """Split a line into (text, is_ticket_key) parts. The template escapes each part and links the keys, so a message
    can never inject HTML."""
    text = text or ""
    parts, at = [], 0
    for m in TICKET_KEY.finditer(text):
        if m.start() > at:
            parts.append((text[at:m.start()], False))
        parts.append((m.group(), True))
        at = m.end()
    if at < len(text):
        parts.append((text[at:], False))
    return parts


# A line names a role by its id ("ABC-1: dev on in_dev") or as its agent ("ABC-1: Dev agent started").
_ROLE_SAID = {**{role: role for role in ROLE_NAMES},
              **{name if name.endswith("agent") else f"{name} agent": role for role, name in ROLE_NAMES.items()}}
_ROLE = re.compile(r"(?<![A-Za-z0-9_-])(" + "|".join(sorted(map(re.escape, _ROLE_SAID), key=len, reverse=True))
                   + r")(?![A-Za-z0-9_-])")


def log_entry(line: str) -> dict:
    """One line of the activity log: its time, its words, and the ticket and role it is about, for the chip and the
    filter. A role is only read from a line that names a ticket, so "dev" in an ordinary sentence is not a chip."""
    time, sep, text = line.partition("  ")
    if not sep:
        time, text = "", line
    key = TICKET_KEY.search(text)
    role = _ROLE.search(text) if key else None
    return {"time": time, "text": text, "ticket": key.group() if key else "", "role": _ROLE_SAID[role.group()] if role else ""}


def preview(body: str | None, limit: int = PREVIEW_LIMIT) -> dict:
    """The collapsed view of a comment: leading `key: value` metadata lines skipped, the rest joined and cut on a word
    boundary with an ellipsis. `more` says the full text has something the preview does not."""
    lines = [line.strip() for line in (body or "").strip().splitlines() if line.strip()]
    rest = list(lines)
    while rest and METADATA_LINE.match(rest[0]):
        rest.pop(0)
    skipped = bool(rest) and len(rest) < len(lines)  # nothing but metadata: show it rather than nothing
    content = " ".join(rest or lines)
    if len(content) <= limit:
        return {"text": content, "more": skipped}
    cut = content[:limit]
    if not content[limit].isspace() and " " in cut:
        cut = cut[:cut.rindex(" ")]
    return {"text": cut.rstrip(" ,;:-") + "…", "more": True}


# terminal colour and cursor codes, as test runners print them
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b.?")


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)


def headline(reason: str | None, limit: int = 200) -> str:
    """What happened, in a line: a long failure keeps its first sentence and leaves the log to be opened."""
    text = strip_ansi(reason or "").strip()
    # a PokeRun failure says what failed, then ": " and the end of the log
    found = re.match(r"(.*?\bon top of [^:\n]+):\s", text)
    line = found.group(1) + "." if found else text.split("\n", 1)[0].strip()
    return line if len(line) <= limit else line[:limit].rsplit(" ", 1)[0] + "…"


_SPAN = re.compile(r"`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?://[^\s)]+)\)")


def _spans(line: str) -> list[tuple[str, str, str]]:
    """(kind, text, link) pieces of one line: "text", "code", "bold" or "link"."""
    out, at = [], 0
    for m in _SPAN.finditer(line):
        if m.start() > at:
            out.append(("text", line[at:m.start()], ""))
        out.append(("code", m[1], "") if m[1] else ("bold", m[2], "") if m[2] else ("link", m[3], m[4]))
        at = m.end()
    if at < len(line):
        out.append(("text", line[at:], ""))
    return out


def markdown_blocks(text: str | None) -> list[dict]:
    """The Markdown a pull request description uses (headings, lists, code, paragraphs) as data: {kind, lines}."""
    blocks: list[dict] = []
    code: list[str] | None = None
    open_kind = ""

    def add(kind: str, line) -> None:
        nonlocal open_kind
        if kind != open_kind or kind == "heading":
            blocks.append({"kind": kind, "lines": []})
        blocks[-1]["lines"].append(line)
        open_kind = kind

    for line in (text or "").replace("\r", "").split("\n"):
        if code is not None:
            if line.strip().startswith("```"):
                blocks.append({"kind": "code", "lines": code})
                code, open_kind = None, ""
            else:
                code.append(line)
        elif line.strip().startswith("```"):
            code = []
        elif found := re.match(r"\s*#{1,6}\s+(.*)", line):
            add("heading", _spans(found[1]))
        elif found := re.match(r"\s*(?:[-*]|\d+\.)\s+(.*)", line):
            add("list", _spans(found[1]))
        elif not line.strip():
            open_kind = ""
        else:
            add("paragraph", _spans(line))
    if code is not None:
        blocks.append({"kind": "code", "lines": code})
    return blocks
