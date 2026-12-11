"""The pipeline page: every ticket as a card in its stage's column, the activity log, and the actions on them."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from urllib.parse import quote

from pokepod.application.harness.run_ticket import NotStarted
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import review
from pokepod.domain.delivery.roles import STAGE_ROLE
from pokepod.domain.execution import run_history
from pokepod.domain.execution.usage import summarize
from pokepod.domain.shared.ticket_key import TicketKey
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web import pipeline as stage_view
from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web.viewmodels.status import agent_runs_now


# The board's four lanes, as the stages each one gathers. A stage not listed goes in the last lane.
LANES = (("plan", "Plan", "blue", ("backlog", "in_refinement", "plan_review", "ready_for_dev")),
         ("build", "Build", "lav", ("in_dev",)),
         ("check", "Check", "sand", ("pr_open", "pr_in_review", "ready_for_perf_review", "ready_for_qa", "qa_approved")),
         ("dispatch", "Dispatch", "sage", ("ready_to_dispatch", "dispatched", "done")))
AGENTS = tuple((role, initials, stage_view.role_name(role), tone) for role, initials, tone in (
    ("product", "PM", "blue"), ("staff", "ST", "lav"), ("dev", "DV", "sage"), ("pr_review", "PR", "sand"),
    ("perf_review", "PF", "blue"), ("qa", "QA", "lav"), ("performance", "PE", "sage"), ("triage", "TR", "sand")))
_AGENT = {a[0]: a for a in AGENTS}


def lane_of(stage: str) -> tuple:
    return next((lane for lane in LANES if stage in lane[3]), LANES[-1])


def short_count(n: int) -> str:
    """A token count as a person reads it: 940, 12K, 3.4M."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    return f"{n / 1_000:.0f}K" if n >= 1_000 else str(n)


def review_text(commands, key: str) -> str:
    """"changes requested, 1 approval; 2 comments waiting for an answer", from the notes the harness wrote. Empty when
    the ticket has no open pull request or nothing has been read."""
    if not commands.last_note(key, "pr"):
        return ""
    if commands.last_note(key, review.ENDED) == "closed":
        return "pull request closed without merging: work stopped"
    line = review.status_line(review.state(commands.last_note(key, review.STATE)))
    waiting = len(review.pending(commands.last_note(key, review.ITEMS), commands.last_note(key, review.HANDLED)))
    drafted = len(review.drafts(commands.last_note(key, review.REPLIES)))
    return "; ".join(p for p in (
        line, f"{waiting} comment{'s' if waiting != 1 else ''} waiting for an answer" if waiting else "",
        f"{drafted} repl{'ies' if drafted != 1 else 'y'} waiting for you" if drafted else "") if p)


def pokerun_review(s, settings, key: str, stage: str, flags) -> str:
    """"needed" or "stale" when this ticket's PokeRun plan waits for a person, else ""."""
    if not (settings.pokerun_approval and settings.repos and stage == "qa_approved") or flags:
        return ""
    try:
        state = s.integration(settings).review(key, settings.test_cmd)
    except (RuntimeError, OSError):  # a repo that cannot be read must not take the page down
        return ""
    return state if state in ("needed", "stale") else ""


def stack_text(publisher, key: str) -> str:
    """Where a ticket's pull request goes in the real world: on top of another ticket's, or straight to main."""
    below = publisher.stacked_on(key)
    if below:
        return f"Stacked on {below}"
    return "Targets main" if publisher.was_stacked(key) else ""


