"""What a setup step answers after a press (#155): what was found, what changed, what was not checked, and what is next.

One card for every step, success or failure. `outcome` is "test" (a check, nothing saved), "save" or "keep" (the person
left things as they are). A result that works but looks wrong is a warning, with the reason, and asks to be confirmed."""

from __future__ import annotations

from urllib.parse import urlsplit

from pokepod.domain.workspace import setup_steps as steps

CHECKED_ONLY = "No setting changed: this was a check."
KEPT = "Nothing changed. The step is marked as looked at."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def card(container, step_id: str, outcome: str, result=None, said: str = "", jira: dict | None = None) -> dict:
    c = container.config()
    failed = result is not None and not result.ok
    found, rows, warnings, not_checked, changed = [], [], [], "", CHECKED_ONLY if outcome == "test" else KEPT
    if result is not None:
        rows = [list(line) for line in result.lines]
    if step_id == "machine":
        bad = sum(1 for r in rows if r[0] == "fail")
        found = [f"{_plural(len(rows), 'check')} run, " + (f"{bad} failed." if bad else "none failed.")] if rows else []
    elif step_id == "jira":
        found, warnings, changed, not_checked = _jira(c, outcome, jira)
    elif step_id == "repos":
        if not rows:
            found = [f"{r.name}: {r.path} ({r.forge or 'no source control chosen'}{', ' + r.remote if r.remote else ''})" for r in c.repos] or ["No repo is linked."]
        warnings = [f"{r[1]}: {r[2]}" for r in rows if r[0] == "warn"]
        changed = "Saved the repo links to workflow.json." if outcome == "save" else changed
        not_checked = "Nothing was pushed, so your right to push has not been checked."
    elif step_id == "commands":
        have = container.project_commands()
        found = [f"Test command: {have.get('test_cmd') or have.get('found') or 'none'}",
                 f"Install command: {have.get('install_cmd') or have.get('install_found') or 'nothing to install'}"]
        if have.get("build_cmd"):
            found.append(f"Build commands: {have['build_cmd']}")
        changed = "Saved the commands to workflow.json." if outcome == "save" else changed
        not_checked = "The commands have not been run. They run in each ticket's checkout."
    elif step_id == "apps":
        if outcome != "test":
            found = ["Browser checks are off for this repo." if c.agents.app_cmd.strip() == "none"
                     else _plural(len(c.agents.apps), "saved app") + "."]
        elif not rows:
            found = [result.message or "No app command is saved, so nothing was started."]
        changed = "Saved to workflow.json: this repo has no app to test." if outcome == "save" else changed
        not_checked = "Signing in to the app was not tried." if rows else ""
    elif step_id == "agent_commands":
        found = [f"{role}: {', '.join(e['pattern'] for e in entries)}" for role, entries in sorted(c.agents.commands.items())] \
            or ["No role may run commands."]
    elif step_id == "automation":
        found = [("Autopilot between your decisions" if c.agents.auto_run else "Manual: nothing starts by itself")
                 + f", {_plural(c.agents.max_concurrent_runs, 'run')} at once."]
        changed = "Saved how automatic Pokepod is to workflow.json." if outcome == "save" else changed
    elif step_id == "integrations":
        found = [f"Enabled plugins: {', '.join(c.enabled_plugins()) or 'none'}."]
    elif step_id == "sharing":
        found = ["You share counts of tokens and finished work." if c.telemetry.consent == "yes" else "Nothing is shared."]
        changed = "Saved your answer to workflow.json." if outcome == "save" else changed
    if failed:
        found = [result.message] if result.message else found
        changed = ("Saved to workflow.json, but the check below failed." if outcome == "save" else CHECKED_ONLY)
        warnings = []
    tone = "bad" if failed else "warn" if warnings else "good"
    following = steps.IDS[min(steps.IDS.index(step_id) + 1, len(steps.IDS) - 1)]
    title = next(s.title for s in steps.STEPS if s.id == following)
    nxt = {"href": f"/setup/{following}", "label": f"Next: {title}"} if following != step_id else None
    headline = {"bad": "This did not work.", "warn": "It worked, but check this.",
                "good": said or {"test": "Checked.", "save": "Saved.", "keep": "Kept as it is."}[outcome]}[tone]
    return {"tone": tone, "headline": headline, "found": found, "rows": rows, "picture": _picture(result),
            "changed": changed, "not_checked": "" if failed else not_checked, "warnings": warnings, "next": nxt,
            "again": bool(next(s for s in steps.STEPS if s.id == step_id).test)}


def _picture(result) -> str:
    from pokepod.entrypoints.web.viewmodels.apps import picture
    return picture(getattr(result, "picture", "") or "") if result is not None else ""


def _jira(c, outcome: str, jira: dict | None):
    board = c.boards[-1] if c.boards else None
    if board is None:
        return ["No board is linked, so nothing was read."], [], KEPT, ""
    name = (jira or {}).get("name") or board.label
    where = (jira or {}).get("site", "")
    if name and name != f"board {board.ref}":
        about = f"{name} (board {board.ref}{', ' + where if where else ''})"
    else:
        about = f"board {board.ref}{' on ' + where if where else ''}"
    link = "Saved the board link to workflow.json. " if outcome == "save" else ""
    unread = f"{link}Nothing was written to Jira." if link else CHECKED_ONLY
    if outcome == "keep" or jira is None:
        return [f"Linked: {about}."], [], KEPT if outcome == "keep" else unread, ""
    if jira.get("error"):
        return ([f"Linked: {about}."], [f"Your tickets could not be read: {jira['error']}"], unread, "")
    sprint = f"active sprint {jira['sprint']}, {_plural(jira['active'], 'ticket')} in it" if jira["sprint"] else "no active sprint"
    found = [f"Read {about}: {sprint}, {_plural(jira['backlog'], 'ticket')} in the backlog, in {jira['seconds']}s."]
    warnings = [] if jira["active"] else ["No ticket assigned to you is in an active sprint, so agents have nothing to work on. "
                                          "Start a sprint with a ticket of yours in Jira, then test again."]
    return (found, warnings, f"{link}Your tickets were read into Pokepod's own database. Nothing was written to Jira.",
            "Pokepod reads the tickets assigned to you, not the board's own filter. Attachments were not read.")
