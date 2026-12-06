"""The pipeline page: every ticket as a card in its stage's column, the activity log, and the actions on them."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import quote

from pokepod.application.delivery import integration
from pokepod.application.harness.release import ReleaseRefused
from pokepod.application.harness.run_ticket import NotStarted
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery.roles import STAGE_ROLE
from pokepod.domain.execution import run_history
from pokepod.domain.execution.usage import summarize
from pokepod.domain.shared.ticket_key import TicketKey
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web import pipeline as stage_view
from pokepod.entrypoints.web.viewmodels.base import ViewModel


# The board's four lanes, as the stages each one gathers. A stage not listed goes in the last lane.
LANES = (("plan", "Plan", "blue", ("backlog", "in_refinement", "ready_for_dev")),
         ("build", "Build", "lav", ("in_dev",)),
         ("check", "Check", "sand", ("pr_open", "pr_in_review", "ready_for_perf_review", "ready_for_qa", "qa_approved")),
         ("merged", "Merged", "sage", ("merged", "regression", "performance", "deployed")))
AGENTS = (("product", "PM", "Product", "blue"), ("staff", "ST", "Staff", "lav"), ("dev", "DV", "Dev", "sage"),
          ("pr_review", "PR", "PR review", "sand"), ("perf_review", "PF", "Performance review", "blue"),
          ("qa", "QA", "QA", "lav"), ("performance", "PE", "Performance", "sage"), ("triage", "TR", "Triage", "sand"))
_AGENT = {a[0]: a for a in AGENTS}


def lane_of(stage: str) -> tuple:
    return next((lane for lane in LANES if stage in lane[3]), LANES[-1])


def short_count(n: int) -> str:
    """A token count as a person reads it: 940, 12K, 3.4M."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    return f"{n / 1_000:.0f}K" if n >= 1_000 else str(n)


@dataclass
class CardViewModel(ViewModel):
    """One ticket's card. The card template binds to it as `t`."""
    template = "_card.html"
    key: str = ""
    stage: str = ""
    summary: str = ""
    flag_list: list = field(default_factory=list)
    idle: dict | None = None
    flag_reason: str = ""
    in_sprint: bool = False
    role: str | None = None
    can_merge: bool = False
    can_publish: bool = False
    pr_url: str = ""  # the pull request dispatched to the repo, once there is one
    last: dict | None = None
    state: dict = field(default_factory=dict)  # the activity log, so the buttons know when to wait

    @property
    def stage_label(self) -> str:
        return stage_view.STAGE_INFO.get(self.stage, (self.stage, ""))[0]

    @property
    def tone(self) -> str:
        return lane_of(self.stage)[2]

    @property
    def progress(self) -> int:
        """How far along the workflow's stages the ticket is, as a percentage of the way."""
        names = [s["name"] for s in stage_view.ordered_stages()]
        return round(100 * names.index(self.stage) / (len(names) - 1)) if self.stage in names else 0

    @property
    def done(self) -> bool:
        return self.stage == "deployed"

    @property
    def needs_person(self) -> bool:
        return bool(self.flag_list) or self.can_publish or bool(self.idle and self.idle.get("can_run"))

    @property
    def initials(self) -> str:
        return _AGENT[str(self.role)][1] if str(self.role) in _AGENT else ""

    @property
    def role_name(self) -> str:
        return _AGENT[str(self.role)][2] if str(self.role) in _AGENT else ""

    def bindings(self) -> dict:
        return {"t": self, "stage": self.stage, "state": self.state, "vm": self}


@dataclass
class ColumnViewModel(ViewModel):
    """One stage's column: its label, owner, and cards."""
    template = "_col_meta.html"
    stage: str = ""
    label: str = ""
    owner: str = ""
    role: str | None = None
    tickets: list = field(default_factory=list)

    def bindings(self) -> dict:
        return {"col": self, "vm": self}


@dataclass
class ActivityViewModel(ViewModel):
    """What is running, the last result, and the log."""
    template = "_agents_state.html"
    state: dict = field(default_factory=dict)

    @classmethod
    def load(cls) -> "ActivityViewModel":
        return cls(state=activity.snapshot())


