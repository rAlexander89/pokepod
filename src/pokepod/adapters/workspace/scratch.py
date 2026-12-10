"""A throwaway checkout of the repo at one commit, for an eval run. It is its own git worktree on no branch, so nothing an
agent does there reaches a ticket's branch or the main checkout, and it is removed when the run ends."""

from __future__ import annotations

import contextlib
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Iterator

from pokepod.adapters.env import app_start
from pokepod.adapters.runner import deps
from pokepod.domain.execution import run_env


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout


_WORKTREES = threading.Lock()  # git takes its own locks on the repo: two checkouts made or removed at once can collide


class ScratchTrees:
    def __init__(self, repo: Path, parent: Path):
        self._repo, self._parent = Path(repo), Path(parent)

    @contextlib.contextmanager
    def at(self, commit: str) -> Iterator[Path]:
        self._parent.mkdir(parents=True, exist_ok=True)
        tree = Path(tempfile.mkdtemp(prefix="eval-", dir=self._parent)) / "tree"
        with _WORKTREES:
            _git(self._repo, "worktree", "add", "-q", "--detach", str(tree), commit)
        try:
            yield tree
        finally:
            with _WORKTREES:
                subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=self._repo, capture_output=True)

    def resolve(self, ref: str) -> str:
        """The commit a branch name or commit id points at, so two arms start from the very same one."""
        try:
            return _git(self._repo, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
        except RuntimeError as e:
            raise ValueError(f"not a commit in this repo: {ref}") from e

    def snapshot(self, tree: Path, base: str) -> dict:
        """What the work changed against `base`, untracked files included: the diff and its per-file line counts. The checkout
        is left staged (it is thrown away). Files git is told to ignore are not part of it."""
        _git(tree, "add", "-A")
        return {"patch": _git(tree, "diff", "--cached", "--binary", base), "numstat": _git(tree, "diff", "--cached", "--numstat", base)}

    def show(self, commit: str, name: str) -> str | None:
        """A file as it was at a commit; None when it did not exist there."""
        try:
            return _git(self._repo, "show", f"{commit}:{name}")
        except RuntimeError:
            return None


def run_tests(argv: list[str], tree: Path, timeout: float = 900) -> bool:
    """Whether the test command passes in the tree. A command that cannot start or runs too long counts as a failure."""
    try:
        if argv and argv[0].startswith(".venv/"):  # a pip project: the checkout needs its own virtualenv first
            deps.ensure(tree)
        return subprocess.run(argv, cwd=tree, capture_output=True, timeout=timeout,
                              env=app_start.keep_to_itself(run_env.without_pokepod(os.environ), tree)).returncode == 0
    except (subprocess.TimeoutExpired, OSError, deps.InstallFailed):
        return False


def apply_patch(tree: Path, patch: str, message: str) -> None:
    """Apply a diff to a checkout and commit it there. Refuses (and changes nothing) when it does not apply cleanly."""
    check = subprocess.run(["git", "apply", "--check", "--index", "-"], cwd=tree, input=patch, capture_output=True, text=True)
    if check.returncode:
        raise RuntimeError("the change does not apply to that branch as it is now: " + (check.stderr.strip()[:300] or "git apply failed"))
    done = subprocess.run(["git", "apply", "--index", "-"], cwd=tree, input=patch, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[:300] or "git apply failed")
    committed = subprocess.run(["git", "commit", "-q", "-m", message], cwd=tree, capture_output=True, text=True)
    if committed.returncode:
        raise RuntimeError(committed.stderr.strip()[:300] or "git commit failed")
