"""View models for the board pages: the active sprint, the backlog, one item, the outbox, and the deploy panel."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime

from pokepod.application.board.status import board_status
from pokepod.application.tracker.outbox import RETRYABLE
from pokepod.domain.board import stages
from pokepod.domain.board.errors import BoardError
from pokepod.entrypoints.web import pipeline as stage_view
from pokepod.entrypoints.web.viewmodels.base import Screen, ViewModel

UNMAPPED = "(unmapped)"


def group_by_stage(rows) -> list[tuple[str, list[dict]]]:
    """Rows grouped in workflow order. Tickets with no stage come last."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r["stage"] or UNMAPPED, []).append(dict(r))
    ordered = [(s, groups[s]) for s in stages.STAGES if s in groups]
    if UNMAPPED in groups:
        ordered.append((UNMAPPED, groups[UNMAPPED]))
    return ordered


def when(ts, fmt: str = "%b %d, %Y %H:%M") -> str:
    return datetime.fromtimestamp(ts).strftime(fmt) if ts else ""


def sync_line(session, kind: str | None = None) -> dict:
    """How fresh the board is, and what is waiting for Jira, as the pages show it."""
    status = board_status(session.queries, time.time(), kind)
    run, age = status["last_sync"], status["age_seconds"]
    return {
        "status": status,
        "run": dict(run) if run else None,
        "age_text": None if age is None else f"{age // 3600}h {age % 3600 // 60}m ago",
        "stale": age is not None and age > 24 * 3600,
        "pending": len(session.outbox.listing("pending")),
    }


@dataclass
class BoardViewModel(ViewModel):
    """The active sprint, grouped by stage."""
    template = "board.html"
    active = "board"
    groups: list = field(default_factory=list)
    total: int = 0
    blocked: list = field(default_factory=list)
    sync: dict = field(default_factory=dict)
    title: str = "Active sprint"

    @classmethod
    def load(cls, container) -> "BoardViewModel":
        with container.session() as s:
            rows = s.queries.active_board()
            return cls(groups=group_by_stage(rows), total=len(rows),
                       blocked=[dict(r) for r in s.queries.unmapped_stages()], sync=sync_line(s, "active"))


def chips_of(stage: str | None, jira_status: str | None, *, running: bool = False, flagged: bool = False) -> dict:
    """What a table row's two status chips say: Pokepod's (or the org's) stage, and Jira's status."""
    return {"stage_label": stage_view.stage_short(stage), "stage_title": stage_view.stage_chip(stage),
            "stage_owner": stage_view.owner_of(stage),
            "stage_state": stage_view.stage_state(stage, running=running, flagged=flagged),
            "jira_state": stage_view.jira_state(jira_status)}


@dataclass
class BacklogViewModel(ViewModel):
    """The user's tickets that are in no sprint, newest first."""
    template = "backlog.html"
    active = "backlog"
    tickets: list = field(default_factory=list)
    sent: bool = False
    active_sprint: dict | None = None
    sync: dict = field(default_factory=dict)

    @classmethod
    def load(cls, container, sent: bool = False) -> "BacklogViewModel":
        with container.session() as s:
            rows = []
            for r in s.queries.backlog():
                t = dict(r)
                parts = (t.get("assignee_name") or "").split()
                t["initials"] = "".join(p[0] for p in parts[:2]).upper()
                t.update(chips_of(t["stage"] or "backlog", t.get("jira_status")))
                t["world"] = stage_view.world_of(t["stage"])
                t["updated_text"] = when(t.get("jira_updated"), "%b %d")
                rows.append(t)
            rows.sort(key=lambda t: t.get("jira_updated") or 0, reverse=True)
            return cls(tickets=rows, sent=bool(sent), active_sprint=s.queries.active_sprint(), sync=sync_line(s))


@dataclass
class SprintsViewModel(ViewModel):
    """Every sprint on the board, read-only: how many of its tickets the org has merged."""
    template = "sprints.html"
    active = "sprints"
    sprints: list = field(default_factory=list)
    sync: dict = field(default_factory=dict)

    @classmethod
    def load(cls, container) -> "SprintsViewModel":
        with container.session() as s:
            sprints = [{"id": r["id"], "name": r["name"], "sprint_state": r["state"], "total": len(r["tickets"]),
                        "done": sum(1 for t in r["tickets"] if t["stage"] == "done")} for r in s.queries.sprint_rows()]
            return cls(sprints=sprints, sync=sync_line(s))


def _day(epoch) -> str:
    return time.strftime("%b %-d", time.localtime(epoch)) if epoch else ""