@dataclass
class PipelineBoardViewModel(ViewModel):
    """The columns alone: the page fragment the board refreshes."""
    template = "_board.html"
    columns: list = field(default_factory=list)
    lanes: list = field(default_factory=list)  # (id, label, tone, its stages' columns)
    queued: int = 0
    paused: bool = False
    paused_text: str = ""
    state: dict = field(default_factory=dict)
    repos: list = field(default_factory=list)
    access: bool = False
    test_cmd: str = ""
    model: str = ""
    runs_dir: str = ""

    @classmethod
    def load(cls, container) -> "PipelineBoardViewModel":
        settings = container.settings()
        state = activity.snapshot()
        link = settings.link()
        hosted = link is not None and link.forge not in ("", "local")
        with container.session() as s:
            pipeline = s.pipeline(settings)
            paused_at = s.pause.paused_since()
            by_stage: dict[str, list[CardViewModel]] = {}
            for r in sorted(s.queries.pipeline_rows(), key=lambda r: r["key"]):
                last_code = run_history.last_exit_code(s.agent_runs.runs_for(r["key"]))
                flags = r["flags"]
                reason = s.tickets.last_note(r["key"], "flag")
                by_stage.setdefault(r["stage"], []).append(CardViewModel(
                    key=r["key"], stage=r["stage"], summary=r["summary"], flag_list=flags,
                    idle=pipeline.idle_reason(r["key"]), flag_reason=(reason or "") if flags else "",
                    in_sprint=r["sprint_state"] == "active", role=None if flags else STAGE_ROLE.get(r["stage"]),
                    can_publish=r["stage"] == "qa_approved" and hosted and not flags and not s.tickets.last_note(r["key"], "pr")
                    and (s.tickets.last_note(r["key"], integration.NOTE) or "").startswith("ok:"),
                    pr_url=s.tickets.last_note(r["key"], "pr") or "",
                    last={"exit_code": last_code} if last_code is not None else None, state=state))
            queued, paused = s.outbox.pending_count(), s.pause.is_paused()
        columns = [ColumnViewModel(stage=st["name"], label=st["label"], owner=st["owner"], role=st["role"],
                                   tickets=by_stage.get(st["name"], [])) for st in stage_view.ordered_stages()]
        lanes = [(lane, label, tone, [c for c in columns if lane_of(c.stage)[0] == lane]) for lane, label, tone, _ in LANES]
        return cls(columns=columns, lanes=lanes, queued=queued, paused=paused,
                   paused_text=time.strftime("%H:%M", time.localtime(paused_at)) if paused_at else "", state=state,
                   repos=settings.repos, access=settings.claude_code_access, test_cmd=settings.test_cmd,
                   model=settings.model, runs_dir=str(settings.runs_dir))


@dataclass
class PipelineViewModel(PipelineBoardViewModel):
    """The whole pipeline page: the board, the sprint it belongs to, what needs the person, and what agents used."""
    template = "agents.html"
    active = "agents"
    greeting: str = ""
    sprint: dict | None = None  # name, goal, state, done, total, percent, ends, id
    needs: list = field(default_factory=list)
    spend: list = field(default_factory=list)  # (agent name, initials, tone, tokens as text, share of the largest)
    spend_total: str = ""
    agents: list = field(default_factory=list)  # (initials, name, tone, running now)

    @classmethod
    def load(cls, container) -> "PipelineViewModel":
        page = super().load(container)
        hour = time.localtime(container.clock()).tm_hour
        page.greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
        with container.session() as s:
            sprints = s.queries.sprint_rows()
        sprint = next((x for x in sprints if x["state"] == "active"), sprints[0] if sprints else None)
        if sprint is not None:
            done = sum(1 for t in sprint["tickets"] if t["stage"] == "deployed")
            total = len(sprint["tickets"])
            when = sprint["complete_date"] or sprint["end_date"]
            page.sprint = {"id": sprint["id"], "name": sprint["name"], "state": sprint["state"], "done": done,
                           "total": total, "percent": round(100 * done / total) if total else 0,
                           "when": time.strftime("%b %d", time.localtime(when)) if when else ""}
        page.needs = [c for col in page.columns for c in col.tickets if c.needs_person]
        runs = container.usage_log().run_usage()
        if page.sprint is not None:
            runs = [r for r in runs if r.sprint == str(page.sprint["id"])]
        by_agent = summarize(runs, lambda r: r.role)
        top = max((g.total_input + g.output for g in by_agent), default=0)
        page.spend = [(_AGENT.get(g.name, (g.name, g.name[:2].upper(), g.name, "blue"))[2],
                       _AGENT.get(g.name, (g.name, g.name[:2].upper()))[1],
                       _AGENT.get(g.name, ("", "", "", "blue"))[3], short_count(g.total_input + g.output),
                       round(100 * (g.total_input + g.output) / top) if top else 0) for g in by_agent[:5]]
        page.spend_total = short_count(sum(g.total_input + g.output for g in by_agent))
        running = (page.state.get("running") or "").split()
        page.agents = [(initials, name, tone, role in running) for role, initials, name, tone in AGENTS]
        return page


