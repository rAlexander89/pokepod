"""A throwaway checkout of the repo at one commit, for an eval run. It is its own git worktree on no branch, so nothing an
agent does there reaches a ticket's branch or the main checkout, and it is removed when the run ends."""

from __future__ import annotations

import contextlib
import subprocess
import tempfile
from pathlib import Path
from typing import Iterator


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout


class ScratchTrees:
    def __init__(self, repo: Path, parent: Path):
        self._repo, self._parent = Path(repo), Path(parent)

    @contextlib.contextmanager
    def at(self, commit: str) -> Iterator[Path]:
        self._parent.mkdir(parents=True, exist_ok=True)
        tree = Path(tempfile.mkdtemp(prefix="eval-", dir=self._parent)) / "tree"
        _git(self._repo, "worktree", "add", "-q", "--detach", str(tree), commit)
        try:
            yield tree
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=self._repo, capture_output=True)

    def show(self, commit: str, name: str) -> str | None:
        """A file as it was at a commit; None when it did not exist there."""
        try:
            return _git(self._repo, "show", f"{commit}:{name}")
        except RuntimeError:
            return None


def run_tests(argv: list[str], tree: Path, timeout: float = 900) -> bool:
    """Whether the test command passes in the tree. A command that cannot start or runs too long counts as a failure."""
    try:
        return subprocess.run(argv, cwd=tree, capture_output=True, timeout=timeout).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False
