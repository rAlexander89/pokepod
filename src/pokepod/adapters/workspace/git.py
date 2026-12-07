"""A git repository as a Workspace: one branch and worktree per ticket."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from pokepod.application.ports.delivery import Integration
from pokepod.domain.delivery.branches import OLD_PREFIX, PP_DEV, PREFIX, branch_for

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def run_git(argv: list[str], cwd: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)


class GitWorkspace:
    def __init__(self, repo: Path, runs_dir: Path | None = None, runner: Runner = run_git,
                 worktrees: Path | None = None):
        self._repo = Path(repo)
        self._worktrees = Path(worktrees) if worktrees is not None else (
            None if runs_dir is None else Path(runs_dir) / "worktrees")
        self._run = runner

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        proc = self._run(["git", *args], cwd or self._repo)
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout.strip()

    def _worktree(self, key: str) -> Path:
        if self._worktrees is None:
            raise RuntimeError("this workspace has no runs directory, so it has no worktrees")
        return self._worktrees / key

    def ensure_worktree(self, key: str, parent: str | None = None) -> Path:
        branch = branch_for(key)
        worktrees = self._worktrees.resolve() if self._worktrees is not None else self._worktree(key)
        path = worktrees / key
        if path.exists():
            return path
        worktrees.mkdir(parents=True, exist_ok=True)
        if self._git("branch", "--list", branch):
            self._git("worktree", "add", str(path), branch)
        elif parent and self._git("branch", "--list", branch_for(parent)):
            self._git("worktree", "add", "--no-track", "-b", branch, str(path), branch_for(parent))  # stacked
        else:
            base = "main"  # a repo with no hosted remote: its local main is the main
            if self._has_origin():
                self.fetch_main()  # a new ticket starts from the latest main, never an old copy
                base = "origin/main"
            self._git("worktree", "add", "--no-track", "-b", branch, str(path), base)
        return path

    def _has_origin(self) -> bool:
        return run_git(["git", "remote", "get-url", "origin"], self._repo).returncode == 0

    def fetch_main(self) -> None:
        """Fetch the org's main. Called when a branch is created, when a pull request is dispatched, and when an open pull
        request is behind main or conflicts with it."""
        fetch = self._run(["git", "fetch", "-q", "origin", "main"], self._repo)
        if fetch.returncode != 0:
            raise RuntimeError(f"could not fetch the latest main: {fetch.stderr.strip()[-200:]}")

    def bring_up_to_date(self, key: str) -> list[str]:
        """Check the ticket's branch against the latest main. [] when it still applies cleanly, and nothing changes.

        Otherwise main is merged into the ticket's worktree and the conflicted files are returned: the markers are left
        there for dev to resolve and commit. A merge, not a rebase, so a branch already pushed needs no force push.
        """
        if not self._has_origin():
            return []
        self.fetch_main()
        check = self._run(["git", "merge-tree", "--write-tree", "origin/main", branch_for(key)], self._repo)
        if check.returncode == 0:
            return []
        if check.returncode != 1:
            raise RuntimeError(f"could not check {branch_for(key)} against main: {check.stderr.strip()[-200:]}")
        worktree = self.ensure_worktree(key)
        merge = run_git(["git", "merge", "--no-ff", "origin/main", "-m", f"{key}: merge main"], worktree)
        files = run_git(["git", "diff", "--name-only", "--diff-filter=U"], worktree).stdout.split()
        if not files:
            run_git(["git", "merge", "--abort"], worktree)
            raise RuntimeError(f"could not merge main into {branch_for(key)}: "
                               f"{(merge.stderr or merge.stdout).strip()[-200:]}")
        return files

    def update_from_main(self, key: str) -> tuple[bool, list[str]]:
        """Merge the latest main into the ticket's branch, for a pull request that is behind it or conflicts with it.
        (changed, conflicted files). With conflicts, the markers are left in the worktree for dev to resolve and
        commit. A merge, never a rebase, so the pushed branch needs no force push."""
        if not self._has_origin():
            return False, []
        self.fetch_main()
        worktree = self.ensure_worktree(key)
        before = run_git(["git", "rev-parse", "HEAD"], worktree).stdout.strip()
        merge = run_git(["git", "merge", "--no-ff", "origin/main", "-m", f"{key}: merge main"], worktree)
        files = run_git(["git", "diff", "--name-only", "--diff-filter=U"], worktree).stdout.split()
        if files:
            return True, files
        if merge.returncode != 0:
            run_git(["git", "merge", "--abort"], worktree)
            raise RuntimeError(f"could not merge main into {branch_for(key)}: {(merge.stderr or merge.stdout).strip()[-200:]}")
        return run_git(["git", "rev-parse", "HEAD"], worktree).stdout.strip() != before, []

    def build_pp_dev(self, key: str, others: list[str]) -> Integration:
        """Rebuild pp-dev in its own worktree: main as last fetched, the other tickets, then this one.

        The person's own checkout is never touched, and nothing here fetches or pushes.
        """
        base = "origin/main" if run_git(["git", "rev-parse", "--verify", "--quiet", "origin/main"],
                                        self._repo).returncode == 0 else "main"
        if self._worktrees is None:
            raise RuntimeError("this workspace has no runs directory, so it has no worktrees")
        path = self._worktrees.resolve() / PP_DEV
        if not path.exists():
            self._worktrees.mkdir(parents=True, exist_ok=True)
            self._git("worktree", "add", "--no-track", "-B", PP_DEV, str(path), base)
        # reset --hard below discards work, so it only ever runs on pokepod's own pp-dev checkout
        if self._git("rev-parse", "--abbrev-ref", "HEAD", cwd=path) != PP_DEV:
            raise RuntimeError(f"{path} is not on {PP_DEV}; it is left alone")
        run_git(["git", "merge", "--abort"], path)
        self._git("reset", "-q", "--hard", base, cwd=path)
        self._git("clean", "-q", "-fd", cwd=path)

        def merge(ticket: str) -> list[str]:
            """Merge a ticket's branch; the conflicted files, with pp-dev left as it was, when it does not apply."""
            done = run_git(["git", "merge", "--no-ff", branch_for(ticket), "-m", f"{PP_DEV}: {ticket}"], path)
            if done.returncode == 0:
                return []
            files = run_git(["git", "diff", "--name-only", "--diff-filter=U"], path).stdout.split()
            run_git(["git", "merge", "--abort"], path)
            if not files:
                raise RuntimeError((done.stderr or done.stdout).strip()[-200:])
            return files

        included = [other for other in others if not merge(other)]
        files = merge(key)
        if not files:
            return Integration(included=tuple(included))
        theirs = [o for o in included
                  if set(files) & set(self._git("diff", "--name-only", f"{base}...{branch_for(o)}").split("\n"))]
        return Integration(included=tuple(included), files=tuple(files), collides_with=tuple(theirs))

    def _main_ref(self) -> str:
        """The org's main as last fetched, when there is one: the local main can lag it by many commits."""
        has_origin = run_git(["git", "rev-parse", "--verify", "--quiet", "origin/main"], self._repo).returncode == 0
        return "origin/main" if has_origin else "main"

    def diff_range(self, key: str) -> str:
        main = self._main_ref()
        # Local merges read "Merge <branch> (KEY)"; GitHub's read "Merge pull request #N from <owner>/<branch>".
        names = f"({re.escape(PREFIX)}|{re.escape(OLD_PREFIX)}){re.escape(key)}"
        pattern = rf"^Merge (pull request #[0-9]+ from [^ ]+/)?{names}( |$)"
        proc = run_git(["git", "log", main, "--merges", "--format=%H", "-1", "-E", f"--grep={pattern}"], self._repo)
        merge_commit = proc.stdout.strip()
        if merge_commit:
            return f"{merge_commit}^1..{merge_commit}"
        return f"{main}...{branch_for(key)}"

    def checked_out_change(self, path: str = "") -> tuple[str, str]:
        """What the commits checked out here add to main: (the per-file summary, the unified diff). No fetch."""
        has_origin = run_git(["git", "rev-parse", "--verify", "--quiet", "origin/main"], self._repo).returncode == 0
        span = f"{'origin/main' if has_origin else 'main'}...HEAD"
        only = ["--", path] if path else []
        stat = self._git("diff", "--stat=200", span, *only)
        return stat, self._git("diff", span, *only)

    def diff_stat(self, key: str) -> list[str]:
        return run_git(["git", "diff", "--stat", self.diff_range(key)], self._repo).stdout.strip().splitlines()

    def diff_text(self, key: str) -> str:
        return run_git(["git", "diff", self.diff_range(key)], self._repo).stdout

    def branch_head(self, key: str) -> str | None:
        proc = self._run(["git", "rev-parse", "--verify", "--quiet", branch_for(key)], self._repo)
        return proc.stdout.strip() if proc.returncode == 0 else None

    def worktree_exists(self, key: str) -> bool:
        return self._worktree(key).exists()

    def worktree_head(self, key: str) -> str:
        return self._git("rev-parse", "HEAD", cwd=self._worktree(key))

    def remote_url(self) -> str | None:
        """The repo's origin URL, or None if it has none. Always asks git directly."""
        proc = run_git(["git", "remote", "get-url", "origin"], self._repo)
        return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None

    def push_branch(self, key: str) -> tuple[bool, str]:
        """Push the ticket's branch to origin. (ok, the end of git's error when not ok)."""
        proc = self._run(["git", "push", "-u", "origin", branch_for(key)], self._repo)
        return proc.returncode == 0, proc.stderr.strip()[-300:]

    def stray_commits(self, key: str) -> tuple[bool, list[str]]:
        if self._run(["git", "rev-parse", "--verify", "--quiet", "origin/main"], self._repo).returncode != 0:
            return False, ["could not compare with GitHub's main: no origin/main to compare against"]
        log = self._run(["git", "log", "--format=%s", f"origin/main..{branch_for(key)}"], self._repo)
        if log.returncode != 0:
            return False, ["could not read the branch's commits"]
        stray = [line for line in log.stdout.splitlines() if line.strip() and key not in line]
        return (not stray), stray


@dataclass
class TestOutcome:
    ok: bool
    output: str = ""


class ShellTestRunner:
    """Runs the test command in the ticket's worktree."""

    __test__ = False  # not a pytest class

    def __init__(self, runs_dir: Path):
        self._worktrees = Path(runs_dir) / "worktrees"

    def run(self, key: str, command: str) -> TestOutcome:
        proc = subprocess.run(command, shell=True, cwd=self._worktrees / key, capture_output=True, text=True,
                              check=False)
        return TestOutcome(proc.returncode == 0, proc.stdout + proc.stderr)
