"""What Pokepod may read while it investigates a failure. Pure.

Investigating is read-only: a short list of exact commands that only report (a version, whether Docker answers, whether an
AWS login is live). Nothing else is ever run to investigate, by the rules or by the investigator agent. A command is allowed
by matching a pattern here, never by a verb alone, and no argument can carry a second command.
"""

from __future__ import annotations

import re

from pokepod.domain.workspace.resolution import Failure
from pokepod.domain.workspace.resolvers import _PROFILE

_WORD = r"[A-Za-z0-9_.@:/+-]{1,80}"
# (name, pattern as a tuple of tokens; a token starting with "~" is a regex for that argument)
ALLOWED: dict[str, tuple[str, ...]] = {
    "git": ("git", "--version"), "brew": ("brew", "--version"), "node": ("node", "--version"), "pnpm": ("pnpm", "--version"),
    "npm": ("npm", "--version"), "yarn": ("yarn", "--version"), "python": ("python3", "--version"), "aws_version": ("aws", "--version"),
    "claude_version": ("claude", "--version"), "claude_auth": ("claude", "auth", "status"), "gh_auth": ("gh", "auth", "status"),
    "docker": ("docker", "info"), "containers": ("docker", "ps"), "arch": ("uname", "-m"),
    "which": ("which", "~" + _WORD),
    "aws_identity": ("aws", "sts", "get-caller-identity", "--profile", "~" + _WORD),
    "listener": ("lsof", "-nP", "~-iTCP:[0-9]{2,5}", "-sTCP:LISTEN"),
}
READ_ONLY_TOOLS = ("Read", "Glob", "Grep", "resolve_facts", "resolve_probe", "resolve_propose")  # all an investigator may hold


def allowed(argv) -> str:
    """The name of the probe this command is, or "" when it is not an allowed read-only command."""
    argv = tuple(str(a) for a in argv or ())
    for name, pattern in ALLOWED.items():
        if len(argv) != len(pattern):
            continue
        if all((re.fullmatch(p[1:], a) if p.startswith("~") else p == a) for p, a in zip(pattern, argv)):
            return name
    return ""


def plan(failure: Failure) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The read-only probes worth running for this failure: (name, argv). Never a fix."""
    c, k = failure.check, failure.kind
    out: list[tuple[str, tuple[str, ...]]] = []
    profile = (_PROFILE.search(failure.text or "") or [None, ""])[1]
    if c in ("python", "git"):
        out.append(("brew", ALLOWED["brew"]))
    if c == "claude_login":
        out.append(("claude_auth", ALLOWED["claude_auth"]))
    if c in ("prereq_docker", "prereq_container") or (c == "start_error" and k == "service_down"):
        out.append(("docker", ALLOWED["docker"]))
    if profile and (c == "prereq_aws" or (c == "start_error" and k == "expired_login")):
        out.append(("aws_identity", ("aws", "sts", "get-caller-identity", "--profile", profile)))
    if c == "prereq_node" or (c == "start_error" and k == "wrong_node"):
        out.append(("node", ALLOWED["node"]))
    return tuple(out)
