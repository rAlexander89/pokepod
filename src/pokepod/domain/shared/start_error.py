"""What a start log says went wrong, in one line. Pure.

A start command can print a hundred lines of warnings before the one that matters (`Unsupported file type`, deprecations),
and the one that matters can be a missing variable, an untracked file that is not in this checkout, an expired login, a
service that is not up or a port in use. `find` reads the log the way a person would: it skips the noise, picks the line
that names the problem, and says what kind of problem it is, so a failed start can say so at once instead of "did not answer
in time". Only names are kept (a variable's name, a path), never a value: the line is redacted, and any value the caller
knows is a secret is taken out first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pokepod.domain.shared.redaction import REDACTED, redact

MISSING_VAR, MISSING_FILE, EXPIRED_LOGIN, SERVICE_DOWN, PORT_IN_USE, WRONG_SCRIPT, OTHER = (
    "missing_variable", "missing_file", "expired_login", "service_down", "port_in_use", "wrong_script", "other")
# A tool the script runs is not there, a package it imports is not installed, the Node version is not the one the repo asks
# for: each is a problem with this machine or this checkout, never a sign that the script is the wrong one.
MISSING_TOOL, MISSING_DEPS, WRONG_NODE = "missing_tool", "missing_deps", "wrong_node"
FATAL_KINDS = (MISSING_VAR, EXPIRED_LOGIN, PORT_IN_USE, WRONG_SCRIPT, MISSING_TOOL, MISSING_DEPS, WRONG_NODE)
MAX_LINE = 220
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_NAME = r"[`'\"]?([A-Za-z_][A-Za-z0-9_]*)[`'\"]?"
# A line that opens with a level below "error" says how it feels about itself: `WARNING: X is not set`, `[WARN] ...`,
# `npm warn ...`, `deprecated ...`, `info ...`, with or without a time in front. It is never the line that stops an app.
_LEVEL = re.compile(r"^\s*(?:[\d:.,TZ+/\-]+\s+)?(?:[\[(<]\s*)?(?:(?:npm|pnpm|yarn|bun)\s+)?"
                    r"(?:⚠️?|\(!\)|warn(?:ing)?|deprecat\w*|info|debug|notice|trace|verbose)(?![A-Za-z0-9_])", re.I)
# A line that says the app goes on without the thing: it is information, whatever words it uses for the lack.
_SOFT = re.compile(r"defaulting to|using (?:the )?default|falling back|fallback|continuing|skipping|will be skipped|is optional|"
                   r"not required|deploying without|running without|proceeding without|disabled|"
                   r"port \d+ is (?:already )?in use,? (?:trying|using)|trying (?:another|a different|\d+)|using \d+ instead", re.I)
LABELS = {"missing_variable": "missing variable", "missing_file": "missing file", "expired_login": "expired login",
          "service_down": "service not up", "port_in_use": "port in use", "wrong_script": "wrong script", "other": "error",
          "other_port": "wrong port", "ipv6_only": "IPv6 only", "missing_tool": "tool not installed",
          "missing_deps": "package not installed", "wrong_node": "wrong Node version"}
_NOISE = re.compile(r"unsupported file type|deprecat|\bwarn(?:ing)?\b|experimental|\[vite\].*(?:optimiz|hmr)|npm notice|"
                    r"update available|browserslist|source ?map", re.I)

# (kind, pattern, group holding the NAME or "" when there is none), most specific first.
_RULES = (
    (MISSING_VAR, re.compile(r"missing (?:required )?env(?:ironment)?(?: variable)?s?\b[:\s]+" + _NAME, re.I), 1),
    (MISSING_VAR, re.compile(r"env(?:ironment)? variable " + _NAME + r" (?:is |was )?(?:not set|required|missing|undefined|not defined)", re.I), 1),
    (MISSING_VAR, re.compile(r"\b([A-Z][A-Z0-9_]{2,}) (?:is |was )?(?:not set|required but|is required|is missing|is undefined|not defined)"), 1),
    (MISSING_VAR, re.compile(r"(?:undefined|missing|empty) (?:env )?(?:variable|value) " + _NAME, re.I), 1),
    (EXPIRED_LOGIN, re.compile(r"token is expired|sso session|aws sso login|expiredtoken|security token .*expired|"
                               r"unable to locate credentials|could not load credentials", re.I), 0),
    (PORT_IN_USE, re.compile(r"EADDRINUSE|address already in use|port \d+ is (?:already )?in use", re.I), 0),
    (SERVICE_DOWN, re.compile(r"ECONNREFUSED|connection refused|could not connect to (?:server|database)|"
                              r"is the server running|connect ETIMEDOUT", re.I), 0),
    (MISSING_FILE, re.compile(r"ENOENT[^'\"]*[`'\"]([^`'\"]+)[`'\"]|no such file or directory[:,]?\s*[`'\"]?([^\s`'\"]+)|"
                              r"cannot find module [`'\"](/[^`'\"]+)[`'\"]", re.I), 1),
    (WRONG_NODE, re.compile(r"ERR_PNPM_UNSUPPORTED_ENGINE|unsupported engine|the engine [\"']?node[\"']? is incompatible|"
                            r"requires node(?:\.js)?(?: version)? ?[<>=^~v\d]|node(?:\.js)? version [<>=^~v\d][\w.<>=^~ ]* is required|"
                            r"you are using node(?:\.js)? v?\d", re.I), 0),
    (MISSING_TOOL, re.compile(r"(?:^|[\s:])([\w@./+-]+): (?:command )?not found|spawn ([\w@./+-]+) ENOENT|"
                              r"executable file not found|is not recognized as an internal or external command", re.I), 1),
    (MISSING_DEPS, re.compile(r"cannot find (?:module|package) [`'\"]([^`'\"./][^`'\"]*)[`'\"]|"
                              r"failed to resolve import [`'\"]([^`'\"./][^`'\"]*)[`'\"]|"
                              r"module not found: error: can't resolve [`'\"]([^`'\"./][^`'\"]*)[`'\"]|"
                              r"could not resolve [`'\"]([^`'\"./][^`'\"]*)[`'\"]", re.I), 1),
    (WRONG_SCRIPT, re.compile(r"missing script[:\s]+" + _NAME + r"|ERR_PNPM_NO_SCRIPT|unknown command|"
                              r"no such (?:script|target)|No rule to make target", re.I), 0),
)
_GENERIC = re.compile(r"\b(error|fatal|exception|failed|cannot|unable)\b", re.I)


def benign(line: str) -> bool:
    """True for a line that is a warning, a deprecation or plain information: it never says why an app did not start."""
    return bool(_LEVEL.match(line))


@dataclass(frozen=True)
class Finding:
    kind: str
    line: str  # the line that matters, redacted and cut short
    name: str = ""  # a variable's name or a path: never a value

    def as_dict(self) -> dict:
        return {"kind": self.kind, "line": self.line, "name": self.name}

    @property
    def label(self) -> str:
        """The kind in words, so a reader can see what the line was taken for."""
        return LABELS.get(self.kind, self.kind)


def clean(text: str, secrets=()) -> str:
    """The text with colour codes gone, each value in `secrets` taken out, and what looks like a credential redacted. The
    secrets are values the caller holds only to keep them out of what is shown and stored."""
    text = _ANSI.sub("", str(text or ""))
    for value in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        text = text.replace(value, REDACTED)
    return redact(text)


def _line(raw: str) -> str:
    raw = " ".join(raw.split())
    return raw if len(raw) <= MAX_LINE else raw[: MAX_LINE - 1].rstrip() + "…"


def find(log: str, secrets=()) -> Finding | None:
    """The finding for a start log, or None when nothing in it names a problem. Noise is skipped; the first line that matches
    the most specific rule wins, and a rule beats the generic "an error happened" fallback."""
    lines = [l for l in clean(log, secrets).splitlines() if l.strip() and not benign(l)]
    if not lines:
        return None
    for kind, pattern, group in _RULES:
        for line in lines:
            if _NOISE.search(line) and not pattern.search(line):
                continue
            m = pattern.search(line)
            if not m:
                continue
            if kind != MISSING_VAR and _NOISE.search(line):
                continue
            if kind in (MISSING_VAR, EXPIRED_LOGIN, PORT_IN_USE) and _SOFT.search(line):
                continue
            name = ""
            if group:
                name = next((g for g in m.groups() if g), "")
                if kind == MISSING_VAR and name.lower() in ("variable", "variables", "environment", "env"):
                    continue
            return Finding(kind, _line(line), name.strip())
    for line in reversed(lines):  # the last real error is nearer the cause than the first warning
        if _GENERIC.search(line) and not _NOISE.search(line) and not _SOFT.search(line):
            return Finding(OTHER, _line(line))
    return None


FIXES = {
    MISSING_VAR: "Set `{name}` (in your environment or the app's `.env.local`).",
    MISSING_FILE: "`{name}` is not in this checkout.",
    EXPIRED_LOGIN: "Sign in again (for AWS SSO: `aws sso login --profile <name>`).",
    SERVICE_DOWN: "Start the service the app connects to (a database or a container), then try again.",
    PORT_IN_USE: "Another program is using the port: stop it, or let Pokepod pick a free port.",
    WRONG_SCRIPT: "That script is not the way to run this app: try the next one.",
    MISSING_TOOL: ("`{name}` is not installed here: install the repo's dependencies in this checkout (`pnpm install`, `yarn "
                   "install` or `npm install`), or install the tool."),
    MISSING_DEPS: "The package `{name}` is not installed in this checkout: install the repo's dependencies, then try again.",
    WRONG_NODE: ("The repo asks for a different Node version than the one Pokepod runs with: switch to the version in its "
                 "`.nvmrc` or `engines` (`nvm use`, `fnm use` or `volta pin`), then start Pokepod from that terminal."),
    "other_port": ("It ignored the port it was given and listens on its own: pass the port to the server inside the quoted "
                   "command, for example `sst bind \"astro dev --port {{port}} --host 127.0.0.1\"`."),
    "ipv6_only": "It listens on the IPv6 loopback only: start it with `--host 127.0.0.1`.",
    OTHER: "",
}


_BUILD_OUTPUT = re.compile(r"(?:^|/)(?:dist|build|out|lib|\.next|\.output|\.svelte-kit|\.astro|\.nuxt|generated)(?:/|$)")


def fix_for(finding: Finding) -> str:
    said = FIXES.get(finding.kind, "").format(name=finding.name or "it")
    if finding.kind == MISSING_FILE and _BUILD_OUTPUT.search(finding.name or ""):
        return said + " It looks like build output: run the repo's build step before starting the app."
    return said


def fatal(log: str) -> Finding | None:
    """A finding that cannot clear up by waiting: the app is still running but has said what is wrong. Only the specific
    kinds count, never the generic fallback, so a noisy but healthy start is not cut short."""
    found = find(log)
    return found if found and found.kind in FATAL_KINDS else None
