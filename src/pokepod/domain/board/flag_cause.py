"""Why a flag is waiting, decided by Pokepod, and what the person can do about it. Pure.

An agent says who it thinks can fix a flag (`who_fixes`), but it is guessing, and a wrong guess sends the person to report a
bug when the fix is a setting only they can change. So the cause is read from what the flag says and what Pokepod knows
(whether the repo's apps are set up), and the fixer and the actions follow from it. "Report this as a Pokepod issue" is only
for a flag with no cause of the person's.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

APPS, LOGIN, COMMANDS, PREREQS = "apps_unset", "no_login", "commands_off", "app_prereqs"
CAUSES = (APPS, LOGIN, COMMANDS, PREREQS)

_COMMANDS = re.compile(r"run_command|agent commands|no command is allowed|commands? (?:is|are) off", re.I)
_COMMANDS_OFF = re.compile(r"off for|not allowed|no command is allowed|refused|is off|are off|gate", re.I)
_LOGIN = re.compile(r"bot account|bot_login|no bot|sign-in account|test account|has no sign-in", re.I)
_APP = re.compile(r"\b(?:apps?|browser|start_app|browser_check|render|localhost|dev server)\b", re.I)
_PREREQ = re.compile(r"cloud (?:credentials|bindings)|bound resources|sst bind|aws sso|sso session|token is expired|docker is not|pages do not render", re.I)
_TICKS = re.compile(r"`([^`]{2,160})`")

# an agent's suggested answer that is really a setting: with a cause that has an action, it becomes the action
_SETTING_OPTION = {
    APPS: re.compile(r"\b(?:point|set|choose|use|save)\b.*\b(?:app command|apps?)\b", re.I),
    LOGIN: re.compile(r"\b(?:bot account|sign-in account|test account|credentials)\b", re.I),
    COMMANDS: re.compile(r"\b(?:allow|turn on|enable|add)\b.*\b(?:run_command|command patterns?|commands?)\b", re.I),
    PREREQS: re.compile(r"\b(?:mark|cannot be tested locally)\b", re.I),
}


def _text(card: dict) -> str:
    return " ".join(str(card.get(k, "")) for k in ("summary", "ask", "detail"))


def pointed(card: dict, candidates: list[dict]) -> str:
    """The candidate app the flag talks about, by its folder or name, or the one Pokepod's own flag recorded."""
    if card.get("app"):
        return str(card["app"])
    low = _text(card).lower()
    for c in candidates:
        if (c.get("root") and c["root"].lower() in low) or re.search(rf"(?<![\w-]){re.escape(c['name'].lower())}(?![\w-])", low):
            return c["name"]
    return ""


def causes(card: dict, *, apps_unset: bool = False) -> list[str]:
    """The causes of this flag that are the person's to fix, most basic first. Empty: nothing Pokepod can tell."""
    text, found = _text(card), []
    if card.get("action") == "set_apps" or (apps_unset and _APP.search(text)):
        found.append(APPS)
    if _LOGIN.search(text) or card.get("action") == "set_app_login":
        found.append(LOGIN)
    if _COMMANDS.search(text) and _COMMANDS_OFF.search(text):
        found.append(COMMANDS)
    if _APP.search(text) and _PREREQ.search(text) and not found:  # the app needs a login or Docker, not a command or an account
        found.append(PREREQS)
    return found


def _pattern(card: dict) -> str:
    """The command the agent asked to be allowed: the first thing in backticks that is not a tool's name."""
    for options in (card.get("ask", ""), card.get("detail", ""), card.get("summary", ""), *card.get("options", [])):
        for found in _TICKS.findall(str(options)):
            if found.strip() and "run_command" not in found and not re.fullmatch(r"[a-z_]+", found.strip()):
                return found.strip()
    return ""


def _role(card: dict) -> str:
    m = re.search(r"\b(?:for|to) the (\w+) role\b|\boff for (?:the )?(\w+)\b", _text(card), re.I)
    return next((g.lower() for g in (m.groups() if m else ()) if g), "qa")


def actions(found: list[str], card: dict, candidates: list[dict]) -> list[dict]:
    """What the person can press, each a link to the setting with what the agent asked for filled in."""
    out, name = [], pointed(card, candidates)
    for cause in found:
        if cause == APPS:
            q = ("?" + urlencode({"candidate": name})) if name else ""
            out.append({"cause": cause, "label": "Open Settings > Apps", "href": f"/settings/apps{q}#set-up",
                        "note": f"{name} is the app these changes point at." if name else "Choose the apps, try each, and save."})
        elif cause == LOGIN:
            q = ("?" + urlencode({"candidate": name})) if name else ""
            out.append({"cause": cause, "label": "Add a bot account", "href": f"/settings/apps{q}#sign-in",
                        "note": "Name the environment variables that hold the test account. The account itself is never stored."})
        elif cause == PREREQS:
            q = ("?" + urlencode({"candidate": name})) if name else ""
            out.append({"cause": cause, "label": "See what the app needs", "href": f"/settings/apps{q}",
                        "note": "Each thing the app takes (a cloud login, Docker, variables) with whether it is in place and the fix."})
        elif cause == COMMANDS:
            role, pattern = _role(card), _pattern(card)
            q = urlencode({"commands_role": role, **({"commands_add": pattern} if pattern else {})}, quote_via=quote)
            out.append({"cause": cause, "label": f"Allow commands for {role}", "href": f"/settings?{q}#agent-commands",
                        "note": (f"Adds `{pattern}` for {role}; you confirm it before it is saved." if pattern
                                 else f"Choose which commands {role} may run; you confirm before it is saved.")})
    return out


def options_left(found: list[str], options: list[str]) -> list[str]:
    """The agent's suggested answers without the ones that are really settings: those became actions."""
    return [o for o in options if not any(_SETTING_OPTION[c].search(o) for c in found)]


def fixer(found: list[str], said: str) -> str:
    """Who can fix it: the person for any cause of theirs, whatever the agent said; otherwise what the agent said."""
    return "person" if found else said


def reportable(found: list[str], card: dict) -> bool:
    """A Pokepod fault, and only that, is reported to the project."""
    return not found and card.get("kind") == "stuck" and fixer(found, card.get("who_fixes", "")) == "pokepod"