@dataclass
class TicketLiveViewModel(ViewModel):
    """A ticket page's live status: whether it is running, and why it is not moving."""
    template = "_ticket_live.html"
    ticket: dict = field(default_factory=dict)
    idle: dict | None = None
    running: str | None = None
    other: str | None = None

    @classmethod
    def load(cls, container, key: str) -> "TicketLiveViewModel":
        settings = container.settings()
        with container.session() as s:
            idle = s.pipeline(settings).idle_reason(key)
        running = activity.snapshot()["running"]
        mine = running if running and running.startswith(key + " ") else None
        return cls(ticket={"key": key}, idle=idle, running=mine, other=running if running and not mine else None)


def board_events(prev_cards: dict, prev_cols: dict, cards: dict, cols: dict) -> list[dict]:
    """The events that turn the last board into the current one. Only what changed is sent.

    cards: key -> (stage, card html). cols: stage -> (has tickets, column header html).
    """
    msgs: list[dict] = []
    for stage, value in cols.items():
        if prev_cols.get(stage) != value:
            msgs.append({"type": "column.update", "stage": stage, "has": value[0], "html": value[1]})
    for key, (stage, html) in cards.items():
        if key not in prev_cards:
            msgs.append({"type": "card.add", "key": key, "stage": stage, "html": html})
            continue
        was_stage, was_html = prev_cards[key]
        if was_stage != stage:
            msgs.append({"type": "card.move", "key": key, "from": was_stage, "to": stage, "html": html})
        elif was_html != html:
            msgs.append({"type": "card.update", "key": key, "html": html})
    for key in prev_cards.keys() - cards.keys():
        msgs.append({"type": "card.remove", "key": key})
    return msgs


# --- what a person can do on the pipeline page ----------------------------------------------------

