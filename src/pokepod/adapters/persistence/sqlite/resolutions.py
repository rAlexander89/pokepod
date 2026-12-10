"""SQLite store of what was tried for each failure Pokepod was asked to fix. Local only: it holds redacted words and commands, never a value."""

from __future__ import annotations

import json
import sqlite3

SCHEMA = """
create table if not exists resolutions (
    id          text primary key,
    check_id    text not null,
    kind        text not null,
    subject     text not null default '',
    failure     text not null default '',
    status      text not null default 'open',
    tried       text not null default '[]',
    suggestion  text not null default '',
    current     text not null default '',
    waits       integer not null default 0,
    updated     integer not null default 0
)
"""


def _row(r) -> dict:
    out = {k: r[k] for k in r.keys()}
    out["tried"] = json.loads(out["tried"] or "[]")
    out["current"] = json.loads(out["current"]) if out["current"] else None
    return out


class SqliteResolutions:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def get(self, rid: str) -> dict | None:
        r = self._conn.execute("select * from resolutions where id = ?", (rid,)).fetchone()
        return _row(r) if r else None

    def put(self, row: dict) -> None:
        self._conn.execute(
            "insert into resolutions (id, check_id, kind, subject, failure, status, tried, suggestion, current, waits, updated) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict(id) do update set failure = excluded.failure, "
            "status = excluded.status, tried = excluded.tried, suggestion = excluded.suggestion, current = excluded.current, "
            "waits = excluded.waits, updated = excluded.updated",
            (row["id"], row["check_id"], row["kind"], row.get("subject", ""), row.get("failure", ""), row.get("status", "open"),
             json.dumps(row.get("tried", [])), row.get("suggestion", ""), json.dumps(row["current"]) if row.get("current") else "",
             int(row.get("waits", 0)), int(row.get("updated", 0))))
        self._conn.commit()

    def rows(self) -> list[dict]:
        return [_row(r) for r in self._conn.execute("select * from resolutions order by updated desc")]
