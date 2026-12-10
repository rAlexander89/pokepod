"""Issue 111, through the container and the toolbox: the wait follows the app, the start time is written down, and a warning
in a slow boot never fails an app that comes up."""
import shlex
import sys
import textwrap

import pytest

from pokepod import bootstrap
from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession
from tests import browser_app
from tests.builders import make_container


@pytest.fixture
def container(tmp_path):
    return make_container(tmp_path, repo=browser_app.make(tmp_path / "repo"), forge="", usage_prediction=False)


def saved(container, name="link"):
    return next(a for a in container.config().agents.apps if a["name"] == name)


def test_a_start_time_is_kept_by_the_first_start_and_replaced_only_by_a_slower_one(container):
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm run dev --port {port}"})
    container.record_boot("link", 31.4)
    container.record_boot("link", 12)
    assert saved(container)["boot_seconds"] == 31
    container.record_boot("link", 50)
    assert saved(container)["boot_seconds"] == 50
    container.record_boot("nobody", 5)  # an app that is not saved: nothing is written


def test_saving_the_app_again_keeps_the_start_time_for_the_same_command_and_forgets_it_for_another(container):
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm run dev --port {port}"})
    container.record_boot("link", 31)
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm run dev --port {port}", "timeout": "120"})
    assert saved(container)["boot_seconds"] == 31 and saved(container)["timeout"] == 120
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm run start --port {port}"}, replacing="link")
    assert saved(container)["boot_seconds"] == 0 and saved(container)["timeout"] == 0


def test_no_start_time_is_written_into_the_config_of_an_install_with_no_saved_apps(container):
    before = container.config().agents.apps
    container.record_boot("default", 20)
    assert container.config().agents.apps == before == []


def test_trying_a_saved_app_waits_as_the_app_asked_and_writes_down_how_long_it_took(container, monkeypatch):
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm run dev --port {port}", "timeout": "90"})
    container.record_boot("link", 20)
    seen = {}

    def prove(command, **kw):
        seen.update(kw)
        return {"ok": True, "url": "http://127.0.0.1:1", "command": command, "message": "answered", "tail": "",
                "screenshot": "", "state": "answered", "cause": "", "needs": "", "seconds": 44}
    monkeypatch.setattr(bootstrap, "prove_app_command", prove)
    assert container.prove_app("pnpm run dev --port {port}")["ok"]
    assert seen["saved"] == 90 and seen["recorded"] == 20
    assert saved(container)["boot_seconds"] == 44  # slower than the last time: the next wait follows it


SLOW_BOOT = textwrap.dedent('''
    import http.server, sys, time
    print("WARNING: DD_API_KEY_SECRET_ARN is not set for LoanOfficerEcsStack — deploying without the Datadog sidecar.", flush=True)
    time.sleep(2.5)
    http.server.test(HandlerClass=http.server.SimpleHTTPRequestHandler, port=int(sys.argv[1]), bind="127.0.0.1")
''')


def test_a_slow_boot_that_prints_the_warning_first_is_a_started_app_and_reports_its_time(tmp_path):
    script = tmp_path / "boot.py"
    script.write_text(SLOW_BOOT)
    work = tmp_path / "work"
    work.mkdir()
    times = []
    session = LocalAppSession(AppSettings(role="qa", worktree=work, app_cmd=f"{shlex.quote(sys.executable)} {script} {{port}}",
                                          on_boot=times.append))
    try:
        started = session.start_app()
        assert started["url"].startswith("http://127.0.0.1:")
        assert len(times) == 1 and times[0] >= 2.5
    finally:
        session.stop_app()


def test_the_wait_a_session_uses_comes_from_the_saved_app(tmp_path, monkeypatch):
    from pokepod.adapters.env import app_start
    work = tmp_path / "work"
    work.mkdir()
    seen = {}

    def wait_for(proc, url, **kw):
        seen.update(kw)
        raise app_start.StartFailure("never", command=kw["command"], state="slow", exit_code=None, tail="")
    monkeypatch.setattr(app_start, "wait_for", wait_for)
    for settings, want in ((dict(), 60), (dict(start_timeout=45), 45), (dict(boot_seconds=40), 95)):
        session = LocalAppSession(AppSettings(role="qa", worktree=work, app_cmd=f"{shlex.quote(sys.executable)} -c pass {{port}}", **settings))
        with pytest.raises(app_start.StartFailure):
            session.start_app()
        assert seen["timeout"] == want, settings


def test_the_apps_page_has_a_wait_field_that_saves_and_says_what_the_last_start_took(container, monkeypatch):
    from fastapi.testclient import TestClient
    from pokepod.entrypoints.web.app import create_app
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    container.upsert_app({"name": "link", "root": "apps/link", "command": "pnpm run dev --port {port}"})
    container.record_boot("link", 31)
    page = client.get("/settings/apps").text
    assert 'name="timeout"' in page and "twice the 31s its last start took" in page
