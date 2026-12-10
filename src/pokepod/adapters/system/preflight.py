"""`pokepod doctor`: checks that a machine can run the Claude Code flow.

The first flow targets Apple Silicon Macs. Each check reports ok, warn, or fail.
A failed required check makes `pokepod doctor` exit non-zero. The system calls are
passed in, so tests run anywhere.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable

from pokepod.adapters.system.claude_cli import CLAUDE_BIN, KEY_VARS, subscription_env
from pokepod.domain.workspace import claude_access


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # "ok", "warn", or "fail"
    detail: str

    @property
    def failed(self) -> bool:
        return self.status == "fail"


def _auth_status(claude_bin: str, env: dict[str, str]) -> dict:
    proc = subprocess.run([claude_bin, "auth", "status", "--json"], capture_output=True, text=True,
                          timeout=30, check=False, env=env)
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return {}


def _browser_problem() -> str:
    """"" when the headless browser starts, else what to do about it."""
    from pokepod.adapters.browser.check import NoBrowser, launch_chromium
    try:
        _, close = launch_chromium()
    except NoBrowser as e:
        return str(e)
    close()
    return ""


def claude_probe(
    *,
    which: Callable[[str], str | None] = shutil.which,
    auth_status: Callable[[str, dict[str, str]], dict] = _auth_status,
    environ: dict[str, str] | None = None,
) -> tuple[bool, bool]:
    """(installed, signed in with a subscription), for the one question that decides Claude Code access. Cheap: it asks
    `claude auth status` and nothing else, unlike the full checks, which also start a browser."""
    environ = dict(os.environ if environ is None else environ)
    claude = which(CLAUDE_BIN)
    if not claude:
        return False, False
    try:
        status = auth_status(claude, subscription_env(environ))
    except Exception:  # a claude that cannot be asked is not signed in as far as anyone can tell
        return True, False
    return True, bool(status.get("loggedIn")) and not (status.get("authMethod") == "api_key" or status.get("apiKeySource"))


def run_checks(
    *,
    system: str | None = None,
    machine: str | None = None,
    python_version: tuple[int, int] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    auth_status: Callable[[str, dict[str, str]], dict] = _auth_status,
    environ: dict[str, str] | None = None,
    claude_code_access: bool = False,
    access_disallowed: bool = False,
    browser_problem: Callable[[], str] = _browser_problem,
) -> list[Check]:
    system = system or sys.platform
    machine = machine or platform.machine()
    python_version = python_version or sys.version_info[:2]
    environ = dict(os.environ if environ is None else environ)
    checks: list[Check] = []

    is_mac_arm = system == "darwin" and machine == "arm64"
    checks.append(Check("apple silicon mac", "ok" if is_mac_arm else "fail",
                        f"{system} {machine}" if not is_mac_arm else "darwin arm64"))

    py_ok = python_version >= (3, 11)
    checks.append(Check("python 3.11+", "ok" if py_ok else "fail", f"{python_version[0]}.{python_version[1]}"))

    git = which("git")
    checks.append(Check("git", "ok" if git else "fail", git or "not on PATH"))

    claude = which(CLAUDE_BIN)
    signed_in = False
    checks.append(Check("claude cli", "ok" if claude else "fail", claude or "not on PATH; install Claude Code first"))

    if claude:
        present = [v for v in KEY_VARS if environ.get(v)]
        if present:
            checks.append(Check("api key variables", "warn",
                                f"{', '.join(present)} set here; pokepod runs remove them, so runs use the login"))
        else:
            checks.append(Check("api key variables", "ok", "none set"))

        status = auth_status(claude, subscription_env(environ))
        logged_in = bool(status.get("loggedIn"))
        method = status.get("authMethod", "unknown")
        if not logged_in:
            checks.append(Check("claude login", "fail", "not logged in; run `claude auth login` and choose your subscription"))
        elif method == "api_key" or status.get("apiKeySource"):
            checks.append(Check("claude login", "fail",
                                f"login uses an API key ({method}); sign in with your subscription instead"))
        else:
            checks.append(Check("claude login", "ok", f"signed in ({method})"))
            signed_in = True

    problem = browser_problem()  # a warning: only the browser check and QA's screenshots need it
    checks.append(Check("playwright browser", "warn" if problem else "ok",
                        problem or "headless Chromium starts, so the browser check and screenshots work"))

    state = claude_access.assess(on=claude_code_access, disallowed=access_disallowed, installed=bool(claude), signed_in=signed_in)
    checks.append(Check("claude code access", "ok" if state == claude_access.ENABLED else "fail", ACCESS_DETAIL[state]))
    return checks


# What the access check says in each state. Each names what is wrong and the one way out.
ACCESS_DETAIL = {
    claude_access.ENABLED: "enabled",
    claude_access.NOT_INSTALLED: "not enabled: Claude Code is not installed on this machine; install it first",
    claude_access.NOT_SIGNED_IN: "not enabled: Claude Code is not signed in; run `claude auth login` and choose your subscription",
    claude_access.DISALLOWED: "turned off by whoever runs this machine (POKEPOD_DISALLOW_CLAUDE_CODE or model.claude_code_disallowed); "
                              "ask them to allow it",
    claude_access.OFF: "off, though Claude Code is installed and signed in; press Enable on the setup page, or run "
                       "`pokepod model set --enable-claude-code`",
}


def format_checks(checks: list[Check]) -> str:
    marks = {"ok": "ok  ", "warn": "warn", "fail": "FAIL"}
    return "\n".join(f"[{marks[c.status]}] {c.name}: {c.detail}" for c in checks)


class MacMachineChecks:
    """MachineChecks for this machine."""

    def run_checks(self, *, claude_code_access: bool, access_disallowed: bool = False) -> list:
        return run_checks(claude_code_access=claude_code_access, access_disallowed=access_disallowed)

    def claude_probe(self) -> tuple[bool, bool]:
        return claude_probe()

    def format_checks(self, checks: list) -> str:
        return format_checks(checks)
