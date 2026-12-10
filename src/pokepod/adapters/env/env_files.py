"""The env files of a repo: which exist untracked, which variable NAMES they hold, and (only to keep them out of what is shown
and stored) the values they hold.

`names` returns the part of each line before `=`. `secret_values` returns what is after it so a caller can take it out of a log
before the log is shown or kept: those values live in memory for the length of one call and are never returned to a person, an
agent, a record or a log. `carry` puts an approved file into a worktree: a symlink by default (one source), a copy when asked.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

_KEY = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", re.M)
_LINE = re.compile(r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=\s*(.*?)\s*$", re.M)
_SAMPLE = re.compile(r"\.(?:example|sample|template|dist|defaults?)$", re.I)
_ENV = re.compile(r"^\.env(?:\.[\w.-]+)?$")
LINK, COPY, NO, ASK = "link", "copy", "no", "ask"


def is_env_name(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return bool(_ENV.match(name)) and not _SAMPLE.search(name)


def safe_path(path: str) -> bool:
    """A path inside the repo: relative, no `..`, nothing under `.git` or `node_modules`."""
    parts = Path(path).parts
    return bool(parts) and not os.path.isabs(path) and ".." not in parts and ".git" not in parts and "node_modules" not in parts


def untracked(repo: str, run=subprocess.run) -> list[str]:
    """The env files that exist in the main checkout and are not tracked by git (so a worktree does not get them)."""
    try:
        done = run(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--", ":(glob)**/.env*"],
                   cwd=os.path.expanduser(repo), capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode:
        return []
    return sorted(p for p in done.stdout.splitlines() if is_env_name(p) and safe_path(p))


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")[:50_000]
    except OSError:
        return ""


def names(repo: str, path: str) -> list[str]:
    """The variable names in one env file (no values)."""
    if not safe_path(path):
        return []
    return sorted(set(_KEY.findall(_read(Path(os.path.expanduser(repo)) / path))))


def secret_values(repo: str, paths: list[str]) -> set[str]:
    """The values in these env files, held only to be taken out of text before it is shown or kept."""
    out: set[str] = set()
    for path in paths:
        if not safe_path(path):
            continue
        for raw in _LINE.findall(_read(Path(os.path.expanduser(repo)) / path)):
            value = raw.strip().strip("'\"")
            if len(value) >= 4:
                out.add(value)
                # a secret inside a longer value (a password in a connection string) is just as much one: its pieces too
                out.update(p for p in re.split(r"[:/@?&=,;\s'\"]+", value) if len(p) >= 6 and any(c.isdigit() for c in p))
    return out


def carry(repo: str, tree: str, decisions: dict) -> list[dict]:
    """Put each approved env file from the main checkout into the worktree at `tree`, at the same path. A symlink unless the
    decision is `copy`. Files not approved are never carried. Nothing is overwritten. Returns [{path, how}] for what was done."""
    done: list[dict] = []
    root, target = Path(os.path.expanduser(repo)), Path(tree)
    for path, how in sorted((decisions or {}).items()):
        if how not in (LINK, COPY) or not safe_path(path) or not is_env_name(path):
            continue
        source, dest = root / path, target / path
        if not source.is_file() or dest.exists() or dest.is_symlink():
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if how == COPY:
                shutil.copyfile(source, dest)
                dest.chmod(0o600)
            else:
                dest.symlink_to(source.resolve())
            done.append({"path": path, "how": how})
        except OSError:
            continue
    return done


def mirror(source_tree: str, tree: str, run=subprocess.run) -> list[dict]:
    """Give a second checkout of the same repo the env files a ticket's checkout already holds (the ones a person approved
    and `carry` put there): a link stays a link to the same source, a copy is copied. Used for the base side of a browser
    check, so the app before the change runs the way the app after it does. Only ignored `.env*` files, never overwritten."""
    done: list[dict] = []
    src, dest = Path(source_tree), Path(tree)
    for path in untracked(source_tree, run):
        source, target = src / path, dest / path
        if target.exists() or target.is_symlink():
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_symlink():
                target.symlink_to(os.path.realpath(source))
                done.append({"path": path, "how": LINK})
            elif source.is_file():
                shutil.copyfile(source, target)
                target.chmod(0o600)
                done.append({"path": path, "how": COPY})
        except OSError:
            continue
    return done
