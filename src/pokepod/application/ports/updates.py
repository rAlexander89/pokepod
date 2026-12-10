"""What the update service needs from outside: the list of releases, the install it would change, and where it remembers
the last check. The service takes these as arguments; the adapters behind them hold the network, git and pip."""

from __future__ import annotations

from typing import Optional, Protocol

from pokepod.domain.workspace.update_plan import InstallInfo


class SourceUnavailable(Exception):
    """The releases could not be read (offline, rate limited, the repository not found). The message says which, in words."""


class ReleaseSource(Protocol):
    def fetch(self) -> list[dict]:
        """GitHub's release rows, as the API answers them. Raises SourceUnavailable."""


class Install(Protocol):
    def detect(self) -> InstallInfo:
        """What this install is and whether it is safe to move."""

    def run(self, argv: tuple) -> tuple[int, str]:
        """Run one command; (exit status, the end of its output). Never raises for a command that fails."""

    def changelog(self, root: str) -> str:
        """The text of CHANGELOG.md in the checkout, or ''."""


class UpdateStore(Protocol):
    def save(self, *, checked_at: int, current: str, latest_tag: str, latest_pre: bool, error: str) -> None: ...

    def last(self) -> Optional[dict]:
        """{"checked_at", "current", "latest_tag", "latest_pre", "error", "notified_tag"} or None before the first check."""

    def mark_notified(self, tag: str) -> None: ...