@dataclass
class CardViewModel(ViewModel):
    """One ticket's card. The card template binds to it as `t`."""
    template = "_card.html"
    key: str = ""
    stage: str = ""
    summary: str = ""
    repo: str = ""  # the repo it is worked in, shown when several are linked
    priority: str | None = None
    points: float | None = None
    flag_list: list = field(default_factory=list)
    idle: dict | None = None
    flag_reason: str = ""
    in_sprint: bool = False
    role: str | None = None
    can_publish: bool = False
    pr_url: str = ""  # the pull request dispatched to the repo, once there is one
    stack: str = ""  # "Stacked on K-1" or "Targets main", for a ticket built on another one's branch
    can_retarget: bool = False  # the pull request underneath was merged: this one can now be aimed at main
    can_refresh: bool = False  # the open pull request is behind main or conflicts with it
    pokerun: str = ""  # "needed" or "stale" while the PokeRun plan waits for a person
    agents_off: bool = False  # an agent would pick this ticket up, but Claude Code access is off
    review: str = ""  # the open pull request's review state in words, and how many reviewer comments wait for an answer
    last: dict | None = None
    state: dict = field(default_factory=dict)  # the activity log, so the buttons know when to wait
    running: str = ""  # the agent working on this ticket now, by name
    running_initials: str = ""

    @property
    def stage_label(self) -> str:
        return stage_view.STAGE_INFO.get(self.stage, (self.stage, ""))[0]

    @property
    def stage_chip(self) -> str:
        """"Pokepod: Dev" or "GitHub: With the org": the stage and whose it is."""
        return stage_view.stage_chip(self.stage)

    @property
    def chip_text(self) -> str:
        return stage_view.stage_short(self.stage)

    @property
    def chip_owner(self) -> str:
        return stage_view.owner_of(self.stage)

    @property
    def chip_state(self) -> str:
        from pokepod.entrypoints.web.viewmodels.status import running_on
        running = running_on(self.state or {}, self.key)
        return stage_view.stage_state(self.stage, running=running, flagged=bool(self.flag_list) or self.awaiting_pokerun,
                                      failed=bool(self.last and self.last["exit_code"] != 0))

    @property
    def tone(self) -> str:
        return stage_view.world_tone(self.stage)  # lavender for Pokepod's own stages, sand for what the org and Jira own

    @property
    def progress(self) -> int:
        """How far along the workflow's stages the ticket is, as a percentage of the way."""
        names = [s["name"] for s in stage_view.ordered_stages()]
        return round(100 * names.index(self.stage) / (len(names) - 1)) if self.stage in names else 0

    @property
    def done(self) -> bool:
        return self.stage == "done"

    @property
    def needs_person(self) -> bool:
        return bool(self.flag_list) or self.can_publish or self.awaiting_plan or self.awaiting_pokerun or bool(
            self.idle and self.idle.get("can_run") and self.idle.get("wait") != "outside")  # not ours: no call on you

    @property
    def awaiting_plan(self) -> bool:
        """The plan is agreed and waits for a person to approve it before dev starts."""
        return self.stage == "plan_review" and not self.flag_list

    @property
    def awaiting_pokerun(self) -> bool:
        return self.pokerun in ("needed", "stale") and not self.flag_list

    @property
    def run_label(self) -> str:
        """What the button under an idle reason says."""
        wait = (self.idle or {}).get("wait")
        if not wait:
            return "Run again"
        return {"research": "Start research", "replanning": "Start re-planning"}.get(self.idle.get("step"), "Run")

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

    @property
    def world(self) -> str:
        return stage_view.WORLDS[stage_view.world_of(self.stage)][0]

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
    waiting_with_agents_off: int = 0  # tickets an agent would pick up if Claude Code access were on: one banner covers them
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
        state = activity.snapshot(settings.limits.total)
        hosted_repos = {r.name for r in settings.repos if r.forge not in ("", "local")}
        with container.session() as s:
            found = s.ticket_repos(settings)
            pipeline = s.pipeline(settings)
            publisher = s.publish(settings)
            paused_at = s.pause.paused_since()
            live = {r["key"]: r["role"] for r in agent_runs_now(state["jobs"])}
            by_stage: dict[str, list[CardViewModel]] = {}
            for r in sorted(s.queries.pipeline_rows(), key=lambda r: r["key"]):
                last_code = run_history.last_exit_code(s.agent_runs.runs_for(r["key"]))
                flags = r["flags"]
                reason = s.tickets.last_note(r["key"], "flag")
                working = live.get(r["key"])
                repo = found.name(r["key"]) if settings.repos else ""
                hosted = repo in hosted_repos
                by_stage.setdefault(r["stage"], []).append(CardViewModel(
                    running=stage_view.role_name(working) if working else "",
                    running_initials=_AGENT[working][1] if working in _AGENT else "",
                    key=r["key"], stage=r["stage"], summary=r["summary"], repo=repo if len(settings.repos) > 1 else "", flag_list=flags, priority=r.get("priority"), points=r.get("points"),
                    idle=None if working else pipeline.idle_reason(r["key"]), flag_reason=(reason or "") if flags else "",
                    in_sprint=r["sprint_state"] == "active", role=None if flags else STAGE_ROLE.get(r["stage"]),
                    can_publish=r["stage"] == "ready_to_dispatch" and hosted and not flags
                    and not review.ended(s.tickets.last_note(r["key"], review.ENDED)),
                    pr_url=s.tickets.last_note(r["key"], "pr") or "",
                    stack=stack_text(publisher, r["key"]), can_retarget=publisher.needs_retarget(r["key"]),
                    review=review_text(s.tickets, r["key"]) if r["stage"] != "done" else "",
                    can_refresh=publisher.needs_refresh(r["key"]),
                    pokerun=pokerun_review(s, settings, r["key"], r["stage"], flags),
                    agents_off=not settings.claude_code_access and not flags and r["sprint_state"] == "active"
                    and bool(STAGE_ROLE.get(r["stage"])),
                    last={"exit_code": last_code} if last_code is not None else None, state=state))
            queued, paused = s.outbox.pending_count(), s.pause.is_paused()
        columns = [ColumnViewModel(stage=st["name"], label=st["label"], owner=st["owner"], role=st["role"],
                                   tickets=sorted(by_stage.get(st["name"], []), key=lambda c: not c.running)) for st in stage_view.ordered_stages()]
        lanes = [(lane, label, tone, [c for c in columns if lane_of(c.stage)[0] == lane]) for lane, label, tone, _ in LANES]
        return cls(columns=columns, lanes=lanes, queued=queued, paused=paused,
                   waiting_with_agents_off=sum(1 for c in columns for t in c.tickets if t.agents_off),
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
    now: object = None  # NowViewModel: the Now strip, the header line and the Agents panel

    @classmethod
    def load(cls, container) -> "PipelineViewModel":
        page = super().load(container)
        hour = time.localtime(container.clock()).tm_hour
        page.greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
        with container.session() as s:
            sprints = s.queries.sprint_rows()
        sprint = next((x for x in sprints if x["state"] == "active"), sprints[0] if sprints else None)
        if sprint is not None:
            done = sum(1 for t in sprint["tickets"] if t["stage"] == "done")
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
        page.spend = [(_AGENT.get(g.name, (g.name, g.name[:2].upper(), stage_view.role_name(g.name), "blue"))[2],
                       _AGENT.get(g.name, (g.name, g.name[:2].upper()))[1],
                       _AGENT.get(g.name, ("", "", "", "blue"))[3], short_count(g.total_input + g.output),
                       round(100 * (g.total_input + g.output) / top) if top else 0) for g in by_agent[:5]]
        page.spend_total = short_count(sum(g.total_input + g.output for g in by_agent))
        from pokepod.entrypoints.web.viewmodels.now import NowViewModel
        page.now = NowViewModel.load(container, page)
        return page


@dataclass
class TicketLiveViewModel(ViewModel):
    """A ticket page's live status: whether it is running, and why it is not moving."""
    template = "_ticket_live.html"
    ticket: dict = field(default_factory=dict)
    status: dict = field(default_factory=dict)  # the one line: running, waiting for an agent, for you, for the org, or idle
    other: str | None = None

    @classmethod
    def load(cls, container, key: str) -> "TicketLiveViewModel":
        from pokepod.entrypoints.web.viewmodels.status import for_ticket
        settings = container.settings()
        with container.session() as s:
            status = for_ticket(s, settings, key)
        others = [j["label"] for j in activity.snapshot()["jobs"] if not j["label"].startswith(key + " ")]
        # beside a run of this ticket, or a reason that already names the other job, a second line is noise
        quiet = status["kind"] == "running" or bool(status["run"] and "is running" in status["run"]["why_not"])
        return cls(ticket={"key": key}, status=status, other=others[0] if others and not quiet else None)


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
            return f"(exit {code})"  # the activity log's "finished" line says it

        why = activity.try_start(f"{key} {plan.role}", work, ticket=key, role=plan.role,
                                 limit=settings.limits.total)
        if why:
            notice = f"Not started: {why}."
            self.log(f"{key}: {notice}")
        else:
            notice = f"Started the {stage_view.agent_name(plan.role)}. Watching it here."  # try_start logged the start
        return notice

    def adopt(self, key: str) -> str:
        """A person hands a ticket that was started elsewhere to the loop."""
        with self.c.session() as s:
            if s.tickets.get(key) is None:
                return f"No ticket {key}."
            s.tickets.record_note(key, "user", "adopted", "adopted by you: the loop may work on it", once=True)
        self.log(f"{key}: adopted")
        return "Adopted. The loop may work on it now, as your automation settings say."

    def pokerun(self, key: str) -> str:
        """Start a ticket's PokeRun by hand, or right after its plan is approved."""
        settings = self.c.settings()
        with self.c.session() as s:
            if s.pause.is_paused():
                return "Not started: work is paused. Resume it, then start the PokeRun."
            if not settings.repos or key not in s.integration(settings).pending():
                return "Not started: this ticket is not waiting for a PokeRun."
            if key not in s.integration(settings).runnable(settings.test_cmd):
                return "Not started: approve the PokeRun plan first."
        work = self.c.background_work(settings).pokerun
        if not activity.start(f"PokeRun for {key}", lambda: work(key)):
            return "Not started: another action is already running."
        return "Started the PokeRun."

    @staticmethod
    def ticket_url(key: str, notice: str) -> str:
        return f"/sprints/ticket/{key}?notice={quote(notice)}"

    def retarget(self, key: str, confirm: str) -> None:
        if confirm != "yes":
            return self.log(f"{key}: retargeting needs the confirm box ticked")
        settings = self.c.settings()

        def work():
            with self.c.session() as s:
                s.publish(settings).retarget(key, confirm=True)
            self.log(f"{key}: pull request now targets main")

        if not activity.start(f"retarget {key}", work):
            self.log("another action is already running")

    def run_planning(self, key: str) -> str:
        """Start planning on a ticket that has no plan: it goes to refinement, and the next agent in turn runs. Returns what
        to tell the person."""
        try:
            with self.c.session() as s:
                ticket = s.tickets.get(key)
                if ticket is not None and ticket.stage in ("backlog", "ready_for_dev"):
                    s.tickets.move_stage(key, "in_refinement", "user", "planning started by hand")
        except BoardError as e:
            return str(e)
        return self.run_one(key)

    def refresh(self, key: str, confirm: str) -> None:
        if confirm != "yes":
            return self.log(f"{key}: updating the branch needs the confirm box ticked")
        settings = self.c.settings()

        def work():
            with self.c.session() as s:
                s.publish(settings).keep_current(key, confirm=True)
            self.log(f"{key}: the pull request is up to date with main")

        if not activity.start(f"update {key} from main", work):
            self.log("another action is already running")

    def reply_to_reviewer(self, key: str, item: str, body: str, action: str, confirm: str) -> str:
        """Post a reply the PR agent drafted, as the person read or edited it, or throw it away. Returns what to tell them."""
        try:
            with self.c.session() as s:
                desk = s.review_desk()
                if action == "discard":
                    desk.discard_reply(key, item)
                    return "Reply discarded."
                if confirm != "yes":
                    return "Posting a reply needs the confirm."
                desk.post_reply(key, item, body)
                return "Reply posted to the pull request."
        except BoardError as e:
            return str(e)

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

    def predict(self, key: str) -> str:
        """Start the token prediction agent on a planned ticket."""
        settings = self.c.settings()
        if not settings.claude_code_access:
            return "Not started: Claude Code access is off. Turn it on in Settings."

        def work():
            with self.c.session() as s:
                s.passes(settings).run_agent("estimator", key)

        if not activity.start(f"token prediction for {key}", work):
            return "Not started: another action is already running."
        return "Started the token prediction. It shows here when it is done."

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
