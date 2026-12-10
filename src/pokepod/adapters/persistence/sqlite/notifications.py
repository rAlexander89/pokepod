"""The notice log: the SQLite adapter for the notice ports. Notices are kept with their kind, source, and message."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from pokepod.adapters.persistence.sqlite.schema import connect
from pokepod.application.ports.notifications import NOTICE_KINDS, NoticeQueries, NoticeSink, local_path


class NotificationLog(NoticeSink, NoticeQueries):
    def __init__(self, db_path: Path, clock: Callable[[], float] = time.time):
        self._db = Path(db_path)
        self._clock = clock

    def raise_notice(self, kind: str, source: str, message: str, action: str = "", ticket: str = "",
                     stage: str = "", href: str = "", link_text: str = "") -> None:
        if kind not in NOTICE_KINDS:
            raise ValueError(f"a notice is one of {NOTICE_KINDS}, not {kind!r}")
        if href and not local_path(href):
            raise ValueError(f"a notice links to a page of this app, starting with /, not {href!r}")
        conn = connect(self._db)
        try:
            with conn:
                conn.execute("insert into notification (created_at, kind, source, message, action, ticket, stage, href, "
                             "link_text) values (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (int(self._clock()), kind, source, message, action, ticket, stage, href, link_text))
        finally:
            conn.close()

    def open_notices(self) -> list[dict]:
        conn = connect(self._db)
        try:
            rows = conn.execute("select id, created_at, kind, source, message, action, ticket, stage, href, link_text, seen_at from notification "
                                "where acknowledged_at is null order by id desc").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def has_raised(self, source: str) -> bool:
        """Whether a notice from this source was ever raised, acknowledged or not: for what is said once."""
        conn = connect(self._db)
        try:
            return conn.execute("select 1 from notification where source = ? limit 1", (source,)).fetchone() is not None
        finally:
            conn.close()

    def acknowledge(self, notice_id: int) -> bool:
        conn = connect(self._db)
        try:
            with conn:
                cur = conn.execute("update notification set acknowledged_at = ? where id = ? and acknowledged_at is null",
                                   (int(self._clock()), notice_id))
            return cur.rowcount == 1
        finally:
            conn.close()

    def acknowledge_all(self) -> int:
        conn = connect(self._db)
        try:
            with conn:
                cur = conn.execute("update notification set acknowledged_at = ? where acknowledged_at is null",
                                   (int(self._clock()),))
            return cur.rowcount
        finally:
            conn.close()

    def mark_seen(self, notice_id: int) -> None:
        """The person opened it: it stops popping up, and stays listed until it is dealt with."""
        conn = connect(self._db)
        try:
            with conn:
                conn.execute("update notification set seen_at = ? where id = ? and seen_at is null",
                             (int(self._clock()), notice_id))
        finally:
            conn.close()

    def resolve_ticket_run(self, source: str, ticket: str, kind: str = "error") -> int:
        if not source or not ticket:
            return 0
        conn = connect(self._db)
        try:
            with conn:
                cur = conn.execute(
                    "update notification set acknowledged_at = ? where source = ? and ticket = ? and kind = ? "
                    "and acknowledged_at is null", (int(self._clock()), source, ticket, kind))
            return cur.rowcount
        finally:
            conn.close()

    def resolve_action(self, action: str) -> int:
        if not action:
            return 0
        conn = connect(self._db)
        try:
            with conn:
                cur = conn.execute(
                    "update notification set acknowledged_at = ? where action = ? and acknowledged_at is null "
                    "and kind in ('error', 'warning')", (int(self._clock()), action))
            return cur.rowcount
        finally:
            conn.close()

