"""SQLite store of the changes Dev made and what git later showed of their lines. Local only: nothing here is sent anywhere."""

from __future__ import annotations

import json
import sqlite3

SCHEMA = """
create table if not exists dev_change (
    ticket_key text primary key,
    commits    text not null default '[]',
    merged_at  integer not null,
    overall    text not null default '',
    model      text not null default ''
);
create table if not exists outcome_check (
    ticket_key     text not null,
    days           integer not null,
    written        integer not null default 0,
    traced         integer not null default 0,
    unattributable integer not null default 0,
    surviving      integer not null default 0,
    rewritten      integer not null default 0,
    fixes          integer not null default 0,
    reason         text not null default '',
    checked_at     integer not null,
    primary key (ticket_key, days)
);
"""


class SqliteOutcomes:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        conn.row_factory = sqlite3.Row

    def track(self, key: str, commits: list[str], merged_at: int, overall: str, model: str) -> None:
        self._conn.execute(
            "insert into dev_change (ticket_key, commits, merged_at, overall, model) values (?,?,?,?,?) "
            "on conflict(ticket_key) do update set commits = excluded.commits, merged_at = excluded.merged_at, "
            "overall = excluded.overall, model = excluded.model",
            (key, json.dumps(commits), merged_at, overall, model))
        self._conn.commit()

    def changes(self) -> list[dict]:
        return [{"key": r["ticket_key"], "commits": json.loads(r["commits"]), "merged_at": r["merged_at"],
                 "overall": r["overall"], "model": r["model"]}
                for r in self._conn.execute("select * from dev_change order by merged_at")]

    def done(self, key: str) -> set[int]:
        return {r["days"] for r in self._conn.execute("select days from outcome_check where ticket_key = ?", (key,))}

    def add_check(self, key: str, days: int, numbers: dict, reason: str, now: int) -> None:
        self._conn.execute(
            "insert or replace into outcome_check (ticket_key, days, written, traced, unattributable, surviving, rewritten, "
            "fixes, reason, checked_at) values (?,?,?,?,?,?,?,?,?,?)",
            (key, days, numbers["written"], numbers["traced"], numbers["unattributable"], numbers["surviving"],
             numbers["rewritten"], numbers["fixes"], reason, now))
        self._conn.commit()

    def checks(self) -> list[dict]:
        """Each check with its change's overall outcome and model."""
        return [dict(r) for r in self._conn.execute(
            "select c.ticket_key as key, c.days, c.written, c.traced, c.unattributable, c.surviving, c.rewritten, c.fixes, "
            "c.reason, c.checked_at, d.overall, d.model from outcome_check c join dev_change d on d.ticket_key = c.ticket_key "
            "order by c.days, c.ticket_key")]
