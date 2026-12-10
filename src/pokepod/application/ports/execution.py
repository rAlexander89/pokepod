"""Execution ports: where an agent's prompt comes from, and what runs it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pokepod.domain.execution.agent_run import AgentRunRequest, RunResult


class PromptLibrary(Protocol):
    def role_prompt(self, role: str) -> str:
        """The role's system prompt. Raises FileNotFoundError if the role has none."""
        ...

    def tool_grants(self, role: str) -> tuple[str, ...] | None:
        """The gateway tools the role is granted. None when no grants are known: the runner then uses its own profile."""
        ...

    def models(self, role: str) -> tuple[str, tuple[str, ...]]:
        """(the model the agent starts on, the models it may use); ("", ()) when nobody chose."""
        ...

    def version(self, role: str) -> int | None:
        """The agent's current version, when it has versions."""
        ...

    def skills(self, role: str) -> tuple[str, ...]:
        """The names of the Claude Code skills the role may use. Empty when it has none."""
        ...


class AgentRunner(Protocol):
    """Runs one agent in a ticket's worktree, connected to the gateway with the request's scope."""

    def run(self, request: AgentRunRequest) -> RunResult: ...


@dataclass(frozen=True)
class RunFolder:
    """One run of a ticket as it is on disk. A run in progress has a folder before it has a record."""
    run_id: str  # the folder's name, "<role>-<start time>"
    role: str
    started_at: int
    changed_at: float  # when the output last grew
    size: int = 0  # of the output so far


@dataclass(frozen=True)
class OutputPage:
    """A window of a run's file: (byte offset, line) pairs. A line of None was too long to load."""
    lines: list
    start: int  # the offset of the first line: more can be read before it when above 0
    end: int  # where to read from next
    more: bool = False  # there is already more after `end`


class RunOutput(Protocol):
    """The files of a ticket's agent runs. Every argument that names a file is checked: None for anything outside."""

    def runs(self, key: str) -> list[RunFolder]:
        """Newest first."""
        ...

    def read(self, key: str, run_id: str, *, name: str = "output.jsonl", after: int | None = None,
             before: int | None = None, finished: bool = False) -> OutputPage | None:
        """`after` reads forward from an offset; without it, the last lines before `before` (or the end). A last line
        with no newline is left out unless the run is finished."""
        ...

    def path(self, key: str, run_id: str, name: str) -> Path | None:
        """The file itself, for the raw view."""
        ...

    def browser_file(self, key: str, run_id: str, name: str) -> Path | None:
        """One file of the run's browser check: its report, a screenshot or a log excerpt."""
        ...

    def browser_report(self, key: str, run_id: str) -> dict | None: ...

    def browser_bundle(self, key: str, run_id: str) -> bytes | None:
        """The browser check's files as a zip."""
        ...


class Toolbox(Protocol):
    """What an agent run may do to its own worktree."""

    def head(self) -> str:
        """The commit checked out in the run's worktree. Raises ValueError if the run has no worktree."""
        ...

    def branch_ids(self) -> list[str]:
        """The ids of the commits the run's branch adds to the default branch, oldest first (empty if it cannot say)."""
        ...

    def stray_commits(self) -> tuple[bool, list[str]]:
        """(ok, stray): ok when every commit the branch adds to the remote main carries the ticket key."""
        ...

    def changed_files(self) -> list[str]:
        """The files the branch's commits change compared with main."""
        ...

    def uncommitted(self) -> bool: ...

    def compare_base(self, approved: str = "") -> tuple[str, str]:
        """(name, commit) a browser check compares the worktree with: `approved` when the branch has moved on from it,
        else where it left main."""
        ...

    def diff(self, path: str = "") -> tuple[str, str]:
        """(per-file summary, unified diff) of what the run's branch adds to main, for one path or all of them."""
        ...

    def run_tests(self) -> dict:
        """exit_code and the tail of the output."""
        ...

    def repair_commit_keys(self) -> int:
        """Put the ticket key on the branch's commits that lack it. Refused for a pushed branch. Returns how many changed."""
        ...

    def reword_commit(self, message: str) -> tuple[str, str]:
        """Rewrite the tip commit's message on the ticket's own unpushed branch. Returns (old id, new id)."""
        ...

    def commit_rules(self) -> str:
        """What a commit message has to satisfy in this repo, in words for the agent."""
        ...

    def commit_record(self) -> str:
        """The message last committed and the rules applied, or ""."""
        ...

    def squash_branch(self, message: str) -> tuple[str, str]:
        """Make the branch's commits one. Same limits as reword_commit. Returns (old tip, new commit)."""
        ...

    def git_log(self, path: str = "", n: int = 20, since: str = "", author: str = "", grep: str = "") -> dict:
        """Read-only: commits (short id, author, date, subject), capped. {text, truncated, note?}."""
        ...

    def git_blame(self, path: str, start: int = 1, end: int = 0) -> dict:
        """Read-only: the commit, author, date and summary behind each line of a file range."""
        ...

    def git_show(self, commit: str, path: str = "") -> dict:
        """Read-only: one commit's message and diff (or one file's part of it), size-capped."""
        ...

    def git_branch_commits(self) -> dict:
        """Read-only: the commits the ticket's branch adds on top of origin/main."""
        ...

    def commit(self, message: str) -> str:
        """Commit everything in the worktree to the run's branch. Returns the head commit."""
        ...

    def worktree_path(self) -> str:
        """The run's worktree. Raises ValueError if the run has no worktree."""
        ...

    def realpath(self, path: str) -> str:
        """The path with every symlink and .. resolved."""
        ...

    def run_steps(self, steps, timeout: float) -> dict:
        """Run the commands the policy allowed (a plan's steps), in the worktree, with a scrubbed environment, a time limit
        that kills the whole process group and an output cap. exit_code, output_tail, duration_s, timed_out."""
        ...


class AppSession(Protocol):
    """The project's app, as one agent run uses it: start it, fetch pages, sign in as its bot."""

    def start_app(self) -> dict: ...

    def fetch_local(self, path: str) -> dict: ...

    def screenshot_page(self, path: str, viewports: list[str] | None = None) -> dict: ...

    def inspect_interaction(self, path: str, selector: str, viewport: str = "desktop") -> dict: ...

    def measure_scroll(self, path: str, selector: str, viewport: str = "desktop") -> dict: ...

    def stop_app(self) -> dict: ...

    def browser_check(self, *, key: str, targets: list[dict], viewports: list[str], base: tuple[str, str],
                      head: tuple[str, str], out_dir: str = "", base_root: str = "", threshold: float | None = None,
                      large: float | None = None) -> dict:
        """Render the targets on the base and on the worktree and compare them; the report, with its folder as `dir`."""
        ...

    def bot_login(self) -> dict: ...

    def bot_logout(self) -> dict: ...
