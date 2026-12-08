"""Read-only git history for agents: log, blame, show, and what the ticket's branch adds to main.

The model's text never becomes a git flag. Every argument goes through one validation layer (`_plain`, `_path`, `_commit`),
the argv is built here, and git runs with no pager, no external diff or textconv, no hooks, no system config and no network.
Nothing in this module writes to the repository.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from pokepod.adapters.workspace.git import default_branch
from pokepod.domain.delivery.branches import branch_for

HEX_ID = re.compile(r"^[0-9a-f]{4,40}$")
SAFE_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
FILTER_TEXT = re.compile(r"^[^\x00\r\n]{1,200}$")


class HistoryError(ValueError):
    """An argument was refused, or git could not answer. The message says why."""


class GitHistory:
    MAX_COMMITS = 200
    MAX_CHARS = 20000
    MAX_BLAME_LINES = 400
    TIMEOUT = 30

    def __init__(self, worktree: Path | None, key: str):
        if worktree is None:
            raise HistoryError("no worktree for this run")
        self._wt, self._key = Path(worktree), key

    # --- the one validation layer ---------------------------------------------------------------

    @staticmethod
    def _plain(value: str, name: str) -> str:
        """Text that goes after a flag's `=` or after `--`. Never starts with a dash, no control characters."""
        value = str(value)
        if value.startswith("-"):
            raise HistoryError(f"{name} must not start with '-'")
        if not FILTER_TEXT.match(value):
            raise HistoryError(f"{name} is empty-looking, too long (200 characters), or has control characters")
        return value

    def _path(self, path: str) -> str:
        """A path inside the worktree, relative to it (symlinks that lead out are refused)."""
        path = str(path).strip()
        if path.startswith("-"):
            raise HistoryError("path must not start with '-'")
        if "\x00" in path or "\n" in path:
            raise HistoryError("path has control characters")
        root = self._wt.resolve()
        parts = Path(path).parts
        if ".." in parts:
            raise HistoryError("path is outside the worktree")
        target = (root / path).resolve()
        try:
            rel = target.relative_to(root)
        except ValueError:
            raise HistoryError("path is outside the worktree") from None
        return rel.as_posix()

    def _commit(self, commit: str) -> str:
        """A hex id that is a commit here, `HEAD`, the default branch on origin, or a ticket branch (`pp-*`, with or without refs/heads/)."""
        commit = str(commit).strip()
        if commit.startswith("-"):
            raise HistoryError("commit must not start with '-'")
        upstream = f"origin/{default_branch(self._wt)}"
        if commit in ("HEAD", upstream):
            ref = commit
        elif HEX_ID.match(commit):
            ref = commit
        else:
            name = commit.removeprefix("refs/heads/")
            if not (name.startswith("pp-") and SAFE_REF.match(name) and ".." not in name and not name.endswith((".lock", "/", "."))):
                raise HistoryError(f"commit must be a hex commit id, HEAD, {upstream}, or a pp-* branch")
            ref = f"refs/heads/{name}"
        proc = self._git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}", check=False)
        if proc.returncode != 0:
            raise HistoryError(f"{commit} is not a commit in this repository")
        return proc.stdout.strip()

    # --- running git ----------------------------------------------------------------------------

    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
                    "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "LC_ALL": "C"})
        return env

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        argv = ["git", "--no-pager", "--literal-pathspecs", "-c", "core.pager=cat", "-c", "protocol.allow=never",
                "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false", "-c", "diff.external=",
                "-c", "core.quotepath=false", *args]
        try:
            proc = subprocess.run(argv, cwd=self._wt, capture_output=True, text=True, errors="replace", check=False,
                                  env=self._env(), timeout=self.TIMEOUT)
        except subprocess.TimeoutExpired:
            raise HistoryError(f"git {args[0]} took longer than {self.TIMEOUT} seconds") from None
        if check and proc.returncode != 0:
            raise HistoryError(f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
        return proc

    def _capped(self, text: str, **extra) -> dict:
        out = {"text": text, "truncated": False, **extra}
        if len(text) > self.MAX_CHARS:
            cut = text.rfind("\n", 0, self.MAX_CHARS)
            out["text"] = text[:cut if cut > 0 else self.MAX_CHARS]
            out.update(truncated=True, note=f"output truncated at {self.MAX_CHARS} characters (of {len(text)}); "
                                            "narrow it with a path or a smaller range")
        return out

    # --- the tools ------------------------------------------------------------------------------

    LOG_FORMAT = "--format=%h%x09%an%x09%ad%x09%s"

    def _list(self, extra: list[str], n: int) -> dict:
        n = max(1, min(int(n), self.MAX_COMMITS))
        raw = self._git("log", "--no-color", "--date=short", self.LOG_FORMAT, f"--max-count={n + 1}", *extra).stdout
        lines = raw.splitlines()
        more = len(lines) > n
        out = self._capped("\n".join(lines[:n]))
        if more:
            out["truncated"] = True
            out["note"] = f"showing the newest {n} commits; there are more (n is at most {self.MAX_COMMITS}): narrow it or raise n"
        return out

    def log(self, path: str = "", n: int = 20, since: str = "", author: str = "", grep: str = "") -> dict:
        extra: list[str] = ["--no-ext-diff", "--no-textconv"]
        if since:
            extra.append(f"--since={self._plain(since, 'since')}")
        if author:
            extra.append(f"--author={self._plain(author, 'author')}")
        if grep:
            extra += ["--fixed-strings", f"--grep={self._plain(grep, 'grep')}"]
        extra.append("HEAD")
        if path:
            rel = self._path(path)
            if rel not in ("", "."):
                extra += ["--follow", "--", rel]
        return self._list(extra, n)

    def blame(self, path: str, start: int = 1, end: int = 0) -> dict:
        rel = self._path(path)
        if rel in ("", "."):
            raise HistoryError("blame needs a file")
        start, end = max(1, int(start)), int(end)
        if end and end < start:
            raise HistoryError("end must not be before start")
        wanted = end
        if end:
            end = min(end, start + self.MAX_BLAME_LINES - 1)
        clipped = end == 0 or end < wanted
        if end == 0:
            end = start + self.MAX_BLAME_LINES - 1  # an open range is capped too
        span = f"{start},{end}"
        raw = self._git("blame", "--line-porcelain", "-L", span, "HEAD", "--", rel).stdout
        rows, meta, sha, final = [], {}, "", 0
        for line in raw.splitlines():
            if line.startswith("\t"):
                when = datetime.fromtimestamp(int(meta.get("author-time", 0)), timezone.utc).strftime("%Y-%m-%d")
                rows.append(f"{final:>5} {sha[:8]} {meta.get('author', '?')} {when} {meta.get('summary', '')} | {line[1:]}")
            elif re.match(r"^[0-9a-f]{40} \d+ \d+", line):
                parts = line.split()
                sha, final, meta = parts[0], int(parts[2]), {}
            elif " " in line:
                k, v = line.split(" ", 1)
                meta[k] = v
        out = self._capped("\n".join(rows))
        if clipped and len(rows) >= self.MAX_BLAME_LINES and not out["truncated"]:
            out.update(truncated=True, note=f"at most {self.MAX_BLAME_LINES} lines per call: ask for the next range with start")
        return out

    def show(self, commit: str, path: str = "") -> dict:
        sha = self._commit(commit)
        argv = ["show", "--no-color", "--no-ext-diff", "--no-textconv", "--date=iso", "--stat", "--patch",
                "--format=commit %H%nAuthor: %an%nDate:   %ad%n%n%B", sha]
        if path:
            rel = self._path(path)
            if rel not in ("", "."):
                argv += ["--", rel]
        return self._capped(self._git(*argv).stdout)

    def branch_commits(self) -> dict:
        branch = branch_for(self._key)
        name = default_branch(self._wt)
        if self._git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}", check=False).returncode != 0:
            raise HistoryError(f"there is no origin/{name} to compare this branch with")
        if self._git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode != 0:
            raise HistoryError(f"there is no branch {branch} here")
        return self._list([f"refs/remotes/origin/{name}..refs/heads/{branch}"], self.MAX_COMMITS)
