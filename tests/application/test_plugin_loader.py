"""The loader checks each plugin, registers it, and reports every refusal."""

import pytest

from pokepod import plugin_api as api
from pokepod.application.plugins.loader import load
from pokepod.application.plugins.registry import RegistrationError


class Plugin:
    """A stand-in for an installed plugin: a manifest and a register method."""

    def __init__(self, name, version="0.1.0", api_range=">=0.1,<0.2", on_register=None):
        self.manifest = api.Manifest(name=name, version=version, api=api_range, source="https://example.test/p")
        self._on_register = on_register
        self.registered = False

    def register(self, host):
        self.registered = True
        if self._on_register:
            self._on_register(host)


def names(report):
    return report.loaded


def test_an_enabled_plugin_loads_and_registers():
    b = Plugin("pokepod-jira")
    report = load([("pokepod-jira", b)], enabled=["pokepod-jira"])
    assert names(report) == ["pokepod-jira"] and b.registered and report.rejected == {}


def test_a_disabled_plugin_is_not_loaded_and_not_reported():
    b = Plugin("pokepod-jira")
    report = load([("pokepod-jira", b)], enabled=[])
    assert not b.registered and report.loaded == [] and report.rejected == {}


def test_a_plugin_for_another_api_is_refused_with_the_reason():
    report = load([("old", Plugin("old", api_range=">=0.0,<0.1"))], enabled=["old"])
    assert report.loaded == [] and "needs plugin API" in report.rejected["old"]


def test_a_bad_version_range_is_refused_not_crashed_on():
    report = load([("bad", Plugin("bad", api_range="nonsense"))], enabled=["bad"])
    assert "bad version range" in report.rejected["bad"]


def test_plugins_do_not_depend_on_each_other():
    """A plugin cannot name another plugin: it depends only on the plugin API and its own libraries."""
    a = Plugin("a")
    b = Plugin("b")
    report = load([("a", a), ("b", b)], enabled=["a", "b"])
    assert report.loaded == ["a", "b"] and report.rejected == {}


def test_a_plugin_whose_name_differs_from_its_entry_point_is_refused():
    report = load([("alias", Plugin("real-name"))], enabled=["alias"])
    assert "says 'real-name'" in report.rejected["alias"]


def test_something_that_is_not_a_plugin_is_refused():
    report = load([("junk", object())], enabled=["junk"])
    assert "not a plugin" in report.rejected["junk"]


def test_a_broken_entry_point_is_reported_when_enabled():
    report = load([], enabled=["pokepod-jira"], broken={"pokepod-jira": "could not load: ImportError"})
    assert report.rejected == {"pokepod-jira": "could not load: ImportError"}


def test_a_plugin_that_fails_to_register_does_not_stop_the_others():
    def explode(host):
        raise RuntimeError("boom")

    report = load([("bad", Plugin("bad", on_register=explode)), ("good", Plugin("good"))],
                  enabled=["bad", "good"])
    assert report.loaded == ["good"] and "failed to register: boom" in report.rejected["bad"]


# --- what a plugin registers -------------------------------------------------------------------

def test_registrations_are_recorded_under_their_plugin():
    def register(host):
        host.provide("ItemSource", "jira", lambda: "jira-source")
        host.command("jira", lambda p: None, lambda a: 0)
        host.subscribe("item.transitioned", lambda e: None, priority=5)
        host.migrations("pokepod-jira", [(1, "table", lambda c: None)])

    report = load([("pokepod-jira", Plugin("pokepod-jira", on_register=register))], enabled=["pokepod-jira"])
    reg = report.registry
    assert reg.provider("ItemSource")() == "jira-source"
    assert "jira" in reg.commands and reg.commands["jira"][0] == "pokepod-jira"
    assert reg.subscribers("item.transitioned")[0].plugin == "pokepod-jira"
    assert reg.migrations[0].namespace == "pokepod-jira"


def test_two_plugins_cannot_provide_the_same_name_for_a_port():
    def first(h):
        h.provide("SourceControl", "github", lambda: 1)

    def second(h):
        h.provide("SourceControl", "github", lambda: 2)

    report = load([("a", Plugin("a", on_register=first)), ("b", Plugin("b", on_register=second))], enabled=["a", "b"])
    assert report.loaded == ["a"] and "already does" in report.rejected["b"]


def test_a_port_with_several_providers_needs_a_choice():
    def offer(h):
        h.provide("SourceControl", "github", lambda: "gh")
        h.provide("SourceControl", "gitlab", lambda: "gl")

    report = load([("forges", Plugin("forges", on_register=offer))], enabled=["forges"])
    with pytest.raises(RegistrationError, match="choose one"):
        report.registry.provider("SourceControl")
    assert report.registry.provider("SourceControl", "gitlab")() == "gl"


def test_subscribers_run_by_priority_then_plugin_name():
    def a(h): h.subscribe("e", lambda _: None, priority=10)
    def b(h): h.subscribe("e", lambda _: None, priority=0)
    report = load([("zeta", Plugin("zeta", on_register=a)), ("alpha", Plugin("alpha", on_register=b))],
                  enabled=["zeta", "alpha"])
    assert [s.plugin for s in report.registry.subscribers("e")] == ["alpha", "zeta"]


def test_a_command_name_cannot_be_taken_twice():
    def one(h): h.command("sync", lambda p: None, lambda a: 0)
    report = load([("a", Plugin("a", on_register=one)), ("b", Plugin("b", on_register=one))], enabled=["a", "b"])
    assert "already has it" in report.rejected["b"]


def test_migration_steps_must_be_numbered_from_one():
    def bad(h): h.migrations("x", [(2, "skips", lambda c: None)])
    report = load([("x", Plugin("x", on_register=bad))], enabled=["x"])
    assert "numbered" in report.rejected["x"]
