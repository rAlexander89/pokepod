"""Fetch a checkout's dependencies before something needs them. An agent works in a fresh copy of the repo, which has
none of what git does not track, so tests and the app cannot run in it until this has."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

from pokepod.adapters.env.app_start import argv
from pokepod.domain.execution import find_tests, install_error, run_env

TIMEOUT = 900
_MANIFESTS = ("package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock",
              "bun.lockb", ".yarnrc.yml", "pnpm-workspace.yaml", "pyproject.toml", "poetry.lock", "pdm.lock", "requirements.txt",
              "requirements-dev.txt", "setup.py", "Gemfile", "Gemfile.lock", "mix.exs", "mix.lock")


class InstallFailed(RuntimeError):
    """The install did not finish. `why` names the cause when the output shows one (a registry login, a Node version, a
    lockfile); `command` and `tail` say what ran and what it printed."""

    def __init__(self, message: str, *, command: str = "", tail: str = "", why: install_error.Why | None = None):
        super().__init__(message)
        self.command, self.tail, self.why = command, tail, why


def environment(base: dict | None = None) -> dict:
    """What an install runs in: not a terminal, and told not to ask. Corepack would otherwise stop to ask before it downloads
    the package manager a repo names, and add a `packageManager` line to package.json that the agent then commits."""
    env = run_env.without_pokepod(os.environ if base is None else base)
    env.update({"COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "COREPACK_ENABLE_AUTO_PIN": "0", "NO_COLOR": "1",
                "ADBLOCK": "1", "DISABLE_OPENCOLLECTIVE": "1"})
    return env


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
    command = command or find_tests.install(names, lambda name: _text(worktree / name))
    if not command:
        return
    venv = ".venv" in command
    node = "package.json" in names
    if node and _would_be_committed(worktree, "node_modules"):
        raise InstallFailed("not installing: node_modules is not ignored by git, so an agent's commit would take it in. "
                            "Add node_modules to .gitignore.")
    wanted = _fingerprint(worktree, command, names)
    stamp = _stamp(worktree)
    if (stamp is not None and stamp.exists() and stamp.read_text() == wanted and (not node or "node_modules" in names)
            and (not venv or ".venv" in names)):
        return
    if venv and _would_be_committed(worktree, ".venv"):  # a virtualenv that ignores itself: an agent's commit never takes it in
        (worktree / ".venv").mkdir(exist_ok=True)
        (worktree / ".venv" / ".gitignore").write_text("*\n")
    try:
        done = subprocess.run(argv(command), cwd=worktree, capture_output=True, text=True, timeout=TIMEOUT,
                              check=False, stdin=subprocess.DEVNULL, env=environment())
    except (OSError, ValueError) as e:
        why = install_error.Why(install_error.NO_TOOL, f"`{command.split()[0] if command.strip() else command}` could not start",
                                install_error.FIXES[install_error.NO_TOOL]) if isinstance(e, OSError) else None
        raise InstallFailed(f"installing dependencies failed: `{command}` could not start: {e}", command=command,
                            tail=str(e), why=why) from None
    except subprocess.TimeoutExpired:
        raise InstallFailed(f"installing dependencies failed: `{command}` ran past {TIMEOUT} seconds", command=command) from None
    if done.returncode != 0:
        tail = (done.stdout + done.stderr)[-3000:]
        why = install_error.explain(done.stdout + "\n" + done.stderr)
        said = f"\nWhy: {why.line}\n{why.fix}".rstrip() if why and why.kind != install_error.OTHER else ""
        raise InstallFailed(f"installing dependencies failed: `{command}` exited {done.returncode}{said}\n{tail}",
                            command=command, tail=tail, why=why)
    if stamp is not None:
        stamp.write_text(wanted)


def _text(path: Path) -> str:
    try:
        return path.read_text(errors="replace")[:200_000]
    except OSError:
        return ""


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
