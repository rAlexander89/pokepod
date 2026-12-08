"""SQLite store of token predictions: one row per prediction. A ticket that is planned again gets a new version, and the
earlier rows stay. The JSON columns are text, which SQLite's json functions can query."""

from __future__ import annotations

import json
import sqlite3

SCHEMA = """
create table if not exists token_prediction (
    id                 integer primary key autoincrement,
    ticket_key         text not null,
    version            integer not null,
    nature             text not null,
    area               text not null,
    dev_model          text not null,            -- the model the prediction agent chose for dev
    chosen_model       text not null default '', -- what the person chose instead, when they did
    prediction         text not null,            -- JSON: tokens per model and kind, reasoning
    setup              text not null,            -- JSON: the agent versions and models in force
    plan_model         text not null default '', -- the model staff wrote this plan on
    planning           text not null default '{}', -- JSON: what product and staff used to write it
    result             text not null default '{}',
    outcome            text not null default '', -- '' while open, else merged, closed, abandoned or replaced
    difference         integer,                  -- counted tokens used minus predicted
    difference_pct     real,
    plan_at            integer not null default 0,
    from_run           integer not null,         -- runs after this agent_run id belong to this row
    from_event         integer not null,
    created_at         integer not null,
    closed_at          integer,
    telemetry_sent_at  integer,
    unique (ticket_key, version)
);
create index if not exists token_prediction_open on token_prediction (outcome, ticket_key);
"""

_JSON = ("prediction", "setup", "planning", "result")
_SENT_BACK_BY = ("pr_review", "perf_review", "qa", "performance", "pr_agent", "harness")


def _row(r) -> dict:
    out = dict(r)
    for name in _JSON:
        out[name] = json.loads(out[name] or "{}")
    return out


class SqlitePredictions:
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def _all(self, where: str = "", args: tuple = ()) -> list[dict]:
        return [_row(r) for r in self._conn.execute(f"select * from token_prediction {where}", args)]

    def instance_id(self) -> str:
        """The random id the telemetry server gave this copy, or ""."""
        row = self._conn.execute("select value from meta where key = 'telemetry_instance'").fetchone()
        return row[0] if row else ""

    def set_instance_id(self, value: str) -> None:
        self._set_meta("telemetry_instance", value)

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute("insert into meta (key, value) values (?, ?) on conflict(key) do update set value = excluded.value",
                           (key, value))
        self._conn.commit()

    def retired_ids(self) -> list[str]:
        """Ids the server has still to be told to end."""
        row = self._conn.execute("select value from meta where key = 'telemetry_retired'").fetchone()
        return json.loads(row[0]) if row and row[0] else []

    def forget_retired(self, value: str) -> None:
        self._set_meta("telemetry_retired", json.dumps([v for v in self.retired_ids() if v != value]))

    def retire_instance(self) -> None:
        """Sharing was turned off: stop using the id, drop its tokens, and remember to tell the server."""
        held = self.instance_id()
        if held:
            self._set_meta("telemetry_retired", json.dumps([*self.retired_ids(), held]))
            self.set_instance_id("")
        self._conn.execute("update token_prediction set telemetry_token = '' where telemetry_token != ''")
        self._conn.commit()

    def open_row(self, key: str) -> dict | None:
        rows = self._all("where ticket_key = ? and outcome = '' order by version desc limit 1", (key,))
        return rows[0] if rows else None

    def latest(self, key: str) -> dict | None:
        rows = self._all("where ticket_key = ? order by version desc limit 1", (key,))
        return rows[0] if rows else None

    def for_ticket(self, key: str) -> list[dict]:
        return self._all("where ticket_key = ? order by version", (key,))

    def open_rows(self) -> list[dict]:
        return self._all("where outcome = '' order by id")

    def with_outcome(self, *outcomes: str) -> list[dict]:
        marks = ",".join("?" * len(outcomes))
        return self._all(f"where outcome in ({marks}) order by id", outcomes)

    def newest(self, limit: int = 100) -> list[dict]:
        return self._all("order by id desc limit ?", (limit,))

    def add(self, *, key: str, nature: str, area: str, dev_model: str, prediction: dict, setup: dict, plan_at: int,
            at: int, plan_model: str = "", planning: dict | None = None) -> int:
        version = (self.latest(key) or {}).get("version", 0) + 1
        run, event = self.watermarks(key)
        cur = self._conn.execute(
            "insert into token_prediction (ticket_key, version, nature, area, dev_model, prediction, setup, plan_at, "
            "from_run, from_event, created_at, plan_model, planning) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (key, version, nature, area, dev_model, json.dumps(prediction), json.dumps(setup), plan_at, run, event, at,
             plan_model, json.dumps(planning or {})))
        self._conn.commit()
        return cur.lastrowid

    def update(self, row_id: int, **fields) -> None:
        if not fields:
            return
        values = [json.dumps(v) if k in _JSON else v for k, v in fields.items()]
        self._conn.execute(f"update token_prediction set {', '.join(f'{k} = ?' for k in fields)} where id = ?",
                           (*values, row_id))
        self._conn.commit()

    # --- what really happened ----------------------------------------------------------------

    def watermarks(self, key: str) -> tuple[int, int]:
        run = self._conn.execute("select coalesce(max(id), 0) from agent_run where key = ?", (key,)).fetchone()[0]
        event = self._conn.execute("select coalesce(max(id), 0) from ticket_event where ticket_key = ?", (key,)).fetchone()[0]
        return run, event

    def runs_since(self, key: str, after: int) -> list[dict]:
        """Each run after the watermark with the tokens it reported; `model` is None when it reported none."""
        return [dict(r) for r in self._conn.execute(
            "select a.id, a.role, c.model, c.input_tokens as new_input, c.output_tokens as output, "
            "c.cache_write_tokens as cache_write, c.cache_read_tokens as cache_read "
            "from agent_run a left join llm_calls c on c.run_id = a.output_path and c.ticket = a.key "
            "where a.key = ? and a.id > ? order by a.id", (key, after))]

    def count_notes(self, kind: str) -> int:
        """How many notes of this kind the whole board has: the place in a rotation."""
        return self._conn.execute("select count(*) from ticket_event where kind = ?", (kind,)).fetchone()[0]

    def sent_back_since(self, key: str, after: int) -> int:
        marks = ",".join("?" * len(_SENT_BACK_BY))
        return self._conn.execute(
            "select count(*) from ticket_event where ticket_key = ? and id > ? and kind = 'stage' "
            f"and to_value in ('in_dev', 'in_refinement') and actor in ({marks})",
            (key, after, *_SENT_BACK_BY)).fetchone()[0]
