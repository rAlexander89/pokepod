"""Plugins can serve their own paths and run cycle steps. Core paths are never taken over."""

import pytest
from fastapi.testclient import TestClient

from tests.builders import migrated
from pokepod import plugin_api as api
from pokepod.application.plugins.loader import load
from pokepod.application.plugins.registry import RegistrationError
from pokepod.entrypoints.web import auto_loop
from pokepod.entrypoints.web.app import create_app


class Plugin:
    def __init__(self, name, on_register):
        self.manifest = api.Manifest(name=name, version="1.0.0", api=">=0.1,<0.2", source="https://example.test/p")
        self._on_register = on_register

    def register(self, host):
        self._on_register(host)


def app_with(tmp_path, plugins):
    report = load([(b.manifest.name, b) for b in plugins], enabled=[b.manifest.name for b in plugins])
    return create_app(config_path=tmp_path / "workflow.json", db_path=migrated(tmp_path), plugins=report)


def test_a_plugin_route_is_served(tmp_path):
    def register(host):
        host.route("/x/hello", lambda: {"hello": "world"})

    client = TestClient(app_with(tmp_path, [Plugin("pokepod-hello", register)]))
    assert client.get("/x/hello").json() == {"hello": "world"}


def test_a_plugin_cannot_take_a_core_path(tmp_path):
    def register(host):
        host.route("/runs", lambda: "mine")

    with pytest.raises(RegistrationError, match="already serves"):
        app_with(tmp_path, [Plugin("pokepod-bad", register)])


def test_two_plugins_cannot_serve_the_same_path():
    def first(host):
        host.route("/x/one", lambda: 1)

    def second(host):
        host.route("/x/one", lambda: 2)

    report = load([("a", Plugin("a", first)), ("b", Plugin("b", second))], enabled=["a", "b"])
    assert report.loaded == ["a"] and "already does" in report.rejected["b"]


def test_a_route_must_start_with_a_slash():
    def register(host):
        host.route("no-slash", lambda: 1)

    report = load([("a", Plugin("a", register))], enabled=["a"])
    assert "starts with /" in report.rejected["a"]


def test_a_failing_cycle_step_is_logged_and_the_others_run():
    ran, logged = [], []

    def boom():
        raise RuntimeError("kaboom")

    auto_loop.run_cycle_steps([boom, lambda: ran.append("second")], log=logged.append)
    assert ran == ["second"]
    assert logged == ["a plugin's cycle step failed: kaboom"]


def test_cycle_steps_run_in_priority_order():
    order = []

    def a(host):
        host.cycle_step(lambda: order.append("late"), priority=9)

    def b(host):
        host.cycle_step(lambda: order.append("early"), priority=1)

    report = load([("a", Plugin("a", a)), ("b", Plugin("b", b))], enabled=["a", "b"])
    auto_loop.run_cycle_steps(report.registry.cycle_step_functions())
    assert order == ["early", "late"]
