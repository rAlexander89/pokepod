"""One agent run: what it is told, what environment its gateway gets, and what came back."""

from __future__ import annotations

import re
import time

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from pokepod.domain.execution.command_policy import rules_to_json
from pokepod.domain.execution.usage import TokenUsage

STAGE_NOTES = {
    "in_refinement": ("This is refinement. Product and Staff take turns on this ticket. Product shapes the work "
                      "with the user's intent; Staff checks it technically. Staff moves the ticket to plan review "
                      "when the two agree; a person approves the plan there before dev starts. Until then, leave your reasons in a comment for the other agent."),
}

REVIEW_STAGES = ("pr_open", "pr_in_review", "ready_for_perf_review", "ready_for_qa")
REVIEW_NOTE = ("Read the change itself with get_diff before you give a verdict, following next_offset to the end. "
               "Do not approve a change you have not read.")


@dataclass(frozen=True)
class RunResult:
    exit_code: int | None  # None when the run was stopped for time
    timed_out: bool
    output_path: Path  # stream-json events, one per line
    final: dict | None  # the last "result" event, if the run produced one
    usage: TokenUsage | None = None  # None when the runner reported no count


@dataclass
class AgentResult:
    key: str
    stage: str
    role: str
    run: RunResult | None


@dataclass(frozen=True)
class AgentRunRequest:
    worktree: Path
    prompt: str
    system_prompt: str
    model: str
    run_dir: Path
    role: str
    tools: tuple[str, ...] = ()  # the gateway tools the agent is granted; empty means the runner's own profile
    skills: tuple[str, ...] = ()  # the Claude Code skills the agent may use; empty means none
    gateway_env: dict[str, str] = field(default_factory=dict)
    access: bool = False
    timeout: float = 3600.0
    max_cost_usd: float = 0.0  # the runner stops the run when it has spent this much; 0 sets no cap


def brief(detail: dict, role: str | None = None) -> str:
    """The task an agent is given: the ticket, its stage notes, and its recent comments."""
    t = detail["ticket"]
    lines = [
        f"Ticket {t['key']}: {t['summary']}",
        f"Status in Jira: {t['jira_status']}. Internal stage: {t['stage']}.",
        "",
        "Description:",
        t.get("description") or "(none)",
    ]
    if t.get("stage") in STAGE_NOTES:
        lines += ["", STAGE_NOTES[t["stage"]]]
    if t.get("stage") in REVIEW_STAGES:
        lines += ["", REVIEW_NOTE]
    if t.get("acceptance"):
        lines += ["", "Acceptance criteria:", t["acceptance"]]
    # A reviewing agent reads afresh: its own earlier verdicts are left out so it does not simply repeat them. A planning
    # agent keeps its own: a re-plan has to see what it said before.
    comments = [c for c in detail.get("comments", []) if c.get("body")
                and (role is None or role in PLANNING_ROLES or role == "triage" or c.get("author") != role)]
    lines += _comments_section(comments)
    named = attachments_named(t.get("description") or "", *[c["body"] for c in comments])
    if named:
        lines += ["", "Attachments this ticket names (you cannot open them; say so in your comment if the plan depends on one): "
                  + ", ".join(named)]
    return "\n".join(lines)


PLANNING_ROLES = ("product", "staff")
MAX_COMMENTS = 20          # a longer thread than this, or more text than MAX_COMMENT_CHARS, is trimmed in the middle
MAX_COMMENT_CHARS = 40_000
KEEP_OLDEST, KEEP_NEWEST = 3, 10  # the start of a thread holds the original context, the end holds where it got to
SOURCES = {"jira": "Jira", "agent": "agent", "user": "user"}


def _comments_section(comments: list[dict]) -> list[str]:
    """The whole thread, oldest first, each with who wrote it, where it came from and when. A thread too long to fit keeps
    its oldest and newest comments, whole, and says how many were left out between them."""
    if not comments:
        return []
    too_long = len(comments) > MAX_COMMENTS or sum(len(c["body"]) for c in comments) > MAX_COMMENT_CHARS
    shown, left_out = comments, 0
    if too_long and len(comments) > KEEP_OLDEST + KEEP_NEWEST:
        shown, left_out = comments[:KEEP_OLDEST] + comments[-KEEP_NEWEST:], len(comments) - KEEP_OLDEST - KEEP_NEWEST

    def line(c: dict) -> str:
        when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(c["created_at"])) + " UTC" if c.get("created_at") else "undated"
        return f"- {c['author']} ({SOURCES.get(c.get('origin'), c.get('origin') or 'unknown')}, {when}): {c['body']}"

    out = ["", f"Comments, oldest first ({len(comments)} in all):"] + [line(c) for c in shown[:KEEP_OLDEST if left_out else None]]
    if left_out:
        out.append(f"[{left_out} comment{'s' if left_out != 1 else ''} in between left out so this fits. "
                   f"The {KEEP_OLDEST} oldest and the {KEEP_NEWEST} newest are here in full.]")
        out += [line(c) for c in shown[KEEP_OLDEST:]]
    return out


_ATTACHMENT = re.compile(r"!([^!\s|]+\.[A-Za-z0-9]{2,5})(?:\|[^!]*)?!|\[\^([^\]]+)\]|/secure/attachment/\d+/([^\s)\]\"'<>]+)"
                         r"|\battached (?:file |document |transcript |screenshot |image |log )?\"?([\w.\-]+\.[A-Za-z0-9]{2,5})\"?")


