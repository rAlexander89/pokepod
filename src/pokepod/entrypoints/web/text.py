"""Small pure text helpers for the templates: ticket keys in a line, and a comment's preview."""

from __future__ import annotations

import re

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
