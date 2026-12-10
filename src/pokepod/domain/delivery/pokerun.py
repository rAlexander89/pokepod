"""The PokeRun plan, as pure rules: what a PokeRun will merge and run, and whether a person's approval still covers it.

A PokeRun is the test run after QA: main, the other tickets that already passed, then this ticket, merged on a local branch
that is never pushed, with the plan's checks run there. The plan is built from facts the harness reads (commits) and from
the configured test command, plus what a person edited. No agent's text is ever part of it.

A check is a dict with a `kind`: "command", or "browser" (before and after screenshots of the app with the errors each
side shows, see domain/shared/browser.py). Both are in the same list, covered by the same fingerprint and approval. A
browser check is only part of a plan a person approves: its targets start as the ones QA looked at, and its steps are
browser actions, never commands.
"""

from __future__ import annotations

import hashlib
import json

from pokepod.domain.shared import browser
from pokepod.domain.shared.automation import POKERUN_EXPLAIN as EXPLAIN

STOP = "pokerun_review"  # the wait between "QA approved" and the run; the ticket's stored stage stays qa_approved
PLAN_NOTE = "pokerun_plan"
APPROVED_NOTE = "pokerun_approved"
RESULT_NOTE = "pokerun_result"
CRITERIA = "Every command exits 0. They run in order, and the first failure stops the run."
NEEDS = "No app is started and no data or environment is set up: the PokeRun runs only these commands."
TIMEOUT = 3600  # seconds one command may take, unless a person changes it
MAX_TIMEOUT = 4 * 3600
MAX_COMMANDS = 10
BROWSER_TIMEOUT = 900
BROWSER_CRITERIA = "The browser check passes when the PokeRun checkout shows no error that main does not."
BROWSER_NEEDS = ("The browser check starts your app twice with the app command, once on main and once on the PokeRun "
                 "checkout, and opens it in a headless browser. It sets up no data.")
FROM_QA = "qa"  # browser targets taken from QA's own check

CONFIGURED = "configured"  # the configured test command, run as your own user, as it always has been
YOURS = "you"  # a command a person added or changed in the plan: it goes through the command policy and the sandbox


def command_check(command: str, *, test_cmd: str, network: bool = False, timeout: int = TIMEOUT,
                  install_cmd: str = "", build_cmd: tuple = ()) -> dict:
    # the test command and the install before it are the project's own setup: both run the same way
    configured = bool(command.strip()) and command.strip() in (test_cmd.strip(), install_cmd.strip(),
                                                               *(c.strip() for c in build_cmd))
    return {"kind": "command", "command": command.strip(), "timeout": int(timeout),
            "network": True if configured else bool(network), "source": CONFIGURED if configured else YOURS}


def browser_check(targets: list, *, source: str = YOURS) -> dict:
    """Raises browser.BadTarget for targets that are not page paths and known steps."""
    return {"kind": "browser", "targets": browser.targets(targets), "timeout": BROWSER_TIMEOUT, "source": source}


def default_checks(test_cmd: str, browser_targets: list | None = None, install_cmd: str = "",
                   build_cmd: tuple = ()) -> list[dict]:
    # the checkout is fresh: install, build, then test
    commands = [install_cmd, *build_cmd, test_cmd] if test_cmd.strip() or build_cmd else []
    checks = [command_check(c, test_cmd=test_cmd, install_cmd=install_cmd, build_cmd=build_cmd) for c in commands if c.strip()]
    return checks + ([browser_check(browser_targets, source=FROM_QA)] if browser_targets else [])


def commands_of(plan: dict) -> list[dict]:
    return [c for c in plan["checks"] if c["kind"] == "command"]


def browser_of(plan: dict) -> dict | None:
    return next((c for c in plan["checks"] if c["kind"] == "browser"), None)


def criteria(plan: dict) -> str:
    return f"{CRITERIA} {BROWSER_CRITERIA}" if browser_of(plan) else CRITERIA


