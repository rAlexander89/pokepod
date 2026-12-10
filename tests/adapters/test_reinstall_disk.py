"""Reinstall on disk, in temp folders: what is found, the backup and restore, and the safety rules. Never the real home."""
import os
import sqlite3
import subprocess
import tarfile
from pathlib import Path

import pytest

from pokepod.adapters.workspace import reinstall as disk
from pokepod.domain.execution import leftovers as judging
from pokepod.domain.workspace import reinstall as rules
from tests.builders import git, make_repo, migrated

SECRET = "sentinel-secret-value-7788"
FAKE_LOOK = lambda pid: {"began": "t0", "leader": True}  # noqa: E731


@pytest.fixture
def land(tmp_path):
    """An install in tmp_path/home: a database with a memory row, a config, a session, run folders, one ticket checkout."""
    home = tmp_path / "home"
    home.mkdir()
    db = migrated(home)
    conn = sqlite3.connect(str(db))
    conn.execute("insert into app_notes (repo, app, at, body) values ('api', 'web', 1, 'runs with pnpm dev')")
    conn.commit()
    conn.close()
    config = home / "workflow.json"
    config.write_text('{"schema_version": 1}\n')
    (home / "sessions").mkdir()
    (home / "sessions" / "web.json").write_text(f'[{{"cookie": "{SECRET}"}}]')
    runs = home / "runs"
    (runs / "scout").mkdir(parents=True)
    (runs / "scout" / "note.txt").write_text("x")
    (runs / "keepsake").mkdir()
    repo = make_repo(tmp_path / "api")
    (repo / ".env.local").write_text(f"TOKEN={SECRET}\n")
    tree = runs / "worktrees" / "T-1"
    git(["worktree", "add", "-q", "-b", "t1", str(tree)], repo)
    os.symlink(repo / ".env.local", tree / ".env.local")  # what carrying an env file in leaves behind
    started = home / "started"
    return type("Land", (), dict(home=home, db=db, config=config, runs=runs, repo=repo, tree=tree, started=started,
                                 tmp=tmp_path))


def find(land, **kw):
    return disk.find(db=land.db, config=land.config, runs_dir=land.runs, started_dir=land.started, repos=(str(land.repo),),
                     look=FAKE_LOOK, **kw)


def migrate(db):
    from pokepod.adapters.persistence.sqlite.schema import upgrade
    from tests.builders import migrated as _m  # noqa: F401
    from pokepod.adapters.plugins.discovery import load_installed
    from pokepod.bootstrap import plugin_namespaces
    from pokepod.domain.workspace.config import BUNDLED_PLUGINS
    upgrade(db, extra=plugin_namespaces(load_installed(list(BUNDLED_PLUGINS))))


def run(land, plan, found, **kw):
    return disk.execute(plan, found, db=land.db, config=land.config, roots=(land.home, land.runs, land.started), migrate=migrate,
                        started_dir=land.started, look=FAKE_LOOK, **kw)


def groups(found):
    return {(i.group, Path(i.path).name) for i in found.items}


def test_it_finds_what_pokepod_made_and_nothing_of_the_persons(land):
    found = find(land)
    seen = groups(found)
    assert {(rules.DATA, "pokepod.sqlite"), (rules.SETTINGS, "workflow.json"), (rules.SESSIONS, "sessions"),
            (rules.RUNS, "scout"), (rules.WORKTREES, "T-1"), (rules.OTHER, "keepsake")} <= seen
    assert not any(str(land.repo) == i.path for i in found.items)
    assert found.protected[0] == str(land.repo.resolve())


def test_a_symlinked_env_file_in_a_checkout_is_not_unsaved_work_but_a_new_file_is(land):
    assert find(land).trees[0].problem == ""
    (land.tree / "new.txt").write_text("work")
    assert "changed file" in find(land).trees[0].problem
    (land.tree / "new.txt").unlink()
    (land.tree / "app.txt").write_text("v2\n")
    assert "changed file" in find(land).trees[0].problem
    git(["commit", "-qam", "more"], land.tree)
    assert "not pushed" in find(land).trees[0].problem


def test_an_app_run_that_is_still_alive_is_found_as_running(land):
    land.started.mkdir()
    (land.started / "started.json").write_text(
        '[{"pid": 4242, "began": "t0", "command": "pnpm dev", "owner_pid": %d, "owner_began": "t0", "kind": "session"}]' % os.getpid())
    assert any("running" in r for r in find(land).running)


def test_a_server_that_is_running_here_is_found_and_this_process_is_not(land):
    (land.home / disk.SERVING).write_text('{"pid": 4242, "began": "t0"}')
    assert "server is running" in disk.serving(land.db, look=FAKE_LOOK)
    (land.home / disk.SERVING).write_text('{"pid": %d, "began": "t0"}' % os.getpid())
    assert disk.serving(land.db, look=FAKE_LOOK) == ""
    (land.home / disk.SERVING).write_text('{"pid": 4242, "began": "other"}')
    assert disk.serving(land.db, look=FAKE_LOOK) == ""  # the number was reused by something else


def test_looking_does_not_make_the_started_folder(land):
    find(land)
    assert not land.started.exists()


