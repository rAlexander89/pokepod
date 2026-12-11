"""The ticket page: where a ticket is in the pipeline, what its agents did, and what a person can do about it."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode

from pokepod.domain.workspace import ticket_repo
from pokepod.domain.board import flag_card, flag_cause
from pokepod.application.delivery import integration
from pokepod.application.delivery.plan import limitations
from pokepod.domain.execution.prediction import PredictionError
from pokepod.domain.board.events import PERF_NOTE, last_build, perf_review_needed
from pokepod.domain.delivery import intake, worklog
from pokepod.domain.delivery import pokerun as pokerun_rules
from pokepod.domain.board.errors import BoardError
from pokepod.domain.delivery import review
from pokepod.domain.execution import browser_report, run_output
from pokepod.domain.shared import browser as browser_rules
from pokepod.domain.workspace import app_prereqs, app_registry
from pokepod.entrypoints.web.viewmodels.proposed_pr import dispatch_button
from pokepod.entrypoints.web.viewmodels.rerun import rerun_control
from pokepod.entrypoints.web.viewmodels.reply import reply_box
from pokepod.entrypoints.web.viewmodels.prediction import model_chip, ticket_card, ticket_tokens
from pokepod.entrypoints.web.viewmodels.status import BOOKKEEPING, comment_source, event_source, for_ticket as status_for_ticket
from pokepod.domain.delivery.roles import STAGE_ROLE
from pokepod.entrypoints.web import pipeline as stage_view
from pokepod.entrypoints.web.pipeline import role_words
from pokepod.entrypoints.web.text import headline, strip_ansi
from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.viewmodels.board import when
from pokepod.entrypoints.web.viewmodels.browser import browser_card
from pokepod.entrypoints.web.viewmodels.pipeline import PipelineCommands
from pokepod.entrypoints.web.viewmodels.pokerun import pokerun_card
from pokepod.entrypoints.web.viewmodels.run_output import RunOutputViewModel, secrets
from pokepod.entrypoints.web.viewmodels.status import running_on

SEND_BACK_STAGES = ("in_dev", "pr_open", "ready_for_qa")


def ticket_chips(t: dict, stage: str | None, pr_url: str, s, key: str, waits: bool = False) -> list[dict]:
    """The status chips of a ticket page, each naming its owner: Jira's status, Pokepod's stage, and the org's pull
    request. Each is {owner, text, state, title, href}."""
    import re
    jira = t["jira_status"] or "unknown"
    running = running_on(activity.snapshot(), key)
    chips = [{"owner": "jira", "text": jira, "state": stage_view.jira_state(jira), "title": f"Jira: {jira}", "href": ""},
             {"owner": stage_view.owner_of(stage), "text": stage_view.stage_short(stage), "title": stage_view.stage_chip(stage),
              "state": stage_view.stage_state(stage, running=running, flagged=bool(t.get("flag_list")) or waits), "href": ""}]
    if pr_url:
        number = re.search(r"/pull/(\d+)", pr_url)
        state = review.state(s.tickets.last_note(key, review.STATE))
        word = ("merged" if stage == "done" or state.get("state") == "MERGED" else "closed" if state.get("state") == "CLOSED"
                else review.status_line(state) or "open")
        pr = f"PR{' #' + number.group(1) if number else ''}"
        chips.append({"owner": "github", "text": f"{pr}: {word}", "state": stage_view.pr_state(word, state.get("decision")),
                      "title": f"GitHub {pr}: {word}", "href": pr_url})
    return chips


POKERUN_KINDS = (pokerun_rules.PLAN_NOTE, pokerun_rules.APPROVED_NOTE, pokerun_rules.RESULT_NOTE, integration.NOTE)


def pokerun_words(event: dict) -> str:
    """A PokeRun note in the history, in words: the note itself is the plan or result as data."""
    kind = event["kind"]
    if kind == pokerun_rules.PLAN_NOTE:
        return "Plan changed by you" if event["actor"] == "user" else "Plan written"
    if kind == pokerun_rules.APPROVED_NOTE:
        return "Plan approved"
    if kind == integration.NOTE:
        return f"Passed at {(event['detail'] or '')[3:11]}"
    return "Run passed" if '"ok": true' in (event["detail"] or "") else "Run failed"


def full_comment(event: dict, comments: list[dict]) -> str:
    """The whole text behind a comment event, found in the comment table by author and time (the event keeps only its
    first characters, and older ones fewer). Falls back to what the event kept."""
    kept = event.get("detail") or ""
    same = [c for c in comments if c["author"] == event["actor"] and c["created_at"] == event["at"] and c["body"]]
    return next((c["body"] for c in same if c["body"].startswith(kept)), kept)


def _keep_what_was_said_about_apps(container, card: dict, text: str) -> None:
    """An answer to a question about an app is kept for the next run: the app chosen for a package is remembered, and what
    was said about running an app becomes a note on it. Nothing here widens what any agent may do."""
    if card.get("action") == "choose_app" and text in (card.get("options") or []):
        container.remember_app_choice(card.get("package", ""), text)
    elif card.get("action") in ("set_app", "set_app_login") and card.get("app"):
        container.add_app_note(card["app"], text)


def _app_note(s, key: str) -> dict:
    """What the run recorded about which app it chose for this ticket and why, or {}."""
    try:
        raw = s.tickets.last_note(key, app_registry.NOTE)
        found = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def _hidden(text: str) -> str:
    return run_output.redact(text, secrets())  # as the output panel does: nothing on a page may carry a token


def _tail(path: str, limit: int = 3000) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8 * limit))  # hide before cutting, so a cut never leaves half a token showing
            return _hidden(strip_ansi(f.read().decode("utf-8", "replace")))[-limit:].strip()
    except OSError:
        return ""


def _replying(asked: list[dict], text: str) -> str:
    """The comment an agent reads: what was asked, then what the person said. A flag they set themselves asked nothing."""
    questions = [flag_card.question(f) for f in asked if f["actor"] != "user"]
    return "".join(f"Answering: {q}\n" for q in questions) + ("\n" if questions else "") + text


def needs_signature(flags, asked: list[dict]) -> str:
    """Changes when what the ticket asks changes, so an open page knows to redraw it."""
    said = f"{','.join(flags)}|{len(asked)}|{asked[-1]['reason'] if asked else ''}"
    return hashlib.sha1(said.encode()).hexdigest()[:12]


def current_needs(container, key: str) -> str | None:
    """The signature of what the ticket asks right now, for the live stream; None for a ticket that is not there."""
    with container.session() as s:
        ticket = s.tickets.get(key)
        return None if ticket is None else needs_signature(ticket.flags, s.tickets.open_questions(key))


def _card(events: list[dict], runs: list[dict]) -> dict | None:
    """The newest flag's card, with its label, who can fix it, and the link that reports a Pokepod problem."""
    reason = next((e["detail"] for e in events if e["kind"] == "flag"), "")  # `events` are newest first
    card = flag_card.for_flag([(e["kind"], e["detail"]) for e in events], reason)
    if card is None:
        return None
    run = Path(runs[0]["output_path"]).parent.name if runs and runs[0].get("output_path") else "none"
    report = ""
    if card["kind"] == "stuck" and card["who_fixes"] == "pokepod":
        report = "/report?" + urlencode({"what": f"An agent got stuck: {card['summary']}", "detail": f"Run: {run}"})
    return {**card, "label": flag_card.LABELS[card["kind"]], "fixer": flag_card.FIXERS.get(card["who_fixes"], ""),
            "report": report}


