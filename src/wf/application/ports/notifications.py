"""The notification ports: how the engine and its plugins raise notices to the user, and how the user reads them.

A notice has a kind (error, warning, or info), a source (the plugin or part of the engine that raised it), and a
message. It stays open until it is acknowledged.
"""

from __future__ import annotations

from typing import Protocol

NOTICE_KINDS = ("error", "warning", "info", "success")
RETRYABLE_KINDS = ("error", "warning")  # a success clears these when the action that raised them succeeds


class NoticeSink(Protocol):
    """Records a notice. The engine, and every plugin through the host, raise notices through this."""

    def raise_notice(self, kind: str, source: str, message: str, action: str = "", ticket: str = "",
                     stage: str = "") -> None:
        """`action` names what the user can try again, for example "jira.sync"; empty when there is nothing to retry.
        `ticket` and `stage` say where an error came from, when it came from a ticket at a stage."""
        ...


class NoticeQueries(Protocol):
    """Reads the notices the user has not acknowledged yet, and acknowledges them."""

    def open_notices(self) -> list[dict]: ...

    def acknowledge(self, notice_id: int) -> bool: ...

    def resolve_action(self, action: str) -> int:
        """Acknowledge the open errors and warnings raised by an action, after that action has succeeded."""
        ...
