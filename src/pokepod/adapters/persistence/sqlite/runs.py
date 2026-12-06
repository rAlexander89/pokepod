"""SQLite run registry: one row per workflow run."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from pokepod.domain.execution.run import Run

SCHEMA = """
create table if not exists runs (
    id text primary key,
    request text not null,
    status text not null,
    created_at integer not null
)
"""


# The columns a Run is built from. Named, not "*", so a column added to the table later does not break this.
_COLUMNS = "id, request, status, created_at"


class SqliteRunRegistry:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def create(self, run_id: str, request: str, status: str = "running") -> Run:
        run = Run(run_id, request, status, int(time.time()))
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "insert into runs (id, request, status, created_at) values (?, ?, ?, ?)",
                (run.id, run.request, run.status, run.created_at),
            )
        return run

    def set_status(self, run_id: str, status: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("update runs set status = ? where id = ?", (status, run_id))

    def get(self, run_id: str) -> Run | None:
        with closing(self._connect()) as conn:
            row = conn.execute(f"select {_COLUMNS} from runs where id = ?", (run_id,)).fetchone()
        return Run(**dict(row)) if row else None

    def list(self) -> list[Run]:
        with closing(self._connect()) as conn:
            rows = conn.execute(f"select {_COLUMNS} from runs order by created_at desc").fetchall()
        return [Run(**dict(r)) for r in rows]