def test_the_backup_is_private_whole_and_leaves_sessions_out(land):
    made = disk.backup(db=land.db, config=land.config)
    assert made.parent == land.home / disk.BACKUP_DIR
    assert (made.stat().st_mode & 0o777) == 0o600 and (made.parent.stat().st_mode & 0o777) == 0o700
    with tarfile.open(made) as tar:
        assert sorted(tar.getnames()) == ["MANIFEST.json", "pokepod.sqlite", "workflow.json"]
    assert SECRET.encode() not in made.read_bytes()


def test_a_backup_restores_the_database_and_config(land, tmp_path):
    made = disk.backup(db=land.db, config=land.config)
    land.db.unlink()
    land.config.write_text("changed")
    disk.restore(made, db=land.db, config=land.config)
    assert land.config.read_text() == '{"schema_version": 1}\n'
    row = sqlite3.connect(str(land.db)).execute("select body from app_notes").fetchone()
    assert row == ("runs with pnpm dev",)


def test_a_file_that_is_not_a_backup_is_refused_whole(land, tmp_path):
    evil = tmp_path / "evil.tar.gz"
    with tarfile.open(evil, "w:gz") as tar:
        f = tmp_path / "x"
        f.write_text("x")
        tar.add(f, arcname="../escape.txt")
    with pytest.raises(disk.RestoreError):
        disk.restore(evil, db=land.db, config=land.config)
    assert not (tmp_path.parent / "escape.txt").exists()
    with pytest.raises(disk.RestoreError):
        disk.restore(tmp_path / "missing.tar.gz", db=land.db, config=land.config)


def test_a_reinstall_backs_up_removes_what_it_lists_and_makes_a_database_from_zero(land):
    found = find(land)
    report = run(land, rules.build(found), found)
    assert report.backup and report.backup.exists() and not report.errors
    assert not land.config.exists() and not (land.home / "sessions").exists() and not (land.runs / "scout").exists()
    assert (land.runs / "keepsake").exists() and land.tree.exists()  # not Pokepod's, and checkouts were not asked for
    assert land.repo.exists() and (land.repo / ".env.local").read_text() == f"TOKEN={SECRET}\n"
    new = migrated(land.tmp, "new.sqlite")
    schema = lambda p: sorted(sqlite3.connect(str(p)).execute("select type, name, sql from sqlite_master where name not like 'sqlite_%'"))  # noqa: E731
    assert schema(land.db) == schema(new)
    assert sqlite3.connect(str(land.db)).execute("select count(*) from app_notes").fetchone() == (0,)


def test_keep_memory_carries_the_memory_rows_into_the_new_database(land):
    found = find(land)
    report = run(land, rules.build(found, keep=frozenset({"memory"})), found, make_backup=False)
    assert report.memory_rows >= 1 and report.backup is None
    assert sqlite3.connect(str(land.db)).execute("select body from app_notes").fetchone() == ("runs with pnpm dev",)


def test_keep_settings_and_sessions_leave_them_alone(land):
    found = find(land)
    run(land, rules.build(found, keep=frozenset({"settings", "sessions"})), found, make_backup=False)
    assert land.config.exists() and (land.home / "sessions" / "web.json").exists()


def test_checkouts_are_removed_with_the_flag_and_unregistered_from_the_repository(land):
    found = find(land)
    run(land, rules.build(found, worktrees=True), found, make_backup=False)
    assert not land.tree.exists()
    assert "T-1" not in git(["worktree", "list"], land.repo)
    assert "t1" in git(["branch", "--list"], land.repo)  # the branch is theirs and stays


def test_a_blocked_plan_is_not_run(land):
    (land.tree / "work.txt").write_text("unsaved")
    found = find(land)
    plan = rules.build(found, worktrees=True)
    with pytest.raises(RuntimeError):
        run(land, plan, found)
    assert land.db.exists() and land.config.exists()


def test_it_never_removes_a_path_outside_the_folders_it_owns_or_inside_a_repository(land):
    outside = land.tmp / "elsewhere"
    outside.mkdir()
    inside_repo = land.repo / "build"
    inside_repo.mkdir()
    found = rules.Found(items=(rules.Item(rules.RUNS, str(outside), 1), rules.Item(rules.RUNS, str(inside_repo), 1)),
                        protected=(str(land.repo.resolve()),))
    plan = rules.Plan(remove=found.items, keep=(), blocked=())
    report = run(land, plan, found, make_backup=False)
    assert outside.exists() and inside_repo.exists() and len(report.errors) == 2


def test_no_value_from_any_file_is_in_what_it_prints_or_reports(land):
    found = find(land)
    plan = rules.build(found, worktrees=True)
    text = "\n".join(rules.lines(plan))
    report = run(land, plan, found)
    assert SECRET not in text and SECRET not in repr(report) and SECRET.encode() not in report.backup.read_bytes()


def test_a_scratch_folder_is_private_and_has_a_current_database_and_refuses_one_in_use(land, tmp_path):
    folder = disk.scratch(tmp_path / "wizard", migrate)
    assert (folder.stat().st_mode & 0o777) == 0o700 and (folder / "pokepod.sqlite").exists()
    with pytest.raises(FileExistsError):
        disk.scratch(folder, migrate)
