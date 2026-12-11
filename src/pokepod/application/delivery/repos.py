"""Which repo each ticket is worked in, read from the ticket and its history, and the workspace that follows it."""

from __future__ import annotations

import json
from typing import Callable

from pokepod.domain.workspace import ticket_repo


class TicketRepos:
    """The choice for each ticket. `repos` is (name, folder name) in linked order; answers are kept for one session."""

    def __init__(self, repos: list[tuple[str, str]], label_map: dict[str, str], *, detail: Callable[[str], dict | None],
                 has_branch: Callable[[str, str], bool]):
        self._repos = list(repos)
        self._labels = dict(label_map)
        self._detail = detail
        self._has_branch = has_branch  # (repo name, ticket key): does that repo hold the ticket's branch
        self._seen: dict[str, ticket_repo.Choice] = {}

    @property
    def names(self) -> list[str]:
        return [n for n, _ in self._repos]

    @property
    def default(self) -> str:
        return self._repos[0][0] if self._repos else ""

    def choice(self, key: str) -> ticket_repo.Choice:
        if len(self._repos) < 2:
            return ticket_repo.choose(self._repos)
        if key not in self._seen:
            self._seen[key] = self._read(key)
        return self._seen[key]

    def forget(self, key: str) -> None:
        self._seen.pop(key, None)

    def name(self, key: str) -> str:
        """The repo to work in. A repo that is no longer linked falls back to the default for reading; a run refuses it."""
        found = self.choice(key)
        return self.default if found.missing else found.name

    def _read(self, key: str) -> ticket_repo.Choice:
        detail = self._detail(key) or {"ticket": {}, "events": []}
        ticket = detail["ticket"]
        notes = {ticket_repo.PINNED: "", ticket_repo.CHOSEN: ""}
        for e in detail["events"]:
            if e.get("kind") in notes:
                notes[e["kind"]] = e.get("detail") or ""
        pinned = notes[ticket_repo.PINNED]
        if not pinned:  # a branch made before the note existed, or by hand
            pinned = next((n for n in self.names if self._has_branch(n, key)), "")
        try:
            labels = json.loads(ticket.get("labels") or "[]")
        except ValueError:
            labels = []
        text = " ".join(str(ticket.get(f) or "") for f in ("summary", "description", "acceptance"))
        return ticket_repo.choose(self._repos, pinned=pinned, chosen=notes[ticket_repo.CHOSEN], labels=labels,
                                  label_map=self._labels, text=text)


class RoutedWorkspace:
    """The Workspace contract over several repos: each call about a ticket goes to the repo that ticket is worked in.
    A call that names no ticket goes to the default repo; use `of(workspace, key)` where the ticket matters."""

    def __init__(self, repos: TicketRepos, make: Callable[[str], object]):
        self.repos = repos
        self._make = make
        self._made: dict[str, object] = {}

    def named(self, name: str):
        if name not in self._made:
            self._made[name] = self._make(name)
        return self._made[name]

    def for_key(self, key: str):
        return self.named(self.repos.name(key))

    def __getattr__(self, method: str):
        if method.startswith("_") or not callable(getattr(self.named(self.repos.default), method)):
            raise AttributeError(method)
        keyed = {"ensure_worktree", "bring_up_to_date", "update_from_main", "build_pp_dev", "diff_range", "diff_stat",
                 "diff_text", "unpushed", "branch_head", "worktree_exists", "worktree_head", "push_branch", "stray_commits"}

        def call(*args, **kwargs):
            key = (args[0] if args else kwargs.get("key")) if method in keyed else None
            target = self.for_key(key) if key else self.named(self.repos.default)
            return getattr(target, method)(*args, **kwargs)
        return call


def of(workspace, key: str):
    """The workspace of the repo `key` is worked in. A workspace over one repo is that already."""
    return workspace.for_key(key) if isinstance(workspace, RoutedWorkspace) else workspace
