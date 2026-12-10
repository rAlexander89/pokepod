"""The untracked files of a repo that a ticket's checkout may need: env files, a registry login (`.npmrc`, `.yarnrc.yml`) and
certificates. Which exist, which setting NAMES they hold, and (only to keep them out of what is shown and stored) the values.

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

from pokepod.domain.workspace import credential_files

LINK, COPY, NO, ASK = "link", "copy", "no", "ask"
# what `git ls-files` is asked for: every kind a person may be asked to carry
_GLOBS = (":(glob)**/.env*", ":(glob)**/.npmrc", ":(glob)**/.yarnrc", ":(glob)**/.yarnrc.yml", ":(glob)**/.yarnrc.yaml",
          ":(glob)**/.pnpmrc", ":(glob)**/*.pem", ":(glob)**/*.crt", ":(glob)**/*.cer", ":(glob)**/*.ca-bundle",
          ":(exclude,glob)**/node_modules/**")


def is_env_name(path: str) -> bool:
    return credential_files.is_env_name(path)


def kind(path: str) -> str:
    return credential_files.kind(path)


def safe_path(path: str) -> bool:
    """A path inside the repo: relative, no `..`, nothing under `.git` or `node_modules`."""
    parts = Path(path).parts
    return bool(parts) and not os.path.isabs(path) and ".." not in parts and ".git" not in parts and "node_modules" not in parts


def _listed(repo: str, run=subprocess.run) -> list[str]:
    """Untracked files of the kinds a person may be asked about: the git-ignored ones (a `.env.local`) and the ones git
    has simply never been told about (a `.npmrc` nobody ignored)."""
    found: set[str] = set()
    for flags in (["--ignored"], []):
        try:
            done = run(["git", "ls-files", "--others", *flags, "--exclude-standard", "--", *_GLOBS],
                       cwd=os.path.expanduser(repo), capture_output=True, text=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if not done.returncode:
            found.update(done.stdout.splitlines())
    return sorted(p for p in found if credential_files.kind(p) and safe_path(p))


def untracked(repo: str, run=subprocess.run) -> list[str]:
    """The files that exist in the main checkout, are not tracked by git (so a worktree does not get them), and may be offered
    to the person to carry: env files, a registry login, certificates. A file for production, or a private key, is not here:
    see `refused`."""
    return [p for p in _listed(repo, run) if not _refused(repo, p)]


def refused(repo: str, run=subprocess.run) -> list[dict]:
    """[{path, why}] for the untracked files that are never carried (production, private keys): shown, so the person knows."""
    out = []
    for p in _listed(repo, run):
        why = _refused(repo, p)
        if why:
            out.append({"path": p, "why": why})
    return out


def _refused(repo: str, path: str) -> str:
    text = _read(Path(os.path.expanduser(repo)) / path) if credential_files.kind(path) == credential_files.CERT else ""
    return credential_files.refusal(path, text)


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")[:50_000]
    except OSError:
        return ""


def names(repo: str, path: str) -> list[str]:
    """The setting names in one file (no values): variables in an env file, keys in a registry login file."""
    if not safe_path(path):
        return []
    return credential_files.names(path, _read(Path(os.path.expanduser(repo)) / path))


def secret_values(repo: str, paths: list[str]) -> set[str]:
    """The values in these files, held only to be taken out of text before it is shown or kept."""
    out: set[str] = set()
    for path in paths:
        if safe_path(path):
            out |= credential_files.values(path, _read(Path(os.path.expanduser(repo)) / path))
    return out


def carry(repo: str, tree: str, decisions: dict) -> list[dict]:
    """Put each approved file from the main checkout into the worktree at `tree`, at the same path. A symlink unless the
    decision is `copy`. Files not approved are never carried. Nothing is overwritten. Returns [{path, how}] for what was done."""
    done: list[dict] = []
    root, target = Path(os.path.expanduser(repo)), Path(tree)
    for path, how in sorted((decisions or {}).items()):
        if how not in (LINK, COPY) or not safe_path(path) or not credential_files.kind(path) or _refused(repo, path):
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
