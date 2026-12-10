"""Reading what became of Dev's lines from git: blame at a later commit, and the later commits that took them away.

Read-only. Git runs with no pager and no prompts, in the repo it is given. A path that cannot be traced is counted, not guessed.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from pokepod.domain.execution import outcomes

IGNORE_FILE = ".git-blame-ignore-revs"


class BlameReader:
    def __init__(self, repo: Path):
        self._repo = Path(repo)

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        env = {**os.environ, "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        return subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=self._repo, capture_output=True, text=True,
                              env=env, check=check)

    def has(self, commit: str) -> bool:
        return self._git("cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0

    def in_history(self, commit: str, rev: str) -> bool:
        """Dev's commit is part of the history `rev` stands on: a squash merge leaves it on a side branch, where blame never sees it."""
        return self._git("merge-base", "--is-ancestor", commit, rev, check=False).returncode == 0

    def commits_for(self, key: str, merged_at: int, limit: int = 40) -> list[str]:
        """The commits whose message names the ticket and that were made no later than a day after it merged, oldest first.
        For a record written before Dev's record listed its commits: where git can still find them, they are followed too."""
        if not key.strip():
            return []
        pattern = rf"(^|[^A-Za-z0-9]){re.escape(key.strip())}([^0-9]|$)"
        out = self._git("log", "--all", "--no-merges", "--extended-regexp", f"--grep={pattern}", f"--before={int(merged_at) + outcomes.DAY}",
                        "--format=%H", "-n", str(limit), check=False).stdout.split()
        return list(reversed(out))

    def written(self, commits: list[str]) -> dict[str, int]:
        """Lines added to each file by these commits. A merge commit adds none of its own."""
        total: dict[str, int] = {}
        for sha in commits:
            if not self.has(sha) or len(self._git("rev-list", "--parents", "-n", "1", sha).stdout.split()) > 2:
                continue
            diff = self._git("show", "--format=", "--no-color", "--no-ext-diff", "-U0", "-M", sha).stdout
            for path, n in outcomes.added(diff).items():
                total[path] = total.get(path, 0) + n
        return total

    def rev_at(self, ts: int, ref: str = "HEAD") -> str:
        """The newest commit on the first-parent line of `ref` made at or before a time. Empty when there is none."""
        return self._git("rev-list", "-1", "--first-parent", f"--before={int(ts)}", ref, check=False).stdout.strip()

    def _blame(self, rev: str, path: str, *extra: str) -> list[str] | None:
        ignore = ["--ignore-revs-file", IGNORE_FILE] if (self._repo / IGNORE_FILE).exists() else []
        out = self._git("blame", "-w", "-M", "-C", "--line-porcelain", *ignore, *extra, rev, "--", path, check=False)
        return outcomes.blamed(out.stdout) if out.returncode == 0 else None

    def surviving(self, rev: str, commits: set[str], paths: dict[str, int]) -> tuple[int, int]:
        """(lines still blamed to these commits at `rev`, lines written in files that cannot be traced there)."""
        alive = lost = 0
        for path, wrote in paths.items():
            lines = self._blame(rev, path)
            if lines is None:
                lost += wrote
            else:
                alive += sum(1 for sha in lines if sha in commits)
        return alive, lost

    def rewrites(self, rev: str, commits: set[str], paths: dict[str, int]) -> list[dict]:
        """The later commits (reachable from `rev`, not from Dev's own) that took away lines Dev wrote: each with how many, and
        whether its message says it fixes or reverts something. Whitespace-only changes are not seen (diff -w)."""
        newer = self._git("log", rev, "--not", *sorted(commits), "--no-merges", "--format=%H%x09%s", "--", *paths,
                          check=False).stdout.splitlines()
        found = []
        for line in newer:
            sha, _, subject = line.partition("\t")
            gone = 0
            diff = self._git("diff", "-w", "-U0", "--no-color", "--no-ext-diff", f"{sha}^", sha, "--", *paths, check=False).stdout
            for path, ranges in outcomes.removed(diff).items():
                for start, count in ranges:
                    lines = self._blame(f"{sha}^", path, "-L", f"{start},{start + count - 1}") or []
                    gone += sum(1 for c in lines if c in commits)
            if gone:
                found.append({"commit": sha, "lines": gone, "fix": outcomes.is_fix(subject)})
        return found

    def check(self, commits: list[str], merged_at: int, days: int) -> dict | None:
        """The numbers for one window, as of the commit that was there `days` after the merge. None if Dev's commits are not in
        this repo (squashed away, or a different clone): nothing can be said, and nothing is made up."""
        rev = self.rev_at(merged_at + days * outcomes.DAY)
        known = [c for c in commits if self.has(c) and rev and self.in_history(c, rev)]
        if not known:
            return None
        paths = self.written(known)
        if not paths:
            return None
        ours = set(known)
        alive, lost = self.surviving(rev, ours, paths)
        later = self.rewrites(rev, ours, paths)
        return outcomes.measure(written=sum(paths.values()), surviving=alive, unattributable=lost,
                                rewritten=sum(r["lines"] for r in later), fixes=sum(r["fix"] for r in later))
