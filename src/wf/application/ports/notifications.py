"""The notification ports: how the engine and its plugins raise notices to the user, and how the user reads them.

A notice has a kind (error, warning, or info), a source (the plugin or part of the engine that raised it), and a
message. It stays open until it is acknowledged.
"""

from __future__ import annotations

from typing import Protocol

NOTICE_KINDS = ("error", "warning", "info")


class NoticeSink(Protocol):
    """Records a notice. The engine, and every plugin through the host, raise notices through this."""

    def raise_notice(self, kind: str, source: str, message: str) -> None: ...


class NoticeQueries(Protocol):
    """Reads the notices the user has not acknowledged yet, and acknowledges them."""

    def open_notices(self) -> list[dict]: ...

    def acknowledge(self, notice_id: int) -> bool: ...
