"""The pull request that dispatching would open, as the person reads it first."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pokepod.application.delivery.plan import limitations
from pokepod.domain.board.errors import BoardError
from pokepod.domain.board.events import last_build, perf_review_needed
from pokepod.entrypoints.web import diffview
from pokepod.entrypoints.web.pipeline import role_name
from pokepod.entrypoints.web.viewmodels.diff import DiffViewModel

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
    caveats: list[str] = []
    for comment in reversed((s.queries.ticket_detail(key) or {}).get("comments", [])):
        if comment["author"] in CAVEATS_FROM:
            caveats += [c for c in caveats_in(comment["body"] or "") if c not in caveats]
    skipped = not perf_review_needed(s.tickets.history(key))
    checks = [(role_name(r), "skipped" if skipped and r == "perf_review" else "passed" if r in proposal["approved"] else "missing")
              for r in proposal["required"]] + [("PokeRun", "passed" if proposal["pokerun"] else "missing")]
    built = last_build(s.tickets.history(key))
    if built and built.get("head") == proposal["head"]:
        checks.append(("Build", "passed" if built["ok"] else "missing"))
    return {**proposal, "files": [{"name": f.title, "adds": f.adds, "dels": f.dels} for f in changed.files],
            "adds": changed.adds, "dels": changed.dels, "checks": checks, "caveats": caveats[:8]}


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
        page.notice = notice
        return page
