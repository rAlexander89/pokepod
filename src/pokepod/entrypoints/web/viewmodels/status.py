"""What a ticket is doing right now, in one line, from state Pokepod already has.

The ticket page's status line, its Run button and the Sprints page's "Now" column all read this, so they never disagree.
Nothing here reads a database: the caller gathers the facts.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from pokepod.domain.delivery.plan_gate import PLAN_FIRST
from pokepod.domain.shared.automation import BY_ID, OUTSIDE
from pokepod.domain.shared.ticket_key import TicketKey
from pokepod.entrypoints.web.pipeline import agent_name, role_name, role_words

# The words for who a ticket is waiting on. "you" is a person, "org" is the organization's reviewers.
KINDS = ("running", "agent", "you", "org", "idle", "done")


def said_why(why: str, role=None) -> str:
    """A reason the rules wrote, with role ids said as names."""
    if role:
        why = why.replace(f"The {role} agent", f"The {agent_name(role)}")
    return role_words(why)


def started_text(epoch: float | int | None) -> str:
    return time.strftime("%H:%M", time.localtime(epoch)) if epoch else ""


def since_text(epoch: float | int | None, now: float) -> str:
    """"started 14:35 (2m ago)", or "" when the start is not known. Whole minutes, so a live page is not redrawn each second."""
    if not epoch:
        return ""
    minutes = max(0, int(now - epoch)) // 60
    ago = "just now" if not minutes else f"{minutes}m ago" if minutes < 60 else f"{minutes // 60}h {minutes % 60}m ago"
    return f"started {started_text(epoch)} ({ago})"


def duration_text(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60} min"


def role_of_running(label: str | None, key: str) -> str | None:
    """The role of the agent run now going on this ticket, from the activity label "<KEY> <role>"; None for any other job."""
    if label and label.startswith(key + " "):
        parts = label.split()
        return parts[1] if len(parts) > 1 else None
    return None


def agent_runs_now(jobs: list[dict]) -> list[dict]:
    """The agent runs among the jobs in flight: [{key, role, started_at}]."""
    out = []
    for j in jobs:
        key, role = j.get("ticket"), j.get("role")
        if not key:
            first = j["label"].split()
            key = first[0] if len(first) == 2 and TicketKey.is_valid(first[0]) else ""
            role = role_of_running(j["label"], key) if key else ""
        if key:
            out.append({"key": key, "role": str(role or ""), "started_at": j.get("started_at")})
    return out


def next_step(role: str | None, *, stage: str | None, flagged: bool = False, paused: bool = False,
              plan_approval: bool = True, pokerun_approval: bool = False) -> str:
    """What happens after the run now going, in plain words."""
    if flagged and role != "triage":
        return "Next: you answer the flag"
    if paused:
        return "Next: nothing new starts until you resume work"
    if role == "staff":
        who = "you approve the plan" if plan_approval else role_name("dev")
        return f"Next: {who}, once product and staff agree"
    if role == "pr_agent":
        return "Next: the org reviews" if stage == "dispatched" else "Next: you dispatch the pull request"
    if role == "qa":
        return f"Next: {'you approve the PokeRun plan' if pokerun_approval else 'PokeRun'}, when this finishes"
    follows = {"product": "staff", "dev": "pr_review", "pr_review": "perf_review", "perf_review": "qa"}.get(role or "")
    after = (role_name(follows) if follows else
             {"triage": "whatever triage decides"}.get(role or "", "the ticket's next step"))
    return f"Next: {after}, when this finishes"


def last_result(runs: list) -> dict | None:
    """How the newest run (`runs` is newest first) ended: {ok, text, href}. The record's time is when the run ended; the
    run's folder is named "<role>-<start time>"."""
    if not runs:
        return None
    run = runs[0]
    who = agent_name(run.role)
    if not run.failed:
        start = Path(run.output_path).parent.name.rsplit("-", 1)[-1]
        took = f" (took {duration_text(run.started_at - int(start))})" if start.isdigit() and run.started_at >= int(start) else ""
        return {"ok": True, "text": f"Done: {who}, ok{took}", "href": "#live-output"}
    how = " (timed out)" if run.timed_out else f" (exit {run.exit_code})" if run.exit_code is not None else ""
    return {"ok": False, "text": f"Failed: {who}{how}", "href": "#live-output"}


