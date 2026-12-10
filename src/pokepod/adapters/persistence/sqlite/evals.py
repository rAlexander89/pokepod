"""SQLite store of eval cases and the runs made on them. All of it stays on this machine until a person shares results."""

from __future__ import annotations

import json
import sqlite3

SCHEMA = """
create table if not exists eval_case (
    id         integer primary key autoincrement,
    title      text not null,
    brief      text not null,
    start      text not null,
    check_kind text not null,
    test_cmd   text not null default '',
    nature     text not null default 'other',
    hidden     text not null default '{}',
    source     text not null default '',
    created_at integer not null
);
create table if not exists eval_result (
    id               integer primary key autoincrement,
    case_id          integer not null references eval_case(id),
    variant          text not null,
    model            text not null default '',
    changed_roles    text not null default '[]',
    passed           integer,
    tokens           text not null,
    seconds          real not null default 0,
    plan_steps       integer not null default 0,
    steps_not_needed integer not null default 0,
    run_dir          text not null default '',
    shared_at        integer,
    created_at       integer not null,
    report           text not null default ''
);
create index if not exists eval_result_variant on eval_result (variant, case_id);
"""


def _case(r) -> dict:
    return {"id": r["id"], "title": r["title"], "brief": r["brief"], "start": r["start"], "check": r["check_kind"],
            "test_cmd": r["test_cmd"], "nature": r["nature"], "hidden": json.loads(r["hidden"] or "{}"),
            "source": r["source"], "created_at": r["created_at"]}


def _result(r) -> dict:
    return {"id": r["id"], "case_id": r["case_id"], "variant": r["variant"], "model": r["model"],
            "changed_roles": json.loads(r["changed_roles"]), "passed": None if r["passed"] is None else bool(r["passed"]),
            "tokens": json.loads(r["tokens"]), "seconds": r["seconds"], "plan_steps": r["plan_steps"],
            "steps_not_needed": r["steps_not_needed"], "report": r["report"], "run_dir": r["run_dir"], "shared_at": r["shared_at"],
            "created_at": r["created_at"]}


class SqliteEvals:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        conn.row_factory = sqlite3.Row

    def add_case(self, c: dict, source: str, now: int) -> int:
        cur = self._conn.execute(
            "insert into eval_case (title, brief, start, check_kind, test_cmd, nature, hidden, source, created_at) "
            "values (?,?,?,?,?,?,?,?,?)",
            (c["title"], c["brief"], c["start"], c["check"], c["test_cmd"], c["nature"], json.dumps(c["hidden"]),
             source, now))
        self._conn.commit()
        return cur.lastrowid

    def cases(self) -> list[dict]:
        return [_case(r) for r in self._conn.execute("select * from eval_case order by id")]

    def case(self, case_id: int) -> dict | None:
        r = self._conn.execute("select * from eval_case where id = ?", (case_id,)).fetchone()
        return _case(r) if r else None

    def add_result(self, r: dict, run_dir: str, now: int) -> int:
        cur = self._conn.execute(
            "insert into eval_result (case_id, variant, model, changed_roles, passed, tokens, seconds, plan_steps, "
            "steps_not_needed, report, run_dir, created_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["case_id"], r["variant"], r["model"], json.dumps(r["changed_roles"]),
             None if r["passed"] is None else int(r["passed"]), json.dumps(r["tokens"]), r["seconds"], r["plan_steps"],
             r["steps_not_needed"], r.get("report", ""), run_dir, now))
        self._conn.commit()
        return cur.lastrowid

    def results(self, variant: str | None = None) -> list[dict]:
        sql, args = "select * from eval_result", ()
        if variant:
            sql, args = sql + " where variant = ?", (variant,)
        return [_result(r) for r in self._conn.execute(sql + " order by id", args)]

    def mark_shared(self, ids: list[int], now: int) -> None:
        self._conn.executemany("update eval_result set shared_at = ? where id = ?", [(now, i) for i in ids])
        self._conn.commit()