class PipelineCommands:
    """The buttons: each one calls a use case, tells the activity log, and says where to go next."""

    def __init__(self, container):
        self.c = container
        self.log = activity.log

    def pause(self) -> None:
        with self.c.session() as s:
            changed = s.pause.pause("paused by a person", int(self.c.clock()))
        self.log("work paused: no new run or stage move starts; a run already in progress finishes"
                 if changed else "work was already paused")

    def resume(self) -> None:
        with self.c.session() as s:
            changed = s.pause.resume(int(self.c.clock()))
        self.log("work resumed" if changed else "work was not paused")

    def run_pass(self) -> None:
        settings = self.c.settings()
        with self.c.session() as s:
            paused = s.pause.is_paused()
        if paused:
            self.log("work is paused: resume it before starting a pass")
        elif not settings.repos:
            self.log("no repo is linked: add one on the Links page first")
        elif not activity.start("one pass", self.c.background_work(settings).run_pass):
            self.log("a pass is already running")

    def run_one(self, key: str) -> str:
        """Start the agent for a ticket's stage by hand. Returns the notice to show on the ticket page."""
        settings = self.c.settings()
        with self.c.session() as s:
            try:
                plan = s.run_ticket(settings).prepare(key)
            except NotStarted as e:
                self.log(f"{key}: {e}")
                return str(e)

        def work():
            with self.c.session() as s:
                code = s.run_ticket(settings).execute(plan)
            self.log(f"{key}: {plan.role} finished (exit {code})")

        if not activity.start(f"{key} {plan.role}", work):
            notice = "Not started: another action is already running. Try again when it finishes."
        else:
            notice = f"Started the {plan.role} agent on {key}. The result appears below and in the Activity log."
        self.log(f"{key}: {notice}")
        return notice

    @staticmethod
    def ticket_url(key: str, notice: str) -> str:
        return f"/board/ticket/{key}?notice={quote(notice)}"

    def carry_over(self, confirm: str) -> None:
        """Move the not-Done tickets of closed sprints into the next upcoming sprint, in one Jira write."""
        if confirm != "yes":
            return self.log("moving tickets to the next sprint needs the confirm box ticked")
        settings = self.c.settings()
        with self.c.session() as s:
            carry = s.release(settings).carry_over()
        if carry is None:
            return self.log("carry over: no not-done tickets in a closed sprint")
        if carry.target is None:
            return self.log("carry over: there is no upcoming sprint to move them to")

        def work():
            with self.c.session() as s:
                s.jira(settings).move_tickets_to_sprint(carry.keys, carry.target)

        if not activity.start(f"move {len(carry.keys)} ticket(s) to {carry.target['name']}", work):
            self.log("another action is already running")

    def close_sprint(self, sprint_id: str, confirm: str) -> None:
        """Close an active sprint in Jira, moving its not-Done tickets to the next sprint first. The page follows it."""
        ops = self.c.operations
        if confirm != "yes":
            ops.refused("Close sprint", "Tick the confirm box first.")
            return self.log("closing a sprint needs the confirm box ticked")
        settings = self.c.settings()
        try:
            with self.c.session() as s:
                plan = s.release(settings).close_plan(sprint_id)
        except ReleaseRefused as e:
            ops.refused("Close sprint", str(e))
            return self.log(f"close sprint refused: {e}")
        from pokepod.application.harness.jira import JiraService
        trail = ops.begin(f"Close {plan.sprint['name']}", JiraService.close_steps(plan))

        def work():
            with self.c.session() as s:
                s.jira(settings).close_sprint(plan, trail)

        if not activity.start(f"close {plan.sprint['name']}", work):
            trail.fail(trail.steps[0].name, "another action is already running")
            trail.finish(False, "another action is already running")
            self.log("another action is already running")

    def finish_sprint_tickets(self, sprint_id: str, confirm: str) -> None:
        """Move a closed sprint's Done tickets to Done in Jira (they are still unfinished there). The page follows it."""
        ops = self.c.operations
        title = "Move Done tickets to Done in Jira"
        if confirm != "yes":
            ops.refused(title, "Tick the confirm box first.")
            return self.log("moving tickets to Done in Jira needs the confirm box ticked")
        settings = self.c.settings()
        try:
            with self.c.session() as s:
                sprint, keys = s.release(settings).finish_plan(sprint_id)
        except ReleaseRefused as e:
            ops.refused(title, str(e))
            return self.log(f"{title}: refused: {e}")
        from pokepod.application.harness.jira import JiraService
        trail = ops.begin(title, JiraService.finish_steps(sprint["name"], keys))

        def work():
            try:
                with self.c.session() as s:
                    s.jira(settings).finish_tickets(sprint, keys, trail)
            except Exception:
                raise

        if not activity.start(title, work):
            trail.fail(trail.steps[0].name, "another action is already running")
            trail.finish(False, "another action is already running")
            self.log("another action is already running")

    def release(self, confirm: str) -> None:
        """The one manual step: a person promotes GitHub's main to prod."""
        if confirm != "yes":
            return self.log("deploy to prod needs the confirm box ticked")
        settings = self.c.settings()
        try:
            with self.c.session() as s:
                sha = s.release(settings).release(settings)
            self.log(f"promote of main to prod started at {sha[:8]} (by you)")
        except ReleaseRefused as e:
            self.log(f"deploy to prod refused: {e}")

    def merge(self, key: str) -> None:
        settings = self.c.settings()

        def work():
            with self.c.session() as s:
                head = s.merge(settings).merge(key, settings.test_cmd)
            self.log(f"{key} merged into main at {head[:8]}")

        if not activity.start(f"merge {key}", work):
            self.log("another action is already running")

    def publish(self, key: str, confirm: str) -> None:
        if confirm != "yes":
            return self.log(f"{key}: publish needs the confirm box ticked")
        settings = self.c.settings()

        def work():
            with self.c.session() as s:
                url = s.publish(settings).open_pull_request(key, confirm=True)
            self.log(f"{key} pull request: {url}")

        if not activity.start(f"publish {key}", work):
            self.log("another action is already running")

    def jira_sync(self) -> None:
        if not activity.start("jira sync", self.c.background_work(self.c.settings()).jira_sync):
            self.log("another action is already running")

    def jira_send(self, confirm: str) -> None:
        if confirm != "yes":
            return self.log("sending to Jira needs the confirm box ticked")
        settings = self.c.settings()

        def work():
            with self.c.session() as s:
                s.jira(settings).send_queued()

        if not activity.start("send to Jira", work):
            self.log("another action is already running")

    def move_tickets_to_sprint(self, keys: list[str]) -> None:
        """Move the tickets the browser sent into the active sprint, in one Jira write."""
        keys = [k for k in keys if TicketKey.is_valid(k)]
        settings = self.c.settings()
        with self.c.session() as s:
            sprint = s.queries.active_sprint()
        if sprint is None or not keys:
            return self.log("hopper: nothing to move, or no active sprint")

        def work():
            with self.c.session() as s:
                s.jira(settings).move_tickets_to_sprint(keys, sprint)

        if not activity.start(f"move {len(keys)} ticket(s) to sprint", work):
            self.log("another action is already running")

    def move_to_sprint(self, key: str) -> None:
        """One of the user's tickets joins the active sprint. Jira is written, then read back."""
        settings = self.c.settings()
        with self.c.session() as s:
            sprint = s.queries.active_sprint()
        if sprint is None:
            return self.log(f"{key}: no active sprint to move into")

        def work():
            with self.c.session() as s:
                s.jira(settings).move_to_sprint(key, sprint)

        if not activity.start(f"move {key} to sprint", work):
            self.log("another action is already running")
