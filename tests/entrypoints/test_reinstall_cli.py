"""`pokepod reinstall` as a person runs it: the dry run, the confirm, the backup and restore, POKEPOD_HOME and the scratch install."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from pokepod.adapters.env import leftovers
from pokepod.entrypoints.cli import main
from tests.builders import git, make_repo, migrated

SECRET = "cli-sentinel-secret-5544"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway install made the supported way (`--scratch`), with POKEPOD_HOME pointing at it, and decoy files in the
    current folder that a reinstall must never touch."""
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    (elsewhere / "pokepod.sqlite").write_text("not this one")
    (elsewhere / "workflow.json").write_text('{"decoy": true}')
    monkeypatch.chdir(elsewhere)
    for var in ("POKEPOD_DB", "POKEPOD_CONFIG", "POKEPOD_STARTED_DIR"):
        monkeypatch.delenv(var, raising=False)
    folder = tmp_path / "wizard"
    assert main(["reinstall", "--scratch", str(folder)]) == 0
    monkeypatch.setenv("POKEPOD_HOME", str(folder))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    (folder / "workflow.json").write_text('{"schema_version": 1}\n')
    (folder / "sessions").mkdir()
    (folder / "sessions" / "web.json").write_text(f'[{{"v": "{SECRET}"}}]')
    conn = sqlite3.connect(str(folder / "pokepod.sqlite"))
    conn.execute("insert into app_notes (repo, app, at, body) values ('api', 'web', 1, 'runs with pnpm dev')")
    conn.commit()
    conn.close()
    return folder


def test_with_no_flags_and_no_terminal_it_only_shows_what_it_would_do(home, capsys):
    assert main(["reinstall"]) == 0
    out = capsys.readouterr().out
    assert "Would remove:" in out and "Nothing was changed" in out and str(home / "pokepod.sqlite") in out
    assert (home / "workflow.json").exists() and (home / "sessions" / "web.json").exists()


def test_dry_run_never_asks_and_never_changes_anything(home, capsys):
    assert main(["reinstall", "--dry-run", "--yes"]) == 0
    assert "Dry run: nothing was changed." in capsys.readouterr().out
    assert (home / "workflow.json").exists() and not (home / "reinstall-backups").exists()


