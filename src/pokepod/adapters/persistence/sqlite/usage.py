"""SQLite token-usage ledger."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Callable

from pokepod.domain.execution.usage import AgentAudit, RunUsage, TokenUsage, UsageRecord, sprint_at

SCHEMA = """
create table if not exists llm_calls (
    id integer primary key autoincrement,
    created_at integer not null,
    agent text not null,
    run_id text,
    ticket text,
    model text not null,
    input_tokens integer not null,
    output_tokens integer not null,
    cache_read_tokens integer not null default 0,
    cache_write_tokens integer not null default 0,
    duration_ms integer,
    note text
);
create index if not exists llm_calls_agent on llm_calls (agent);
"""


class SqliteUsageLog:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self._clock = clock

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def record(self, rec: UsageRecord) -> None:
        if min(rec.input_tokens, rec.output_tokens, rec.cache_read_tokens, rec.cache_write_tokens) < 0:
            raise ValueError("token counts cannot be negative")
        with closing(self._connect()) as conn, conn:
            conn.execute(
                "insert into llm_calls (created_at, agent, run_id, ticket, model, input_tokens, "
                "output_tokens, cache_read_tokens, cache_write_tokens, duration_ms, note) "
                "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(self._clock()) if rec.created_at is None else rec.created_at,
                    rec.agent,
                    rec.run_id,
                    rec.ticket,
                    rec.model,
                    rec.input_tokens,
                    rec.output_tokens,
                    rec.cache_read_tokens,
                    rec.cache_write_tokens,
                    rec.duration_ms,
                    rec.note,
                ),
            )

    def audit(self) -> list[AgentAudit]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "select agent, count(*) as calls, "
                "sum(input_tokens) as tin, sum(output_tokens) as tout, "
                "sum(cache_read_tokens) as tcr, sum(cache_read_tokens + cache_write_tokens + input_tokens) as tall_in "
                "from llm_calls group by agent order by agent"
            ).fetchall()
        out = []
        for r in rows:
            calls = r["calls"]
            out.append(
                AgentAudit(
                    agent=r["agent"],
                    calls=calls,
                    avg_input=r["tin"] / calls,
                    avg_output=r["tout"] / calls,
                    total_input=r["tin"],
                    total_output=r["tout"],
                    cache_hit_ratio=(r["tcr"] / r["tall_in"]) if r["tall_in"] else 0.0,
                )
            )
        return out

    def largest_calls(self, limit: int = 5) -> list[dict]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "select agent, ticket, model, input_tokens, output_tokens, created_at "
                "from llm_calls order by input_tokens + output_tokens desc limit ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def run_usage(self) -> list[RunUsage]:
        """Every agent run with its tokens, oldest first, then any model call that was not an agent run."""
        with closing(self._connect()) as conn:
            runs = conn.execute(
                "select a.key, a.stage, a.role, a.started_at as at, c.model, c.input_tokens, c.output_tokens, "
                "c.cache_read_tokens, c.cache_write_tokens from agent_run a "
                # one row per run: runs that shared a log give its tokens to the last of them, the one that wrote it
                "left join llm_calls c on c.id = (select max(id) from llm_calls where run_id = a.output_path) "
                "and a.id = (select max(id) from agent_run where output_path = a.output_path) "
                "order by a.id").fetchall()
            others = conn.execute(
                "select coalesce(ticket, '') as key, '' as stage, agent as role, created_at as at, model, input_tokens, "
                "output_tokens, cache_read_tokens, cache_write_tokens from llm_calls c where not exists "
                "(select 1 from agent_run a where a.output_path = c.run_id) order by id").fetchall()
            current = {r["key"]: r["sprint_id"] for r in conn.execute("select key, sprint_id from ticket")}
            history: dict[str, list] = {}
            for r in conn.execute("select ticket_key, at, from_value, to_value from ticket_event "
                                  "where kind = 'sprint' order by at, id"):
                history.setdefault(r["ticket_key"], []).append((r["at"], r["from_value"], r["to_value"]))
        return [RunUsage(r["key"], r["stage"], r["role"], r["at"], None if r["model"] is None else TokenUsage(
            r["model"], r["input_tokens"], r["output_tokens"], r["cache_read_tokens"], r["cache_write_tokens"]),
            sprint_at(history.get(r["key"], []), current.get(r["key"]), r["at"])) for r in [*runs, *others]]

    def sprint_names(self) -> dict[str, str]:
        with closing(self._connect()) as conn:
            return {str(r["id"]): r["name"] for r in conn.execute("select id, name from sprint")}

    def unrecorded_runs(self) -> list[dict]:
        """Agent runs with no tokens recorded yet."""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "select a.key, a.role, a.started_at, a.output_path from agent_run a where not exists "
                "(select 1 from llm_calls c where c.run_id = a.output_path) "
                "and a.id = (select max(id) from agent_run where output_path = a.output_path) order by a.id").fetchall()
        return [dict(r) for r in rows]
