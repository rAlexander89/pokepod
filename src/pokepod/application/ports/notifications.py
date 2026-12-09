"""The notification ports: how the engine and its plugins raise notices to the user, and how the user reads them.

A notice has a kind (error, warning, or info), a source (the plugin or part of the engine that raised it), and a
message. It stays open until it is acknowledged.
"""

from __future__ import annotations

from typing import Protocol

NOTICE_KINDS = ("error", "warning", "info", "success")
RETRYABLE_KINDS = ("error", "warning")  # a success clears these when the action that raised them succeeds


def local_path(href: str) -> bool:
    """Whether a link stays in this app: a path from the root, never another site (nor "//host", which a browser reads
    as one)."""
    return href.startswith("/") and not href.startswith("//") and "\\" not in href and href.isprintable()


class NoticeSink(Protocol):
    """Records a notice. The engine, and every plugin through the host, raise notices through this."""

    def raise_notice(self, kind: str, source: str, message: str, action: str = "", ticket: str = "",
                     stage: str = "", href: str = "", link_text: str = "") -> None:
        """`href` is a page of this app the notice leads to, with `link_text` on its button.
        `action` names what the user can try again, for example "jira.sync"; empty when there is nothing to retry.
        `ticket` and `stage` say where an error came from, when it came from a ticket at a stage."""
        ...


class NoticeQueries(Protocol):
    """Reads the notices the user has not acknowledged yet, and acknowledges them."""

    def open_notices(self) -> list[dict]: ...

    def acknowledge(self, notice_id: int) -> bool: ...

    def has_raised(self, source: str) -> bool:
        """Whether a notice from this source was ever raised, acknowledged or not."""
        ...

    def acknowledge_all(self) -> int:
        """Acknowledge every open notice. The records stay. Returns how many were open."""
        ...

    def resolve_ticket_run(self, source: str, ticket: str, kind: str = "error") -> int:
        """Acknowledge the open errors that a ticket's runs of this source raised ("dev run", for a ticket), after a later
        run of the same role on the same ticket succeeded: whatever stopped it is resolved."""
        ...

    def resolve_action(self, action: str) -> int:
        """Acknowledge the open errors and warnings raised by an action, after that action has succeeded."""
        ...
