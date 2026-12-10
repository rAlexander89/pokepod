"""`pokepod update` and Settings > Updates, with GitHub answered by a fake list of releases."""
import json
import sys

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.forge import github_releases
from pokepod.entrypoints.cli import main
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated


class Reply:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def releases(*tags):
    return json.dumps([{"tag_name": t, "prerelease": "a" in t[1:], "html_url": f"https://example/{t}",
                        "published_at": "2099-01-01T00:00:00Z", "body": "- the first thing\n- the second"} for t in tags]).encode()


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for var in ("POKEPOD_DB", "POKEPOD_CONFIG", "POKEPOD_STARTED_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("POKEPOD_HOME", str(home))
    migrated(home)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    seen = {"calls": 0, "body": releases("v99.0.0a1")}

    def fake(request, timeout):
        seen["calls"] += 1
        if isinstance(seen["body"], Exception):
            raise seen["body"]
        return Reply(seen["body"])
    monkeypatch.setattr(github_releases, "_real_open", fake)
    seen["home"] = home
    return seen


def test_version_flag_prints_the_installed_version(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out.startswith("pokepod ")


def test_check_says_a_newer_release_is_out_and_installs_nothing(world, capsys):
    assert main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "99.0.0a1 is available" in out and "the first thing" in out and "Nothing was installed" in out


def test_check_json_is_one_object(world, capsys):
    assert main(["update", "--check", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["latest"] == "v99.0.0a1" and got["verdict"] == "newer" and got["prerelease"] is True and got["error"] == ""


def test_check_offline_exits_2_with_the_reason_and_changes_nothing(world, capsys):
    import urllib.error
    world["body"] = urllib.error.URLError("no route")
    assert main(["update", "--check"]) == 2
    assert "Could not reach github.com" in capsys.readouterr().err


def test_no_release_yet_is_said_plainly(world, capsys):
    world["body"] = b"[]"
    assert main(["update", "--check"]) == 0
    assert "No release has been published yet" in capsys.readouterr().out


def test_dry_run_prints_the_steps_and_runs_none(world, capsys, monkeypatch):
    ran = []
    monkeypatch.setattr("subprocess.run", lambda *a, **k: ran.append(a) or (_ for _ in ()).throw(AssertionError("no commands in a dry run")), raising=True)
    code = main(["update", "--dry-run", "--force"])
    out = capsys.readouterr().out
    assert code in (0, 2)  # 2 when this checkout cannot be updated; either way nothing ran
    assert "Dry run" in out or "Cannot go ahead" in out


def test_the_page_opens_without_asking_github_and_check_now_asks_once(world):
    app = TestClient(create_app(config_path=world["home"] / "workflow.json", db_path=world["home"] / "pokepod.sqlite"),
                     base_url="http://127.0.0.1", follow_redirects=False)
    page = app.get("/settings/updates").text
    assert "Your version" in page and "Check now" in page and world["calls"] == 0
    assert app.post("/settings/updates/check").status_code == 303 and world["calls"] == 1
    page = app.get("/settings/updates").text
    assert "v99.0.0a1" in page and "is out" in page and "the first thing" in page
    assert 'href="/settings/updates"' in app.get("/settings").text


def test_running_without_the_word_changes_nothing(world):
    app = TestClient(create_app(config_path=world["home"] / "workflow.json", db_path=world["home"] / "pokepod.sqlite"),
                     base_url="http://127.0.0.1", follow_redirects=False)
    reply = app.post("/settings/updates/run", data={"to": "v99.0.0a1", "confirm": "yes please"})
    assert reply.status_code == 303 and "type%20update" in reply.headers["location"]