@dataclass
class SprintViewModel(ViewModel):
    """One sprint: where it stands, its tickets, and what the agents spent on them."""
    template = "sprint.html"
    active = "sprints"
    sprint: dict = field(default_factory=dict)
    tickets: list = field(default_factory=list)  # each ticket with its tokens
    done: int = 0
    overall: object = None
    by_agent: list = field(default_factory=list)
    tokens: dict | None = None  # predicted against used, at the bottom of the page
    has_points: bool = True  # False when a sync found no story points field in Jira
    sprint_points: dict = field(default_factory=dict)  # {total, done, unpointed}

    @property
    def percent(self) -> int:
        return round(100 * self.done / len(self.tickets)) if self.tickets else 0

    @classmethod
    def load(cls, container, sprint_id: str) -> "SprintViewModel | None":
        from pokepod.domain.execution.usage import summarize, total
        from pokepod.entrypoints.web import activity
        from pokepod.entrypoints.web.viewmodels.pipeline import pokerun_review
        from pokepod.entrypoints.web.viewmodels.status import now_cell, role_of_running
        from pokepod.entrypoints.web.viewmodels.prediction import sprint_tokens
        settings = container.settings()
        container.refresh_stale_jira()  # opening an out-of-date sprint reads Jira again, when no model is needed
        labels = [j["label"] for j in activity.snapshot()["jobs"]]
        with container.session() as s:
            row = next((r for r in s.queries.sprint_rows() if r["id"] == sprint_id), None)
            if row is None:
                return None
            pipeline = s.pipeline(settings)
            for t in row["tickets"]:  # what each ticket is doing now: the role running, who is next, or whether it is you
                t["waits"] = pokerun_review(s, settings, t["key"], t["stage"], t["flags"])
                t["now"] = now_cell(stage=t["stage"], flags=t["flags"], running_role=next((r for r in (role_of_running(l, t["key"]) for l in labels) if r), None),
                                    next_role=pipeline.next_role(t["key"]), access=settings.claude_code_access, pokerun=t["waits"])
        runs = [r for r in container.usage_log().run_usage() if r.sprint == sprint_id]
        spent = {t.name: t for t in summarize([r for r in runs if r.key], lambda r: r.key)}
        tickets = [{**t, **chips_of(t["stage"], t.get("jira_status"), running=bool(t["now"] and t["now"]["state"] == "active"),
                                flagged=bool(t["flags"] or t["waits"])), "world": stage_view.world_of(t["stage"]),
                    "tokens": spent.get(t["key"])} for t in row["tickets"]]
        with container.session() as s:
            predicted = sprint_tokens(s, tickets)
            has_points = s.queries.has_points_field() or any(t["points"] is not None for t in tickets)
        pointed = [t for t in tickets if t["points"] is not None]
        totals = {"total": sum(t["points"] for t in pointed), "done": sum(t["points"] for t in pointed if t["stage"] == "done"),
                  "unpointed": len(tickets) - len(pointed)}
        info = {"id": row["id"], "name": row["name"], "state": row["state"], "goal": row["goal"] or "",
                "start": _day(row["start_date"]), "end": _day(row["end_date"]), "completed": _day(row["complete_date"])}
        return cls(sprint=info, tickets=tickets, tokens=predicted, has_points=has_points, sprint_points=totals, done=sum(1 for t in tickets if t["stage"] == "done"),
                   overall=total(runs), by_agent=summarize(runs, lambda r: stage_view.role_name(r.role)))


@dataclass
class ItemViewModel(ViewModel):
    """One ticket from the backlog's point of view: its details, links, comments, and history."""
    template = "item.html"
    active = "backlog"
    ticket: dict = field(default_factory=dict)
    links: list = field(default_factory=list)
    comments: list = field(default_factory=list)
    events: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    stage: str | None = None
    stage_label: str = ""
    owner: str = "pokepod"  # whose stage it is, for its chip
    jira_tone: str = "neutral"
    active_sprint: dict | None = None
    in_active_sprint: bool = False
    sprint_name: str | None = None
    updated_text: str = ""
    synced_text: str = ""

    @classmethod
    def load(cls, container, key: str) -> "ItemViewModel | None":
        with container.session() as s:
            detail = s.queries.ticket_detail(key)
            if detail is None:
                return None
            t = detail["ticket"]
            active = s.queries.active_sprint()
            stage = t["stage"]
            return cls(
                ticket=t, links=s.queries.ticket_links(key),
                comments=[dict(x, when=when(x["created_at"])) for x in detail["comments"]],
                events=[dict(x, when=when(x["at"])) for x in reversed(detail["events"])],
                labels=json.loads(t["labels"] or "[]"), stage=stage,
                stage_label=stage_view.stage_short(stage) if stage else "Not started",
                owner=stage_view.owner_of(stage), jira_tone=stage_view.jira_state(t["jira_status"]),
                active_sprint=dict(active) if active else None,
                in_active_sprint=bool(active and t["sprint_id"] == active["id"]),
                sprint_name=s.queries.sprint_name(t["sprint_id"]) if t["sprint_id"] else None,
                updated_text=when(t.get("jira_updated")), synced_text=when(t.get("synced_at")))


@dataclass
class OutboxViewModel(ViewModel):
    """The moves waiting to go to Jira, and what happened to each."""
    template = "outbox.html"
    active = "outbox"
    items: list = field(default_factory=list)
    retryable: tuple = RETRYABLE
    title: str = "Outbox"

    @classmethod
    def load(cls, container) -> "OutboxViewModel":
        with container.session() as s:
            return cls(items=s.outbox.listing())

    @staticmethod
    def retry(container, item_id: int) -> None:
        """Put an item back to pending. An item that cannot be retried is left alone."""
        try:
            with container.session() as s:
                s.outbox.retry(item_id)
        except BoardError:
            pass
