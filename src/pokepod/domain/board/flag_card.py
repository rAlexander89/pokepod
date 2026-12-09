"""What a "Needs you" flag asks of the person. Pure.

The flag's one-sentence summary is its reason, so every page and alert shows it. The rest is a note beside it.
"""

from __future__ import annotations

import json

NOTE = "flag_card"
LABELS = {"question": "Decision needed", "stuck": "Stuck", "unsafe": "Needs approval", "external": "Changed outside Pokepod"}
FIXERS = {"agent": "The agent can fix this when it runs again.",
          "pokepod": "This is a problem in Pokepod, not something you decide. Its maintainer can fix it.",
          "repo": "The repo's owner can fix this (its setup, its rules or its access)."}
ACTIONS = ("move_done",)  # one-press answers Pokepod's own flags may offer
SUMMARY_MAX = 200


def make(kind: str, summary: str, ask: str = "", options=(), detail: str = "", who_fixes: str = "", action: str = "") -> dict:
    """The checked fields. What is refused says what to send instead."""
    kind, summary, ask = str(kind).strip(), " ".join(str(summary).split()), " ".join(str(ask).split())
    options = [" ".join(str(o).split()) for o in options or () if str(o).strip()]
    if kind not in LABELS:
        raise ValueError(f"flag not set: kind must be one of {', '.join(LABELS)}")
    if not summary:
        raise ValueError("flag not set: give a summary, one plain sentence saying what is wrong, and try again")
    if len(summary) > SUMMARY_MAX:
        raise ValueError(f"flag not set: keep the summary within {SUMMARY_MAX} characters and put the rest in detail")
    if kind == "question" and not ask:
        raise ValueError("flag not set: a question needs an ask, one sentence saying what the person should decide")
    if options and not 2 <= len(options) <= 4:
        raise ValueError("flag not set: give 2 to 4 options, or none")
    if kind == "stuck":
        who_fixes = who_fixes or "agent"
        if who_fixes not in FIXERS:
            raise ValueError(f"flag not set: who_fixes must be one of {', '.join(FIXERS)}")
    return {"kind": kind, "summary": summary, "ask": ask[:300], "options": [o[:60] for o in options],
            "detail": str(detail).strip()[:4000], "who_fixes": who_fixes if kind == "stuck" else "",
            "action": action if action in ACTIONS else ""}


def of(kind: str, message: str, ask: str, **more) -> dict:
    """For Pokepod's own flags: the first line of the message is the summary, and all of it is the detail."""
    first = " ".join(str(message).strip().split("\n", 1)[0].split())
    short = first if len(first) <= SUMMARY_MAX else first[:SUMMARY_MAX - 1].rsplit(" ", 1)[0] + "…"
    more.setdefault("detail", "" if short == str(message).strip() else str(message))
    return make(kind, short or "Something needs you", ask, **more)


def encode(card: dict) -> str:
    return json.dumps(card, sort_keys=True)


def for_flag(events, reason: str) -> dict | None:
    """The card of the flag whose reason is `reason`, from newest-first (kind, detail) pairs; None for a free-text flag."""
    for kind, detail in events:
        if kind != NOTE:
            continue
        try:
            card = json.loads(detail or "")
        except ValueError:
            continue
        if isinstance(card, dict) and card.get("summary") == reason and card.get("kind") in LABELS:
            return card
    return None


def headline(card: dict) -> str:
    """What an alert says: the label and the summary."""
    return f"{LABELS[card['kind']]}: {card['summary']}"
