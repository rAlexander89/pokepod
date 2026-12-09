"""The app a run starts, chosen from what its ticket changes.

A repo with several apps has several app sessions. The one to use is chosen when a tool needs it, from the files the
branch changes so far, so a dev run that has only just begun and a QA run that follows it each see the right app. A repo
with one command keeps one session and is never asked anything.
"""

from __future__ import annotations

from typing import Callable

from pokepod.domain.execution.app_failure import AppChoiceNeeded, AppsNotSetUp, NoAppToTest
from pokepod.domain.workspace import app_registry


class AppRouter:
    def __init__(self, *, apps: list[dict], answers: dict, notes: dict, changed: Callable[[], list[str]],
                 text: Callable[[], str], packages: Callable[[], dict], make: Callable[[dict], object]):
        self._apps, self._answers, self.notes = apps, dict(answers), dict(notes)
        self._changed, self._text, self._packages, self._make = changed, text, packages, make
        self._sessions: dict[str, object] = {}

    def selection(self) -> dict:
        """{app, reason, ask, skip, candidates, package} for the files changed so far."""
        try:
            changed = list(self._changed())
        except Exception:
            changed = []
        return app_registry.select(self._apps, changed, self._packages(), self._answers, self._text())

    def _session(self):
        sel = self.selection()
        if sel["ask"]:
            raise AppChoiceNeeded(sel)
        if sel["skip"]:
            raise NoAppToTest(sel, sel["reason"])
        chosen = sel["app"]
        if chosen["untestable"]:
            raise NoAppToTest(sel, f"{chosen['name']} cannot be tested locally"
                                   + (f": {chosen['reason']}" if chosen["reason"] else ""))
        if chosen["name"] not in self._sessions:
            self._sessions[chosen["name"]] = self._make(chosen)
        return self._sessions[chosen["name"]]

    # the AppSession port, each call on the chosen app's own session
    def start_app(self) -> dict:
        return self._session().start_app()

    def fetch_local(self, path: str) -> dict:
        return self._session().fetch_local(path)

    def screenshot_page(self, path: str, viewports=None) -> dict:
        return self._session().screenshot_page(path, viewports)

    def inspect_interaction(self, path: str, selector: str, viewport: str = "desktop") -> dict:
        return self._session().inspect_interaction(path, selector, viewport)

    def measure_scroll(self, path: str, selector: str, viewport: str = "desktop") -> dict:
        return self._session().measure_scroll(path, selector, viewport)

    def browser_check(self, **kwargs) -> dict:
        return self._session().browser_check(**kwargs)

    def bot_login(self) -> dict:
        return self._session().bot_login()

    def bot_logout(self) -> dict:
        return self._session().bot_logout()

    def stop_app(self) -> dict:
        stopped = [s.stop_app() for s in self._sessions.values()]
        return stopped[0] if len(stopped) == 1 else {"stopped": True}


class UnsetApps:
    """The apps of a repo that holds several and has none set up. Every one is a guess, so nothing starts: each tool that
    would start or use an app says so, and the gateway asks the person once."""

    def __init__(self, *, candidates: list[dict], changed: Callable[[], list[str]], text: Callable[[], str],
                 packages: Callable[[], dict]):
        self._candidates, self._changed, self._text, self._packages = candidates, changed, text, packages
        self.notes: dict = {}

    def selection(self) -> dict:
        try:
            changed = list(self._changed())
        except Exception:
            changed = []
        return app_registry.unset_view(self._candidates, changed, self._packages(), self._text())

    def _refuse(self, *_, **__):
        raise AppsNotSetUp(self.selection())

    start_app = fetch_local = screenshot_page = inspect_interaction = measure_scroll = browser_check = _refuse
    bot_login = bot_logout = _refuse

    def stop_app(self) -> dict:
        return {"stopped": True}