def _with_causes(container, card: dict | None) -> dict | None:
    """Who can fix this flag and what the person can press, decided by Pokepod from the cause and not from what the agent
    claimed. Recomputed on every page load, so a flag raised before a fix existed shows the new actions at once."""
    if not card:
        return card
    unset = container.apps_unset()
    found = flag_cause.causes(card, apps_unset=bool(unset))
    if not found:
        return {**card, "causes": [], "actions": []}
    ask = ""
    if flag_cause.PREREQS in found:  # what the app takes and is missing now, from this machine
        ask = app_prereqs.ask(next((c["checks"] for c in container.app_choices()["candidates"] if c.get("checks")), []))
    return {**card, "causes": found, "fixer": flag_card.FIXERS[flag_cause.fixer(found, card["who_fixes"])], "report": "",
            "prereq_ask": ask,
            "actions": flag_cause.actions(found, card, unset or container.app_candidates()),
            "options": flag_cause.options_left(found, card["options"])}


def _with_app_choices(container, key: str, card: dict | None) -> dict | None:
    """A flag that asks for the app command also lists the commands found in the repo, best first, and what happened to
    the ones already tried from this card."""
    if not card or card.get("action") != "set_app":
        return card
    failed = {a["command"]: a["message"] for a in container.app_attempts.get(key, [])}
    found = [{**c, "failed": failed.get(c["command"], "")} for c in container.app_choices()["candidates"]]
    typed = [{"command": c, "failed": m} for c, m in failed.items() if c not in {x["command"] for x in found}]
    todo = app_prereqs.ask(next((c["checks"] for c in found if c.get("checks") and not c["docs_broken"]), []))
    return {**card, "candidates": found + typed, "prereq_ask": todo}


