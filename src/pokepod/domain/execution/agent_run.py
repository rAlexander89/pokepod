"""One agent run: what it is told, what environment its gateway gets, and what came back."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from pokepod.domain.execution.usage import TokenUsage

STAGE_NOTES = {
    "in_refinement": ("This is refinement. Product and Staff take turns on this ticket. Product shapes the work "
                      "with the user's intent; Staff checks it technically. Staff moves the ticket to Ready for dev "
                      "when the two agree. Until then, leave your reasons in a comment for the other agent."),
    "regression": ("This is the regression stage on dev. Run the regression against the dev app. "
                   "Approvals from earlier stages do not count here. If the regression passes, "
                   "call approve_ticket to record it. If it fails, flag_ticket with what failed."),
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
    gateway_env: dict[str, str] = field(default_factory=dict)
    access: bool = False
    timeout: float = 3600.0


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
    # An agent reviews afresh: its own earlier verdicts are left out so it does not simply repeat them.
    comments = [c for c in detail.get("comments", []) if c.get("body") and (role is None or role == "triage" or c.get("author") != role)]
    if comments:
        lines += ["", "Comments:"] + [f"- {c['author']}: {c['body']}" for c in comments[-10:]]
    return "\n".join(lines)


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
                runner_secret: str = "", tools: tuple[str, ...] = ()) -> dict[str, str]:
    """The scope the gateway gets from the environment: who the agent is, and what it may reach.

    The runner secret goes to the dev deploy's hostname only. Prod is never configured here. The granted tools go
    in POKEPOD_TOOLS; with no grants the gateway offers all its tools, as it did before grants existed.
    """
    env = {
        "POKEPOD_ROLE": role, "POKEPOD_KEY": key, "POKEPOD_DB": db_path, "POKEPOD_WORKTREE": str(worktree),
        "POKEPOD_TEST_CMD": test_cmd, "POKEPOD_APP_CMD": app_cmd, "POKEPOD_APP_URL": app_url,
        "POKEPOD_BOT_EMAIL": bot_email, "POKEPOD_BOT_CREDENTIALS": credentials_path,
    }
    if tools:
        env["POKEPOD_TOOLS"] = ",".join(tools)
    if runner_secret and regression_url:
        env["POKEPOD_RUNNER_SECRET"] = runner_secret
        env["POKEPOD_RUNNER_SECRET_HOST"] = urlsplit(regression_url).hostname or ""
    if on_dev:
        env["POKEPOD_BOT_APP"] = regression_url  # the bot signs in to the same app it tests
    return env
