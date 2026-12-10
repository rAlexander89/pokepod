"""Where Pokepod remembers its last look for a newer version: one row, on this machine, sent nowhere."""

from __future__ import annotations

from pathlib import Path
from typing import Optional


SCHEMA = """
create table if not exists update_check (
    id            integer primary key check (id = 1),
    checked_at    integer not null,
    current       text not null default '',
    latest_tag    text not null default '',
    latest_pre    integer not null default 0,
    error         text not null default '',
    notified_tag  text not null default ''
);
"""


def connect(path):
    """The shared connection helper lives in schema.py, which imports this module for its table: import it at the call."""
    from pokepod.adapters.persistence.sqlite.schema import connect as _connect
    return _connect(path)


class SqliteUpdateCheck:
    def __init__(self, db_path: Path):
        self._db = Path(db_path)

    def save(self, *, checked_at: int, current: str, latest_tag: str, latest_pre: bool, error: str) -> None:
        conn = connect(self._db)
        try:
            with conn:
                conn.execute(
                    "insert into update_check (id, checked_at, current, latest_tag, latest_pre, error) values (1,?,?,?,?,?) "
                    "on conflict(id) do update set checked_at = excluded.checked_at, current = excluded.current, "
                    "latest_tag = excluded.latest_tag, latest_pre = excluded.latest_pre, error = excluded.error",
                    (checked_at, current, latest_tag, int(latest_pre), error))
        finally:
            conn.close()

    def last(self) -> Optional[dict]:
        conn = connect(self._db)
        try:
            row = conn.execute("select checked_at, current, latest_tag, latest_pre, error, notified_tag from update_check "
                               "where id = 1").fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {"checked_at": row[0], "current": row[1], "latest_tag": row[2], "latest_pre": bool(row[3]), "error": row[4],
                "notified_tag": row[5]}

    def mark_notified(self, tag: str) -> None:
        conn = connect(self._db)
        try:
            with conn:
                conn.execute("update update_check set notified_tag = ? where id = 1", (tag,))
        finally:
            conn.close()
