"""What a ticket is doing right now, in one line, from state Pokepod already has.

The ticket page's status line, its Run button and the Sprints page's "Now" column all read this, so they never disagree.
Nothing here reads a database: the caller gathers the facts.
"""

from __future__ import annotations

import time

from pokepod.domain.delivery.review import ended

# The words for who a ticket is waiting on. "you" is a person, "org" is the organization's reviewers.
KINDS = ("running", "agent", "you", "org", "idle", "done")


def started_text(epoch: float | int | None) -> str:
    return time.strftime("%H:%M", time.localtime(epoch)) if epoch else ""


def role_of_running(label: str | None, key: str) -> str | None:
    """The role of the agent run now going on this ticket, from the activity label "<KEY> <role>"; None for any other job."""
    if label and label.startswith(key + " "):
        parts = label.split()
        return parts[1] if len(parts) > 1 else None
    return None


def status_line(*, key: str, stage: str | None, flags: list, flag_reason: str = "", next_role: str | None,
                idle: dict | None, running: str | None, started_at: float | None, other_running: str | None = None,
                paused: bool = False, access: bool = True, pr_url: str = "", review: str = "", pr_ended: str | None = None) -> dict:
    """{kind, text, role, run: {label, enabled, why_not} | None}. One line, whatever the ticket is waiting for.

    `run` is the Run button: labelled with the role that would run, and disabled with the reason whenever a run would not
    start (one is going now, work is paused, the ticket waits for a person, agents are off, or nothing is waiting)."""
    role = next_role
    label = f"Run {role} agent" if role else "Run"

    def out(kind: str, text: str, enabled: bool = False, why_not: str = "", shown: bool = True) -> dict:
        return {"kind": kind, "text": text, "role": role if kind in ("agent", "running") else None,
                "run": {"label": label, "enabled": enabled, "why_not": why_not} if shown else None}

    now = role_of_running(running, key)
    if running and running.startswith(key + " "):
        who = f"{now} agent" if now else "an action"
        since = started_text(started_at)
        return {"kind": "running", "text": f"Running now: {who}{', started ' + since if since else ''}", "role": now,
                "run": {"label": label, "enabled": False, "why_not": f"a {now or 'run'} is already running on this ticket"}}
    if stage == "done":
        return out("done", "Done: the org merged the pull request.", shown=False)
    if pr_ended == "closed":
        return out("you", "Waiting for you: the pull request was closed without merging, so work stopped. Reopen it to carry on.",
                   why_not="the pull request was closed", shown=False)
    if flags:
        why = (flag_reason or ", ".join(flags)).strip()
        return out("you", f"Waiting for you: {why}", why_not="the ticket waits for a person (clear the flag first)")
    if stage == "plan_review":
        return out("you", "Waiting for you: approve the plan.", why_not="the plan waits for you to approve it", shown=False)
    if stage == "ready_to_dispatch" and not role:
        return out("you", "Waiting for you: dispatch the pull request." if not pr_url else "Waiting for you: update the pull request.",
                   why_not="the ticket waits for you to dispatch it")
    if paused:
        return out("idle", "Nothing is running: work is paused. It resumes when you press Resume work.", why_not="work is paused")
    if other_running and role:
        return out("agent", f"Waiting for the {role} agent: another action is running first ({other_running}).", why_not=f"another action is running: {other_running}")
    if role and not access:
        return out("agent", f"Waiting for the {role} agent, but agents are off: turn on Claude Code access in Settings.",
                   why_not="Claude Code access is off")
    if role and not idle:
        verb = "to answer the reviewers" if stage == "dispatched" else "to write the pull request" if stage == "ready_to_dispatch" else "(next pass)"
        return out("agent", f"Waiting for the {role} agent {verb}", enabled=True)
    if stage == "dispatched" or (pr_url and stage not in ("backlog", "in_refinement")):
        tail = f" {review}." if review else ""
        return out("org", f"Waiting for the org (pull request open).{tail}", why_not="nothing for an agent to do while the org reviews")
    if idle:
        said = idle["why"] if idle["why"].startswith("Waiting for") else f"Nothing to do: {idle['why']}"
        return out("idle", said, enabled=bool(idle.get("can_run")),
                   why_not="" if idle.get("can_run") else idle["why"])
    return out("idle", "Nothing to do: no agent works on this stage.", why_not="no agent works on this stage")


def for_ticket(s, settings, key: str) -> dict:
    """The status line of one ticket, from a board session: its stage, flags, what is running now, who works next."""
    from pokepod.entrypoints.web import activity
    from pokepod.entrypoints.web.viewmodels.pipeline import review_text
    from pokepod.domain.delivery import review
    row = s.queries.pipeline_row(key)
    pipeline = s.pipeline(settings)
    snap = activity.snapshot(settings.limits.total)
    labels = [j["label"] for j in snap["jobs"]]
    running = next((j for j in snap["jobs"] if j["label"].startswith(key + " ")), None)
    mine = running["label"] if running else None
    others = [j["label"] for j in snap["jobs"] if j["label"] != mine]
    return status_line(
        key=key, stage=row["stage"] if row else None, flags=list(row["flags"]) if row else [],
        flag_reason=s.tickets.last_note(key, "flag") or "", next_role=pipeline.next_role(key), idle=pipeline.idle_reason(key),
        running=mine, started_at=running["started_at"] if running else snap["started_at"],
        other_running=(others[0] if others and snap["full"] and not mine else None),
        paused=s.pause.is_paused(), access=settings.claude_code_access, pr_url=s.tickets.last_note(key, "pr") or "",
        review=review_text(s.tickets, key), pr_ended=s.tickets.last_note(key, review.ENDED))


# Where an event or comment came from: this machine's pipeline, Jira, or the org's GitHub pull request.
JIRA_ACTORS = ("sync", "outbox", "jira-agent")
GITHUB_KINDS = ("pr", "pushed", "refreshed", "retargeted", "pr_ended", "review_ready", "pr_draft", "stack")
BOOKKEEPING = ("review_items", "review_state", "review_handled", "review_replies")  # the PR agent's notes: not for people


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


def now_cell(*, stage: str | None, flags: list, running_role: str | None, next_role: str | None = None, access: bool = True) -> str:
    """The Sprints page's "Now" column for one ticket: the role running, "next: <role>", "you", or "org"."""
    if running_role:
        return f"{running_role} running"
    if stage == "done":
        return ""
    if flags or stage in ("plan_review", "ready_to_dispatch"):
        return "you"
    if stage == "dispatched":
        return "org"
    if next_role:
        return f"next: {next_role}" if access else f"next: {next_role} (agents off)"
    return ""
