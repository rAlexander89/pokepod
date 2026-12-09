"""The pipeline: move tickets along, plan a pass of the loop, and explain why a ticket is not moving.

Each method gathers facts through the injected ports, asks a pure function in
`pokepod.domain.delivery.pipeline` what to do, and acts on the answer through the ticket commands.
"""

from __future__ import annotations

import json
from dataclasses import replace

from pokepod.application.board.tickets import TicketCommands
from pokepod.application.ports.board import BoardQueries
from pokepod.application.ports.delivery import Workspace
from pokepod.application.ports.persistence import AgentRunRepository, PauseState
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import pipeline as rules, intake, worklog
from pokepod.domain.shared.automation import Automation
from pokepod.domain.shared.concurrency import Limits
from pokepod.domain.board.events import perf_review_needed
from pokepod.domain.delivery import plan_gate, review
from pokepod.domain.execution import run_history
from pokepod.domain.delivery.roles import (
    PAUSABLE, PR_AGENT_ROLE, PR_AGENT_STAGES, REFINEMENT_STAGES, STAGE_ROLE, next_refinement_role, unmet_blockers,
)

HARNESS = "harness"


class PipelineService:
    def __init__(self, *, commands: TicketCommands, queries: BoardQueries, pause: PauseState,
                 runs: AgentRunRepository, workspace: Workspace, plan_for_ready_tickets: bool = True, intake: bool = False, qa_planner: bool = False,
                 work_review: bool = False,
                 plan_approval: bool = True, automation: Automation | None = None):
        self._automation = automation  # only to explain why a ticket waits; a pass is planned with what it is given
        self._intake = intake
        self._qa_planner, self._work_review = qa_planner, work_review
        self._plan_first = plan_for_ready_tickets  # a ticket Jira marks Ready for Dev is planned here before dev
        self._plan_approval = plan_approval
        self._commands = commands
        self._queries = queries
        self._pause = pause
        self._runs = runs
        self._workspace = workspace

    # --- advancing --------------------------------------------------------------------------

    def advance(self, automation: Automation | None = None) -> list[str]:
        """Move tickets along the steps that need no agent judgement. Returns the keys moved.

        Dispatching a pull request is a person's step; nothing here does it.
        While work is paused, no ticket moves. When the loop calls it (`automation`), a ticket it does not own is not
        sent back to dev behind a kicked-back prerequisite: that would hand someone else's work to the dev agent.
        """
        if self._pause.is_paused():
            return []
        moved: list[str] = []
        for key in self._queries.sprint_backlog_keys():
            self._move(key, rules.SPRINT_BACKLOG_MOVE)
            moved.append(key)
        for row in self._queries.kicked_back_dependents(PAUSABLE):
            if automation is not None and not self.owned(row["key"]):
                continue
            self._move(row["key"], rules.paused_move(row["blocker"]))
            moved.append(row["key"])
        for row in self._queries.keys_in_stages(("ready_for_dev",)):
            key, ticket = row["key"], self._commands.get(row["key"])
            if ticket is None or ticket.flags or self._ended(key):
                continue
            where = self._planning_route(key)
            if where is not None:  # no plan was made here: product and staff go first, then you approve it, then dev
                self._move(key, rules.Move(where, "no plan made here yet: " + (
                    "product and staff already looked, so you approve the plan" if where == "plan_review"
                    else "product and staff plan it first")))
                moved.append(key)
        for row in self._queries.keys_in_stages(rules.ADVANCE_STAGES):
            ticket = self._commands.get(row["key"])
            if ticket is None or ticket.flags or self._ended(row["key"]):
                continue  # held until a person clears the flag; or its pull request ended
            move = rules.advance_move(self._advance_facts(row["key"], row["stage"]))
            if move is not None:
                self._move(row["key"], move)
                moved.append(row["key"])
        return moved

    def _planning(self, key: str) -> tuple[set[str], bool]:
        """Which planners (product, staff) have looked at this ticket, and whether a person approved its current plan.
        A planner has looked if it ran on the ticket or left a comment."""
        detail = self._queries.ticket_detail(key)
        comments = [c for c in (detail["comments"] if detail else []) if c.get("author") in plan_gate.PLANNERS]
        seen = {c["author"] for c in comments} | {r.role for r in self._runs.runs_for(key) if r.role in plan_gate.PLANNERS}
        plan_at = max((c.get("created_at") or 0 for c in comments), default=0)
        note = self._commands.last_note(key, "plan_approved")
        try:
            approved_at = json.loads(note).get("plan_at", 0) if note else None
        except ValueError:
            approved_at = None
        return seen, approved_at is not None and approved_at >= plan_at

    def _planning_route(self, key: str) -> str | None:
        """Where a ticket at ready_for_dev must go before dev may start, or None when dev may."""
        if not self._plan_first:
            return None
        seen, approved = self._planning(key)
        return plan_gate.route(enabled=True, stage="ready_for_dev",
                               has_dev_run=any(r.role == "dev" for r in self._runs.runs_for(key)), approved=approved,
                               plan_approval=self._plan_approval, planners_seen=seen)

    def _move(self, key: str, move: rules.Move) -> None:
        self._commands.move_stage(key, move.to_stage, HARNESS, move.reason)

    def _advance_facts(self, key: str, stage: str) -> rules.AdvanceFacts:
        head = self._workspace.branch_head(key)
        if head is None:
            return rules.AdvanceFacts(stage)
        return rules.AdvanceFacts(stage, head=head, approved_at_head=frozenset(self._commands.approvals_at(key, head)),
                                  perf_review=perf_review_needed(self._commands.history(key)))

    # --- one pass ---------------------------------------------------------------------------

    # --- whose work it is ------------------------------------------------------------------

    def paused(self) -> bool:
        return self._pause.is_paused()

    def owned(self, key: str, stage: str | None = None) -> bool:
        """Whether the loop may work on this ticket: see `rules.owned`."""
        if stage is None:
            row = self._queries.pipeline_row(key)
            if row is None:
                return False
            stage = row["stage"]
        return rules.owned(
            stage, dispatched_here=bool(self._commands.last_note(key, "pr")),
            dev_worked=any(r.role == "dev" for r in self._runs.runs_for(key)) or any(
                e.actor == "dev" and e.kind == "stage" for e in self._commands.history(key)),
            plan_approved=self._commands.last_note(key, "plan_approved") is not None,
            adopted=self._commands.last_note(key, "adopted") is not None)

    def may_try(self, key: str, automation: Automation) -> bool:
        """Whether the loop may start this ticket's PokeRun."""
        row = self._queries.pipeline_row(key)
        if row is None or row["flags"] or self._ended(key) or not self.owned(key, row["stage"]):
            return False
        return automation.legacy or row["sprint_state"] == "active"

    def _replanning(self, key: str, stage: str) -> bool:
        return stage in REFINEMENT_STAGES and bool(self._commands.last_note(key, "pr"))

    def research_started(self, key: str) -> bool:
        return rules.research_started(self._commands.history(key))

    def plan_pass(self, limits: Limits | None = None, running=(),
                  automation: Automation | None = None) -> list[rules.PlannedAction]:
        """Which ticket gets which role this pass, and which are held back and why. Empty while paused.
        `limits` and `running` (the (role, key) pairs in flight) decide how many may start; the default is one at a time."""
        if self._pause.is_paused():
            return []
        rows = [r for r in self._queries.pipeline_rows() if not self._ended(r["key"])]
        stage_of = {r["key"]: r["stage"] for r in rows}
        tickets = [rules.PassTicket(r["key"], r["stage"], tuple(r["flags"]), r["sort_order"], r["sprint_state"])
                   for r in rows]
        related = self._related(rows)
        facts = {t.key: replace(self._ticket_facts(t.key, t.stage, stage_of), related=related.get(t.key, ()))
                 for t in tickets if rules.is_candidate(t) or t.stage == "in_dev"}
        return rules.plan_pass(tickets, facts, limits, running, automation)

    def _related(self, rows: list[dict]) -> dict[str, tuple[str, ...]]:
        """For each ticket, the tickets it never runs beside: its prerequisites, the tickets that wait for it, and those
        on the same stack."""
        links: dict[str, set[str]] = {r["key"]: set() for r in rows}
        for r in rows:
            parents = set(self._commands.blockers(r["key"]))
            stacked = self._commands.last_note(r["key"], "stack")
            if stacked:
                parents.add(stacked)
            for p in parents:
                links[r["key"]].add(p)
                links.setdefault(p, set()).add(r["key"])
        # tickets on one stack are related through their shared parent too
        for key, neighbours in list(links.items()):
            for a in neighbours:
                links.setdefault(a, set()).update(neighbours - {a})
        return {k: tuple(sorted(v - {k})) for k, v in links.items()}

    def _work_runs(self, key: str):
        return run_history.without_triage(self._runs.runs_for(key))

    def _tries(self, key: str):
        """The runs that count toward the retry limits: those since the person last cleared a flag or moved the ticket.
        Their answer gives the agents fresh tries."""
        since = max((e.at for e in self._commands.history(key)
                     if str(e.actor) == "user" and e.kind in ("unflag", "stage")), default=None)
        runs = self._work_runs(key)
        return runs if since is None else [r for r in runs if r.started_at > since]

    def plan_triage(self, now: int | None = None, automation: Automation | None = None) -> list[rules.PlannedAction]:
        """The tickets triage should look at: flagged by an agent, or idle after a run that ended without a verdict.
        Empty while paused."""
        import time as _time
        if self._pause.is_paused() or (automation is not None and not automation.runs("triage")):
            return []
        now = int(_time.time()) if now is None else now
        tickets, facts = [], {}
        for r in self._queries.pipeline_rows():
            if r["stage"] not in rules.TRIAGE_STAGES or self._ended(r["key"]) or (
                    automation is not None and not self.owned(r["key"], r["stage"])):
                continue
            detail = self._queries.ticket_detail(r["key"])
            events = detail["events"] if detail else []
            flag = next((e for e in reversed(events) if e.get("kind") == "flag"), None) if r["flags"] else None
            idle, anchor = False, flag
            if not r["flags"] and r["stage"] not in REFINEMENT_STAGES and STAGE_ROLE.get(r["stage"]):
                last = run_history.last_run(self._work_runs(r["key"]), r["stage"])
                if (last is not None and not last.failed and now - last.started_at >= rules.IDLE_SECONDS
                        and not self._commands.changed_since(r["key"], last.started_at, last.role)):
                    idle = True
                    anchor = {"at": last.started_at, "id": 0, "actor": last.role, "detail": ""}
            if r["flags"] and flag is None:
                continue
            if not r["flags"] and not idle:
                continue
            triaged = any(e.get("actor") == "triage" and (e.get("at") or 0) >= (anchor.get("at") or 0)
                          and (e.get("id") or 0) > (anchor.get("id") or 0) for e in events)
            tickets.append(rules.PassTicket(r["key"], r["stage"], tuple(r["flags"]), r["sort_order"], r["sprint_state"]))
            facts[r["key"]] = rules.TriageFacts(
                flagged_by_a_person=bool(flag and flag.get("actor") == "user"), triaged_since_flag=triaged,
                flag_reason=(flag.get("detail") or "") if flag else "", idle_after_run=idle)
        return rules.plan_triage(tickets, facts)

    def _ended(self, key: str) -> bool:
        """The ticket's pull request was merged or closed: no agent works on it any more."""
        return review.ended(self._commands.last_note(key, review.ENDED))

    def _pr_work(self, key: str, stage: str) -> bool:
        """Whether the PR agent has something to do for this ticket: reviewers waiting for an answer on the open pull
        request, or a pull request that has no title and description yet. A run that finished and changed nothing does
        not run again until something does (a new review comment is a change)."""
        if stage == "dispatched":
            work = bool(review.pending(self._commands.last_note(key, review.ITEMS),
                                       self._commands.last_note(key, review.HANDLED)))
        elif stage == "ready_to_dispatch" and not self._commands.last_note(key, "pr"):
            try:
                head = self._workspace.branch_head(key)
            except BoardError:  # no repo linked: there is no branch to write up, and the page must still open
                head = None
            work = head is not None and review.draft_for(self._commands.last_note(key, review.DRAFT), head) is None
        else:
            work = False
        return work and not self._finished_and_unchanged(key, stage)

    def _ticket_facts(self, key: str, stage: str, stage_of: dict[str, str]) -> rules.TicketFacts:
        in_refinement = stage in REFINEMENT_STAGES
        return rules.TicketFacts(
            pr_work=self._pr_work(key, stage) if stage in PR_AGENT_STAGES else False,
            refinement_role=self.refinement_role(key) if in_refinement else None,
            finished_and_unchanged=False if in_refinement or stage in PR_AGENT_STAGES
            else self._finished_and_unchanged(key, stage),
            product_rounds=run_history.product_rounds(self._tries(key)) if in_refinement else 0,
            failed_in_a_row=run_history.failed_in_a_row(self._tries(key), stage),
            owned=self.owned(key, stage), replanning=self._replanning(key, stage),
            research_started=in_refinement and self.research_started(key),
            unmet_blockers=tuple(unmet_blockers(self._commands.blockers(key), stage_of))
            if stage == "ready_for_dev" else (),
            awaiting_planning=stage == "ready_for_dev" and self._planning_route(key) is not None,
            first_role="qa_planner" if self.awaiting_qa_plan(key, stage) else None,
        )

    # --- intake: step 0 -----------------------------------------------------------------------

    def awaiting_intake(self, key: str, stage: str | None = None) -> bool:
        """A ticket nobody has worked on yet, which intake has not decided about: no planner starts before it has. After
        three runs without a decision it steps aside."""
        if not self._intake:
            return False
        if stage is None:
            row = self._queries.pipeline_row(key)
            stage = row["stage"] if row else None
        if stage not in intake.STAGES or self._ended(key):
            return False
        history = self._commands.history(key)
        if any(e.kind in (intake.NOTE, "plan_approved", "pr") for e in history):
            return False
        runs = self._runs.runs_for(key)
        if any(str(r.role) != "intake" for r in runs) or len(runs) >= 3:
            return False
        detail = self._queries.ticket_detail(key) or {"comments": []}
        return not any(c.get("author") in ("product", "staff") for c in detail["comments"])

    def next_intake(self) -> str | None:
        """The ticket intake should look at now: new, in the active sprint and not flagged. One at a time."""
        if not self._intake or self._pause.is_paused():
            return None
        return next((r["key"] for r in self._queries.pipeline_rows()
                     if r["sprint_state"] == "active" and not r["flags"] and self.awaiting_intake(r["key"], r["stage"])), None)

    # --- the QA planner, before QA; the work review, after the merge ---------------------------

    def awaiting_qa_plan(self, key: str, stage: str) -> bool:
        """The ticket has just arrived for QA and nobody has said what to check. After two runs without a plan it steps
        aside, and QA decides for itself."""
        if not self._qa_planner or stage != "ready_for_qa":
            return False
        round_ = worklog.since_stage(self._commands.history(key), "ready_for_qa")
        if any(e.kind == worklog.QA_PLAN for e in round_):
            return False
        arrived = next((e.at for e in round_ if e.kind == "stage"), 0)
        return sum(str(r.role) == "qa_planner" and r.started_at >= arrived for r in self._runs.runs_for(key)) < 2

    def next_review(self) -> str | None:
        """A merged ticket with something to judge and no judgement yet. One at a time, and never more than two tries."""
        if not self._work_review or self._pause.is_paused():
            return None
        for row in self._queries.pipeline_rows():
            key = row["key"]
            if self._commands.last_note(key, review.ENDED) != "merged":
                continue
            found = worklog.latest(self._commands.history(key))
            if (found.get(worklog.REVIEW) or not (found.get(worklog.PLAN) or found.get(worklog.WORK))
                    or sum(str(r.role) == "retro" for r in self._runs.runs_for(key)) >= 2):
                continue
            return key
        return None

    def planners(self, key: str) -> dict | None:
        """What intake decided for this ticket, or None."""
        return intake.route(self._commands.history(key))

    def refinement_role(self, key: str) -> str:
        """Whose turn it is in refinement: product goes first, then staff, and so on. A run that failed said nothing, so it
        is still that role's turn (the limit on failures in a row stops a run that keeps failing)."""
        if self.awaiting_intake(key):
            return "intake"
        done = [r for r in self._work_runs(key) if not r.failed]
        return intake.turn(self.planners(key), str(next_refinement_role(run_history.last_role_at(done, "in_refinement"))))

    def _finished_and_unchanged(self, key: str, stage: str) -> bool:
        """True when the last run in this stage succeeded and nothing has happened to the ticket since.

        An event by anyone other than that run's own role counts as a change, so a review that sends the
        ticket back to this stage makes the stage run again.
        """
        last = run_history.last_run(self._work_runs(key), stage)
        if last is None or last.failed:
            return False
        return not self._commands.changed_since(key, last.started_at, last.role)

    def next_role(self, key: str) -> str | None:
        """The agent role a pass would run on this ticket next, or None when no agent will (the stage has none, or nothing
        is waiting for it). The status line and the Run button name this role."""
        row = self._queries.pipeline_row(key)
        if row is None or row["stage"] is None:
            return None
        stage = row["stage"]
        if self.awaiting_intake(key, stage):
            return "intake"
        if stage in REFINEMENT_STAGES:
            return self.refinement_role(key)
        if stage in PR_AGENT_STAGES:
            return str(PR_AGENT_ROLE) if self._pr_work(key, stage) else None
        if self.awaiting_qa_plan(key, stage):
            return "qa_planner"
        role = STAGE_ROLE.get(stage)
        return str(role) if role else None

    # --- why a ticket is not moving ---------------------------------------------------------

    def idle_reason(self, key: str) -> dict | None:
        """Why a ticket is not moving, or None when the next pass will pick it up."""
        row = self._queries.pipeline_row(key)
        if row is None or row["stage"] is None:
            return None
        stage = row["stage"]
        in_refinement = stage in REFINEMENT_STAGES
        role = (self.refinement_role(key) if in_refinement
                else PR_AGENT_ROLE if stage in PR_AGENT_STAGES
                else "qa_planner" if self.awaiting_qa_plan(key, stage) else STAGE_ROLE.get(stage))
        return rules.idle_reason(rules.IdleFacts(
            stage=stage, flags=tuple(row["flags"]), sprint_state=row["sprint_state"],
            paused=self._pause.is_paused(), role=role,
            product_rounds=run_history.product_rounds(self._tries(key)) if in_refinement else 0,
            failed_in_a_row=run_history.failed_in_a_row(self._tries(key), stage),
            automation=self._automation, owned=self.owned(key, stage), replanning=self._replanning(key, stage),
            research_started=in_refinement and self.research_started(key),
            unmet_blockers=tuple(unmet_blockers(self._commands.blockers(key), self._queries.stage_by_key()))
            if stage == "ready_for_dev" else (),
            finished_and_unchanged=False if in_refinement or stage in PR_AGENT_STAGES
            else self._finished_and_unchanged(key, stage),
            pr_work=self._pr_work(key, stage) if stage in PR_AGENT_STAGES else False,
            awaiting_planning=stage == "ready_for_dev" and self._planning_route(key) is not None,
        ))
