"""What `run_command` will and will not run. Pure: it reads a command string and says "run these argvs" or "denied: why".

The command is parsed into argv with shlex and every decision is made on the argv, never on the raw string. Order:

  1. the role may have the tool at all (dev, performance, QA), and a person has allowed something for it;
  2. the string has no newline, no `$`, no backtick, and no operator but `&&` (chains: each part is judged alone);
  3. each part passes the ALWAYS-DENIED rules, which no allowlist entry can lift;
  4. each part matches an allowlist pattern, argv token by argv token.

Paths are judged after resolving them (`realpath` is handed in, so symlinks count). This module cannot run anything and
holds no state; the adapter that runs the argvs lives in `pokepod.adapters.runner.shell`.
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shlex
from dataclasses import dataclass
from typing import Callable, Iterable

from pokepod.domain.shared.roles import SHELL_ROLES

ELIGIBLE_ROLES = SHELL_ROLES  # the roles that edit or run code (dev, performance, qa); every other role never gets a shell
DEFAULT_TIMEOUT = 600  # seconds, per command
MAX_COMMAND_CHARS = 2000
MAX_STEPS = 6  # parts in one `a && b && c` chain

HOW_TO_ENABLE = ("run_command is off for the {role} role: no command is allowed yet. A person turns it on in pokepod: "
                 "Settings > Agent commands, add a command pattern for {role} (for example 'pnpm lint'), or accept a preset.")

# --- what no allowlist entry can lift ---------------------------------------------------------------------------

# Refused wherever they appear in the command (so `pnpm exec curl` is refused too).
NETWORK_TOOLS = ("curl", "wget", "ssh", "scp", "sftp", "nc", "ncat", "netcat", "telnet", "ftp", "rsync", "socat")
ELEVATION_TOOLS = ("sudo", "doas", "su", "chown", "chgrp")
# Refused as the program. Each one runs other commands (or dumps the environment), which would walk around the policy.
WRAPPER_PROGRAMS = ("sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "env", "printenv", "xargs", "nohup", "exec",
                    "eval", "command", "builtin", "source", "setsid", "time", "timeout", "nice", "ionice", "script", "watch",
                    "osascript", "open", "launchctl", "sandbox-exec", "docker", "podman", "kubectl", "aws", "gcloud", "az",
                    "gh", "glab", "crontab", "at")
SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".netrc")
GIT_NEVER = {  # subcommand -> why; refused even when a person allows `git *`
    "push": "git push is never allowed: only the dispatch service pushes, and a person presses the button",
    "remote": "git remote is never allowed: the remotes are not the agent's to change",
    "config": "git config is never allowed: the config is shared with the real checkout",
    "fetch": "git fetch is never allowed: nothing here talks to a remote",
    "pull": "git pull is never allowed: nothing here talks to a remote",
    "worktree": "git worktree is never allowed: worktrees belong to pokepod",
    "filter-branch": "git filter-branch is never allowed: it rewrites history",
    "filter-repo": "git filter-repo is never allowed: it rewrites history",
    "clone": "git clone is never allowed: nothing here talks to a remote",
    "ls-remote": "git ls-remote is never allowed: nothing here talks to a remote",
    "submodule": "git submodule is never allowed: it reaches remotes",
    "update-ref": "git update-ref is never allowed: refs change only through the commit tools",
    "symbolic-ref": "git symbolic-ref is never allowed: refs change only through the commit tools",
    "reflog": "git reflog is never allowed: history changes only through the commit tools",
    "gc": "git gc is never allowed: it deletes objects the real checkout shares",
    "prune": "git prune is never allowed: it deletes objects the real checkout shares",
}
GIT_READ_ONLY = ("status", "log", "diff", "show", "ls-files", "ls-tree", "rev-parse", "blame", "grep", "describe", "shortlog",
                 "cat-file", "rev-list", "name-rev", "diff-tree", "merge-base", "show-ref", "diff-index", "diff-files")
GIT_GLOBAL_OK = ("--no-pager", "--no-optional-locks", "-P")  # the only options allowed before the subcommand
GIT_BAD_OPTIONS = ("--output", "-O", "--open-files-in-pager", "--ext-diff", "--exec", "--upload-pack", "--receive-pack",
                   "--textconv", "--no-index")  # each writes a file, runs a program, or reads outside the repo
GIT_BRANCH_LISTING = ("--show-current", "--list", "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose",
                      "--contains", "--merged", "--no-merged")

_OPERATOR = re.compile(r"^[();<>|&]+$")
_URL = re.compile(r"(://|^[\w.-]+@[\w.-]+:)")


class Denied(Exception):
    """The command is refused. The message is what the agent is told."""


@dataclass(frozen=True)
class Rule:
    """One allowlist entry: an argv pattern (a final `*` token means any further arguments) and whether it may use the network."""
    pattern: str
    network: bool = False


@dataclass(frozen=True)
class Step:
    argv: tuple[str, ...]
    network: bool  # the matching entry says it needs the network
    pattern: str


@dataclass(frozen=True)
class Grant:
    """What one run may do with run_command: the entries a person allowed for its role, its time limit, and the files
    (the pokepod database and config) no command may touch."""
    rules: tuple[Rule, ...] = ()
    timeout: float = DEFAULT_TIMEOUT
    protected: tuple[str, ...] = ()


def rules_to_json(rules: Iterable[Rule]) -> str:
    return json.dumps([{"pattern": r.pattern, "network": r.network} for r in rules])


def rules_from_json(raw: str) -> tuple[Rule, ...]:
    """The entries in the gateway's environment. Anything unreadable is no entries at all: the tool stays off."""
    try:
        items = json.loads(raw or "[]")
        return tuple(Rule(str(i["pattern"]), i.get("network") is True) for i in items)
    except (ValueError, TypeError, KeyError, AttributeError):
        return ()


