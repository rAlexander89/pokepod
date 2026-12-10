"""The migration runner: fresh and old databases converge, reruns change nothing, newer databases are refused,
and a plugin namespace is confined to its own tables."""

import json
import sqlite3
from pathlib import Path

import pytest

from pokepod.entrypoints.cli import main

from pokepod.adapters.persistence.sqlite import migrations
from pokepod.adapters.persistence.sqlite.migrations import Confinement, Namespace, NewerDatabase, NotCurrent, Step
from pokepod.adapters.persistence.sqlite.schema import CORE, connect, namespaces, require_current, upgrade

# The schema after the newest step. Regenerate it on purpose when a step changes the schema.
FIXTURE = Path(__file__).with_name("fixtures") / "schema_current.json"


def dump(path: Path) -> dict:
    """The structure of a database: tables with their columns and foreign keys, indexes, and views."""
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    out = {}
    for r in c.execute("select type, name, tbl_name from sqlite_master where name not like 'sqlite_%' "
                       "and name != 'schema_migrations' order by type, name"):
        name = r["name"]
        if r["type"] == "table":
            cols = [tuple(x) for x in c.execute(f"pragma table_info('{name}')")]
            fks = [tuple(x) for x in c.execute(f"pragma foreign_key_list('{name}')")]
            out[f"table {name}"] = {"columns": sorted(str(x) for x in cols), "foreign_keys": sorted(str(x) for x in fks)}
        elif r["type"] == "index":
            out[f"index {name}"] = {"table": r["tbl_name"], "columns": [x[2] for x in c.execute(f"pragma index_info('{name}')")]}
        else:
            out[f"{r['type']} {name}"] = {}
    c.close()
    return out


def history(path: Path) -> list:
    c = sqlite3.connect(str(path))
    rows = c.execute("select namespace, version, name from schema_migrations order by namespace, version").fetchall()
    c.close()
    return rows


