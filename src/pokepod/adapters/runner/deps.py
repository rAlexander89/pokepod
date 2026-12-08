"""Fetch a checkout's dependencies before something needs them. An agent works in a fresh copy of the repo, which has
none of what git does not track, so tests and the app cannot run in it until this has."""

from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
from pathlib import Path

from pokepod.domain.execution import find_tests

TIMEOUT = 900
_MANIFESTS = ("package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
              "bun.lockb", "pyproject.toml", "poetry.lock", "Gemfile", "Gemfile.lock", "mix.exs", "mix.lock")


class InstallFailed(RuntimeError):
    pass


def ensure(worktree: Path, configured: str = "") -> None:
    """Install unless this checkout already has what its manifests ask for. `configured` is the command a person typed;
    "" finds one and "none" does nothing. Raises InstallFailed with the end of the output."""
    worktree = Path(worktree)
    command = configured.strip()
    if command == find_tests.OFF:
        return
    try:
        names = os.listdir(worktree)
    except OSError:
        return
    command = command or find_tests.install(names)
    if not command:
        return
    node = "package.json" in names
    if node and _would_be_committed(worktree, "node_modules"):
        raise InstallFailed("not installing: node_modules is not ignored by git, so an agent's commit would take it in. "
                            "Add node_modules to .gitignore.")
    wanted = _fingerprint(worktree, command, names)
    stamp = _stamp(worktree)
    if stamp is not None and stamp.exists() and stamp.read_text() == wanted and (not node or "node_modules" in names):
        return
    try:
        done = subprocess.run(shlex.split(command), cwd=worktree, capture_output=True, text=True, timeout=TIMEOUT,
                              check=False)
    except (OSError, ValueError) as e:
        raise InstallFailed(f"installing dependencies failed: `{command}` could not start: {e}") from None
    except subprocess.TimeoutExpired:
        raise InstallFailed(f"installing dependencies failed: `{command}` ran past {TIMEOUT} seconds") from None
    if done.returncode != 0:
        raise InstallFailed(f"installing dependencies failed: `{command}` exited {done.returncode}\n"
                            f"{(done.stdout + done.stderr)[-3000:]}")
    if stamp is not None:
        stamp.write_text(wanted)


def _would_be_committed(worktree: Path, folder: str) -> bool:
    # 0: ignored. 1: not ignored. Anything else: not a git checkout, so nothing is committed from it.
    return subprocess.run(["git", "check-ignore", "-q", folder + "/x"], cwd=worktree, capture_output=True,
                          check=False).returncode == 1


def _fingerprint(worktree: Path, command: str, names: list[str]) -> str:
    seen = hashlib.sha256(command.encode())
    for name in _MANIFESTS:
        if name in names:
            seen.update(name.encode() + b"\0" + (worktree / name).read_bytes())
    return seen.hexdigest()


def _stamp(worktree: Path) -> Path | None:
    """In the checkout's own git folder: nothing is added to the files being worked on."""
    found = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=worktree, capture_output=True, text=True,
                           check=False)
    return Path(found.stdout.strip()) / "pokepod-installed" if found.returncode == 0 else None