SAVED = " Saved. I will check whether it worked."


def _remember(s, key: str, asked: list[dict], how: str, text: str = "") -> bool:
    """Keep what the person did about these flags, in fix memory, before the flags clear. It never fails what they were
    doing: with memory off, or on any trouble, nothing is saved and this says so."""
    try:
        ticket = s.tickets.get(key)
        runs = s.agent_runs.runs_for(key)  # newest first
        run_id = Path(runs[0].output_path).parent.name if runs else ""
        return bool(s.fix_memory().resolved(key=key, stage=str(ticket.stage), asked=asked, how=how, text=text, run_id=run_id))
    except Exception:
        return False


def _with_seen_before(container, card: dict | None) -> dict | None:
    """Earlier flags like this one and what fixed them, from fix memory on this machine, for the card to show."""
    if not card:
        return card
    try:
        with container.session() as s:
            seen = s.fix_memory().seen_before(summary=card["summary"], ask=card.get("ask", ""), evidence=card.get("detail", ""))
    except Exception:
        seen = []
    return {**card, "seen": seen}


def _with_resolution(container, key: str, card: dict | None, note: dict | None = None) -> dict | None:
    """When the flag is about something Pokepod can investigate (an app that will not start, an account, a command that is off),
    the card gets the same diagnosis and fix every failed step gets. A question an agent asks of the person gets none."""
    if not card:
        return card
    from pokepod.entrypoints.web.viewmodels import resolution
    try:
        failure = container.flag_failure(card)
        shown = resolution.cards(container, [failure], f"/sprints/ticket/{key}", note) if failure else []
    except Exception:
        shown = []
    return {**card, "resolution": shown[0] if shown else None}


def _report_link(summary: str, detail: str) -> str:
    """The Report a problem page with this problem filled in. The ticket's key is not in it, and the text was hidden
    of tokens already; the person reads and edits it there before anything goes to GitHub."""
    return "/report?" + urlencode({"what": summary, "detail": detail[-1500:]})


def flag_reason_of(events: list[dict], t: dict) -> str:
    return next((e["detail"] for e in events if e["kind"] == "flag"), "") if t["flag_list"] else ""


def run_problems(key: str, notices: list[dict], runs: list[dict], flag_reason: str) -> list[dict]:
    """What went wrong with this ticket that a person has not dealt with: open errors and warnings about it, and its
    latest run when that failed. What the flag already says is not said again. `runs` are newest first.
    Each is {summary, full, notice, failed_run}."""
    said = headline(role_words(flag_reason), 10_000).rstrip(".")
    found, sources = [], set()
    for n in notices:
        if n["ticket"] != key or n["kind"] not in ("error", "warning") or n["source"] == "needs you":  # the flag says it
            continue
        sources.add(n["source"])
        # an agent run's notice starts "KEY at stage (runs ...; can move to ...): ": the page already says where it is
        text = _hidden(strip_ansi(re.sub(rf"^{re.escape(key)} at \w+ \([^)]*\):\s*", "", n["message"]))).strip()
        summary = headline(role_words(text))
        if said and (summary.rstrip(".…") in said or said in summary):
            continue
        found.append({"summary": summary, "full": role_words(text), "notice": n["id"], "failed_run": False,
                      "report": _report_link(summary, role_words(text))})
    last = runs[0] if runs else None
    if last and (last["exit_code"] != 0 or last["timed_out"]) and f"{last['role']} run" not in sources:
        how = "ran past its time limit" if last["timed_out"] else f"failed (exit {last['exit_code']})"
        tail = _tail(last["output_path"].replace("output.jsonl", "stderr.log"))
        summary = f"The {stage_view.agent_name(last['role'])} run {how}."
        found.append({"summary": summary, "full": tail, "notice": None, "failed_run": True,
                      "report": _report_link(summary, tail)})
    return found


