"""Which linked repo a ticket is worked in, and why. Pure.

With one repo linked there is nothing to decide. With several, in order: the repo its work already started in; the person's
own choice on the ticket; a label they mapped to a repo; the one repo whose name the ticket's text mentions; the first
linked, which is the default."""

from __future__ import annotations

import re
from dataclasses import dataclass

PINNED = "repo"  # ticket history note: the repo the ticket's branch was made in
CHOSEN = "repo_choice"  # ticket history note: the repo the person picked ("" takes the pick back)


@dataclass(frozen=True)
class Choice:
    name: str  # "" when no repo is linked
    how: str  # "only", "started", "chosen", "label", "text", "default" or "unlinked"
    reason: str
    missing: str = ""  # work started in, or the person picked, a repo that is no longer linked

    @property
    def locked(self) -> bool:
        return self.how == "started"


def _mentions(text: str, name: str) -> bool:
    return len(name) >= 3 and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)", text, re.I) is not None


def choose(repos: list[tuple[str, str]], *, pinned: str = "", chosen: str = "", labels: list[str] | None = None,
           label_map: dict[str, str] | None = None, text: str = "") -> Choice:
    """`repos` is (name, folder name) in the order they were linked."""
    names = [n for n, _ in repos]
    if not names:
        return Choice("", "only", "no repo is linked")
    if len(names) == 1:
        return Choice(names[0], "only", "the only linked repo")
    if pinned:
        if pinned in names:
            return Choice(pinned, "started", "work on this ticket started there")
        return Choice(pinned, "unlinked", f"work on this ticket started in {pinned}, which is no longer linked", pinned)
    if chosen:
        if chosen in names:
            return Choice(chosen, "chosen", "you chose it for this ticket")
        return Choice(chosen, "unlinked", f"you chose {chosen}, which is no longer linked", chosen)
    mapped = {k.strip().lower(): v for k, v in (label_map or {}).items()}
    for label in labels or []:
        name = mapped.get(str(label).strip().lower())
        if name in names:
            return Choice(name, "label", f"the label {label} is mapped to it")
    named = [n for n, folder in repos if _mentions(text, n) or _mentions(text, folder)]
    if len(named) == 1:
        return Choice(named[0], "text", "the ticket mentions it by name")
    why = "the ticket mentions more than one repo, so the default is used" if named else "the default: the first repo linked"
    return Choice(names[0], "default", why)


def parse_label_map(text: str, repos: list[str]) -> dict[str, str]:
    """`label = repo` lines as a person types them. Raises ValueError naming the line that cannot be used."""
    out: dict[str, str] = {}
    for line in str(text or "").splitlines():
        if not line.strip():
            continue
        label, sep, repo = line.partition("=")
        label, repo = label.strip(), repo.strip()
        if not sep or not label or not repo:
            raise ValueError(f"write each line as label = repo, not {line.strip()!r}")
        if repo not in repos:
            raise ValueError(f"no linked repo is called {repo!r}")
        out[label] = repo
    return out


def brief(choice: Choice, names: list[str]) -> str:
    """What an agent is told when several repos are linked."""
    if len(names) < 2:
        return ""
    others = ", ".join(n for n in names if n != choice.name)
    return (f"\n\nSeveral repos are linked. This ticket is worked in {choice.name} ({choice.reason}). You may change only that "
            f"repo. The others ({others}) are not part of this run: if the ticket needs a change in one of them, or in a repo "
            "that is not linked, flag the ticket and say which repo and what change.")
