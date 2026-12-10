"""The drafts and the settings, in this plugin's own tables."""

from __future__ import annotations

import json
from contextlib import closing
from typing import Any, Callable

DRAFTS = "ralexander89_pr_review__draft"
SETTINGS = "ralexander89_pr_review__setting"
DEFAULTS = {"watch": "on", "start_hour": "7", "end_hour": "18", "minutes": "7", "model": "claude-sonnet-5-5"}
COLUMNS = ("id", "repo", "number", "url", "title", "author", "head", "reason", "status", "verdict", "summary",
           "findings", "files", "note", "attempts", "created_at", "updated_at", "posted_url")
_JSON = ("findings", "files")


def create(conn) -> None:
    conn.execute(f"""create table {DRAFTS} (
        id integer primary key autoincrement, repo text not null, number integer not null, url text not null,
        title text not null, author text not null, head text not null, reason text not null, status text not null,
        verdict text not null default '', summary text not null default '', findings text not null default '[]',
        files text not null default '[]', note text not null default '', attempts integer not null default 0,
        created_at integer not null, updated_at integer not null, posted_url text not null default '')""")
    conn.execute(f"create table {SETTINGS} (name text primary key, value text not null)")


STEPS = [(1, "drafts and settings", create)]


class Store:
    def __init__(self, connect: Callable[[], Any]):
        self._connect = connect

    def _write(self, sql: str, args: tuple = ()) -> tuple[int, int]:
        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(sql, args)
            return cursor.lastrowid, cursor.rowcount

    def _drafts(self, tail: str, args: tuple = ()) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(f"select {', '.join(COLUMNS)} from {DRAFTS} {tail}", args).fetchall()
        out = [dict(zip(COLUMNS, tuple(r))) for r in rows]
        for row in out:
            for name in _JSON:
                row[name] = json.loads(row[name])
        return out

    def settings(self) -> dict:
        with closing(self._connect()) as conn:
            saved = dict(tuple(r) for r in conn.execute(f"select name, value from {SETTINGS}").fetchall())
        return {**DEFAULTS, **saved}

    def save_settings(self, values: dict) -> None:
        for name, value in values.items():
            self._write(f"insert into {SETTINGS} (name, value) values (?, ?) "
                        "on conflict (name) do update set value = excluded.value", (name, value))

    def get(self, draft_id: int) -> dict | None:
        rows = self._drafts("where id = ?", (draft_id,))
        return rows[0] if rows else None

    def latest(self, repo: str, number: int) -> dict | None:
        rows = self._drafts("where repo = ? and number = ? order by id desc limit 1", (repo, number))
        return rows[0] if rows else None

    def with_status(self, *statuses: str) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        return self._drafts(f"where status in ({marks}) order by id", statuses)

    def newest(self, limit: int = 30) -> list[dict]:
        return self._drafts("order by id desc limit ?", (limit,))

    def add(self, *, repo: str, pr: dict, reason: str, now: int) -> int:
        row_id, _ = self._write(
            f"insert into {DRAFTS} (repo, number, url, title, author, head, reason, status, created_at, updated_at) "
            "values (?, ?, ?, ?, ?, ?, ?, 'reviewing', ?, ?)",
            (repo, pr["number"], pr["url"], pr["title"], (pr.get("author") or {}).get("login", ""), pr["headRefOid"],
             reason, now, now))
        return row_id

    def update(self, draft_id: int, now: int, **fields) -> None:
        values = [json.dumps(v) if k in _JSON else v for k, v in fields.items()]
        sets = ", ".join(f"{k} = ?" for k in [*fields, "updated_at"])
        self._write(f"update {DRAFTS} set {sets} where id = ?", (*values, now, draft_id))

    def claim(self, draft_id: int, was: str, becomes: str) -> bool:
        """Move a draft between statuses only if it still has the first one, so two clicks cannot post twice."""
        _, changed = self._write(f"update {DRAFTS} set status = ? where id = ? and status = ?", (becomes, draft_id, was))
        return changed == 1
