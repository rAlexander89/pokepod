"""SQLite store of fix memory records and their vectors. All of it stays on this machine: nothing here is ever sent."""

from __future__ import annotations

import json
import sqlite3

SCHEMA = """
create table if not exists fix_memory (
    id          integer primary key autoincrement,
    at          integer not null,
    ticket      text not null,
    flag        text not null default '',
    repo        text not null default '',
    kind        text not null,
    role        text not null default '',
    stage       text not null default '',
    summary     text not null,
    ask         text not null default '',
    evidence    text not null default '',
    run_id      text not null default '',
    how         text not null,
    text        text not null default '',
    settings    text not null default '[]',
    fingerprint text not null,
    fix_key     text not null,
    verdict     text not null default 'unknown',
    why         text not null default '',
    scored_at   integer not null default 0,
    no_suggest  integer not null default 0,
    embedder    text not null default '',
    vector      text not null default '[]'
);
create index if not exists fix_memory_fingerprint on fix_memory (fingerprint, fix_key);
create index if not exists fix_memory_ticket on fix_memory (ticket, verdict);
create table if not exists app_notes (
    repo        text not null,
    app         text not null,
    at          integer not null,
    body        text not null,
    primary key (repo, app)
)
"""

_COLUMNS = ("id", "at", "ticket", "flag", "repo", "kind", "role", "stage", "summary", "ask", "evidence", "run_id", "how", "text",
            "settings", "fingerprint", "fix_key", "verdict", "why", "scored_at", "no_suggest", "embedder")


def _row(r, with_vectors: bool) -> dict:
    out = {c: r[c] for c in _COLUMNS}
    out["settings"] = json.loads(out["settings"] or "[]")
    out["no_suggest"] = bool(out["no_suggest"])
    if with_vectors:
        out["vector"] = json.loads(r["vector"] or "[]")
    return out


class SqliteFixMemory:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def add(self, record: dict, vector: list[float], embedder: str) -> int:
        cur = self._conn.execute(
            "insert into fix_memory (at, ticket, flag, repo, kind, role, stage, summary, ask, evidence, run_id, how, text, "
            "settings, fingerprint, fix_key, verdict, why, scored_at, no_suggest, embedder, vector) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (record["at"], record["ticket"], record.get("flag", ""), record["repo"], record["kind"], record["role"],
             record["stage"], record["summary"], record["ask"], record["evidence"], record["run_id"], record["how"],
             record["text"], json.dumps(record["settings"]), record["fingerprint"], record["fix_key"], record["verdict"],
             record["why"], record["scored_at"], embedder, json.dumps([round(x, 5) for x in vector])))
        self._conn.commit()
        return int(cur.lastrowid)

    def get(self, record_id: int) -> dict | None:
        r = self._conn.execute("select * from fix_memory where id = ?", (record_id,)).fetchone()
        return _row(r, False) if r else None

    def rows(self, with_vectors: bool = False, embedder: str = "") -> list[dict]:
        sql = "select * from fix_memory" + (" where embedder = ?" if embedder else "") + " order by at desc, id desc"
        return [_row(r, with_vectors) for r in self._conn.execute(sql, (embedder,) if embedder else ())]

    def open_for_scoring(self, since: int) -> list[dict]:
        """Records still unknown, and the ones called "worked" recently (a flag that comes back later turns them over)."""
        return [_row(r, False) for r in self._conn.execute(
            "select * from fix_memory where verdict = 'unknown' or (verdict = 'worked' and scored_at >= ?) order by at", (since,))]

    def set_verdict(self, record_id: int, verdict: str, why: str, at: int) -> None:
        self._conn.execute("update fix_memory set verdict = ?, why = ?, scored_at = ? where id = ?", (verdict, why, at, record_id))
        self._conn.commit()

    def set_summary(self, record_id: int, summary: str, vector: list[float], embedder: str) -> None:
        self._conn.execute("update fix_memory set summary = ?, vector = ?, embedder = ? where id = ?",
                           (summary, json.dumps([round(x, 5) for x in vector]), embedder, record_id))
        self._conn.commit()

    def set_no_suggest(self, record_id: int, on: bool) -> None:
        self._conn.execute("update fix_memory set no_suggest = ? where id = ?", (1 if on else 0, record_id))
        self._conn.commit()

    def set_vector(self, record_id: int, vector: list[float], embedder: str) -> None:
        self._conn.execute("update fix_memory set vector = ?, embedder = ? where id = ?",
                           (json.dumps([round(x, 5) for x in vector]), embedder, record_id))
        self._conn.commit()

    def delete(self, record_id: int) -> bool:
        """The record and its vector (one row holds both)."""
        gone = self._conn.execute("delete from fix_memory where id = ?", (record_id,)).rowcount > 0
        self._conn.commit()
        return gone

    def delete_many(self, ids: list[int]) -> None:
        for record_id in ids:
            self.delete(record_id)

    def delete_all(self) -> int:
        gone = self._conn.execute("delete from fix_memory").rowcount
        self._conn.commit()
        return gone

    def count(self) -> int:
        return int(self._conn.execute("select count(*) from fix_memory").fetchone()[0])

    def size_bytes(self) -> int:
        row = self._conn.execute("select coalesce(sum(length(summary) + length(ask) + length(evidence) + length(text) + "
                                 "length(settings) + length(vector)), 0) from fix_memory").fetchone()
        return int(row[0])


class SqliteAppNotes:
    """The scout's notes, one for each app of a repo, in the fix memory's own database. Names and paths only: the note is
    cleaned (see domain/workspace/scout.py) before it reaches here."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def get(self, repo: str, app: str) -> dict | None:
        r = self._conn.execute("select body from app_notes where repo = ? and app = ?", (repo, app)).fetchone()
        return json.loads(r["body"]) if r else None

    def put(self, repo: str, app: str, note: dict) -> None:
        self._conn.execute("insert into app_notes (repo, app, at, body) values (?, ?, ?, ?) "
                           "on conflict (repo, app) do update set at = excluded.at, body = excluded.body",
                           (repo, app, int(note.get("written_at") or 0), json.dumps(note, sort_keys=True)))
        self._conn.commit()

    def adopt(self, repo: str) -> int:
        """Notes written before a repo was linked sit under an empty repo name. Move each to `repo`, keeping the newer one
        where both exist, so one app has one note. Returns how many were moved or dropped."""
        if not repo:
            return 0
        rows = self._conn.execute("select app, at, body from app_notes where repo = ''").fetchall()
        for r in rows:
            have = self._conn.execute("select at from app_notes where repo = ? and app = ?", (repo, r["app"])).fetchone()
            if have is None or r["at"] > have["at"]:
                self._conn.execute("insert into app_notes (repo, app, at, body) values (?, ?, ?, ?) on conflict (repo, app) "
                                   "do update set at = excluded.at, body = excluded.body", (repo, r["app"], r["at"], r["body"]))
        self._conn.execute("delete from app_notes where repo = ''")
        self._conn.commit()
        return len(rows)

    def all(self, repo: str) -> list[dict]:
        return [json.loads(r["body"]) for r in self._conn.execute("select body from app_notes where repo = ? order by app", (repo,))]

    def delete(self, repo: str, app: str) -> bool:
        gone = self._conn.execute("delete from app_notes where repo = ? and app = ?", (repo, app)).rowcount > 0
        self._conn.commit()
        return gone

    def clear(self) -> int:
        gone = self._conn.execute("delete from app_notes").rowcount
        self._conn.commit()
        return gone
