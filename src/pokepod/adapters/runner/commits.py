"""Correcting a ticket's own commits, safely: reword the tip, squash the branch, or add the ticket key where it is missing.
Every message is written to the repo's own commit rules.

Pokepod's rule is that only dispatch pushes, and nothing is ever force-pushed. So a commit can be rewritten only while it is
local: on this ticket's own `pp-<KEY>` branch, in its own worktree, never one that has been pushed or has a pull request,
never during a merge or a rebase. Every operation goes through one guard.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

from pokepod.adapters.workspace.git import default_branch, repo_rules
from pokepod.domain.delivery import commit_format
from pokepod.domain.delivery.branches import branch_for


ANY_TICKET_KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")


class CommitError(RuntimeError):
    """A rewrite was refused, or failed. The message says why and what can be done."""


def formatted(worktree: Path, key: str, message: str, style: str) -> tuple[str, str]:
    """(the message to commit, the rules applied). Refused, naming the rule, when it cannot be made to pass."""
    rules = repo_rules(worktree)
    made = commit_format.build(key, message, rules, style)
    if bad := commit_format.problems(key, made, rules, style):
        raise CommitError("not committed. The repo's commit rules refuse this message: " + "; ".join(bad) +
                          ". Pokepod adds the ticket trailer itself.")
    return made, "KEY: message, as set for this repo" if style == "key" else rules.summary()


class BranchRewriter:
    def __init__(self, worktree: Path | None, key: str, style: str = "conventional"):
        if worktree is None:
            raise CommitError("no worktree for this run")
        self._wt, self._key, self._branch, self._style = Path(worktree), key, branch_for(key), style
        self.last: tuple[str, str] = ("", "")  # the message last written, and the rules applied

    def _format(self, message: str) -> str:
        self.last = formatted(self._wt, self._key, message, self._style)
        return self.last[0]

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
        self._git("commit", "--amend", "-m", self._format(message))
        return old, self.head()

    def squash(self, message: str) -> tuple[str, str]:
        """Make every commit since main one commit with this message. Returns (old tip, new commit)."""
        base = self.guard()
        old = self.head()
        made = self._format(message)  # refused before the branch is touched
        self._git("reset", "--soft", base)
        committed = self._git("commit", "-m", made, check=False)
        if committed.returncode != 0:
            self._git("reset", "--soft", old)  # put the branch back exactly as it was
            raise CommitError(f"could not commit the squash: {(committed.stderr or committed.stdout).strip()[-300:]}")
        return old, self.head()

    def _messages(self, base: str) -> list[str]:
        log = self._git("log", "--format=%B%x00", f"{base}..HEAD").stdout
        return [m.strip() for m in log.split("\0") if m.strip()]

    def missing_the_key(self) -> list[str]:
        """The subjects of the branch's own commits that name the ticket nowhere, subject or trailer."""
        return [m.split("\n", 1)[0] for m in self._messages(self._base()) if self._key not in m]

    def add_the_key(self) -> int:
        """Name the ticket on every commit of the branch that lacks it. Returns how many were changed (0 when none)."""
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
        rules = repo_rules(self._wt)
        with tempfile.TemporaryDirectory() as tmp:
            # each new message is written ahead, named by its commit, so filter-branch runs nothing but cat
            for sha in self._git("rev-list", f"{base}..HEAD").stdout.split():
                message = self._git("log", "-1", "--format=%B", sha).stdout.strip()
                if self._key not in message:
                    message = commit_format.build(self._key, message, rules, self._style)
                (Path(tmp) / sha).write_text(message + "\n")
            self._git("filter-branch", "-f", "--msg-filter", 'cat "$POKEPOD_MESSAGES/$GIT_COMMIT"', f"{base}..HEAD",
                      env={"POKEPOD_MESSAGES": tmp, "FILTER_BRANCH_SQUELCH_WARNING": "1"})
        self._git("update-ref", "-d", f"refs/original/refs/heads/{self._branch}", check=False)  # filter-branch's backup
        return len(missing)
