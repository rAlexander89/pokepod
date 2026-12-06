"""One migration runner for every SQLite namespace.

A namespace is the core, or a plugin. Each has numbered steps, applied in order and recorded in one table,
`schema_migrations`. Opening a database never changes it: only `apply` does, and `pokepod upgrade` calls that.

A plugin namespace (`plugin=True`) runs its steps under an authorizer that allows changes only to tables and
views whose names start with the namespace prefix. It cannot touch core tables, attach files, or change pragmas.
"""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Callable, Iterable

BOOKKEEPING = """
create table if not exists schema_migrations (
    namespace  text not null,
    version    integer not null,
    name       text not null,
    applied_at integer not null,
    primary key (namespace, version)
);
"""


def table_prefix(identity: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", identity.lower()).strip("_") + "__"


class NotCurrent(Exception):
    """The database is missing, or steps are waiting. Run `pokepod upgrade`."""

    def __init__(self, message: str, pending: Iterable = ()):
        super().__init__(message)
        self.pending = list(pending)


class NewerDatabase(Exception):
    """The database was migrated by newer code than this one. Nothing is changed."""


@dataclass(frozen=True)
class Step:
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class Namespace:
    name: str
    steps: tuple[Step, ...]
    plugin: bool = False

    def __post_init__(self) -> None:
        versions = [s.version for s in self.steps]
        if versions != list(range(1, len(versions) + 1)):
            raise ValueError(f"{self.name}: steps must be numbered 1, 2, ... in order, got {versions}")

    @property
    def prefix(self) -> str:
        """The prefix a plugin's table names start with: the identity, lower-cased, with every run of characters
        that is not a letter or digit as one underscore. "rAlexander89/agents" is "ralexander89_agents__"."""
        return table_prefix(self.name)

    @property
    def latest(self) -> int:
        return len(self.steps)


Plan = list  # of (Namespace, Step)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("select 1 from sqlite_master where type = 'table' and name = ?", (name,)).fetchone() is not None


def applied_versions(conn: sqlite3.Connection, namespace: str) -> dict[int, str]:
    if not _table_exists(conn, "schema_migrations"):
        return {}
    rows = conn.execute("select version, name from schema_migrations where namespace = ?", (namespace,))
    return {version: name for version, name in rows}


def plan(conn: sqlite3.Connection, namespaces: Iterable[Namespace]) -> Plan:
    """The steps this database still needs, in order. Raises NewerDatabase if it is ahead of this code."""
    out: Plan = []
    for ns in namespaces:
        have = applied_versions(conn, ns.name)
        newest = max(have, default=0)
        if newest > ns.latest:
            raise NewerDatabase(
                f"{ns.name}: the database is at step {newest}, but this code knows up to step {ns.latest}. "
                "Use the newer pokepod, or restore a backup.")
        out.extend((ns, step) for step in ns.steps if step.version not in have)
    return out


def apply(conn: sqlite3.Connection, steps: Plan, clock: Callable[[], float] = time.time) -> None:
    """Run each step and record it, one step at a time. A failing step rolls back and stops the run.

    Connection must be in autocommit mode (isolation_level=None). Some steps call libraries that commit on their
    own, so the record is written after the step and the transaction is closed only if still open.
    """
    conn.execute(BOOKKEEPING)
    for ns, step in steps:
        conn.execute("begin immediate")
        try:
            before = _schema(conn) if ns.plugin else None
            if ns.plugin:
                conn.set_authorizer(confine(ns.prefix))
            try:
                step.apply(conn)
            finally:
                conn.set_authorizer(None)
            if ns.plugin:
                _check_confined(ns, before, _schema(conn))
            conn.execute(
                "insert into schema_migrations (namespace, version, name, applied_at) values (?, ?, ?, ?)",
                (ns.name, step.version, step.name, int(clock())))
            if conn.in_transaction:
                conn.execute("commit")
        except Exception:
            if conn.in_transaction:
                conn.execute("rollback")
            raise


class Confinement(Exception):
    """A plugin step changed something outside its own tables. The step was rolled back."""


def _schema(conn: sqlite3.Connection) -> set:
    return set(conn.execute("select type, name, tbl_name, sql from sqlite_master").fetchall())


def _check_confined(ns: Namespace, before: set, after: set) -> None:
    """Every schema object a plugin step created, changed or dropped must belong to the plugin. SQLite reports
    DDL as writes to sqlite_master, which the authorizer cannot tell apart, so the check compares the schema
    before and after. sqlite_sequence is created by SQLite itself when a table uses AUTOINCREMENT."""
    for kind, name, table, _sql in before ^ after:
        if name == "sqlite_sequence":
            continue
        owner = table if kind in ("index", "trigger") else name
        if not owner or not owner.startswith(ns.prefix):
            raise Confinement(f"{ns.name} changed {kind} {name}, which is not one of its tables")


# --- confinement for plugin namespaces -------------------------------------------------------

_ALWAYS_OK = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION,
              sqlite3.SQLITE_SAVEPOINT, sqlite3.SQLITE_RECURSIVE}
# SQLite's own schema tables: DDL is written here, and SQLite maintains sqlite_sequence for AUTOINCREMENT.
_SYSTEM = {"sqlite_master", "sqlite_schema", "sqlite_sequence"}


def confine(prefix: str) -> Callable[..., int]:
    """The authorizer for a plugin's connection: see `_confine`."""
    return _confine(prefix)


def _confine(prefix: str) -> Callable[..., int]:
    """An authorizer for a plugin step. It blocks reads and writes of core tables, pragmas, attach, temp objects,
    and triggers. Schema changes are checked separately by `_check_confined`."""

    def own(name: str | None) -> bool:
        return name is not None and name.startswith(prefix)

    def authorize(action: int, a1: str | None, a2: str | None, db: str | None, source: str | None) -> int:
        if action in _ALWAYS_OK:
            return sqlite3.SQLITE_OK
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE, sqlite3.SQLITE_READ):
            allowed = own(a1) or a1 in _SYSTEM
        elif action in (sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_VIEW,
                        sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_VIEW):
            allowed = own(a1)
        elif action in (sqlite3.SQLITE_CREATE_INDEX, sqlite3.SQLITE_DROP_INDEX, sqlite3.SQLITE_ALTER_TABLE):
            allowed = own(a2)
        else:  # temp objects, triggers, pragmas, attach/detach, reindex, analyze
            allowed = False
        return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY

    return authorize
