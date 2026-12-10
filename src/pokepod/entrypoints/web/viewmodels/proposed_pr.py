"""The pull request that dispatching would open, as the person reads it first."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pokepod.application.delivery.plan import limitations
from pokepod.domain.board.errors import BoardError
from pokepod.domain.board.events import last_build, perf_review_needed
from pokepod.domain.delivery import rerun
from pokepod.entrypoints.web import activity, diffview, headsup
from pokepod.entrypoints.web.pipeline import role_name
from pokepod.entrypoints.web.viewmodels.diff import DiffViewModel
from pokepod.entrypoints.web.viewmodels.rerun import rerun_control

CAVEATS_FROM = ("dev", "pr_review", "perf_review", "qa", "pr_agent")
# what a reviewer says about work left unproven, beyond the "could not read or check" that plans report
UNPROVEN = re.compile(r"\b(?:not|never) (?:run|tested|verified|built|exercised)\b|\bunverified\b|\buntested\b|"
                      r"\b(?:didn't|did not|couldn't|could not) (?:run|test|build)\b|\bhas to confirm\b", re.I)


def caveats_in(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"(?<=[.;!?\n])\s+|\n+", text or "")]
    unproven = [p[:240] for p in parts if p and UNPROVEN.search(p)]
    return limitations(text) + [p for p in unproven if p not in limitations(text)]


def proposal_card(s, settings, key: str) -> dict | None:
    """The proposal with what the page adds to it: the files changed, the checks in words and the agents' caveats."""
    if not settings.repos:
        return None
    try:
        proposal = s.publish(settings).proposal(key)
        if proposal is None:
            return None
        changed = diffview.parse(s.workspace(settings).diff_text(key))
    except (RuntimeError, OSError):
        return None
    history = s.tickets.history(key)
    said = _said(s, key, history)
    skipped = not perf_review_needed(history)

    def state(role: str) -> str:
        if skipped and role == "perf_review":
            return "skipped"
        return "passed" if role in proposal["approved"] else "stale" if role in proposal["stale"] else "missing"

    checks = [(role_name(r), state(r)) for r in proposal["required"]]
    checks.append(("PokeRun", "passed" if proposal["pokerun"] else "stale" if proposal["pokerun_stale"] else "missing"))
    built = last_build(history)
    if built:
        checks.append(("Build", "stale" if built.get("head") != proposal["head"] else "passed" if built["ok"] else "failed"))
    return {**proposal, "files": [{"name": f.title, "adds": f.adds, "dels": f.dels} for f in changed.files],
            "adds": changed.adds, "dels": changed.dels, "checks": checks, "unverified": headsup.groups(said),
            "verified": [r for r in rerun.results(history) if r["ok"]]}


def _said(s, key: str, history) -> list[tuple[str, str]]:
    """(who, line) for everything the agents left unproven. A re-run that proved something takes its lines away: what was
    said before it about a subject it checked, and what QA said before it at all."""
    since = rerun.last_request(history)
    proven = {headsup.subject(r["command"]) for r in rerun.results(history) if r["ok"]}
    said = []
    for comment in (s.queries.ticket_detail(key) or {}).get("comments", []):
        if comment["author"] not in CAVEATS_FROM:
            continue
        older = since is not None and (comment.get("created_at") or 0) < since["at"]
        for line in caveats_in(comment["body"] or ""):
            if older and (comment["author"] == "qa" or headsup.subject(line) in proven):
                continue
            said.append((role_name(comment["author"]), line))
    return said


def confirm_words(p: dict) -> str:
    if p["url"]:
        return (f"This pushes {len(p['commits'])} commit(s) on {p['branch']} to the open pull request in {p['repo']} and asks "
                "its reviewers to look again. Pocket Pod does not merge it.")
    return (f"This pushes {p['branch']} and opens a pull request in {p['repo']} into {p['base']}, under your name, titled: "
            f"{p['title']}. Pocket Pod does not merge it.")


@dataclass
class ProposedPrViewModel(DiffViewModel):
    template = "proposed_pr.html"
    proposal: dict | None = None
    notice: str = ""
    rerun: dict | None = None

    @staticmethod
    def edit(container, key: str, title: str, words: str) -> str:
        """Save the person's title and description. Returns what to tell them."""
        try:
            with container.session() as s:
                s.publish(container.settings()).edit_draft(key, title, words)
        except BoardError as e:
            return str(e)
        return "Saved. This is what Dispatch will send."

    @classmethod
    def open(cls, container, key: str, notice: str = "") -> "ProposedPrViewModel":
        settings = container.settings()
        page = cls.load(container, key)
        with container.session() as s:
            page.proposal = proposal_card(s, settings, key)
        page.button, page.rerun = dispatch_button(page.proposal), rerun_control(container, key)
        page.notice = notice
        return page


def dispatch_button(p: dict | None) -> dict | None:
    """The Dispatch button as every page shows it: its words, the confirm, and why it cannot be pressed."""
    if p is None:
        return None
    why = ("This repo is local only, so there is nowhere to dispatch it." if not p["hosted"] else
           "The repo has no origin remote, so there is nowhere to push it." if not p["remote"] else
           f"Stacked on {p['waits_for']}: dispatch that one first." if p["waits_for"] else
           "The PokeRun has not passed at the current commit." if not p["pokerun"] else
           "Pokepod is busy with another run. You can send it when that finishes." if activity.snapshot()["jobs"] else "")
    return {"key": p["key"], "label": "Update PR" if p["url"] else "Dispatch PR", "confirm": confirm_words(p), "why_not": why}
