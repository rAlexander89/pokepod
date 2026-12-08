"""Delivery ports: the places the pipeline reads state from that are not the board."""

from __future__ import annotations

from pathlib import Path
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Integration:
    """What happened when a ticket was merged for a PokeRun."""
    included: tuple[str, ...] = ()  # the other tickets merged in
    files: tuple[str, ...] = ()  # conflicted files; empty when the ticket merged
    collides_with: tuple[str, ...] = ()  # which of those tickets changed them; empty means main did


class Workspace(Protocol):
    """The repository the agents work in, with one branch per ticket."""

    def unpushed(self, key: str) -> list[str]: ...

    def branch_head(self, key: str) -> str | None:
        """The commit the ticket's branch points at, or None if the branch does not exist."""
        ...

    def base_branch(self) -> str:
        """The repo's default branch (main, master, ...): what ticket branches start from and pull requests go into."""
        ...

    def ensure_worktree(self, key: str, parent: str | None = None) -> Path:
        """The ticket's worktree on its branch. A new branch starts from main, or from the parent ticket's branch."""
        ...

    def bring_up_to_date(self, key: str) -> list[str]:
        """Fetch main and check the branch still applies. [] if so; else the files left conflicted for dev."""
        ...

    def update_from_main(self, key: str) -> tuple[bool, list[str]]:
        """Merge the latest main into the branch: (changed, conflicted files)."""
        ...

    def build_pp_dev(self, key: str, others: list[str], at: dict[str, str] | None = None,
                     base: str = "") -> "Integration":
        """Rebuild the PokeRun branch from main (or `base`), merge the other tickets, then this one. `at` names the exact
        commit to merge for a ticket; without it, its branch."""
        ...

    def base_commit(self) -> tuple[str, str]:
        """(ref, commit) of the main a PokeRun starts from."""
        ...

    def diff_range(self, key: str) -> str:
        """What to diff for a ticket: its changes as merged into main, or its branch against main."""
        ...

    def diff_stat(self, key: str) -> list[str]:
        """The lines of `git diff --stat` for the ticket's change, the summary last."""
        ...

    def diff_text(self, key: str) -> str:
        """The ticket's change as a unified diff."""
        ...

    def worktree_exists(self, key: str) -> bool: ...

    def worktree_head(self, key: str) -> str:
        """The commit checked out in the ticket's worktree."""
        ...

    def remote_url(self) -> str | None:
        """The repo's origin URL, or None if it has none."""
        ...

    def push_branch(self, key: str) -> tuple[bool, str]:
        """Push the ticket's branch to origin. (ok, the end of the error when not ok)."""
        ...

    def stray_commits(self, key: str) -> tuple[bool, list[str]]:
        """(ok, stray): ok when every commit the branch adds to the remote main carries the ticket key."""
        ...


class TestRunner(Protocol):
    """Runs a PokeRun plan's commands in the PokeRun checkout."""

    def refusal(self, command: str, network: bool) -> str:
        """Why a person's command may not be in a plan, or "" when it may."""
        ...

    def run(self, check: dict) -> dict:
        """Run one command check: {exit_code, timed_out, duration_s, output}. exit_code is None when it timed out."""
        ...


class PullRequests(Protocol):
    """The hosted pull requests."""

    def status(self, url: str) -> dict:
        """ok, merged, state, checks, commit_subjects, head (and error when not ok)."""
        ...


class BrowserRunner(Protocol):
    """A PokeRun plan's browser check, on the PokeRun checkout."""

    def run(self, key: str, targets: list[dict], base: tuple[str, str]) -> tuple[dict, str]:
        """(the report, the id of the run folder holding its files)."""
        ...