def _blocked_by(why: str) -> str:
    """An idle reason that stops a run, said as the reason and what to do about it."""
    if why == PLAN_FIRST:
        return "there is no approved plan yet. Run planning first."
    if why.startswith("Not in an active sprint"):
        return "the ticket is not in an active sprint. Move it into the sprint first."
    waiting = re.match(r"Waiting for (.+) to be finished first\.", why)
    if waiting:
        return f"{waiting[1]} is not finished. It can run once that is."
    return said_why(why)


def running_on(snapshot: dict, key: str) -> bool:
    """Whether any job in flight is on this ticket: the activity snapshot lists one job, or several in `jobs`."""
    labels = [j["label"] for j in snapshot.get("jobs") or []] or [snapshot.get("running")]
    return any(str(label or "").startswith(key + " ") for label in labels)


def status_line(*, key: str, stage: str | None, flags: list, flag_reason: str = "", next_role: str | None,
                idle: dict | None, running: str | None, started_at: float | None, other_running: str | None = None,
                paused: bool = False, access: bool = True, pr_url: str = "", review: str = "", pr_ended: str | None = None,
                result: dict | None = None, plan_approval: bool = True, now: float | None = None,
                autopilot: bool = False, held: str = "", pokerun_approval: bool = False) -> dict:
    """{kind, text, role, next, result, run: {label, enabled, why_not, href, link} | None}. One line, whatever the ticket
    is waiting for.

    `run` is the Run button, labelled with the role that would run. It is None while a run is going and when there is
    nothing to run. When something stops a run it is disabled, and `why_not` says what and how to fix it.

    `autopilot` says the loop is on; `held` is why it is not starting this ticket's next run yet (a limit). `idle` with a
    `wait` is a step the loop leaves to a person ("manual"), or a ticket it does not own ("outside", with `adopt`)."""
    role = next_role
    label = f"Run {agent_name(role)}" if role else "Run"
    waiting = f"Waiting for the {agent_name(role)}"
    now = time.time() if now is None else now

    mine = bool(running and running.startswith(key + " "))
    if mine:
        who = role_of_running(running, key)
        since = since_text(started_at, now)
        return {"kind": "running", "role": who, "run": None, "result": None, "autopilot": autopilot, "adopt": False,
                "text": f"Running now: {agent_name(who) if who else 'an action'}{', ' + since if since else ''}",
                "next": next_step(who, stage=stage, flagged=bool(flags), paused=paused, plan_approval=plan_approval,
                                  pokerun_approval=pokerun_approval)}

    def out(kind: str, text: str, enabled: bool = False, why_not: str = "", href: str = "", link: str = "") -> dict:
        shown = bool(enabled or why_not)
        return {"kind": kind, "text": text, "role": role if kind == "agent" else None, "next": "",
                "autopilot": autopilot and stage != "done", "adopt": False,
                "result": None if stage == "done" else result,
                "run": {"label": label, "enabled": enabled, "why_not": why_not, "href": href, "link": link} if shown else None}

    if stage == "done":
        return out("done", "Done: the org merged the pull request.")
    if pr_ended == "closed":
        return out("you", "Waiting for you: the pull request was closed without merging, so work stopped. Reopen it to carry on.")
    if flags:  # the Needs you panel says what happened and holds every action: no second copy, no disabled button here
        return {**out("you", "Waiting for you: this ticket is flagged."), "answer": True}
    if stage == "plan_review":
        return out("you", "Waiting for you: approve the plan.")
    if (idle or {}).get("wait") == "approval":
        return out("you", idle["why"])
    if stage == "ready_to_dispatch" and not role:
        line = out("you", "Waiting for you: dispatch the pull request." if not pr_url else "Waiting for you: update the pull request.")
        return {**line, "dispatch": "Update PR" if pr_url else "Dispatch PR"}
    if paused:
        return out("idle", "Nothing is running: work is paused.",
                   why_not="work is paused. Press Resume work on the Board." if role else "", href="/agents", link="Open the Board")
    if role and not access:
        return out("agent", f"{waiting}, but agents are off.",
                   why_not="Claude Code access is off. Turn it on in Settings.", href="/settings#claude-code-access",
                   link="Open Settings")
    wait = (idle or {}).get("wait")
    if wait:
        step = idle.get("step")
        label = {"research": "Start research", "replanning": "Start re-planning", "pp_dev": "Run PokeRun"}.get(step, label)
        line = out("you" if wait == "manual" else "idle", idle["why"], enabled=not other_running,
                   why_not=f"{role_words(other_running)} is running. It can start when that finishes." if other_running else "")
        if step == "pp_dev":
            line["run"]["action"] = f"/agents/pokerun/{key}"
        line["adopt"] = wait == "outside"
        return line
    if other_running and role:
        key_of = other_running.split()[0]
        busy = role_of_running(other_running, key_of) if TicketKey.is_valid(key_of) else None
        what = f"the {agent_name(busy)} on {key_of}" if busy else role_words(other_running)
        return out("agent", f"{waiting}: {what} is running first.", why_not=f"{what} is running. It can start when that finishes.")
    if role and not idle and held:
        return out("agent", f"{waiting}: {role_words(held)}", enabled=True)
    if role and not idle:
        verb = "to answer the reviewers" if stage == "dispatched" else "to write the pull request" if stage == "ready_to_dispatch" else "(starts automatically)" if autopilot else "(next pass)"
        return out("agent", f"{waiting} {verb}", enabled=True)
    if stage == "dispatched" or (pr_url and stage not in ("backlog", "in_refinement")):
        tail = f" {review}." if review else ""
        return out("org", f"Waiting for the org (pull request open).{tail}")
    if idle:
        why = said_why(idle["why"], role)
        said = why if why.startswith("Waiting for") else f"Nothing to do: {why}"
        can = bool(idle.get("can_run"))
        return out("idle", said, enabled=can, why_not="" if can or not role else _blocked_by(idle["why"]))
    return out("idle", "Nothing to do: no agent works on this stage.")