@dataclass
class TicketViewModel(ViewModel):
    template = "ticket.html"
    active = "agents"
    ticket: dict = field(default_factory=dict)
    comments: list = field(default_factory=list)
    events: list = field(default_factory=list)
    noise_count: int = 0
    paired_on: bool = False  # paired runs are allowed: the ticket page offers one
    flag_reason: str = ""
    also_asked: list = field(default_factory=list)
    needs_sig: str = ""
    card: dict | None = None  # what the flag asks; None for an old free-text flag
    outbox_items: list = field(default_factory=list)
    runs: list = field(default_factory=list)
    next_role: str | None = None
    notice: str = ""
    notice_transient: bool = False  # a "Started ..." banner: the status line takes over from it
    stages: list = field(default_factory=list)
    title: str = ""
    failures: list = field(default_factory=list)
    flow: list = field(default_factory=list)
    plan_view: dict | None = None  # the plan so far, shown whatever the stage; None once the ticket is past planning with none
    plan_missing: bool = False  # before dev, and neither product nor staff has said anything: "No plan yet"
    plan: dict | None = None  # the plan to approve, while the ticket is in plan review
    approved: dict | None = None  # the last approval of a plan: who, when
    prediction: dict | None = None  # the token prediction, and the model choice while the plan waits
    pokerun: dict | None = None  # the PokeRun plan and its result, from QA approved onwards
    browser: dict | None = None  # the last browser check: before and after, and the errors
    browser_off: bool = False  # the person turned browser checks off for this repo
    app_choice: dict = field(default_factory=dict)  # which app QA chose for this ticket and why, from the run's record
    status: dict = field(default_factory=dict)  # the one status line, and the Run button
    other: str | None = None
    chips: list = field(default_factory=list)  # [{text, world, href?}]: each says whose status it is
    mapping: dict = field(default_factory=dict)  # the Pokepod stage and the Jira status it sends
    history_filter: str = ""
    history_sources: list = field(default_factory=list)  # [(source, count)]
    history_note: str = ""  # what to say when there is nothing to list
    org_pr: bool = False  # a pull request exists on the org's repo
    output: RunOutputViewModel | None = None  # the panel with one run's timeline
    button: dict | None = None  # Dispatch, when the ticket is ready for it
    rerun: dict | None = None  # Re-run QA, in the stages where it makes sense
    reply: dict | None = None  # the one reply box on a flagged ticket: its choices, default and stage menu
    problems: list = field(default_factory=list)  # run_problems: shown at the top of the page
    planners: dict | None = None  # what intake decided: {product, staff, why, by}
    work: dict = field(default_factory=dict)  # the plan's steps, Dev's account, the QA plan and the review
    work_words: dict = field(default_factory=lambda: {"categories": worklog.CATEGORIES, "verdicts": worklog.VERDICTS,
                                                      "overall": worklog.OVERALL})
    can_replan: bool = False  # intake skipped a planner and nothing is built yet: the person may ask for both
    build: dict | None = None  # the last build an agent ran: {ok, command, head}
    perf_needed: bool = True
    can_set_perf: bool = False  # not yet at the performance review: the person may still turn it on or off
    model: str = ""  # "Dev · claude-...": shown beside the chips
    tokens: dict | None = None  # the Tokens section at the bottom of the page
    sprint: dict | None = None  # {id, name} of the sprint the ticket is in, for the trail back; None in the backlog
    repo: dict | None = None  # which repo the ticket is worked in and why, when several are linked

    @classmethod
    def load(cls, container, key: str, notice: str = "", history: str = "", run: str = "",
             with_output: bool = True) -> "TicketViewModel | None":
        settings = container.settings()
        with container.session() as s:
            detail = s.queries.ticket_detail(key)
            if detail is None:
                return None
            sprint = next(({"id": x["id"], "name": x["name"]} for x in s.queries.sprint_rows()
                           if any(r["key"] == key for r in x["tickets"])), None)
            runs = [dict(dataclasses.asdict(r), when=when(r.started_at, "%b %d %H:%M"))
                    for r in s.agent_runs.runs_for(key)]
            events = [dict(e, when=when(e["at"], "%b %d %H:%M"), source=event_source(e)) for e in reversed(detail["events"])]
            seen = browser_card(container.run_output(), key, detail["events"])
            started_by_loop = {e["detail"] for e in events if e["kind"] == "auto_start"}
            asked_again = {e["detail"] for e in events if e["kind"] == "rerun_run"}
            for r in runs:
                r["auto"] = Path(r["output_path"]).parent.name in started_by_loop
                r["rerun"] = Path(r["output_path"]).parent.name in asked_again
            for e in events:
                if e["kind"] == "auto_start":
                    who = (e["detail"] or "").rsplit("-", 1)[0]
                    e["detail"] = ("PokeRun" if e["detail"] == "pp-dev" else f"{stage_view.agent_name(who)} run") + " started automatically"
                elif e["kind"] in POKERUN_KINDS:
                    e["detail"] = pokerun_words(e)
                elif e["kind"] == browser_rules.NOTE:
                    checked = browser_report.read_note(e["detail"])
                    e["detail"] = checked["summary"] if checked else "Checked"
            for e in events:
                if e["kind"] == ticket_repo.CHOSEN:
                    e["detail"] = f"chose the repo {e['detail']}" if e["detail"] else "left the repo to be worked out"
            noise = [e for e in events if e["actor"] == "sync" or e["kind"] == ticket_repo.PINNED or (e["actor"] == "outbox" and e["kind"] == "stage")
                     or e["kind"] in BOOKKEEPING]
            events = [e for e in events if e not in noise]
            for e in events:
                if e["kind"] == "comment":
                    e["body"] = full_comment(e, detail["comments"])
            counts = {name: sum(1 for e in events if e["source"] == name) for name in ("Pokepod", "Jira", "GitHub")}
            shown = [e for e in events if not history or e["source"].lower() == history.lower()]
            for c in detail["comments"]:
                c["source"] = comment_source(c)
                c["limits"] = limitations(c["body"] or "")
            failures = [
                {"step": f"{stage_view.agent_name(r['role'])} on {stage_view.stage_name(r['stage'])}", "job": "agent run", "url": "",
                 "reasons": ["timed out" if r["timed_out"] else f"exit {r['exit_code']}"],
                 "output": r["output_path"], "stderr": r["output_path"].replace("output.jsonl", "stderr.log")}
                for r in runs if r["exit_code"] not in (0, None) or r["timed_out"]]
            t = detail["ticket"]
            t["flag_list"] = json.loads(t["flags"] or "[]")
            t["label_list"] = json.loads(t["labels"] or "[]")
            everything = s.plan_review().plan(key)
            plan = everything if t["stage"] == "plan_review" else None
            before_dev = t["stage"] in ("backlog", "in_refinement", "plan_review", "ready_for_dev")
            plan_view = everything if t["stage"] != "plan_review" and (everything["comments"] or before_dev) else None
            approved = s.plan_review().approval(key)
            prediction = ticket_card(s, settings, key, t["stage"])
            pr_url = s.tickets.last_note(key, "pr")
            gh = s.pull_requests.status(pr_url) if pr_url else {}
            stage = t["stage"]
            status = status_for_ticket(s, settings, key)
            tried = pokerun_card(s, settings, key, stage)
            started = notice.startswith("Started the ")
            if started and status["kind"] != "running":
                notice = ""  # the run is over: the status line says how it went
            expected = s.tickets.status_for(t["project_key"], stage) if stage else None
            fallback = ""
            if not shown:
                moved = next((e for e in noise + events if e["kind"] == "stage"), None)
                fallback = ("" if history else (
                    f"Set by sync: Jira's status {t['jira_status']!r} put it in {stage_view.STAGE_INFO.get(stage, (stage,))[0]}."
                    if not moved or moved["actor"] == "sync" else
                    f"Moved {(moved['from_value'] or '').replace('_', ' ')} to {(moved['to_value'] or '').replace('_', ' ')} by {moved['actor']}."))
                if history:
                    fallback = f"No {history} events."
            card = _with_causes(container, _card(noise + events, runs)) if t["flag_list"] else None
            return cls(
                output=RunOutputViewModel.load(container, key, run) if with_output else None,
                repo=container.ticket_repo_view(key),
                ticket=t, comments=detail["comments"], events=shown, noise_count=len(noise), paired_on=container.config().agents.paired_runs is True,
                flag_reason=next((e["detail"] for e in events if e["kind"] == "flag"), "") if t["flag_list"] else "",
                card=_with_resolution(container, key, _with_seen_before(container, _with_app_choices(container, key, card))) if t["flag_list"] else None,
                also_asked=[flag_card.question(f) for f in s.tickets.open_questions(key)[:-1] if f["actor"] != "user"],
                needs_sig=needs_signature(t["flag_list"], s.tickets.open_questions(key)),
                sprint=sprint, button=dispatch_button(status.get("proposal")), rerun=(rerun := rerun_control(container, key)),
                reply=reply_box(key, stage, flagged=bool(t["flag_list"]), rerun=rerun if t["flag_list"] else None,
                                seen=flag_reason_of(events, t),
                                card=card,
                                asked_by=next((f["actor"] for f in reversed(s.tickets.open_questions(key))), "")),
                work=worklog.latest(s.tickets.history(key)),
                planners=(planned := intake.route(s.tickets.history(key))),
                can_replan=bool(planned and not (planned["product"] and planned["staff"])
                                and stage in ("backlog", "in_refinement", "plan_review")),
                build=last_build(s.tickets.history(key)),
                perf_needed=perf_review_needed(s.tickets.history(key)),
                can_set_perf=stage in ("backlog", "in_refinement", "plan_review", "ready_for_dev", "in_dev", "pr_open", "pr_in_review"),
                model=model_chip(s, settings, key, None if t["flag_list"] else STAGE_ROLE.get(stage or ""),
                                 running_on(activity.snapshot(), key) and status.get("role")),
                tokens=ticket_tokens(s, key),
                problems=run_problems(key, container.notices().open_notices(), runs,
                                      next((e["detail"] for e in events if e["kind"] == "flag"), "") if t["flag_list"] else ""),
                outbox_items=s.outbox.for_ticket(key), runs=runs,
                next_role=None if t["flag_list"] else STAGE_ROLE.get(stage or ""), notice=notice,
                notice_transient=started and bool(notice), stages=stage_view.progress(stage), title=key, failures=failures,
                plan=plan, approved=approved, prediction=prediction, status=status, other=None, plan_view=plan_view,
                plan_missing=before_dev and not everything["comments"],
                chips=ticket_chips(t, stage, pr_url, s, key, waits=bool(tried and tried["waits"])), org_pr=bool(pr_url),
                pokerun=tried, browser=seen, browser_off=container.browser_checks_off(), app_choice=_app_note(s, key),
                mapping={"stage": stage_view.STAGE_INFO.get(stage, (stage or "unmapped",))[0], "expected": expected,
                         "jira": t["jira_status"], "differs": bool(expected and expected != t["jira_status"])},
                history_filter=history.lower(), history_sources=[(n, c) for n, c in counts.items()], history_note=fallback,
                flow=stage_view.flow_states(
                    stage,
                    last_run_failed=bool(runs and (runs[0]["exit_code"] != 0 or runs[0]["timed_out"])),
                    pr_checks=gh.get("checks", "none"),
                    pr_closed=gh.get("ok") and gh.get("state") == "CLOSED", flagged=bool(t["flag_list"])))

    # --- what a person can do ----------------------------------------------------------------

    @staticmethod
    def send_back(container, key: str, to: str, reason: str) -> None:
        """Send a ticket back to an earlier stage with a reason, and clear its flags so the pipeline restarts from
        there. Returns what to tell the person."""
        text = reason.strip()
        if to not in SEND_BACK_STAGES:
            return "Not sent back: choose a stage."
        if not text:
            return "Not sent back: say what is wrong first."
        try:
            with container.session() as s:
                if s.tickets.get(key) is None:
                    return f"There is no ticket {key}."
                asked = s.tickets.open_questions(key)
                s.tickets.move_stage(key, to, "user", f"sent back: {text[:120]}")  # refused: nothing else changes
                _remember(s, key, asked, "sent_back", text)
                s.tickets.add_comment(key, "user", _replying(asked, f"Sent back to {to}: {text}"), origin="user")
                for flag in list(s.tickets.get(key).flags):
                    s.tickets.clear_flag(key, flag, "user")
        except BoardError as e:
            return f"Not sent back: {e}"
        return "Sent back. The agent reads your reason on its next run."

    @staticmethod
    def approve_plan(container, key: str, note: str, confirm: str, dev_model: str = "") -> str:
        """Send the agreed plan to dev, with an optional note the dev agent reads. Returns what to tell the person."""
        try:
            with container.session() as s:
                s.plan_review().approve(key, confirm=confirm == "yes", note=note)
                s.predictions(container.settings()).choose(key, dev_model)
            return "Plan approved. Dev starts on the next pass."
        except (BoardError, PredictionError) as e:
            return str(e)

    @staticmethod
    def request_plan_changes(container, key: str, text: str) -> str:
        try:
            with container.session() as s:
                s.plan_review().request_changes(key, text)
            return "Sent back to refinement. Product and staff read your note on their next run."
        except BoardError as e:
            return str(e)

    @staticmethod
    def approve_pokerun(container, key: str, seen: str, confirm: str) -> str:
        """Record the approval of the plan the person read, and start the run."""
        settings = container.settings()
        try:
            with container.session() as s:
                s.integration(settings).approve(key, settings.test_cmd, seen=seen, confirm=confirm == "yes")
        except (BoardError, RuntimeError) as e:
            return str(e)
        started = PipelineCommands(container).pokerun(key)
        return started if started.startswith("Started") else f"PokeRun plan approved. {started}"

    @staticmethod
    def edit_pokerun(container, key: str, commands: str, left_out: list, timeout: str, browser: str | None = None) -> str:
        settings = container.settings()
        try:
            with container.session() as s:
                s.integration(settings).edit(key, settings.test_cmd, text=commands, left_out=left_out, timeout=timeout,
                                             browser=browser)
        except (BoardError, RuntimeError) as e:
            return str(e)
        return "PokeRun plan saved. It runs once you approve it."

    @staticmethod
    def send_back_pokerun(container, key: str, reason: str) -> str:
        settings = container.settings()
        try:
            with container.session() as s:
                s.integration(settings).send_back(key, reason)
        except (BoardError, RuntimeError) as e:
            return str(e)
        return "Sent back to QA. QA reads your reason on its next run."

    @staticmethod
    def answer(container, key: str, answer: str, seen: str = "") -> str:
        """The human's answer to a flagged question: it becomes a comment the next run reads, with the question it
        answers, and the flags clear, so the pipeline can continue. `seen` is the question on the page it was written
        on: a newer one is not cleared unread. Returns what to tell the person."""
        text = answer.strip()
        if not text:
            return "Nothing sent: the answer was empty."
        with container.session() as s:
            ticket = s.tickets.get(key)
            if ticket is None:
                return f"There is no ticket {key}."
            asked = s.tickets.open_questions(key)
            if not ticket.flags:
                s.tickets.add_comment(key, "user", text, origin="user")
                return "This ticket was no longer flagged. Your answer is saved as a comment."
            said = " ".join(seen.split())
            if said and asked and " ".join(asked[-1]["reason"].split()) != said:
                s.tickets.add_comment(key, "user", f"Answering: {said}\n\n{text}", origin="user")
                return "A new question arrived while you were writing. Your answer is saved; read the new one."
            s.tickets.add_comment(key, "user", _replying(asked, text), origin="user")
            saved = _remember(s, key, asked, "answered", text)
            own = {f["flag"] for f in asked if f["actor"] == "user"} - {f["flag"] for f in asked if f["actor"] != "user"}
            for flag in [f for f in ticket.flags if f not in own] or list(ticket.flags):
                s.tickets.clear_flag(key, flag, "user")
            left = s.tickets.get(key).flags
            card = (asked[-1].get("card") or {}) if asked else {}
        _keep_what_was_said_about_apps(container, card, text)
        said = f"Answer sent. Your own {', '.join(left)} flag is still on." if left else "Answer sent. The agent reads it on its next run."
        return said + (SAVED if saved else "")

    @staticmethod
    def set_app(container, key: str, command: str, skip: bool = False) -> str:
        """The person's answer to "set the app command": try the command the way agents will and save it only if the app
        answers, or turn browser checks off for the repo. Either clears the flag; a failure keeps it, with the output."""
        if skip:
            container.skip_browser_checks()
            done = "Browser checks are off for this repo."
        else:
            command = command.strip()
            if not command:
                return "Nothing tried: there was no command."
            result = container.prove_app(command)
            if not result["ok"]:
                kept = [a for a in container.app_attempts.get(key, []) if a["command"] != command]
                container.app_attempts[key] = [*kept, {"command": command, "message": result["message"]}]
                return "That command did not start the app. Its output is on the card; try another."
            container.save_app(command)
            container.app_attempts.pop(key, None)
            done = f"Saved: agents start the app with `{command}`."
        saved = False
        with container.session() as s:
            ticket = s.tickets.get(key)
            if ticket is not None:
                s.tickets.add_comment(key, "user", f"{done} Run this again.", origin="user")
                asked = s.tickets.open_questions(key)
                saved = _remember(s, key, asked, "answered", done)
                own = {f["flag"] for f in asked if f["actor"] == "user"} - {f["flag"] for f in asked if f["actor"] != "user"}
                for flag in [f for f in ticket.flags if f not in own] or list(ticket.flags):
                    s.tickets.clear_flag(key, flag, "user")
        return done + " The flag is cleared." + (SAVED if saved else "")

    @staticmethod
    def set_performance_review(container, key: str, needed: bool) -> str:
        try:
            with container.session() as s:
                s.tickets.record_note(key, "user", PERF_NOTE, "yes" if needed else "no")
        except BoardError as e:
            return str(e)
        return "This ticket gets a performance review." if needed else "This ticket skips the performance review."

    @staticmethod
    def plan_with_both(container, key: str) -> str:
        """The person overrules intake: Product and Staff both plan the ticket."""
        try:
            with container.session() as s:
                ticket = s.tickets.get(key)
                if ticket is None or str(ticket.stage) not in ("backlog", "in_refinement", "plan_review"):
                    return "Too late: this ticket is already past planning."
                s.tickets.record_note(key, "user", intake.NOTE, intake.encode(True, True, "you asked for both", "user"))
                if str(ticket.stage) != "in_refinement":
                    s.tickets.move_stage(key, "in_refinement", "user", "planning with product and staff")
        except BoardError as e:
            return str(e)
        return "Product and Staff will both plan this ticket."

    @staticmethod
    def confirm_merged(container, key: str) -> str:
        """The person agrees the merge made elsewhere finishes the ticket. Only where the open flag offers that."""
        with container.session() as s:
            events = [(e.kind, e.detail) for e in reversed(s.tickets.history(key))]
            reason = next((d for k, d in events if k == "flag"), "")
            card = flag_card.for_flag(events, reason)
            ticket = s.tickets.get(key)
            if not ticket or not ticket.flags or not card or card["action"] != "move_done":
                return "Nothing to move: this ticket has no such flag."
            _remember(s, key, s.tickets.open_questions(key), "chose", "Confirmed it was merged outside Pokepod; moved to Done")
            for flag in list(ticket.flags):
                s.tickets.clear_flag(key, flag, "user")
            s.tickets.move_stage(key, "done", "harness", "you confirmed it was merged outside Pokepod")
        return "Moved to Done."

    @staticmethod
    def clear_flags(container, key: str) -> None:
        with container.session() as s:
            ticket = s.tickets.get(key)
            if ticket:
                _remember(s, key, s.tickets.open_questions(key), "cleared")
            for flag in list(ticket.flags if ticket else ()):
                s.tickets.clear_flag(key, flag, "user")

    @staticmethod
    def clear_flag(container, key: str, flag: str) -> None:
        try:
            with container.session() as s:
                _remember(s, key, [f for f in s.tickets.open_questions(key) if f["flag"] == flag], "cleared")
                s.tickets.clear_flag(key, flag, "user")
        except BoardError:
            pass


@dataclass
class TicketFlowViewModel(ViewModel):
    """The flow strip of a ticket page, re-rendered by the live stream when a step changes."""
    template = "_ticket_flow.html"
    flow: list = field(default_factory=list)

    @classmethod
    def load(cls, container, key: str) -> "TicketFlowViewModel | None":
        vm = TicketViewModel.load(container, key, with_output=False)  # asked for every second: the files stay closed
        return None if vm is None else cls(flow=vm.flow)
