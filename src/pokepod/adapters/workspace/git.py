"""A git repository as a Workspace: one branch and worktree per ticket."""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

from pokepod.adapters.env import env_files
from pokepod.adapters.runner.shell import MAX_OUTPUT_BYTES, TAIL_CHARS, ScopedShell, realpath, run_bounded
from pokepod.application.ports.delivery import Integration
from pokepod.domain.delivery import commit_format
from pokepod.domain.delivery import pokerun
from pokepod.domain.delivery.branches import OLD_PREFIX, PP_DEV, PREFIX, branch_for
from pokepod.domain.execution import command_policy

Runner = Callable[[list[str], Path], "subprocess.CompletedProcess[str]"]


def run_git(argv: list[str], cwd: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)


def default_branch(repo: Path) -> str:
    """The branch the repo's work goes into, whatever it is called: the one origin's HEAD names, else main or master,
    else (no remote) what the main checkout is on. Read from the repo or any of its worktrees."""
    def out(*args: str) -> str:
        proc = run_git(["git", *args], repo)
        return proc.stdout.strip() if proc.returncode == 0 else ""

    def has(ref: str) -> bool:
        return bool(out("rev-parse", "--verify", "--quiet", ref))

    named = out("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD").removeprefix("refs/remotes/origin/")
    if named and has(f"refs/remotes/origin/{named}"):
        return named
    for name in ("main", "master"):
        if has(f"refs/remotes/origin/{name}"):
            return name
    if out("remote", "get-url", "origin"):  # nothing fetched yet: ask the remote
        for line in out("ls-remote", "--symref", "origin", "HEAD").splitlines():
            if line.startswith("ref: refs/heads/"):
                return line.split()[1].removeprefix("refs/heads/")
    for name in ("main", "master"):
        if has(f"refs/heads/{name}"):
            return name
    first = out("worktree", "list", "--porcelain").split("\n\n")[0]  # the main checkout is listed first
    on = next((l.removeprefix("branch refs/heads/") for l in first.splitlines() if l.startswith("branch ")), "")
    return on if on and not on.startswith(PREFIX) else "main"