def needs(plan: dict) -> str:
    return BROWSER_NEEDS if browser_of(plan) else NEEDS


def build(*, head: str, base: dict, passed: list[tuple[str, str]], test_cmd: str, edit: dict | None = None,
          browser_targets: list | None = None, can_browse: bool = False, install_cmd: str = "",
          build_cmd: tuple = ()) -> dict:
    """The plan for one ticket. `passed` is (key, commit) of the tickets that already passed, in merge order. `edit` is
    what a person changed: {"checks": [...], "left_out": [keys]}. `browser_targets` are the pages QA checked in a browser;
    `can_browse` says the project has an app to start for a browser check."""
    left_out = sorted(set((edit or {}).get("left_out") or ()))
    default = default_checks(test_cmd, browser_targets if can_browse else None, install_cmd, build_cmd)
    checks = default
    if edit:  # who may run a command how is decided again from today's config, never taken from what was stored
        checks = [command_check(c["command"], test_cmd=test_cmd, install_cmd=install_cmd, build_cmd=build_cmd,
                                network=c.get("network") is True,
                                timeout=c.get("timeout") or TIMEOUT)
                  for c in edit.get("checks") or () if c.get("kind", "command") == "command"]
        checks += [browser_check(c["targets"], source=FROM_QA if c.get("source") == FROM_QA else YOURS)
                   for c in edit.get("checks") or () if c.get("kind") == "browser" and can_browse]
    return {"v": 1, "head": head, "base": base,
            "layered": [{"key": k, "commit": c} for k, c in passed if k not in left_out],
            "left_out": left_out, "checks": checks,
            "edited": bool(edit) and (bool(left_out) or checks != default)}


def fingerprint(plan: dict) -> str:
    """What an approval is for: the commits that get merged and the checks that run."""
    covered = [plan["head"], plan["base"]["commit"], plan["layered"], plan["checks"]]
    return hashlib.sha256(json.dumps(covered, sort_keys=True).encode()).hexdigest()[:16]


def changes(approved: dict, now: dict) -> list[str]:
    """What is different between the plan a person approved and the plan as it would run today, in words."""
    out = []
    if approved["head"] != now["head"]:
        out.append(f"This ticket has a new commit: {approved['head'][:8]} is now {now['head'][:8]}.")
    if approved["base"]["commit"] != now["base"]["commit"]:
        out.append(f"main moved: {approved['base']['commit'][:8]} is now {now['base']['commit'][:8]}.")
    was = {x["key"]: x["commit"] for x in approved["layered"]}
    is_now = {x["key"]: x["commit"] for x in now["layered"]}
    out += [f"{k} would now be merged in too, at {c[:8]}." for k, c in is_now.items() if k not in was]
    out += [f"{k} would no longer be merged in." for k in was if k not in is_now]
    out += [f"{k} has a new commit: {was[k][:8]} is now {c[:8]}." for k, c in is_now.items() if was.get(k, c) != c]
    old = [c["command"] for c in commands_of(approved)]
    new = [c["command"] for c in commands_of(now)]
    out += [f"Command added: {c}" for c in new if c not in old]
    out += [f"Command removed: {c}" for c in old if c not in new]
    if old == new and commands_of(approved) != commands_of(now):
        out.append("A command's time limit or network access changed.")
    was_seen, seen = browser_of(approved), browser_of(now)
    if bool(was_seen) != bool(seen):
        out.append(f"A browser check was {'added' if seen else 'removed'}.")
    elif seen and was_seen["targets"] != seen["targets"]:
        out.append("The browser check's targets changed.")
    return out


def state(approved: dict | None, now: dict) -> str:
    """"needed" (never approved), "stale" (approved something else), or "approved"."""
    if approved is None:
        return "needed"
    return "approved" if fingerprint(approved) == fingerprint(now) else "stale"
