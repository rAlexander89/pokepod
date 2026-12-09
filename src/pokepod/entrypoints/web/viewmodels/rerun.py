"""Re-run QA with a note: who may be asked again, and starting it."""

from __future__ import annotations

from pokepod.domain.delivery import rerun
from pokepod.domain.execution import command_policy
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.viewmodels.reply import reply_box

STAGES = {"qa": ("ready_for_qa", "qa_approved", "ready_to_dispatch")}


def rerun_control(container, key: str, role: str = "qa") -> dict | None:
    """The control as the page shows it, or None where there is nothing to re-run."""
    with container.session() as s:
        ticket = s.tickets.get(key)
        paused = s.pause.is_paused()
    if ticket is None or str(ticket.stage) not in STAGES[role]:
        return None
    settings = container.settings()
    why = ("Claude Code access is off. Turn it on in Settings." if not settings.claude_code_access else
           "Work is paused." if paused else
           "A run is going on this ticket." if any(j["ticket"] == key for j in activity.snapshot()["jobs"]) else
           "Pokepod is busy with another run." if activity.snapshot(settings.limits.total)["full"] else "")
    control = {"key": key, "role": role, "why_not": why, "build": " && ".join(settings.build_cmd)}
    control["reply"] = reply_box(key, str(ticket.stage), flagged=False, rerun=control, sendback=False)  # the stage's own control: one choice
    return control


def _refused(settings, key: str, commands: list[str]) -> str:
    """Why a typed command may not run, or "". What is never allowed stays never allowed."""
    root = settings.repos[0].path if settings.repos else "."
    for command in commands:
        try:
            command_policy.plan(command, role="qa", key=key, rules=(command_policy.Rule(command, True),),
                                worktree=root, realpath=lambda p: p, protected=())
        except command_policy.Denied as e:
            return f"Not started: `{command}` may not run: {e}"
    return ""


def _drop(container, key: str, role: str) -> None:
    """Cancel a request nothing took, so a later run does not pick its commands up unseen."""
    with container.session() as s:
        if rerun.pending(s.tickets.history(key), role):
            s.tickets.record_note(key, "harness", rerun.TAKEN, f"{role}-cancelled")


def remember(s, key: str, instruction: str, commands: list[str]) -> None:
    """Keep that the person re-ran the agent over an open flag, in fix memory. A re-run with no flag open saves nothing."""
    from pokepod.entrypoints.web.viewmodels.ticket import _remember
    asked = s.tickets.open_questions(key)
    if asked:
        said = instruction.strip() or "Ran the agent again"
        _remember(s, key, asked, "reran", said + "".join(f" (allowed once: {c})" for c in commands))


def start(container, key: str, instruction: str, typed: str, role: str = "qa") -> str:
    """Record what the person asked and start the run. Returns what to tell them."""
    control = rerun_control(container, key, role)
    if control is None:
        return "Not started: this ticket is not at a step that can be run again."
    if control["why_not"]:
        return f"Not started: {control['why_not']}"
    settings = container.settings()
    commands = [line.strip() for line in typed.replace("\r", "").split("\n") if line.strip()]
    if refused := _refused(settings, key, commands):
        return refused
    with container.session() as s:
        remember(s, key, instruction, commands)  # before the request: what the flag was, and what the person chose to do
        s.tickets.record_note(key, "user", rerun.REQUEST, rerun.encode(role, instruction, commands))
        said = f"QA re-run requested: {instruction.strip() or 'run QA again'}"
        s.tickets.add_comment(key, "user", said + "".join(f"\nApproved to run once: `{c}`" for c in commands), origin="user")

    def work():
        try:
            with container.session() as s:
                s.passes(settings).run_agent(role, key)
        finally:
            _drop(container, key, role)  # a run that never took the request must not leave its commands behind

    why = activity.try_start(f"{key} {role}", work, ticket=key, role=role, limit=settings.limits.total)
    if why:
        _drop(container, key, role)
        return f"Not started: {why}."
    return "Started the QA agent again."