class GitWorkspace:
    def __init__(self, repo: Path, runs_dir: Path | None = None, runner: Runner = run_git,
                 worktrees: Path | None = None, commit_style: str = "conventional",
                 carried: Callable[[], dict] | None = None):
        self._commit_style = commit_style
        self._carried = carried or (lambda: {})  # path -> link or copy: the untracked files a person approved for worktrees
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
            self._carry_approved(path)  # a file approved after the worktree was made reaches it on the next run
            return path
        worktrees.mkdir(parents=True, exist_ok=True)
        if self._git("branch", "--list", branch):
            self._git("worktree", "add", str(path), branch)
        elif parent and self._git("branch", "--list", branch_for(parent)):
            self._git("worktree", "add", "--no-track", "-b", branch, str(path), branch_for(parent))  # stacked
        else:
            base = self.base_branch()  # a repo with no hosted remote: its local branch is the one
            if self._has_origin():
                self.fetch_main()  # a new ticket starts from the latest main, never an old copy
                base = f"origin/{base}"
            self._git("worktree", "add", "--no-track", "-b", branch, str(path), base)
        self._carry_approved(path)
        return path

    def _carry_approved(self, path: Path) -> None:
        """The untracked files the person approved (an env file the app needs) are linked into a new worktree, so it runs the
        way the main checkout does. Only approved paths; none by default. A failure here never stops the worktree."""
        try:
            env_files.carry(str(self._repo), str(path), self._carried())
        except Exception:
            pass

    def base_branch(self) -> str:
        return default_branch(self._repo)

    def _has_origin(self) -> bool:
        return run_git(["git", "remote", "get-url", "origin"], self._repo).returncode == 0

    def fetch_main(self) -> None:
        """Fetch the org's main. Called when a branch is created, when a pull request is dispatched, and when an open pull
        request is behind main or conflicts with it."""
        name = self.base_branch()
        fetch = self._run(["git", "fetch", "-q", "origin", name], self._repo)
        if fetch.returncode != 0:
            raise RuntimeError(f"could not fetch the latest {name}: {fetch.stderr.strip()[-200:]}")

    def bring_up_to_date(self, key: str) -> list[str]:
        """Check the ticket's branch against the latest main. [] when it still applies cleanly, and nothing changes.

        Otherwise main is merged into the ticket's worktree and the conflicted files are returned: the markers are left
        there for dev to resolve and commit. A merge, not a rebase, so a branch already pushed needs no force push.
        """
        if not self._has_origin():
            return []
        self.fetch_main()
        check = self._run(["git", "merge-tree", "--write-tree", f"origin/{self.base_branch()}", branch_for(key)], self._repo)
        if check.returncode == 0:
            return []
        if check.returncode != 1:
            raise RuntimeError(f"could not check {branch_for(key)} against main: {check.stderr.strip()[-200:]}")
        worktree = self.ensure_worktree(key)
        merge = run_git(["git", "merge", "--no-ff", f"origin/{self.base_branch()}", "-m", self._merge_message(worktree, key)], worktree)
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
        merge = run_git(["git", "merge", "--no-ff", f"origin/{self.base_branch()}", "-m", self._merge_message(worktree, key)], worktree)
        files = run_git(["git", "diff", "--name-only", "--diff-filter=U"], worktree).stdout.split()
        if files:
            return True, files
        if merge.returncode != 0:
            run_git(["git", "merge", "--abort"], worktree)
            raise RuntimeError(f"could not merge main into {branch_for(key)}: {(merge.stderr or merge.stdout).strip()[-200:]}")
        return run_git(["git", "rev-parse", "HEAD"], worktree).stdout.strip() != before, []

    def base_commit(self) -> tuple[str, str]:
        ref = self._main_ref()
        return ref, self._git("rev-parse", ref)

    def build_pp_dev(self, key: str, others: list[str], at: dict[str, str] | None = None,
                     base: str = "") -> Integration:
        """Rebuild pp-dev in its own worktree: main as last fetched (or `base`), the other tickets, then this one.

        The person's own checkout is never touched, and nothing here fetches or pushes.
        """
        base = base or self._main_ref()

        def ref(ticket: str) -> str:
            return (at or {}).get(ticket) or branch_for(ticket)

        if self._worktrees is None:
            raise RuntimeError("this workspace has no runs directory, so it has no worktrees")
        path = self._worktrees.resolve() / PP_DEV
        if path.exists():
            self._give_up_other_repos(path)
        if not path.exists():
            self._worktrees.mkdir(parents=True, exist_ok=True)
            self._git("worktree", "add", "--no-track", "-B", PP_DEV, str(path), base)
        # reset --hard below discards work, so it only ever runs on pokepod's own pp-dev checkout
        if self._git("rev-parse", "--abbrev-ref", "HEAD", cwd=path) != PP_DEV:
            raise RuntimeError(f"{path} is not on the PokeRun branch; it is left alone")
        run_git(["git", "merge", "--abort"], path)
        self._git("reset", "-q", "--hard", base, cwd=path)
        self._git("clean", "-q", "-fd", cwd=path)

        def merge(ticket: str) -> list[str]:
            """Merge a ticket's branch; the conflicted files, with pp-dev left as it was, when it does not apply."""
            done = run_git(["git", "merge", "--no-ff", ref(ticket), "-m", f"{PP_DEV}: {ticket}"], path)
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
                  if set(files) & set(self._git("diff", "--name-only", f"{base}...{ref(o)}").split("\n"))]
        return Integration(included=tuple(included), files=tuple(files), collides_with=tuple(theirs))

    def _give_up_other_repos(self, path: Path) -> None:
        """With several repos linked, the PokeRun checkout may be left from another one: remove it, so it is made again from
        this repo. Only a checkout on the PokeRun's own branch is ever removed."""
        owner = main_checkout(path)
        if owner is None or owner == main_checkout(self._repo):
            return
        if run_git(["git", "rev-parse", "--abbrev-ref", "HEAD"], path).stdout.strip() == PP_DEV:
            self._git("worktree", "remove", "--force", str(path), cwd=owner)

    def _main_ref(self) -> str:
        """The org's main as last fetched, when there is one: the local main can lag it by many commits."""
        name = self.base_branch()
        has_origin = run_git(["git", "rev-parse", "--verify", "--quiet", f"origin/{name}"], self._repo).returncode == 0
        return f"origin/{name}" if has_origin else name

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
        span = f"{self._main_ref()}...HEAD"
        only = ["--", path] if path else []
        stat = self._git("diff", "--stat=200", span, *only)
        return stat, self._git("diff", span, *only)

    def diff_stat(self, key: str) -> list[str]:
        return run_git(["git", "diff", "--stat", self.diff_range(key)], self._repo).stdout.strip().splitlines()

    def diff_text(self, key: str) -> str:
        return run_git(["git", "diff", self.diff_range(key)], self._repo).stdout

    def unpushed(self, key: str) -> list[str]:
        """"hash subject" of the branch's commits that its copy on origin does not have, newest first."""
        pushed = f"refs/remotes/origin/{branch_for(key)}"
        known = run_git(["git", "rev-parse", "--verify", "--quiet", pushed], self._repo).returncode == 0
        log = run_git(["git", "log", "--format=%h %s", f"{pushed if known else self._main_ref()}..{branch_for(key)}"], self._repo)
        return log.stdout.splitlines() if log.returncode == 0 else []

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

    def _merge_message(self, worktree, key: str) -> str:
        rules = repo_rules(Path(worktree))
        return commit_format.build(key, f"merge {self.base_branch()}", rules, self._commit_style)

    def stray_commits(self, key: str) -> tuple[bool, list[str]]:
        upstream = f"origin/{self.base_branch()}"
        if self._run(["git", "rev-parse", "--verify", "--quiet", upstream], self._repo).returncode != 0:
            return False, [f"could not compare with GitHub: no {upstream} to compare against"]
        log = self._run(["git", "log", "--format=%B%x00", f"{upstream}..{branch_for(key)}"], self._repo)
        if log.returncode != 0:
            return False, ["could not read the branch's commits"]
        # the key counts wherever the repo's rules put it: the subject, or a trailer
        stray = [m.split("\n", 1)[0] for m in map(str.strip, log.stdout.split("\0")) if m and key not in m]
        return (not stray), stray