def test_a_fresh_database_matches_the_committed_schema(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    upgrade(p)
    assert dump(p) == json.loads(FIXTURE.read_text())


def test_an_old_database_converges_to_the_same_schema(tmp_path):
    """A database with only step 1 is what a database from before the alter-table fixes looks like."""
    p = tmp_path / "old.sqlite"
    c = sqlite3.connect(str(p), isolation_level=None)
    migrations.apply(c, [(CORE, CORE.steps[0])])
    c.close()
    report = upgrade(p)
    assert [(ns, v) for ns, v, _ in report.steps] == [("core", 2), ("core", 3), ("core", 4), ("core", 5),
                                                      ("core", 6), ("core", 7), ("core", 8), ("core", 9), ("core", 10), ("core", 11), ("core", 12), ("core", 13), ("core", 14), ("core", 15), ("core", 16), ("core", 17), ("core", 18), ("core", 19), ("core", 20), ("core", 21), ("core", 22), ("workflow-langgraph", 1)]
    assert dump(p) == json.loads(FIXTURE.read_text())


def test_running_the_upgrade_twice_changes_nothing(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    upgrade(p)
    before, rows = dump(p), history(p)
    second = upgrade(p)
    assert second.steps == [] and second.backup is None
    assert dump(p) == before and history(p) == rows


def test_each_step_is_recorded_once(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    upgrade(p)
    names = [(ns, v) for ns, v, _ in history(p)]
    assert len(names) == len(set(names))
    assert ("core", 5) in names and ("workflow-langgraph", 1) in names


def test_an_unmigrated_file_refuses_to_open(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    sqlite3.connect(str(p)).close()  # a file with no tables
    with pytest.raises(NotCurrent, match="pokepod upgrade"):
        connect(p)


def test_a_missing_database_is_refused_and_not_created(tmp_path):
    p = tmp_path / "missing.sqlite"
    with pytest.raises(NotCurrent, match="pokepod upgrade"):
        require_current(p)
    assert not p.exists()


def test_opening_a_current_database_changes_nothing(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    upgrade(p)
    before, rows = dump(p), history(p)
    connect(p).close()
    assert dump(p) == before and history(p) == rows


def test_a_newer_database_is_refused_and_left_alone(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    upgrade(p)
    c = sqlite3.connect(str(p))
    c.execute("insert into schema_migrations values ('core', 99, 'from the future', 0)")
    c.commit()
    c.close()
    before = dump(p)
    with pytest.raises(NewerDatabase):
        upgrade(p)
    with pytest.raises(NewerDatabase):
        connect(p)
    assert dump(p) == before
    assert not list(tmp_path.glob("*.bak-*"))  # no backup for a refused upgrade


def test_upgrade_backs_up_an_existing_file_first(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    migrations.apply(sqlite3.connect(str(p), isolation_level=None), [(CORE, CORE.steps[0])])
    report = upgrade(p, clock=lambda: 1_700_000_000.0)
    assert report.backup is not None and report.backup.exists()
    assert dump(report.backup) != dump(p)  # the backup is the database as it was before the steps ran


def test_a_dry_run_reports_and_changes_nothing(tmp_path):
    fresh = tmp_path / "fresh.sqlite"
    report = upgrade(fresh, dry_run=True)
    assert not fresh.exists()
    assert len(report.steps) == sum(len(ns.steps) for ns in namespaces())

    p = tmp_path / "pokepod.sqlite"
    migrations.apply(sqlite3.connect(str(p), isolation_level=None), [(CORE, CORE.steps[0])])
    before = dump(p)
    report = upgrade(p, dry_run=True)
    assert [(ns, v) for ns, v, _ in report.steps] == [("core", 2), ("core", 3), ("core", 4), ("core", 5),
                                                      ("core", 6), ("core", 7), ("core", 8), ("core", 9), ("core", 10), ("core", 11), ("core", 12), ("core", 13), ("core", 14), ("core", 15), ("core", 16), ("core", 17), ("core", 18), ("core", 19), ("core", 20), ("core", 21), ("core", 22), ("workflow-langgraph", 1)]
    assert dump(p) == before and report.backup is None


def test_steps_must_be_numbered_in_order():
    with pytest.raises(ValueError):
        Namespace("bad", (Step(2, "skips one", lambda c: None),))


# --- plugin namespaces are confined to their own tables -------------------------------------

def _demo_namespace():
    def first(conn):
        conn.execute("create table demo__items (id integer primary key, label text)")
        conn.execute("insert into demo__items (label) values ('one')")

    def alters_core(conn):
        conn.execute("alter table core_thing add column x text")

    def makes_other_table(conn):
        conn.execute("create table other (x)")

    def reads_core(conn):
        conn.execute("select * from core_thing").fetchall()

    return Namespace("demo", (Step(1, "own table", first), Step(2, "alter core", alters_core),
                              Step(3, "foreign table", makes_other_table), Step(4, "read core", reads_core)),
                     plugin=True)


def _core_db(tmp_path) -> Path:
    p = tmp_path / "pokepod.sqlite"
    c = sqlite3.connect(str(p), isolation_level=None)
    c.execute("create table core_thing (id integer primary key)")
    c.execute("insert into core_thing default values")
    c.close()
    return p


def test_a_plugin_can_create_and_fill_its_own_table(tmp_path):
    p = _core_db(tmp_path)
    ns = _demo_namespace()
    c = sqlite3.connect(str(p), isolation_level=None)
    migrations.apply(c, [(ns, ns.steps[0])])
    assert c.execute("select label from demo__items").fetchone() == ("one",)
    c.close()


def test_a_plugin_cannot_alter_a_core_table_and_the_step_is_not_recorded(tmp_path):
    p = _core_db(tmp_path)
    ns = _demo_namespace()
    c = sqlite3.connect(str(p), isolation_level=None)
    migrations.apply(c, [(ns, ns.steps[0])])
    with pytest.raises((sqlite3.DatabaseError, Confinement)):
        migrations.apply(c, [(ns, ns.steps[1])])
    assert [r[1] for r in c.execute("pragma table_info(core_thing)")] == ["id"]
    assert c.execute("select version from schema_migrations where namespace = 'demo'").fetchall() == [(1,)]
    c.close()


def test_a_plugin_cannot_create_a_table_without_its_prefix(tmp_path):
    p = _core_db(tmp_path)
    ns = _demo_namespace()
    c = sqlite3.connect(str(p), isolation_level=None)
    with pytest.raises((sqlite3.DatabaseError, Confinement)):  # rejected by the authorizer or the schema check
        migrations.apply(c, [(ns, ns.steps[2])])
    assert c.execute("select name from sqlite_master where name = 'other'").fetchone() is None
    c.close()


def test_a_plugin_cannot_read_core_data(tmp_path):
    p = _core_db(tmp_path)
    ns = _demo_namespace()
    c = sqlite3.connect(str(p), isolation_level=None)
    with pytest.raises(sqlite3.DatabaseError, match="prohibited|not authorized"):
        migrations.apply(c, [(ns, ns.steps[3])])
    c.close()


def test_the_upgrade_command_reports_and_is_idempotent(tmp_path, capsys):
    p = tmp_path / "pokepod.sqlite"
    assert main(["upgrade", "--db", str(p), "--dry-run"]) == 0
    assert not p.exists()
    assert main(["upgrade", "--db", str(p)]) == 0
    assert "step(s) applied" in capsys.readouterr().out
    assert main(["upgrade", "--db", str(p)]) == 0
    assert "up to date" in capsys.readouterr().out


def test_a_command_on_an_unmigrated_database_says_to_upgrade(tmp_path, capsys):
    p = tmp_path / "pokepod.sqlite"
    sqlite3.connect(str(p)).close()
    assert main(["--config", str(tmp_path / "workflow.json"), "board", "--db", str(p)]) == 3
    assert "pokepod upgrade" in capsys.readouterr().err


def test_existing_rows_belong_to_the_default_workflow(tmp_path):
    """A database from before workflow scoping: its rows get workflow_id 'default' and nothing else changes."""
    p = tmp_path / "pokepod.sqlite"
    c = sqlite3.connect(str(p), isolation_level=None)
    migrations.apply(c, [(CORE, CORE.steps[0])])  # step 1 only: no workflow table yet
    c.execute("insert into sprint (id, board_id, name, state, synced_at) values ('s1', 'b', 'Sprint 1', 'active', 0)")
    c.close()
    upgrade(p)
    c = sqlite3.connect(str(p))
    assert c.execute("select workflow_id from sprint where id = 's1'").fetchone() == ("default",)
    assert c.execute("select id, kind from workflow").fetchall() == [("default", "kanban")]
    c.close()


def test_a_second_workflow_can_be_added_by_its_own_row(tmp_path):
    p = migrated_db(tmp_path)
    c = sqlite3.connect(str(p))
    c.execute("insert into workflow (id, kind, settings, created_at) values ('payments', 'kanban', '{}', 1)")
    c.execute("insert into sprint (id, board_id, name, state, synced_at, workflow_id) "
              "values ('p1', 'b', 'Payments 1', 'active', 0, 'payments')")
    c.commit()
    assert c.execute("select count(*) from sprint where workflow_id = 'default'").fetchone() == (0,)
    c.close()


def migrated_db(tmp_path):
    p = tmp_path / "pokepod.sqlite"
    upgrade(p)
    return p