def for_ticket(s, settings, key: str) -> dict:
    """The status line, and for a ticket ready to dispatch, what dispatching would send."""
    from pokepod.entrypoints.web.viewmodels.proposed_pr import confirm_words, proposal_card
    line = _for_ticket(s, settings, key)
    if proposal := proposal_card(s, settings, key):
        line["proposal"], line["confirm"] = proposal, confirm_words(proposal)
    return line


def _for_ticket(s, settings, key: str) -> dict:
    """The status line of one ticket, from a board session: its stage, flags, what is running now, who works next."""
    from pokepod.entrypoints.web import activity
    from pokepod.entrypoints.web.viewmodels.pipeline import pokerun_review, review_text
    from pokepod.domain.delivery import review
    row = s.queries.pipeline_row(key)
    pipeline = s.pipeline(settings)
    snap = activity.snapshot(settings.limits.total)
    running = next((j for j in snap["jobs"] if j["label"].startswith(key + " ")), None)
    mine = running["label"] if running else None
    others = [j["label"] for j in snap["jobs"] if j["label"] != mine]
    automation = settings.automation
    tried = next((j for j in snap["jobs"] if j["label"] == f"PokeRun for {key}"), None)
    if tried:
        since = since_text(tried.get("started_at"), time.time())
        return {"kind": "running", "role": None, "run": None, "result": None, "autopilot": automation.on, "adopt": False,
                "text": f"Running now: PokeRun{', ' + since if since else ''}",
                "next": "Next: you dispatch the pull request, if it passes"}
    idle = pipeline.idle_reason(key)
    held = ""
    if row and not row["flags"]:
        if row["stage"] == "qa_approved":  # the PokeRun is a step with no agent: say what it waits for
            review_state = pokerun_review(s, settings, key, row["stage"], row["flags"])
            if review_state:
                idle = {"why": "Waiting for you: approve the PokeRun plan." if review_state == "needed" else
                        "Waiting for you: the PokeRun plan changed since you approved it. Approve it again.",
                        "wait": "approval"}
            elif automation.on and not pipeline.owned(key, row["stage"]):
                idle = {"why": f"{OUTSIDE}.", "wait": "outside", "can_run": True}
            elif not automation.runs("pp_dev"):
                idle = {"why": f"{BY_ID['pp_dev'].waiting}.", "wait": "manual", "step": "pp_dev", "can_run": True}
            else:
                idle = {"why": "Waiting for the PokeRun (starts automatically).", "can_run": False}
        elif automation.on and idle is None and not mine:
            planned = pipeline.plan_pass(settings.limits, [(r["role"], r["key"]) for r in agent_runs_now(snap["jobs"])], automation)
            held = next((a.skipped for a in planned if a.key == key and a.skipped), "")
    return status_line(
        autopilot=automation.on, held=held,
        key=key, stage=row["stage"] if row else None, flags=list(row["flags"]) if row else [],
        flag_reason=s.tickets.last_note(key, "flag") or "", next_role=pipeline.next_role(key), idle=idle,
        running=mine, started_at=running["started_at"] if running else None,
        other_running=(others[0] if others and snap["full"] and not mine else None),
        paused=s.pause.is_paused(), access=settings.claude_code_access, pr_url=s.tickets.last_note(key, "pr") or "",
        review=review_text(s.tickets, key), pr_ended=s.tickets.last_note(key, review.ENDED),
        result=last_result(s.agent_runs.runs_for(key)), plan_approval=settings.plan_approval,
        pokerun_approval=settings.pokerun_approval)


