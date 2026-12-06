"""Promoting main to prod: the one manual step. A person starts the repo's `deploy-prod.yml`, which deploys the latest
commit of GitHub's main. It is not allowed while a sprint is active: the sprint is closed first, from the same page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pokepod.application.delivery.observer import DeployObserverService
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import Workspace
from pokepod.application.ports.forge import Forge
from pokepod.application.settings import Settings
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import deploys

DONE_STAGE = "deployed"  # "Done (on dev)"
PROD_WORKFLOW_FILE = "deploy-prod.yml"
FLOW_CACHE_SECONDS = 5  # while a deploy runs
FLOW_IDLE_CACHE_SECONDS = 60  # a finished deploy does not change; starting a new one clears the cache


class ReleaseRefused(BoardError):
    pass


@dataclass
class SprintRelease:
    """One sprint on the index. `state` is how far prod has got for its Done tickets: "", running, or released."""
    id: str
    name: str
    sprint_state: str
    total: int
    done: int
    state: str = ""
    reason: str = ""
    keys: list[str] = field(default_factory=list)  # the Done tickets a release notes the deploy on
    start_date: int | None = None
    end_date: int | None = None
    complete_date: int | None = None
    can_close: bool = False  # an active sprint pokepod can close in Jira now
    close_note: str = ""  # what closing does, or why it cannot be done yet
    carry_keys: list[str] = field(default_factory=list)  # not-Done tickets closing moves to the next sprint
    carry_target: dict | None = None
    new_sprint_name: str = ""  # the sprint closing creates because none is upcoming; "" when one already is
    finish_keys: list[str] = field(default_factory=list)  # Done tickets Jira may still show as unfinished
    can_finish: bool = False  # a closed sprint whose Done tickets can be moved to Done in Jira now


@dataclass
class ClosePlan:
    """Closing an active sprint: create the next one if none is upcoming, move the not-Done tickets into the next
    sprint, then close it."""
    sprint: dict  # {"id", "name"}
    keys: list[str]
    target: dict | None  # the upcoming sprint that exists, or None when one is created
    create_name: str  # the name of the sprint to create, or ""
    board_id: str
    done_keys: list[str] = field(default_factory=list)  # Done tickets to move to Done in Jira before closing


def next_sprint_name(name: str) -> str:
    """The name of the sprint after this one: its trailing number plus one ("Sprint 2" -> "Sprint 3")."""
    if re.search(r"\d+\s*$", name):
        return re.sub(r"(\d+)(\s*)$", lambda m: str(int(m.group(1)) + 1) + m.group(2), name)
    return f"{name.strip()} 2"


@dataclass
class PromoteStatus:
    """The promote button: `state` is ready, blocked (with the reason), or running."""
    state: str
    reason: str = ""


@dataclass
class CarryOver:
    """Tickets still not Done in a closed sprint, and the next upcoming sprint they move to (None if there is none)."""
    keys: list[str]
    target: dict | None  # {"id", "name"}
    from_sprints: list[str] = field(default_factory=list)  # names of the closed sprints they sit in


class ReleaseService:
    def __init__(self, *, queries: BoardQueries, workspace: Workspace, observer: DeployObserverService,
                 forge: Forge | None, sprints=None, cache: dict | None = None, clock=None):
        self._cache = cache if cache is not None else {}
        self._clock = clock or (lambda: 0.0)
        self._sprints = sprints  # the SprintManager: creates and closes sprints in Jira
        self._queries = queries
        self._workspace = workspace
        self._observer = observer
        self._forge = forge

    def _workflow(self, repo: str) -> dict | None:
        """The repo's prod workflow, if it has one that can be started by hand."""
        return next((w for w in self._forge.workflows(repo)
                     if w["file"] == PROD_WORKFLOW_FILE and w["dispatchable"]), None)

    def _deployable(self, settings: Settings) -> str:
        """Why prod cannot be deployed from this repo, or "" when it can."""
        link = settings.link()
        if link is None or link.forge in ("", "local") or not link.remote or self._forge is None:
            return "the linked repo has no hosted remote to deploy from"
        if self._workflow(link.remote) is None:
            return f"add .github/workflows/{PROD_WORKFLOW_FILE} to {link.remote}, with a workflow_dispatch trigger"
        return ""

    def flow(self, settings: Settings) -> dict | None:
        """The latest prod deploy that pokepod started, as steps to show (see deploys.prod_flow), or None if pokepod has started
        none. A deploy someone ran by hand on GitHub is not shown: the bar is for watching a promote from here.
        Read from the forge, and cached so a page that refreshes itself does not call it every time."""
        link = settings.link()
        if link is None or link.forge in ("", "local") or not link.remote or self._forge is None:
            return None
        hit = self._cache.get(("prod-flow", link.remote))
        if hit and self._clock() - hit[0] < (FLOW_CACHE_SECONDS if hit[1] is None or hit[1]["running"]
                                             else FLOW_IDLE_CACHE_SECONDS):
            return hit[1]
        name, started = deploys.PROD_WORKFLOW, set()
        for r in self._queries.pipeline_rows():
            note = self._observer.latest(r["key"], "prod:started:")
            if note:
                started.add(deploys.sha_of(note))
            named = self._observer.latest(r["key"], "release:workflow:")
            if named:
                name = named.removeprefix("release:workflow:")
        runs = [r for r in self._forge.runs(link.remote, "main") if r.get("name") == name and r.get("sha") in started]
        result = deploys.prod_flow(runs[0], self._forge.jobs(link.remote, runs[0]["id"])) if runs else None
        self._cache[("prod-flow", link.remote)] = (self._clock(), result)
        return result

    def promote_status(self, settings: Settings) -> PromoteStatus:
        """Whether main can be promoted now, and if not why. An active sprint blocks it: close the sprint first.
        Running while a started deploy has not finished."""
        active = [r["name"] for r in self._queries.sprint_rows() if r["state"] == "active"]
        if active:
            return PromoteStatus("blocked", f"Close {', '.join(active)} first; main is promoted when no sprint is active.")
        reason = self._deployable(settings)
        if reason:
            return PromoteStatus("blocked", reason)
        if any(self._observer.prod_state(k) == "started" for k in self._done_keys()):
            return PromoteStatus("running", "the prod deploy is running")
        return PromoteStatus("ready")

    def _done_keys(self) -> list[str]:
        """The tickets that are Done (on dev): what a promote of main puts into prod."""
        return sorted(r["key"] for r in self._queries.pipeline_rows() if r["stage"] == DONE_STAGE)

    def sprints(self, settings: Settings) -> list[SprintRelease]:
        rows = self._queries.sprint_rows()
        out = []
        for r in rows:
            keys = [t["key"] for t in r["tickets"] if t["stage"] == DONE_STAGE]
            s = SprintRelease(r["id"], r["name"], r["state"], len(r["tickets"]), len(keys), keys=keys,
                              start_date=r["start_date"], end_date=r["end_date"], complete_date=r["complete_date"])
            states = {self._observer.prod_state(k) for k in keys}
            if keys and states == {"success"}:
                s.state = "released"
            elif "started" in states:
                s.state = "running"
            if r["state"] == "active":
                self._plan_close(s, r, rows)
            elif r["state"] == "closed":
                s.finish_keys = self._unfinished_in_jira(keys)
                s.can_finish = bool(s.finish_keys) and self.jira_connected()
            out.append(s)
        return out

    @staticmethod
    def _next_upcoming(rows: list[dict]) -> dict | None:
        """The future sprint that starts first, as {"id", "name"}."""
        upcoming = sorted((r for r in rows if r["state"] == "future"),
                          key=lambda r: (r["start_date"] is None, r["start_date"] or 0, r["id"]))
        return {"id": upcoming[0]["id"], "name": upcoming[0]["name"]} if upcoming else None

    def jira_connected(self) -> bool:
        """Whether pokepod has the Jira credentials it needs to create and close sprints."""
        return self._sprints is not None and self._sprints.configured()

    def _plan_close(self, s: SprintRelease, row: dict, rows: list[dict]) -> None:
        """What closing this active sprint would do: create the next sprint if none is upcoming, move its not-Done
        tickets into the next sprint, close it."""
        s.carry_keys = [t["key"] for t in row["tickets"] if t["stage"] != DONE_STAGE]
        s.finish_keys = self._unfinished_in_jira([t["key"] for t in row["tickets"] if t["stage"] == DONE_STAGE])
        s.carry_target = self._next_upcoming(rows)
        s.new_sprint_name = "" if s.carry_target else next_sprint_name(row["name"])
        if not self.jira_connected():
            s.close_note = "connect Jira in Settings so pokepod can close sprints"
            return
        s.can_close = True
        into = s.carry_target["name"] if s.carry_target else s.new_sprint_name
        steps = ([f"creates {s.new_sprint_name}"] if s.new_sprint_name else [])
        steps += [f"moves {len(s.carry_keys)} not-Done ticket(s) to {into}"] if s.carry_keys else []
        steps = ([f"walks {len(s.finish_keys)} Done ticket(s) through Jira to Done"] if s.finish_keys else []) + steps
        steps.append("closes it")
        s.close_note = ", then ".join(steps)

    def close_plan(self, sprint_id: str) -> ClosePlan:
        """What to do to close an active sprint, or ReleaseRefused."""
        rows = self._queries.sprint_rows()
        row = next((r for r in rows if r["id"] == str(sprint_id)), None)
        if row is None or row["state"] != "active":
            raise ReleaseRefused("that sprint is not active")
        s = SprintRelease(row["id"], row["name"], row["state"], len(row["tickets"]), 0, "open")
        self._plan_close(s, row, rows)
        if not s.can_close:
            raise ReleaseRefused(s.close_note)
        return ClosePlan({"id": row["id"], "name": row["name"]}, s.carry_keys, s.carry_target, s.new_sprint_name,
                         str(row.get("board_id") or ""), s.finish_keys)

    def _unfinished_in_jira(self, keys: list[str]) -> list[str]:
        """The Done tickets that have not yet been moved to Done in Jira by pokepod. The boards need not match, so this is
        remembered per ticket, not read from Jira."""
        return [k for k in keys if not self._observer.latest(k, "jira:done")]

    def finish_plan(self, sprint_id: str) -> tuple[dict, list[str]]:
        """(the sprint, its Done tickets to walk to Done in Jira), or ReleaseRefused."""
        row = next((r for r in self._queries.sprint_rows() if r["id"] == str(sprint_id)), None)
        if row is None or row["state"] != "closed":
            raise ReleaseRefused("that sprint is not closed")
        if not self.jira_connected():
            raise ReleaseRefused("connect Jira in Settings so pokepod can move tickets to Done in Jira")
        keys = self._unfinished_in_jira([t["key"] for t in row["tickets"] if t["stage"] == DONE_STAGE])
        if not keys:
            raise ReleaseRefused("every Done ticket in that sprint has already been moved to Done in Jira")
        return {"id": row["id"], "name": row["name"]}, keys

    def carry_over(self) -> CarryOver | None:
        """The not-Done tickets of closed sprints, to move to the next upcoming sprint. None when there are none.
        Nothing is stored: once Jira has moved them and the board is synced, they are no longer in a closed sprint."""
        rows = self._queries.sprint_rows()
        stuck, names = [], []
        for r in rows:
            left = [t["key"] for t in r["tickets"] if t["stage"] != DONE_STAGE]
            if r["state"] == "closed" and left:
                stuck += left
                names.append(r["name"])
        if not stuck:
            return None
        return CarryOver(sorted(stuck), self._next_upcoming(rows), names)

    def release(self, settings: Settings) -> str:
        """Promote GitHub's main to prod: start the prod workflow for its latest commit, and note it on the Done tickets.
        Returns that commit. Raises ReleaseRefused."""
        status = self.promote_status(settings)
        if status.state != "ready":
            raise ReleaseRefused(status.reason or f"the deploy is {status.state}")
        link = settings.link()
        info = self._workflow(link.remote)
        sha = self._workspace.remote_main_head()
        if not sha:
            raise ReleaseRefused("could not read GitHub's main to deploy")
        started = self._observer.start_release(self._done_keys(), link.remote, info["file"], info["name"], sha)
        self._cache.pop(("prod-flow", link.remote), None)  # the bar must show the new run, not the last one
        if not started:
            raise ReleaseRefused("the prod workflow could not be started")
        return sha
