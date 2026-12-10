"""The resolution of a failure, as a page shows it: the diagnosis and how sure Pokepod is, the one proposed fix with its exact
command, what was tried, and the person's other choices. Built from the service; nothing here runs a fix."""

from __future__ import annotations

from urllib.parse import urlsplit

from pokepod.domain.workspace import resolution as res
from pokepod.domain.workspace.resolution import Failure, Proposal

TONES = {res.SURE: "good", res.LIKELY: "warn", res.GUESS: "neutral"}
WORDS = {res.SURE: "sure", res.LIKELY: "likely", res.GUESS: "a guess"}


def safe_back(back: str, default: str = "/setup") -> str:
    """Only a path on this site: a form field must not send a person elsewhere."""
    path = urlsplit(back or "")
    return default if path.scheme or path.netloc or not (back or "").startswith("/") or (back or "").startswith("//") else back[:300]


def of(failure: dict) -> Failure:
    return Failure(str(failure.get("check", "")), str(failure.get("kind", "")), str(failure.get("text", "")), str(failure.get("subject", "")))


def card(container, failure: Failure, back: str, *, proposal: Proposal | None = None, message: str = "", output: str = "",
         waiting: bool = False, needs_confirm: str = "", ok: bool | None = None) -> dict:
    """Everything the partial needs for one failure."""
    p = proposal or container.resolution().proposal(failure)
    d, a = p.diagnosis, p.action
    return {
        "id": failure.id, "check": failure.check, "kind": failure.kind, "subject": failure.subject, "text": failure.text,
        "back": safe_back(back), "status": p.status,
        "summary": d.summary, "cause": d.cause, "why": d.why, "confidence": WORDS[d.confidence], "tone": TONES[d.confidence],
        "says": d.says, "evidence": list(d.evidence), "known": p.known, "source": p.source,
        "action": {"kind": a.kind, "label": a.label, "command": a.command, "touches": a.touches, "steps": list(a.steps),
                   "who": a.who, "request": a.request, "link": a.link, "runnable": a.runnable, "risk": a.risk,
                   "operator": a.kind == res.OPERATOR, "starts": a.kind == res.START},
        "tried": [{"label": t.label, "command": t.command, "outcome": t.outcome, "output": t.output} for t in p.tried],
        "suggestion": p.suggestion, "message": message, "output": output, "waiting": waiting, "needs_confirm": needs_confirm,
        "ok": ok}


def cards(container, failures: list[Failure], back: str, note: dict | None = None) -> list[dict]:
    """One card for each failure, once. `note` is what the last press said, {id, message, output}, shown on its own card."""
    note = note or {}
    seen, out = set(), []
    for f in failures:
        if f.id in seen:
            continue
        seen.add(f.id)
        try:
            said = note if note.get("id") == f.id else {}
            out.append(card(container, f, back, message=said.get("message", ""), output=said.get("output", "")))
        except Exception as e:  # a resolution that cannot be built must not take the page down: the failure still shows, with the person's part
            out.append(_plain(f, back, str(e)))
    return out


def _plain(f: Failure, back: str, why: str) -> dict:
    return {"id": f.id, "check": f.check, "kind": f.kind, "subject": f.subject, "text": f.text, "back": safe_back(back), "status": res.OPEN,
            "summary": f.text or "Something failed.", "cause": "Pokepod could not investigate this one.", "why": res.clip(why, 160),
            "confidence": WORDS[res.GUESS], "tone": "neutral", "says": res.CONFIDENCE_WORDS[res.GUESS], "evidence": [], "known": "",
            "source": "rules", "tried": [], "suggestion": "", "message": "", "output": "", "waiting": False, "needs_confirm": "", "ok": None,
            "action": {"kind": res.PERSON, "label": "Look into it", "command": "", "steps": ["Read the message above and fix what it names.",
                                                                                   "Press Check again when done."],
                       "who": "you", "request": "", "link": "", "runnable": False, "risk": "", "operator": False, "starts": False}}


def attach(container, value, back: str):
    """The same data with a resolution next to every prerequisite row that is not met: copied, never changed in place, because
    the rows are kept for half a minute and shared."""
    if isinstance(value, list):
        return [attach(container, v, back) for v in value]
    if isinstance(value, dict):
        out = {k: attach(container, v, back) for k, v in value.items()}
        if isinstance(value.get("failure"), dict) and value.get("state") in ("missing", "confirm"):
            out["resolution"] = cards(container, [of(value["failure"])], back)[0:1]
        return out
    return value
