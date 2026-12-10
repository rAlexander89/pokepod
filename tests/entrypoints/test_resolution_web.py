"""The resolution of a failed setup step in the web app: what is shown, that nothing runs before a press, that a press runs the
fix, checks again and turns the step done, and that the person's own words go back to the investigator."""
import html
import re

import pytest
from fastapi.testclient import TestClient

from pokepod.application.workspace.setup import CheckResult
from pokepod.bootstrap import Container, Overrides
from pokepod.domain.workspace import resolution as res
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated


class Runner:
    def __init__(self):
        self.ran, self.fixed = [], False

    def run(self, argv, timeout=0):
        self.ran.append(tuple(argv))
        self.fixed = True
        return {"code": 0, "out": "claude code access enabled"}

    def start(self, argv):
        self.ran.append(tuple(argv))
        return {"code": 0, "out": ""}


@pytest.fixture
def world(tmp_path, monkeypatch):
    runner = Runner()
    line = lambda: (("fail", "claude code access", "not enabled; run `pokepod model set --enable-claude-code` (operator-provisioned only)"),)

    def machine(self):
        return CheckResult(runner.fixed, "" if runner.fixed else "claude code access: " + line()[0][2], () if runner.fixed else line())

    monkeypatch.setattr(Container, "_check_machine", machine)
    monkeypatch.setattr(Container, "machine_failures",
                        lambda self: [] if runner.fixed else [res.Failure("claude_code_access", "not_enabled", "not enabled")])
    seen = {}
    original = Container.__init__

    def init(self, *a, **kw):
        original(self, *a, **kw)
        self.overrides = Overrides(resolve_runner=runner, resolve_probe=lambda argv: {"code": 0, "out": "ok"})
        seen["c"] = self
    monkeypatch.setattr(Container, "__init__", init)
    client = TestClient(create_app(config_path=tmp_path / "workflow.json", db_path=migrated(tmp_path)),
                        follow_redirects=False, base_url="http://127.0.0.1")
    client.runner, client.container = runner, seen["c"]
    return client


def fields_of(body, names="check|kind|subject|text|back"):
    """The hidden fields of the first resolution form, as a browser would send them."""
    return {k: html.unescape(v) for k, v in re.findall(rf'name="({names})" value="([^"]*)"', body)}


def page(client, url="/setup/machine"):
    r = client.get(url)
    assert r.status_code == 200
    return r.text


def test_a_failed_step_shows_the_diagnosis_the_exact_command_and_every_way_out(world):
    client = world
    body = client.post("/setup/machine/test").text
    assert 'data-failure="claude_code_access"' in body and 'data-resolution="run"' in body
    assert "pokepod model set --enable-claude-code" in body
    for words in ("Run this fix", "Show me the command", "Skip for now", "Suggest a different way", "Check again"):
        assert words in body
    assert "sure" in body or "likely" in body  # how sure it is
    assert client.runner.ran == []  # nothing ran before a press


def test_a_failure_already_open_gets_the_flow_on_first_load(world):
    client = world
    client.container.config().setup.broken  # a saved note is what an upgrade finds
    cfg = client.container.config()
    cfg.setup.broken["machine"] = "claude code access: not enabled"
    client.container.save_config(cfg)
    body = page(client)
    assert 'data-failure="claude_code_access"' in body and "Run this fix" in body
    assert client.runner.ran == []


def test_pressing_run_runs_the_fix_checks_again_and_the_step_is_fine(world):
    client = world
    body = client.post("/setup/machine/test").text
    r = client.post("/resolve/run", data=fields_of(body))
    assert r.status_code == 303 and r.headers["location"].startswith("/setup/machine")
    assert client.runner.ran == [("pokepod", "model", "set", "--enable-claude-code")]
    after = page(client, r.headers["location"])
    assert 'data-failure="claude_code_access"' not in after


def test_a_suggestion_is_kept_and_shown_back(world):
    client = world
    body = client.post("/setup/machine/test").text
    r = client.post("/resolve/suggest", data={**fields_of(body), "suggestion": "my login is in a different profile"})
    assert r.status_code == 303
    assert "my login is in a different profile" in page(client, r.headers["location"])


def test_a_back_address_off_this_site_is_ignored(world):
    client = world
    body = client.post("/setup/machine/test").text
    r = client.post("/resolve/skip", data={**fields_of(body), "back": "https://evil.example/x"})
    assert r.headers["location"].startswith("/setup")


def test_the_summary_step_says_how_many_steps_can_resolve_their_own_failures(world):
    assert "10 of 10 steps can resolve their own failures" in page(world, "/setup/summary")



def test_the_health_page_offers_a_fix_for_a_failing_check(world):
    world.container.machine_checks.run_checks = lambda **kw: [
        type("C", (), {"name": "claude code access", "status": "fail", "failed": True,
                       "detail": "not enabled; run `pokepod model set --enable-claude-code`"})()]
    body = page(world, "/settings/health")
    assert 'data-failure="claude_code_access"' in body and "Run this fix" in body and "Suggest a different way" in body
    assert world.runner.ran == []


def refuse_inside_an_event_loop(monkeypatch):
    """Playwright's sync API (the browser check) raises when it is started in a thread that has a running event loop."""
    import asyncio

    def check(self):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return CheckResult(True, "", ())
        raise RuntimeError("It looks like you are using Playwright Sync API inside the asyncio loop.")
    monkeypatch.setattr(Container, "_check_machine", check)
    monkeypatch.setattr(Container, "machine_failures", lambda self: check(self) and [])


@pytest.mark.parametrize("route, extra", [("/resolve/check", {}), ("/resolve/run", {}),
                                          ("/resolve/suggest", {"suggestion": "use another profile"})])
def test_a_check_that_starts_the_browser_runs_off_the_event_loop(world, monkeypatch, route, extra):
    client = world
    body = client.post("/setup/machine/test").text
    refuse_inside_an_event_loop(monkeypatch)
    r = client.post(route, data={**fields_of(body), **extra})
    assert r.status_code == 303
    assert "asyncio" not in r.headers["location"] and "could+not" not in r.headers["location"]