class ShellTestRunner:
    """Runs a PokeRun plan's commands in the PokeRun checkout.

    The configured test command runs as it always has: in a shell, as the user, with their environment. A command a person
    added or changed in a plan goes through `run_command`'s rules (no shell, no push, no paths outside the checkout) and
    its sandbox. Both have a time limit that kills the whole process group.
    """

    __test__ = False  # not a pytest class

    def __init__(self, runs_dir: Path, protected: tuple[str, ...] = ()):
        self._checkout = Path(runs_dir) / "worktrees" / PP_DEV
        self._protected = protected

    def _steps(self, command: str, network: bool):
        return command_policy.person_plan(command, network=network, worktree=str(self._checkout), realpath=realpath,
                                          protected=self._protected).steps

    def refusal(self, command: str, network: bool) -> str:
        try:
            self._steps(command, network)
        except command_policy.Denied as e:
            return str(e)
        return ""

    def run(self, check: dict) -> dict:
        command, timeout = check["command"], check["timeout"]
        if check["source"] == pokerun.CONFIGURED:
            started = time.monotonic()
            ran = run_bounded(["/bin/sh", "-c", command], cwd=self._checkout, env=None, timeout=timeout,
                              tail=TAIL_CHARS, max_bytes=16 * MAX_OUTPUT_BYTES)
            return {"exit_code": ran["exit_code"], "timed_out": ran["timed_out"], "output": ran["output"][-TAIL_CHARS:],
                    "duration_s": round(time.monotonic() - started, 2)}
        try:
            steps = self._steps(command, check["network"])
        except command_policy.Denied as e:
            return {"exit_code": 126, "timed_out": False, "duration_s": 0.0, "output": f"refused: {e}"}
        ran = ScopedShell(self._checkout, protected=self._protected).run(steps, timeout)
        return {"exit_code": ran["exit_code"], "timed_out": ran["timed_out"], "duration_s": ran["duration_s"],
                "output": ran["output_tail"]}


def repo_rules(checkout: Path) -> commit_format.Rules:
    """The commit rules the checkout states. Its files are read, never run."""
    files = {}
    for name in commit_format.FILES:
        try:
            files[name] = (checkout / name).read_text(errors="replace")[:100_000]
        except OSError:
            continue
    return commit_format.read(files)


def local_branches(repo) -> set[str]:
    """The names of the repo's local branches."""
    return set(run_git(["git", "for-each-ref", "--format=%(refname:short)", "refs/heads"],
                       Path(os.path.expanduser(str(repo)))).stdout.split())


def main_checkout(checkout) -> Path | None:
    """The repo a checkout or one of its worktrees belongs to."""
    proc = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=checkout,
                          capture_output=True, text=True, check=False)
    return Path(proc.stdout.strip()).resolve().parent if proc.returncode == 0 else None
