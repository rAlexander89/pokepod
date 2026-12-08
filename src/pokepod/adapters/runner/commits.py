"""Correcting a ticket's own commits, safely: reword the tip, squash the branch, or add the ticket key where it is missing.

Pokepod's rule is that only dispatch pushes, and nothing is ever force-pushed. So a commit can be rewritten only while it is
local: on this ticket's own `pp-<KEY>` branch, in its own worktree, never one that has been pushed or has a pull request,
never during a merge or a rebase. Every operation goes through one guard.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from pokepod.adapters.workspace.git import default_branch
from pokepod.domain.delivery.branches import branch_for


ANY_TICKET_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")


class CommitError(RuntimeError):
    """A rewrite was refused, or failed. The message says why and what can be done."""


def with_key(key: str, message: str) -> str:
    """The message with the ticket key at the front, unless it already names it: every commit a branch adds carries the key."""
    return message if key in message else f"{key}: {message}"


class BranchRewriter:
    def __init__(self, worktree: Path | None, key: str):
        if worktree is None:
            raise CommitError("no worktree for this run")
        self._wt, self._key, self._branch = Path(worktree), key, branch_for(key)

    def _git(self, *args: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
        proc = subprocess.run(["git", *args], cwd=self._wt, capture_output=True, text=True, check=False,
                              env={**os.environ, **(env or {})})
        if check and proc.returncode != 0:
            raise CommitError(f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
        return proc

    def _exists(self, *ref: str) -> bool:
        return self._git("rev-parse", "--verify", "--quiet", *ref, check=False).returncode == 0

    def _in_progress(self) -> str | None:
        for name, what in (("MERGE_HEAD", "a merge"), ("REBASE_HEAD", "a rebase"), ("CHERRY_PICK_HEAD", "a cherry-pick"),
                           ("rebase-merge", "a rebase"), ("rebase-apply", "a rebase")):
            path = self._git("rev-parse", "--git-path", name).stdout.strip()
            if (self._wt / path).exists() or Path(path).exists():
                return what
        return None

    def _base(self) -> str:
        name = default_branch(self._wt)
        for ref in (f"refs/remotes/origin/{name}", f"refs/heads/{name}"):
            if self._exists(ref):
                return self._git("merge-base", ref, "HEAD").stdout.strip()
        raise CommitError(f"there is no {name} to compare this branch with")

    def guard(self) -> str:
        """Refuse unless this branch can be rewritten safely. Returns the commit the branch started from."""
        here = self._git("symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.strip()
        if here != self._branch:
            raise CommitError(f"this run is on {here or 'no branch'}, not {self._branch}: only {self._branch} can be rewritten")
        if self._exists(f"refs/remotes/origin/{self._branch}"):
            raise CommitError(f"{self._branch} has been pushed. Pokepod never rewrites a pushed branch (it never force-pushes), "
                              "so a person has to fix this on the pull request.")
        if (busy := self._in_progress()):
            raise CommitError(f"{busy} is in progress: finish or abort it before changing commits")
        if self._git("diff", "--name-only", "--diff-filter=U").stdout.strip():
            raise CommitError("there are unresolved conflicts: resolve them first")
        base = self._base()
        if self._git("rev-list", "--count", f"{base}..HEAD").stdout.strip() == "0":
            raise CommitError(f"{self._branch} has no commits of its own to change yet")
        return base

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").stdout.strip()

    def reword(self, message: str) -> tuple[str, str]:
        """Rewrite the tip commit's message (git commit --amend). Returns (old id, new id)."""
        self.guard()
        old = self.head()
        self._git("commit", "--amend", "-m", with_key(self._key, message))
        return old, self.head()

    def squash(self, message: str) -> tuple[str, str]:
        """Make every commit since main one commit with this message. Returns (old tip, new commit)."""
        base = self.guard()
        old = self.head()
        self._git("reset", "--soft", base)
        committed = self._git("commit", "-m", with_key(self._key, message), check=False)
        if committed.returncode != 0:
            self._git("reset", "--soft", old)  # put the branch back exactly as it was
            raise CommitError(f"could not commit the squash: {(committed.stderr or committed.stdout).strip()[-300:]}")
        return old, self.head()

    def missing_the_key(self) -> list[str]:
        """The subjects of the branch's own commits that lack the ticket key."""
        base = self._base()
        log = self._git("log", "--format=%s", f"{base}..HEAD").stdout.splitlines()
        return [s for s in log if s.strip() and self._key not in s]

    def add_the_key(self) -> int:
        """Put the ticket key on every commit of the branch that lacks it. Returns how many were changed (0 when none)."""
        base = self.guard()
        missing = self.missing_the_key()
        if not missing:
            return 0
        theirs = [s for s in missing if ANY_TICKET_KEY.search(s)]
        if theirs:  # a commit that names another ticket is not a forgotten key: it is another ticket's work on this branch
            raise CommitError(f"commit(s) that belong to another ticket are on this branch, starting with {theirs[0][:70]!r}: "
                              "they have to be removed, not renamed")
        if self._git("status", "--porcelain").stdout.strip():
            raise CommitError("there are uncommitted changes: commit or discard them first, then the commit messages can be fixed")
        script = ('m=$(cat); case "$m" in *"$POKEPOD_KEY"*) printf \'%s\\n\' "$m";; '
                  '*) printf \'%s: %s\\n\' "$POKEPOD_KEY" "$m";; esac')
        self._git("filter-branch", "-f", "--msg-filter", script, f"{base}..HEAD",
                  env={"POKEPOD_KEY": self._key, "FILTER_BRANCH_SQUELCH_WARNING": "1"})
        self._git("update-ref", "-d", f"refs/original/refs/heads/{self._branch}", check=False)  # filter-branch's backup
        return len(missing)
