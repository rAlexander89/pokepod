"""What a "Needs you" flag asks of the person. Pure.

The flag's one-sentence summary is its reason, so every page and alert shows it. The rest is a note beside it.
"""

from __future__ import annotations

import json

from pokepod.domain.shared.redaction import redact

NOTE = "flag_card"
LABELS = {"question": "Decision needed", "stuck": "Stuck", "unsafe": "Needs approval", "external": "Changed outside Pokepod"}
FIXERS = {"agent": "The agent can fix this when it runs again.",
          "person": "You can fix this: it is a setting or an account only you can give.",
          "pokepod": "This is a problem in Pokepod, not something you decide. Its maintainer can fix it.",
          "repo": "The repo's owner can fix this (its setup, its rules or its access)."}
ACTIONS = ("move_done", "set_app", "set_app_login", "choose_app", "set_apps")  # one-press answers Pokepod's own flags may offer
SUMMARY_MAX = 200


def make(kind: str, summary: str, ask: str = "", options=(), detail: str = "", who_fixes: str = "", action: str = "",
         app: str = "", package: str = "") -> dict:
    """The checked fields. What is refused says what to send instead."""
    # whoever raised it, an agent or Pokepod: a credential in the words is taken out before the flag is kept or shown
    kind, summary, ask = str(kind).strip(), " ".join(redact(summary).split()), " ".join(redact(ask).split())
    options = [" ".join(redact(o).split()) for o in options or () if str(o).strip()]
    detail = redact(detail)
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
    return {"kind": kind, "summary": summary, "ask": ask[:300], "options": [o[:300] for o in options],
            "detail": str(detail).strip()[:4000], "who_fixes": who_fixes if kind == "stuck" else "",
            "action": action if action in ACTIONS else "", "app": str(app)[:40], "package": str(package)[:120]}


def of(kind: str, message: str, ask: str, **more) -> dict:
    """For Pokepod's own flags: the first line of the message is the summary, and all of it is the detail."""
    first = " ".join(str(message).strip().split("\n", 1)[0].split())
    short = first if len(first) <= SUMMARY_MAX else first[:SUMMARY_MAX - 1].rsplit(" ", 1)[0] + "…"
    more.setdefault("detail", "" if short == str(message).strip() else str(message))
    return make(kind, short or "Something needs you", ask, **more)


def encode(card: dict) -> str:
    return json.dumps(card, sort_keys=True)


def _decoded(detail: str) -> dict | None:
    try:
        card = json.loads(detail or "")
    except ValueError:
        return None
    return card if isinstance(card, dict) and card.get("kind") in LABELS else None


def open_flags(history) -> list[dict]:
    """What is still being asked, oldest first, as {flag, actor, reason, card}, from the ticket's history (oldest first).
    One flag can hold several questions: clearing it closes all of them."""
    found: list[dict] = []
    for e in history:
        if e.kind == "flag":
            found.append({"flag": e.to_value, "actor": str(e.actor), "reason": e.detail or "", "card": None})
        elif e.kind == "unflag":
            found = [f for f in found if f["flag"] != e.from_value]
        elif e.kind == NOTE and found:
            card = _decoded(e.detail)
            if card and card.get("summary") == found[-1]["reason"]:
                found[-1]["card"] = card
    return found


def triage_may_clear(entries: list[dict]) -> bool:
    """Triage clears only what an agent can get past. A question, an approval, anything a person set or has to fix
    stays until the person has seen it."""
    return all(f["actor"] != "user" and (f["card"] is None or (
        f["card"]["kind"] == "stuck" and f["card"].get("who_fixes") == "agent" and not f["card"].get("action")))
        for f in entries)


def question(entry: dict) -> str:
    """One open flag in words: what was wrong and what was asked."""
    card = entry["card"] or {}
    said = card.get("summary") or " ".join(entry["reason"].split())[:SUMMARY_MAX] or entry["flag"]
    return f"{said} (Asked: {card['ask']})" if card.get("ask") else said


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