def test_on_a_terminal_the_word_has_to_be_typed(home, capsys, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes please")
    assert main(["reinstall"]) == 1
    assert (home / "workflow.json").exists()
    monkeypatch.setattr("builtins.input", lambda prompt="": "reinstall")
    assert main(["reinstall"]) == 0
    assert not (home / "workflow.json").exists()


def test_yes_backs_up_removes_and_leaves_a_new_database_and_the_wizard_at_step_one(home, capsys):
    assert main(["reinstall", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "backup:" in out and "pokepod reinstall --restore" in out and "step one of setup" in out
    assert not (home / "workflow.json").exists() and not (home / "sessions").exists()
    assert sqlite3.connect(str(home / "pokepod.sqlite")).execute("select count(*) from app_notes").fetchone() == (0,)
    new = migrated(home.parent, "reference.sqlite")
    schema = lambda p: sorted(sqlite3.connect(str(p)).execute("select type, name, sql from sqlite_master where name not like 'sqlite_%'"))  # noqa: E731
    assert schema(home / "pokepod.sqlite") == schema(new)
    assert main(["reinstall"]) == 0  # and the next run has little left to do
    assert SECRET not in out


def test_restore_puts_the_backup_back(home, capsys):
    main(["reinstall", "--yes"])
    backup = next((home / "reinstall-backups").glob("*.tar.gz"))
    capsys.readouterr()
    assert main(["reinstall", "--restore", str(backup), "--yes"]) == 0
    assert (home / "workflow.json").read_text() == '{"schema_version": 1}\n'
    assert sqlite3.connect(str(home / "pokepod.sqlite")).execute("select body from app_notes").fetchone() == ("runs with pnpm dev",)


def test_restore_without_the_confirm_changes_nothing(home, capsys):
    main(["reinstall", "--yes", "--no-backup"])
    assert main(["reinstall", "--restore", str(home / "nothing.tar.gz")]) == 0
    assert "Nothing changed" in capsys.readouterr().out


def test_the_keep_options_keep_what_they_name(home):
    assert main(["reinstall", "--yes", "--no-backup", "--keep-settings", "--keep-sessions", "--keep-memory"]) == 0
    assert (home / "workflow.json").exists() and (home / "sessions" / "web.json").exists()
    assert sqlite3.connect(str(home / "pokepod.sqlite")).execute("select body from app_notes").fetchone() == ("runs with pnpm dev",)


def test_no_backup_makes_none(home):
    assert main(["reinstall", "--yes", "--no-backup"]) == 0
    assert not (home / "reinstall-backups").exists()


def test_it_refuses_while_an_app_or_run_is_running_and_says_what_to_do(home, capsys):
    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        assert leftovers.record(child.pid, "sleep 30", where=home / "started")
        assert main(["reinstall", "--yes"]) == 2
        out = capsys.readouterr().out
        assert "BLOCKED" in out and "stop the run first" in out
        assert (home / "workflow.json").exists() and (home / "pokepod.sqlite").stat().st_size > 0
    finally:
        child.kill()
        child.wait()


def test_pokepod_home_keeps_every_path_inside_it_and_the_real_install_is_untouched(home, tmp_path):
    cwd = Path.cwd()
    assert main(["reinstall", "--yes", "--no-backup"]) == 0
    assert (cwd / "pokepod.sqlite").read_text() == "not this one" and (cwd / "workflow.json").read_text() == '{"decoy": true}'
    from pokepod.adapters.config import home as paths
    assert paths.db_path() == home / "pokepod.sqlite" and paths.runs_dir() == home / "runs"
    assert leftovers.folder() == home / "started"


def test_the_older_variables_still_win_over_pokepod_home(home, monkeypatch, tmp_path):
    from pokepod.adapters.config import home as paths
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "x.sqlite"))
    monkeypatch.setenv("POKEPOD_CONFIG", str(tmp_path / "x.json"))
    assert paths.db_path() == tmp_path / "x.sqlite" and paths.config_path() == tmp_path / "x.json"


def test_ticket_checkouts_need_the_flag_and_unsaved_work_blocks_them(home, tmp_path, capsys):
    repo = make_repo(tmp_path / "api")
    (home / "workflow.json").write_text('{"schema_version": 1, "repos": [{"name": "api", "path": "%s", "remote": ""}]}' % repo)
    tree = home / "runs" / "worktrees" / "T-1"
    git(["worktree", "add", "-q", "-b", "t1", str(tree)], repo)
    assert main(["reinstall", "--yes", "--no-backup", "--keep-settings"]) == 0
    assert tree.exists()
    (tree / "work.txt").write_text("unsaved")
    assert main(["reinstall", "--yes", "--no-backup", "--keep-settings", "--worktrees"]) == 2
    assert tree.exists() and "not committed" in capsys.readouterr().out
    assert main(["reinstall", "--yes", "--no-backup", "--keep-settings", "--worktrees", "--force"]) == 0
    assert not tree.exists() and repo.exists()


def test_scratch_will_not_overwrite_a_folder_in_use(home, capsys):
    assert main(["reinstall", "--scratch", str(home)]) == 2
    assert "not empty" in capsys.readouterr().err


def test_scratch_says_how_to_use_it_and_how_to_start_over(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["reinstall", "--scratch", str(tmp_path / "w2")]) == 0
    out = capsys.readouterr().out
    assert f"POKEPOD_HOME={tmp_path / 'w2'} pokepod init" in out and "pokepod reinstall --yes --no-backup" in out
    assert "Your real install is not touched" in out


def test_no_value_from_a_file_is_printed(home, capsys):
    main(["reinstall"])
    main(["reinstall", "--yes"])
    seen = capsys.readouterr()
    assert SECRET not in seen.out and SECRET not in seen.err
