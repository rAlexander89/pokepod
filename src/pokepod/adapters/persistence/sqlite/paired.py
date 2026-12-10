"""SQLite store of paired runs: one task worked down two paths, and what each arm came to. All of it stays on this machine."""

from __future__ import annotations

import json
import sqlite3

SCHEMA = """
create table if not exists paired_run (
    id             integer primary key autoincrement,
    source         text not null,
    ref            text not null default '',
    title          text not null,
    brief          text not null,
    start          text not null,
    nature         text not null default 'other',
    app            text not null default '',
    test_cmd       text not null default '',
    arm_order      text not null default '[]',
    labels         text not null default '{}',
    status         text not null default 'queued',
    note           text not null default '',
    budget         text not null default '{}',
    peak_live      text not null default '{}',
    verdict        text not null default '',
    verdict_reason text not null default '',
    verdict_at     integer,
    quality        text not null default '{}',
    model          text not null default '',
    shared_at      integer,
    adopted_arm    text not null default '',
    adopted_key    text not null default '',
    created_at     integer not null,
    finished_at    integer
);
create table if not exists paired_arm (
    pair_id    integer not null references paired_run(id),
    arm        text not null,
    status     text not null default 'queued',
    started_at integer,
    metrics    text not null default '{}',
    summary    text not null default '',
    patch_path text not null default '',
    run_dir    text not null default '',
    error      text not null default '',
    waited     real not null default 0,
    primary key (pair_id, arm)
);
create index if not exists paired_run_created on paired_run (created_at)
"""


def _pair(r) -> dict:
    return {"id": r["id"], "source": r["source"], "ref": r["ref"], "title": r["title"], "brief": r["brief"], "start": r["start"],
            "nature": r["nature"], "app": r["app"], "test_cmd": r["test_cmd"], "order": json.loads(r["arm_order"]),
            "labels": json.loads(r["labels"]), "status": r["status"], "note": r["note"], "budget": json.loads(r["budget"]),
            "peak_live": json.loads(r["peak_live"]), "verdict": r["verdict"], "verdict_reason": r["verdict_reason"],
            "verdict_at": r["verdict_at"], "quality": json.loads(r["quality"]), "model": r["model"], "shared_at": r["shared_at"],
            "adopted_arm": r["adopted_arm"], "adopted_key": r["adopted_key"],
            "created_at": r["created_at"], "finished_at": r["finished_at"], "arms": {}}


def _arm(r) -> dict:
    return {"arm": r["arm"], "status": r["status"], "started_at": r["started_at"], "metrics": json.loads(r["metrics"]),
            "summary": r["summary"], "patch_path": r["patch_path"], "run_dir": r["run_dir"], "error": r["error"],
            "waited": r["waited"]}


class SqlitePaired:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        conn.row_factory = sqlite3.Row

    def create(self, *, source: str, ref: str, title: str, brief: str, start: str, nature: str, app: str, test_cmd: str,
               order: list, labels: dict, budget: dict, now: int) -> int:
        cur = self._conn.execute(
            "insert into paired_run (source, ref, title, brief, start, nature, app, test_cmd, arm_order, labels, budget, created_at) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?)",
            (source, ref, title, brief, start, nature, app, test_cmd, json.dumps(order), json.dumps(labels), json.dumps(budget), now))
        pid = cur.lastrowid
        for arm in ("harness", "naked"):
            self._conn.execute("insert into paired_arm (pair_id, arm) values (?, ?)", (pid, arm))
        self._conn.commit()
        return pid

    def get(self, pair_id: int) -> dict | None:
        r = self._conn.execute("select * from paired_run where id = ?", (pair_id,)).fetchone()
        return self._with_arms(_pair(r)) if r else None

    def all(self) -> list[dict]:
        return [self._with_arms(_pair(r)) for r in self._conn.execute("select * from paired_run order by id desc")]

    def _with_arms(self, pair: dict) -> dict:
        pair["arms"] = {r["arm"]: _arm(r) for r in self._conn.execute("select * from paired_arm where pair_id = ?", (pair["id"],))}
        return pair

    def started_since(self, since: int) -> int:
        return self._conn.execute("select count(*) from paired_run where created_at >= ?", (since,)).fetchone()[0]

    def set_status(self, pair_id: int, status: str, note: str = "", now: int | None = None, peak_live: dict | None = None) -> None:
        self._conn.execute(
            "update paired_run set status = ?, note = ?, finished_at = coalesce(?, finished_at), peak_live = coalesce(?, peak_live) "
            "where id = ?", (status, note, now if status in ("done", "failed") else None,
                             None if peak_live is None else json.dumps(peak_live), pair_id))
        self._conn.commit()

    def set_arm(self, pair_id: int, arm: str, *, status: str | None = None, started_at: int | None = None, metrics: dict | None = None,
                summary: str | None = None, patch_path: str | None = None, run_dir: str | None = None, error: str | None = None,
                waited: float | None = None) -> None:
        sets, args = [], []
        for col, value in (("status", status), ("started_at", started_at), ("summary", summary), ("patch_path", patch_path),
                           ("run_dir", run_dir), ("error", error), ("waited", waited)):
            if value is not None:
                sets.append(f"{col} = ?")
                args.append(value)
        if metrics is not None:
            sets.append("metrics = ?")
            args.append(json.dumps(metrics))
        if sets:
            self._conn.execute(f"update paired_arm set {', '.join(sets)} where pair_id = ? and arm = ?", (*args, pair_id, arm))
            self._conn.commit()

    def set_verdict(self, pair_id: int, verdict: str, reason: str, now: int, quality: dict | None = None) -> None:
        self._conn.execute("update paired_run set verdict = ?, verdict_reason = ?, verdict_at = ?, quality = ? where id = ?",
                           (verdict, reason, now, json.dumps(quality or {}), pair_id))
        self._conn.commit()

    def set_model(self, pair_id: int, model: str) -> None:
        self._conn.execute("update paired_run set model = ? where id = ?", (model, pair_id))
        self._conn.commit()

    def mark_shared(self, ids: list[int], now: int) -> None:
        self._conn.executemany("update paired_run set shared_at = ? where id = ?", [(now, i) for i in ids])
        self._conn.commit()

    def set_adopted(self, pair_id: int, arm: str, key: str) -> None:
        self._conn.execute("update paired_run set adopted_arm = ?, adopted_key = ? where id = ?", (arm, key, pair_id))
        self._conn.commit()
