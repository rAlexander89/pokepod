"""Following Dev's merged changes: which lines are still there later, which were rewritten, and which later commits were fixes.

A change is followed once its pull request has merged and Dev's record names the commits (for an older record that does not,
git is asked for the commits whose message names the ticket). At 7, 30 and 90 days after the merge
the reader looks at the repo as it was then. Everything stays on this machine; the Evals page shows the numbers by Dev's own
outcome and by the model it ran on. The reading of git is behind `reader` (see adapters.workspace.blame).
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.delivery import review, worklog
from pokepod.domain.execution import outcomes

NOT_TRACED = "Dev's commits are not in this repo (squashed or merged elsewhere), so nothing can be said of its lines"


class OutcomeTracker:
    def __init__(self, *, store, keys: Callable[[], list[str]], history: Callable[[str], list], reader,
                 model_for: Callable[[str], str], clock: Callable[[], float]):
        self._store, self._keys, self._history = store, keys, history
        self._reader, self._model_for, self._clock = reader, model_for, clock

    def sync(self) -> int:
        """Start following each merged ticket whose Dev record lists commits. Returns how many are followed."""
        followed = 0
        for key in self._keys():
            events = self._history(key)
            merged = [e.at for e in events if e.kind == review.ENDED and e.detail == "merged"]
            commits: list[str] = []
            for found in (worklog.latest([e]) for e in events):  # every round's record counts: a rework adds commits
                commits += [c for c in found.get(worklog.WORK, {}).get("commits", []) if c not in commits]
            if merged and not commits:  # written before Dev's record listed its commits: look in git for what names the ticket
                commits = self._found_in_git(key, merged[-1])
            if not merged or not commits:
                continue
            self._store.track(key, commits, merged[-1], worklog.latest(events).get(worklog.WORK, {}).get("overall", ""),
                              self._model_for(key))
            followed += 1
        return followed

    def _found_in_git(self, key: str, merged_at: int) -> list[str]:
        finder = getattr(self._reader, "commits_for", None)
        try:
            return list(finder(key, merged_at)) if finder else []
        except Exception:
            return []  # git could not be read: the ticket is simply not followed yet

    def check(self) -> int:
        """Run each check whose day has come. Returns how many were made."""
        self.sync()
        now, made = int(self._clock()), 0
        for change in self._store.changes():
            for days in outcomes.due(change["merged_at"], now, self._store.done(change["key"])):
                numbers = self._reader.check(change["commits"], change["merged_at"], days)
                empty = outcomes.measure(written=0, surviving=0, unattributable=0, rewritten=0, fixes=0)
                self._store.add_check(change["key"], days, numbers or empty, "" if numbers else NOT_TRACED, now)
                made += 1
        return made

    def summary(self) -> dict | None:
        """The numbers for the Evals page, as last checked. None when nothing is followed yet."""
        changes, checks = self._store.changes(), self._store.checks()
        if not changes:
            return None
        traced = [c for c in checks if c["traced"]]
        return {"followed": len(changes), "checked": len({c["key"] for c in checks}),
                "untraced": len({c["key"] for c in checks if not c["traced"]}),
                "by_outcome": outcomes.summarize(traced, "overall"), "by_model": outcomes.summarize(traced, "model"),
                "unattributable": sum(c["unattributable"] for c in traced), "written": sum(c["written"] for c in traced)}
