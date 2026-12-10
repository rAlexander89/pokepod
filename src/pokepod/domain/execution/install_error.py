"""Why installing a checkout's dependencies failed, in one line with the fix. Pure.

An app cannot start in a checkout whose install failed, and the start that follows only says "command not found" or "cannot
find module". The install's own output names the cause: a registry that wants a login, a Node version the repo does not
support, a lockfile that is out of date, a package manager that is not there. `explain` reads that output the way a person
would and returns what it is and what to do, so the person is told the install failed and why, not that "the script is wrong".
Only names and lines are kept; the line is redacted before it leaves here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pokepod.domain.shared.redaction import redact

REGISTRY_AUTH, REGISTRY_DOWN, NODE_ENGINE, LOCKFILE, NO_TOOL, PM_VERSION, DISK, OTHER = (
    "registry_auth", "registry_unreachable", "node_engine", "lockfile", "no_tool", "package_manager_version", "disk", "other")
MAX_LINE = 220
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# (kind, pattern), most specific first.
_RULES = (
    (NODE_ENGINE, re.compile(r"ERR_PNPM_UNSUPPORTED_ENGINE|EBADENGINE|engine \"?node\"? is incompatible|unsupported engine|"
                             r"requires? node(?:\.js)? (?:version )?[<>=~^\d]", re.I)),
    (PM_VERSION, re.compile(r"ERR_PNPM_BAD_PM_VERSION|packageManager.*(?:does not match|mismatch)|corepack.*(?:cannot find matching keyid|"
                            r"signature)|this version of (?:pnpm|yarn|npm) is", re.I)),
    (LOCKFILE, re.compile(r"ERR_PNPM_OUTDATED_LOCKFILE|ERR_PNPM_LOCKFILE_CONFIG_MISMATCH|lockfile.*(?:not up to date|needs to be updated|"
                          r"would be updated)|package-lock\.json.*(?:not in sync|out of sync)|npm ci.*can only install|"
                          r"YN0028|lockfile would have been modified", re.I)),
    (REGISTRY_AUTH, re.compile(r"\bE40[13]\b|ERR_PNPM_FETCH_40[13]|unable to authenticate|need to authenticate|"
                               r"authentication (?:token|required)|401 unauthorized|403 forbidden|requires authentication|"
                               r"code ENEEDAUTH", re.I)),
    (REGISTRY_DOWN, re.compile(r"ENOTFOUND|EAI_AGAIN|ERR_PNPM_META_FETCH_FAIL|ERR_PNPM_FETCH_FAIL|network (?:is )?unreachable|"
                               r"getaddrinfo|ETIMEDOUT|ECONNRESET|socket hang up|could not resolve host", re.I)),
    (DISK, re.compile(r"ENOSPC|no space left on device", re.I)),
    (NO_TOOL, re.compile(r"command not found|ENOENT.*(?:spawn|pnpm|yarn|npm|bun|corepack)|executable file not found|"
                         r"is not recognized as", re.I)),
)
_ERRORISH = re.compile(r"\b(err|error|fatal|failed|cannot|unable)\b", re.I)

FIXES = {
    REGISTRY_AUTH: "The package registry wants a login: sign in to it (for a private registry, its login command or the token "
                   "in your `~/.npmrc`), then try again.",
    REGISTRY_DOWN: "The package registry could not be reached: check the network or VPN, then try again.",
    NODE_ENGINE: "This repo asks for a different Node version than the one Pokepod runs with: switch to the version in its "
                 "`.nvmrc`, `.node-version` or `engines` (for example `nvm use`, `fnm use` or `volta pin`), then try again.",
    LOCKFILE: "The lockfile is out of date with package.json: run the install by hand in the repo and commit the lockfile, "
              "then try again.",
    PM_VERSION: "The package manager version the repo asks for is not available: run `corepack enable`, or install that "
                "version, then try again.",
    NO_TOOL: "A tool the install needs is not installed or not on PATH: install it, or start Pokepod from a terminal that "
             "has it.",
    DISK: "The disk is full: free some space, then try again.",
    OTHER: "",
}
LABELS = {REGISTRY_AUTH: "registry login", REGISTRY_DOWN: "registry unreachable", NODE_ENGINE: "wrong Node version",
          LOCKFILE: "lockfile out of date", NO_TOOL: "tool missing", PM_VERSION: "package manager version", DISK: "disk full",
          OTHER: "error"}


@dataclass(frozen=True)
class Why:
    kind: str
    line: str
    fix: str

    @property
    def label(self) -> str:
        return LABELS.get(self.kind, self.kind)


def _line(raw: str) -> str:
    raw = " ".join(raw.split())
    return raw if len(raw) <= MAX_LINE else raw[: MAX_LINE - 1].rstrip() + "…"


def explain(output: str) -> Why | None:
    """The cause named in an install's output, or None when nothing in it is recognised."""
    lines = [l for l in _ANSI.sub("", str(output or "")).splitlines() if l.strip()]
    for kind, pattern in _RULES:
        for line in lines:
            if pattern.search(line):
                return Why(kind, _line(redact(line)), FIXES[kind])
    for line in reversed(lines):  # the last error line is nearer the cause than the first
        if _ERRORISH.search(line):
            return Why(OTHER, _line(redact(line)), "")
    return None
