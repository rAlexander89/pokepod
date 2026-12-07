"""Execution ports: where an agent's prompt comes from, and what runs it."""

from __future__ import annotations

from typing import Protocol

from pokepod.domain.execution.agent_run import AgentRunRequest, RunResult


class PromptLibrary(Protocol):
    def role_prompt(self, role: str) -> str:
        """The role's system prompt. Raises FileNotFoundError if the role has none."""
        ...

    def tool_grants(self, role: str) -> tuple[str, ...] | None:
        """The gateway tools the role is granted. None when no grants are known: the runner then uses its own profile."""
        ...

    def skills(self, role: str) -> tuple[str, ...]:
        """The names of the Claude Code skills the role may use. Empty when it has none."""
        ...


class AgentRunner(Protocol):
    """Runs one agent in a ticket's worktree, connected to the gateway with the request's scope."""

    def run(self, request: AgentRunRequest) -> RunResult: ...


class Toolbox(Protocol):
    """What an agent run may do to its own worktree."""

    def head(self) -> str:
        """The commit checked out in the run's worktree. Raises ValueError if the run has no worktree."""
        ...

    def stray_commits(self) -> tuple[bool, list[str]]:
        """(ok, stray): ok when every commit the branch adds to the remote main carries the ticket key."""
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

    def bot_login(self) -> dict: ...

    def bot_logout(self) -> dict: ...
