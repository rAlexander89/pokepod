"""Settings > Reinstall: the same dry run, a typed word, then step one of setup with the browser's notes cleared."""
import os
import sqlite3
import subprocess

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.env import leftovers
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for var in ("POKEPOD_DB", "POKEPOD_CONFIG", "POKEPOD_STARTED_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("POKEPOD_HOME", str(home))
    db = migrated(home)
    (home / "workflow.json").write_text('{"schema_version": 1}\n')
    (home / "sessions").mkdir()
    (home / "sessions" / "web.json").write_text("[]")
    conn = sqlite3.connect(str(db))
    conn.execute("insert into app_notes (repo, app, at, body) values ('api', 'web', 1, 'note')")
    conn.commit()
    conn.close()
    client = TestClient(create_app(config_path=home / "workflow.json", db_path=db), follow_redirects=False, base_url="http://127.0.0.1")
    client.home, client.db = home, db
    return client


def test_settings_links_to_the_page(world):
    assert 'href="/settings/reinstall"' in world.get("/settings").text


def test_the_page_shows_what_would_go_and_what_stays_and_removes_nothing(world):
    page = world.get("/settings/reinstall").text
    assert "What it would do" in page and str(world.home / "pokepod.sqlite") in page and str(world.home / "sessions") in page
    assert "Never touched" in page and "your repositories" in page and "POKEPOD_HOME" in page
    assert (world.home / "workflow.json").exists()


def test_the_keep_choices_change_the_list(world):
    page = world.get("/settings/reinstall?keep_sessions=yes&keep_settings=yes").text
    assert page.count("Keeps:") >= 2 and "checked" in page


def test_without_the_word_nothing_is_removed(world):
    r = world.post("/settings/reinstall", data={"confirm": "yes"})
    assert r.status_code == 303 and "Nothing%20was%20removed" in r.headers["location"]
    assert (world.home / "workflow.json").exists() and not (world.home / "reinstall-backups").exists()


def test_with_the_word_it_backs_up_removes_and_lands_on_step_one_of_setup(world):
    r = world.post("/settings/reinstall", data={"confirm": "reinstall"})
    assert r.status_code == 303 and r.headers["location"] == "/setup?fresh=1"
    assert not (world.home / "workflow.json").exists() and not (world.home / "sessions").exists()
    assert list((world.home / "reinstall-backups").glob("*.tar.gz"))
    assert sqlite3.connect(str(world.db)).execute("select count(*) from app_notes").fetchone() == (0,)
    first = world.get("/setup?fresh=1")
    assert first.headers["location"] == "/setup/machine?fresh=1"
    assert world.get("/").headers["location"] == "/setup"  # a new install starts at setup


def test_the_first_page_after_clears_what_the_browser_keeps(world):
    world.post("/settings/reinstall", data={"confirm": "reinstall"})
    page = world.get("/setup/machine?fresh=1").text
    assert "get('fresh') !== '1'" in page and "localStorage.removeItem" in page and "sessionStorage.clear()" in page and "pokepod." in page
    assert page.index("sessionStorage.clear()") < page.index("pokepod.sound")  # before the page reads its own keys


def test_keep_settings_through_the_page_keeps_the_config(world):
    world.post("/settings/reinstall", data={"confirm": "reinstall", "keep_settings": "yes", "backup": "no"})
    assert (world.home / "workflow.json").exists() and not (world.home / "reinstall-backups").exists()


def test_a_run_in_progress_blocks_it_on_the_page_and_in_the_post(world):
    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        assert leftovers.record(child.pid, "sleep 30", where=world.home / "started")
        assert "Blocked" in world.get("/settings/reinstall").text
        r = world.post("/settings/reinstall", data={"confirm": "reinstall"})
        assert "Nothing%20was%20removed" in r.headers["location"] and (world.home / "workflow.json").exists()
    finally:
        child.kill()
        child.wait()


def test_the_server_marks_that_it_is_running_so_a_reinstall_from_a_terminal_refuses(world):
    marker = world.home / ".pokepod-serving.json"
    assert marker.exists() and str(os.getpid()) in marker.read_text()


def test_a_reinstall_waits_out_background_work_and_gives_up_without_removing_anything(world, monkeypatch):
    from pokepod.bootstrap import Container
    from pokepod.entrypoints.web.viewmodels import reinstall as vm

    container = Container(world.db, world.home / "workflow.json")
    monkeypatch.setattr(vm, "HOLD_WAIT", 0.05)
    with container.maintenance.working():  # a poller or the loop is mid-write
        done, msg = vm.ReinstallCommands.run(container, [], False, False, False, "reinstall")
    assert done is False and "still running" in msg
    assert (world.home / "workflow.json").exists() and world.db.exists()
    assert container.maintenance.held is False  # nothing is left held


def test_background_work_is_held_off_for_the_whole_rebuild(world, monkeypatch):
    from pokepod.bootstrap import Container
    from pokepod.entrypoints.web.viewmodels import reinstall as vm

    container = Container(world.db, world.home / "workflow.json")
    seen = []
    real = vm.disk.execute

    def watching(*a, **kw):
        with container.maintenance.working() as ok:  # what a poller would ask in the middle of the rebuild
            seen.append(ok)
        return real(*a, **kw)

    monkeypatch.setattr(vm.disk, "execute", watching)
    done, _ = vm.ReinstallCommands.run(container, [], False, False, False, "reinstall")
    assert done is True and seen == [False]
    with container.maintenance.working() as ok:
        assert ok is True  # and it carries on afterwards
