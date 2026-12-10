"""When the environment scout runs, and what the pages and the notice show of it.

It runs when a repo or app is attached, when an app fails to start or render, once for each saved app after an upgrade (with one
notice at the end), and when the repo's run instructions changed since a note was written. Never for a ticket. A run goes in the
background; the page follows its progress. A saved command is never changed here: the scout only writes notes and asks.
"""

from __future__ import annotations

from typing import Callable

from pokepod.application.workspace.scout import ATTACH, FAILED, MANUAL, STALE, UPGRADE, Scout
from pokepod.domain.workspace import scout as rules

NOTICE_KEY = "scout"
STALE_KEY = "scout_stale"


class ScoutDesk:
    def __init__(self, *, scout: Scout, apps: Callable[[], list[dict]], spawn: Callable[[Callable[[], None]], None],
                 raise_notice: Callable[..., None], has_raised: Callable[[str], bool], set_file: Callable[[str, str], None],
                 enabled: Callable[[], bool] = lambda: True, attach_on: Callable[[], bool] = lambda: True):
        self._scout, self._apps, self._spawn = scout, apps, spawn
        self._raise, self._has_raised, self._set_file, self._enabled = raise_notice, has_raised, set_file, enabled
        self._attach_on = attach_on
        self.last: dict[str, dict] = {}  # app -> the result of its last run, for the page

    # --- starting -------------------------------------------------------------------------------------------------

    def start(self, name: str | None = None, trigger: str = MANUAL, notify: bool = False) -> bool:
        """Run the scout for one app, or for each app, in the background. False when nothing was started."""
        if not self._enabled() or self._scout.busy or (trigger == ATTACH and not self._attach_on()):
            return False
        todo = [a for a in self._apps() if name in (None, a["name"])]
        if not todo:
            return False

        def work() -> None:
            for app in todo:
                result = self._scout.run(app, trigger)
                if not result.get("busy"):
                    self.last[app["name"]] = result
            if notify:
                self._announce(UPGRADE)
        self._spawn(work)
        return True

    def on_attach(self) -> bool:
        """A repo or an app was attached: look at it."""
        return self.start(trigger=ATTACH)

    def on_failure(self, name: str) -> bool:
        """An app did not start or render: look again at that app instead of leaving a bare timeout."""
        return self.start(name, trigger=FAILED)

    def after_upgrade(self) -> bool:
        """Once for each saved app (and the repo's own, when none is saved) that has no note yet, in the background, with one
        notice when they are done. Nothing is changed without a confirm."""
        if self._has_raised(NOTICE_KEY) or not self._enabled() or not self._attach_on():  # off: nothing runs by itself
            return False
        fresh = [a for a in self._apps() if self._scout.note(a["name"]) is None]
        if not fresh or self._scout.busy:
            return False
        names = {a["name"] for a in fresh}

        def work() -> None:
            for app in fresh:
                result = self._scout.run(app, UPGRADE)
                if not result.get("busy"):
                    self.last[app["name"]] = result
            self._announce(UPGRADE, names)
        self._spawn(work)
        return True

    def _announce(self, trigger: str, only: set[str] | None = None) -> None:
        if self._has_raised(NOTICE_KEY):
            return
        notes = [n for a in self._apps() if (n := self._scout.note(a["name"])) and (only is None or a["name"] in only)]
        said = rules.notice_text(notes)
        if said:
            self._raise("warning", NOTICE_KEY, said, href="/settings/apps#scout", link_text="Review")

    def announce_stale(self) -> bool:
        """The repo's run instructions changed since a note was written: say so once, and offer a re-run."""
        old = [a["name"] for a in self._apps() if self._scout.is_stale(a["name"], a.get("root", ""))]
        if not old or self._has_raised(STALE_KEY):
            return False
        self._raise("info", STALE_KEY, f"How to run {', '.join(old)} changed in the repo since the scout wrote its notes. "
                    "Run the scout again to refresh them.", href="/settings/apps#scout", link_text="Run the scout")
        return True

    # --- showing --------------------------------------------------------------------------------------------------

    def view(self) -> list[dict]:
        out = []
        for a in self._apps():
            note = self._scout.note(a["name"])
            out.append({"name": a["name"], "root": a.get("root", ""), "note": note, "summary": rules.summary(note),
                        "stale": self._scout.is_stale(a["name"], a.get("root", "")),
                        "progress": self._scout.progress.get(a["name"], ""), "running": a["name"] in self._scout.progress,
                        "asks": (note or {}).get("asks", []),
                        "files": [c for c in (note or {}).get("carry_files", [])]})
        return out

    def edit_note(self, app: str, text: str) -> None:
        self._scout.save_edit(app, text)

    def decide(self, app: str, path: str, decision: str) -> bool:
        """The person's yes (link or copy) or no on carrying one file into ticket checkouts. Kept in settings, and in the note."""
        if decision not in ("link", "copy", "no") or not self._scout.decide_file(app, path, decision):
            return False
        self._set_file(path, decision)
        return True