def attachments_named(*texts: str) -> list[str]:
    """The attachment names a ticket's text mentions: Jira's !image.png! and [^file.pdf] forms, attachment links, and "attached
    notes.txt". In the order first seen, once each."""
    found: list[str] = []
    for text in texts:
        for m in _ATTACHMENT.finditer(text or ""):
            name = next(g for g in m.groups() if g)
            if name not in found:
                found.append(name)
    return found


MAX_TRIAGE_MOVES = 3  # how many times triage may send one ticket back before it leaves it for a person

def triage_report(detail: dict, runs: list, now: int, stage_runners: tuple[str, ...] = ()) -> str:
    """Where this ticket is failing: its stage, its flag and who set it, its runs per stage, and triage's own history."""
    t = detail["ticket"]
    events = detail.get("events", [])
    flags = json_flags(t)
    lines = [f"Ticket {t['key']} is at stage {t['stage']}. Flags: {', '.join(flags) or 'none'}."]
    flag_event = next((e for e in reversed(events) if e.get("kind") == "flag"), None) if flags else None
    if not flags:
        lines.append("The ticket has no flag. It is stuck because the last run at this stage finished without a verdict "
                     "and nothing has changed since, so the engine is waiting.")
    if flag_event is not None:
        lines.append(f"The flag was set by {flag_event.get('actor')}: {(flag_event.get('detail') or '')[:600]}")
    lines.append(f"Roles that run at this stage: {', '.join(stage_runners) or 'none (the harness moves it)'}.")
    lines.append("Recent runs on this ticket, newest first (role, stage, outcome):")
    for r in runs[:10]:
        outcome = "timed out" if r.timed_out else ("ok" if r.exit_code == 0 else f"failed (exit {r.exit_code})")
        lines.append(f"- {r.role} at {r.stage}: {outcome}")
    moves = sum(1 for e in events if e.get("actor") == "triage" and e.get("kind") == "stage")
    lines.append(f"You have sent this ticket back {moves} time(s) of {MAX_TRIAGE_MOVES} allowed. "
                 + ("Do not send it back again: leave your diagnosis and flag it needs-human."
                    if moves >= MAX_TRIAGE_MOVES else ""))
    return "\n".join(lines)


def json_flags(ticket: dict) -> list[str]:
    import json
    raw = ticket.get("flags")
    return list(raw) if isinstance(raw, list) else json.loads(raw or "[]")


def compose_system_prompt(base: str, bot_email: str = "", credentials_path: str = "") -> str:
    """The role's prompt, with the agent's own app login added when it has one."""
    if not bot_email:
        return base
    return base.rstrip() + f"""

## Your app account
- You have your own login to the local app: {bot_email}.
- The password is in the credentials file at {credentials_path}. You cannot open that file.
- Call bot_login before you use the app, and bot_logout when you are done. bot_login reads the password for you and never shows it.
- Never print, paste, log, or write a password anywhere, and never ask for one.
"""


def gateway_env(*, role: str, key: str, db_path: str, worktree: Path, test_cmd: str, app_cmd: str, app_url: str,
                bot_email: str, credentials_path: str, regression_url: str, on_dev: bool,
                runner_secret: str = "", tools: tuple[str, ...] = (), commands: tuple = (), command_timeout: float = 0,
                command_home: str = "", app_port: int = 0, run_dir: str = "", browser: str = "", apps: str = "",
                extra_env: dict | None = None) -> dict[str, str]:
    """The scope the gateway gets from the environment: who the agent is, and what it may reach.

    The runner secret goes to the dev deploy's hostname only. Prod is never configured here. The granted tools go
    in POKEPOD_TOOLS; with no grants the gateway offers all its tools, as it did before grants existed.
    """
    env = {
        "POKEPOD_ROLE": role, "POKEPOD_KEY": key, "POKEPOD_DB": db_path, "POKEPOD_WORKTREE": str(worktree),
        "POKEPOD_TEST_CMD": test_cmd, "POKEPOD_APP_CMD": app_cmd, "POKEPOD_APP_URL": app_url,
        "POKEPOD_BOT_EMAIL": bot_email, "POKEPOD_BOT_CREDENTIALS": credentials_path,
    }
    if browser and role in ("dev", "qa"):  # where this run's browser checks go, and the project's thresholds
        env["POKEPOD_BROWSER"] = browser
        env["POKEPOD_RUN_DIR"] = run_dir
    if apps:  # the repo's apps, which the gateway chooses between by what the ticket changes
        env["POKEPOD_APPS"] = apps
    env.update(extra_env or {})
    if app_port:
        env["POKEPOD_APP_PORT"] = str(app_port)  # this run's slot on the base port: its app is started on it
    if tools:
        env["POKEPOD_TOOLS"] = ",".join(tools)
    if commands:  # the patterns a person allowed this role for run_command; without them the gateway refuses every command
        env["POKEPOD_COMMANDS"] = rules_to_json(commands)
        env["POKEPOD_COMMAND_TIMEOUT"] = str(command_timeout or 600)
        env["POKEPOD_COMMAND_HOME"] = command_home
    if runner_secret and regression_url:
        env["POKEPOD_RUNNER_SECRET"] = runner_secret
        env["POKEPOD_RUNNER_SECRET_HOST"] = urlsplit(regression_url).hostname or ""
    if on_dev:
        env["POKEPOD_BOT_APP"] = regression_url  # the bot signs in to the same app it tests
    return env
