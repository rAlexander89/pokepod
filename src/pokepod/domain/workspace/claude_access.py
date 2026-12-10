"""Claude Code access (issue 130): the four things it can be, said in words, and when it turns itself on. Pure.

Agents run on Claude Code under this machine's own login, so access means two things at once: the machine can run it
(the `claude` CLI is installed and signed in) and the person lets Pokepod use it. Nothing was asking the second question
except a switch that started off, which left a person who had done everything right at a failing step and a command to type.

  enabled         agents can run
  not_installed   the `claude` CLI is not on this machine
  not_signed_in   it is installed but not signed in
  disallowed      the operator of this machine said Claude Code is not to be used (POKEPOD_DISALLOW_CLAUDE_CODE=1, or
                  `model.claude_code_disallowed` in the config). It is the one case a person cannot switch on themselves.
  off             allowed, installed, signed in, and still off: one button turns it on

On a new install it turns on by itself when it can run (`default_applies`). It never turns on over a person's choice
(`claude_code_chosen`), and never where it is disallowed.
"""

from __future__ import annotations

from dataclasses import dataclass

ENABLED, NOT_INSTALLED, NOT_SIGNED_IN, DISALLOWED, OFF = "enabled", "not_installed", "not_signed_in", "disallowed", "off"
DISALLOW_ENV = "POKEPOD_DISALLOW_CLAUDE_CODE"


def disallowed_by_env(environ: dict) -> bool:
    return str(environ.get(DISALLOW_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def assess(*, on: bool, disallowed: bool, installed: bool, signed_in: bool) -> str:
    """Where Claude Code access stands. A disallowed machine is said first: nothing a person does here changes it."""
    if disallowed:
        return DISALLOWED
    if on:
        return ENABLED
    if not installed:
        return NOT_INSTALLED
    if not signed_in:
        return NOT_SIGNED_IN
    return OFF


def can_enable(state: str) -> bool:
    """The Enable button is offered only where it would work."""
    return state == OFF


def default_applies(state: str, *, chosen: bool, new_install: bool) -> bool:
    """A new install, with nothing chosen, that can run it: turn it on. An install in use is never flipped silently."""
    return state == OFF and new_install and not chosen


@dataclass(frozen=True)
class Words:
    """What a page or a terminal says for each state."""
    headline: str
    detail: str
    fix: str = ""  # what a person can do, in words
    command: str = ""  # the command that does it, when there is one, for a page to show as code


def words(state: str) -> Words:
    if state == ENABLED:
        return Words("Claude Code access is on", "Agents can run on this machine's Claude login.")
    if state == NOT_INSTALLED:
        return Words("Claude Code is not installed on this machine",
                     "Pokepod runs its agents on Claude Code, and the claude command was not found on this machine.",
                     "Install Claude Code, then press Test it again.")
    if state == NOT_SIGNED_IN:
        return Words("Claude Code is installed, but not signed in",
                     "Pokepod runs its agents on this machine's Claude login.",
                     "Sign in with your Claude subscription, then press Test it again.", "claude auth login")
    if state == DISALLOWED:
        return Words("Claude Code is turned off by whoever runs this machine",
                     "A setting (POKEPOD_DISALLOW_CLAUDE_CODE, or model.claude_code_disallowed in the config) says Claude Code "
                     "is not to be used here. You cannot switch it on from this page.",
                     "Ask them to allow it. The request below is ready to send.")
    return Words("Claude Code is installed and signed in, but access is off",
                 "Agents cannot run until it is on.", "Press Enable. It changes one setting and nothing else.")


def request_text(machine: str = "this machine") -> str:
    """The message a person sends to whoever disallowed it: what they want, why, and what it lets agents do."""
    return (f"Please allow Claude Code on {machine}. Pokepod runs its agents on Claude Code, under this machine's own Claude "
            "login, and it is switched off here (POKEPOD_DISALLOW_CLAUDE_CODE or model.claude_code_disallowed). Agents work "
            "inside their own git worktrees, may edit and write files there, and what an agent reads is sent to Claude. To "
            "allow it, remove that setting, then press Test it on the setup page.")