@dataclass(frozen=True)
class Plan:
    steps: tuple[Step, ...]


def can_have_run_command(role: str) -> bool:
    return str(role) in ELIGIBLE_ROLES


# --- parsing ----------------------------------------------------------------------------------------------------

def _tokens(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # a # is an ordinary character: what is checked is exactly what runs
    try:
        return list(lexer)
    except ValueError as e:  # an unbalanced quote
        raise Denied(f"the command could not be read as arguments ({e}); quote it properly") from None


def split_chain(command: str) -> list[tuple[str, ...]]:
    """The argv of each part of `a && b`. Refuses anything else that joins or redirects commands."""
    if not command or not command.strip():
        raise Denied("the command is empty")
    if len(command) > MAX_COMMAND_CHARS:
        raise Denied(f"the command is longer than {MAX_COMMAND_CHARS} characters")
    if any(c in command for c in "\n\r\0"):
        raise Denied("a newline in a command is never allowed: one command per call (join with && if each part is allowed)")
    if "`" in command or "$" in command:
        raise Denied("command substitution and variable expansion (`...`, $(...), $VAR) are never allowed: there is no shell, "
                     "give the real arguments")
    parts: list[list[str]] = [[]]
    for tok in _tokens(command):
        if _OPERATOR.match(tok):
            if tok == "&&":
                parts.append([])
                continue
            raise Denied(f"{tok!r} is never allowed: no redirection, pipe, background or other chaining; "
                         "only && between commands that are each allowed")
        parts[-1].append(tok)
    if any(not p for p in parts):
        raise Denied("an empty command next to && (a chain is `a && b`)")
    if len(parts) > MAX_STEPS:
        raise Denied(f"a chain may have at most {MAX_STEPS} commands")
    return [tuple(p) for p in parts]


def parse_pattern(pattern: str) -> tuple[str, ...]:
    """A pattern's argv tokens; ValueError (with why) when it is not a plain command."""
    try:
        parts = split_chain(pattern)
    except Denied as e:
        raise ValueError(str(e)) from None
    if len(parts) != 1:
        raise ValueError("a pattern is one command; add each command of a chain as its own pattern")
    return parts[0]


# --- the always-denied rules --------------------------------------------------------------------------------------

def _base(token: str) -> str:
    return posixpath.basename(token).lower()


def _short_flags(args: Iterable[str]) -> str:
    return "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))


def _git(argv: tuple[str, ...], key: str, strict: bool = True) -> None:
    args = list(argv[1:])
    while args and args[0].startswith("-"):
        if args[0] not in GIT_GLOBAL_OK:
            raise Denied(f"git option {args[0]!r} before the subcommand is never allowed: it can point git at another "
                         "repository or config")
        args.pop(0)
    if not args:
        return  # `git` alone (or a pattern `git *`) names no subcommand: nothing to refuse yet
    sub, rest = args[0], args[1:]
    if sub in GIT_NEVER:
        raise Denied(GIT_NEVER[sub])
    if not strict:
        return  # judging a pattern, not a command: only what no command could ever be allowed to do
    if sub == "branch":
        flags = [a for a in rest if a.startswith("-")]
        bad = [a for a in flags if a not in GIT_BRANCH_LISTING]
        if bad:
            raise Denied(f"git branch {bad[0]} is never allowed: branches are created, changed and deleted by pokepod only "
                         "(deleting with -d or -D is never allowed)")
        if [a for a in rest if not a.startswith("-")] and "--list" not in rest:
            raise Denied("git branch NAME is never allowed: it creates a branch; only listing is allowed")
        return
    if sub in ("checkout", "switch"):
        if rest != [f"pp-{key}"]:
            raise Denied(f"git {sub} is only allowed to this ticket's own branch, pp-{key}, and nothing else "
                         "(no -b, no paths: use the Edit tool for files)")
        return
    if sub not in GIT_READ_ONLY:
        raise Denied(f"git {sub} is not allowed here: git work goes through the dedicated tools (commit, reword_commit, "
                     "squash_branch, get_diff). Only read-only git commands run: " + ", ".join(GIT_READ_ONLY[:8]) + ", ...")
    for a in rest:
        if a == "--" or not a.startswith("-"):
            continue
        if any(a == b or a.startswith(b + "=") or (b == "-O" and a.startswith("-O")) for b in GIT_BAD_OPTIONS):
            raise Denied(f"git {sub} {a.split('=')[0]} is never allowed: it writes a file, runs a program or reads outside "
                         "the repository")


def check_program(argv: tuple[str, ...], key: str = "", strict: bool = True) -> None:
    """The always-denied rules that look only at the argv's words. Nothing an allowlist says changes the answer."""
    program = _base(argv[0])
    for i, tok in enumerate(argv):
        if i and "/" in tok:
            continue  # an argument that is a path (src/ssh) is judged by the path rules, not as a program name
        b = _base(tok)
        if b in NETWORK_TOOLS:
            raise Denied(f"{b} is never allowed: the network is not for agents to reach by hand")
        if b in ELEVATION_TOOLS:
            raise Denied(f"{b} is never allowed: no elevated rights, and no changing owners")
    if "=" in argv[0]:
        raise Denied("setting environment variables in front of a command is never allowed")
    if program in WRAPPER_PROGRAMS:
        why = "dumping the environment" if program in ("env", "printenv") else "running another command through it"
        raise Denied(f"{program} is never allowed: {why} would walk around this policy")
    if program == "git":
        _git(argv, key, strict)
    if program == "chmod" and ("--recursive" in argv or "R" in _short_flags(argv[1:])):
        raise Denied("chmod -R is never allowed")


def _secret_in(token: str) -> str | None:
    """The secret place a token names, if it does: ~/.ssh and the like, the harness's own config."""
    parts = [p for p in re.split(r"[/\\]", token) if p]
    for i, p in enumerate(parts):
        if p in SECRET_DIRS:
            return f"~/{p}"
        if p == ".config" and parts[i + 1:i + 2] == ["gh"]:
            return "~/.config/gh"
        if p == ".git":
            return ".git"
    if parts and parts[-1] == "workflow.json":
        return "the pokepod config (workflow.json)"
    return None


KEY_VALUE = re.compile(r"^[A-Za-z_][\w.\-]*=(.*)$", re.S)  # dd's of=/tmp/x, make's OUT=../x: a name, then a value


def _candidates(token: str) -> list[str]:
    """The path-like strings inside one argument: the argument itself, or the value of --opt=value, of NAME=value, or of -I/path."""
    if not token.startswith("-") and (kv := KEY_VALUE.match(token)):
        return [kv.group(1)] if kv.group(1) else []
    if token.startswith("-"):
        if "=" in token:
            return [token.split("=", 1)[1]]
        if not token.startswith("--"):
            for i in range(1, len(token)):
                rest = token[i:]
                if rest.startswith(("/", "~", "../")) or rest == "..":
                    return [rest]
        return []
    return [token]


def _pathlike(c: str) -> bool:
    return bool(c) and (c.startswith(("/", "~")) or "/" in c or c in (".", "..") or "\\" in c)


def check_paths(argv: tuple[str, ...], *, worktree: str, realpath: Callable[[str], str], protected: Iterable[str] = (),
                network: bool = False) -> None:
    """Every path an argument names must resolve inside the worktree, and none may be a secret place."""
    lexical = posixpath.normpath(worktree)
    root = realpath(worktree)
    guarded = [realpath(p) for p in protected if p]

    def under(p: str, base: str) -> bool:
        return p == base or p.startswith(base.rstrip("/") + "/")

    for tok in argv:
        for c in _candidates(tok):
            if not c:
                continue
            secret = _secret_in(c)
            if secret:
                what = ("the git metadata (.git), which the worktree shares with the real checkout" if secret == ".git"
                        else f"reading or writing {secret}")
                raise Denied(f"{what} is never allowed (argument {tok!r})")
            if _URL.search(c):
                if not network:
                    raise Denied(f"{c!r} reaches the network, and this command pattern has no network access: a person "
                                 "marks a pattern 'needs network' in Settings > Agent commands")
                continue
            if c.startswith("~"):
                raise Denied(f"{c!r} is a home-directory path, which is outside the worktree")
            joined = c if c.startswith("/") else posixpath.join(lexical, c)  # not tidied: the OS follows a symlink before a ..
            if _pathlike(c):
                tidy = posixpath.normpath(joined)
                if not (under(tidy, lexical) or under(tidy, root)):
                    raise Denied(f"{c!r} is outside the worktree (.. and absolute paths cannot leave it)")
            real = realpath(joined)
            if any(under(real, g) for g in guarded):
                raise Denied(f"{c!r} is the pokepod database or config: never allowed")
            if not under(real, root):
                raise Denied(f"{c!r} resolves outside the worktree (a symlink that leaves it): never allowed")
            inner = _secret_in(real[len(root):])  # what the path is called inside the worktree
            if inner:
                raise Denied(f"{c!r} is {inner}: never allowed")
    if _base(argv[0]) == "rm":
        for t in (a for a in argv[1:] if not a.startswith("-")):
            if realpath(t if t.startswith("/") else posixpath.join(lexical, t)) == root:
                raise Denied("rm of the worktree itself is never allowed")


# --- the allowlist -------------------------------------------------------------------------------------------------

def _matches(argv: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    if pattern and pattern[-1] == "*":
        head = pattern[:-1]
        return len(argv) >= len(head) and all(fnmatch.fnmatchcase(a, p) for a, p in zip(argv, head))
    return len(argv) == len(pattern) and all(fnmatch.fnmatchcase(a, p) for a, p in zip(argv, pattern))


def validate_pattern(pattern: str) -> str:
    """The pattern as stored, or ValueError saying why a person cannot add it. A pattern an always-denied rule would
    refuse is turned away here too, so the list never holds an entry that looks like permission and is not."""
    tokens = parse_pattern(pattern)
    if any(c in tokens[0] for c in "*?["):
        raise ValueError("a pattern must name the program (for example 'pnpm lint' or 'make *'); only the arguments may use *")
    try:
        check_program(tuple(t for t in tokens if t != "*"), key="X", strict=False)
    except Denied as e:
        raise ValueError(str(e)) from None
    return " ".join(t if t == "*" else shlex.quote(t) for t in tokens)


def plan(command: str, *, role: str, key: str, rules: Iterable[Rule], worktree: str, realpath: Callable[[str], str],
         protected: Iterable[str] = ()) -> Plan:
    """The argvs to run for this command, or Denied. The checks run in the order in the module's docstring."""
    role = str(role)
    if not can_have_run_command(role):
        raise Denied(f"run_command is never available to the {role} role: only {', '.join(ELIGIBLE_ROLES)} can be granted it")
    rules = [r for r in rules if r.pattern.strip()]
    if not rules:
        raise Denied(HOW_TO_ENABLE.format(role=role))
    steps = []
    for argv in split_chain(command):
        check_program(argv, key)
        matched = []
        for r in rules:
            try:
                if _matches(argv, parse_pattern(r.pattern)):
                    matched.append(r)
            except ValueError:
                continue  # a pattern that is not a plain command never matches
        if not matched:
            shown = " ".join(argv)[:120]
            allowed = ", ".join(sorted({r.pattern for r in rules}))[:300]
            raise Denied(f"{shown!r} is not on the allowlist for {role}. Allowed: {allowed}. A person adds a pattern in "
                         "Settings > Agent commands")
        network = any(r.network for r in matched)
        check_paths(argv, worktree=worktree, realpath=realpath, protected=protected, network=network)
        steps.append(Step(argv, network, matched[0].pattern))
    return Plan(tuple(steps))


def person_plan(command: str, *, network: bool, worktree: str, realpath: Callable[[str], str],
                protected: Iterable[str] = ()) -> Plan:
    """The argvs for a command a person typed into a PokeRun plan. No allowlist: the person is the one allowing it. The
    rules no allowlist can lift still apply (no shell, no push, no network tools, nothing outside the checkout)."""
    steps = []
    for argv in split_chain(command):
        check_program(argv)
        check_paths(argv, worktree=worktree, realpath=realpath, protected=protected, network=network)
        steps.append(Step(argv, network, " ".join(argv)))
    return Plan(tuple(steps))


# --- the allowlist as a person edits it: one entry a line, `[network]` in front of one that may use the network --------------

NETWORK_MARK = "[network]"


def entries_from_text(text: str) -> list[dict]:
    """Entries from the Settings text box: [{pattern, network}]. A blank line is skipped."""
    entries = []
    for line in str(text).splitlines():
        line = line.strip()
        network = line.lower().startswith(NETWORK_MARK)
        if network:
            line = line[len(NETWORK_MARK):].strip()
        if line:
            entries.append({"pattern": line, "network": network})
    return entries


def entries_to_text(entries: Iterable[dict]) -> str:
    return "\n".join((NETWORK_MARK + " " if e.get("network") is True else "") + str(e.get("pattern", "")) for e in entries)


# --- presets: what a repo's own files suggest --------------------------------------------------------------------------

def presets_for(names: Iterable[str]) -> list[dict]:
    """Ready-made allowlist entries for the files at a repo's root: [{id, title, rules: [{pattern, network}]}]."""
    have = set(names)
    out = []
    if "package.json" in have:
        if "pnpm-lock.yaml" in have:
            tool, install = "pnpm", "pnpm install --frozen-lockfile"
        elif "yarn.lock" in have:
            tool, install = "yarn", "yarn install --frozen-lockfile"
        else:
            tool, install = "npm", "npm ci"
        run = f"{tool} run" if tool == "npm" else tool
        out.append({"id": "node", "title": f"Node ({tool}): install from the lockfile, lint, type-check, build",
                    "rules": [{"pattern": install, "network": True}] +
                             [{"pattern": f"{run} {s}", "network": False} for s in ("lint", "typecheck", "build")]})
    if any(n.endswith((".csproj", ".sln", ".slnx")) for n in have):
        out.append({"id": "dotnet", "title": "dotnet: restore, build, format check",
                    "rules": [{"pattern": "dotnet restore", "network": True}, {"pattern": "dotnet build *", "network": False},
                              {"pattern": "dotnet format --verify-no-changes", "network": False}]})
    if "Makefile" in have or "makefile" in have or "GNUmakefile" in have:
        out.append({"id": "make", "title": "make: build, lint, check",
                    "rules": [{"pattern": f"make {t}", "network": False} for t in ("build", "lint", "check")]})
    if "pyproject.toml" in have:
        out.append({"id": "python", "title": "Python: ruff, mypy, pytest (no network)",
                    "rules": [{"pattern": "python -m ruff check *", "network": False},
                              {"pattern": "python -m mypy *", "network": False},
                              {"pattern": "python -m pytest *", "network": False}]})
    return out