# Where an event or comment came from: this machine's pipeline, Jira, or the org's GitHub pull request.
JIRA_ACTORS = ("sync", "outbox", "jira-agent")
GITHUB_KINDS = ("pr", "pushed", "refreshed", "retargeted", "pr_ended", "review_ready", "pr_draft", "stack")
BOOKKEEPING = ("review_items", "review_state", "review_handled", "review_replies", "rerun_request", "rerun_run", "flag_card",
               "plan_steps", "work_log", "qa_plan", "qa_results", "work_review", "dev_no_record")  # not for people


def event_source(event: dict) -> str:
    if event.get("actor") in JIRA_ACTORS:
        return "Jira"
    if event.get("kind") in GITHUB_KINDS:
        return "GitHub"
    return "Pokepod"


def comment_source(comment: dict) -> str:
    if comment.get("origin") == "jira":
        return "Jira"
    if comment.get("origin") == "github" or comment.get("author") == "pr_agent":
        return "GitHub"
    return "Pokepod"


def now_cell(*, stage: str | None, flags: list, running_role: str | None, next_role: str | None = None, access: bool = True,
             pokerun: str = "") -> dict | None:
    """The Sprints page's "Now" marker for one ticket, as a chip {text, state, title}: the role running, the role next,
    what waits for you, or the org. None when there is nothing to do."""
    def chip(text: str, state: str = "neutral", title: str = "") -> dict:
        return {"text": text, "state": state, "title": title or text}

    if running_role:
        return chip(f"Running · {role_name(running_role)}", "active")
    if stage == "done":
        return None
    if flags:
        return chip("You · clear flag", "warn", f"You · clear flag ({', '.join(flags)})")
    if stage == "plan_review":
        return chip("You · approve plan", "warn")
    if pokerun:
        return chip("You · approve PokeRun", "warn")
    if stage == "ready_to_dispatch":
        return chip("You · dispatch PR", "warn")
    if stage == "dispatched":
        return chip("Org · review")
    if next_role:
        text = f"Next · {role_name(next_role)}"
        return chip(text) if access else chip(text, "warn", f"{text} (agents are off: Claude Code access is not enabled)")
    return None
