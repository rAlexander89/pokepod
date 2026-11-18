"""The loader checks each bundle, orders them by requirements, registers them, and reports every refusal."""

import pytest

from wf import plugin_api as api
from wf.application.plugins.loader import load
from wf.application.plugins.registry import RegistrationError


class Bundle:
    """A stand-in for an installed bundle: a manifest and a register method."""

    def __init__(self, name, version="0.1.0", api_range=">=0.1,<0.2", requires=None, on_register=None):
        self.manifest = api.Manifest(name=name, version=version, api=api_range, requires=requires or {})
        self._on_register = on_register
        self.registered = False

    def register(self, host):
        self.registered = True
        if self._on_register:
            self._on_register(host)


def names(report):
    return report.loaded


def test_an_enabled_bundle_loads_and_registers():
    b = Bundle("wf-jira")
    report = load([("wf-jira", b)], enabled=["wf-jira"])
    assert names(report) == ["wf-jira"] and b.registered and report.rejected == {}


def test_a_disabled_bundle_is_not_loaded_and_not_reported():
    b = Bundle("wf-jira")
    report = load([("wf-jira", b)], enabled=[])
    assert not b.registered and report.loaded == [] and report.rejected == {}


def test_a_bundle_for_another_api_is_refused_with_the_reason():
    report = load([("old", Bundle("old", api_range=">=0.0,<0.1"))], enabled=["old"])
    assert report.loaded == [] and "needs plugin API" in report.rejected["old"]


def test_a_bad_version_range_is_refused_not_crashed_on():
    report = load([("bad", Bundle("bad", api_range="nonsense"))], enabled=["bad"])
    assert "bad version range" in report.rejected["bad"]


def test_a_missing_requirement_refuses_the_bundle():
    report = load([("wf-github", Bundle("wf-github", requires={"wf-workflow": ">=1,<2"}))], enabled=["wf-github"])
    assert "requires wf-workflow, which is not installed" in report.rejected["wf-github"]


def test_a_requirement_out_of_range_refuses_the_bundle_and_says_which_version():
    wf = Bundle("wf-workflow", version="2.0.0")
    gh = Bundle("wf-github", requires={"wf-workflow": ">=1,<2"})
    report = load([("wf-workflow", wf), ("wf-github", gh)], enabled=["wf-workflow", "wf-github"])
    assert report.loaded == ["wf-workflow"]
    assert "2.0.0 is installed" in report.rejected["wf-github"]


def test_requirements_register_before_the_bundles_that_need_them():
    order = []
    wf = Bundle("wf-workflow", version="1.0.0", on_register=lambda h: order.append("wf-workflow"))
    gh = Bundle("wf-github", requires={"wf-workflow": ">=1,<2"}, on_register=lambda h: order.append("wf-github"))
    report = load([("wf-github", gh), ("wf-workflow", wf)], enabled=["wf-github", "wf-workflow"])
    assert order == ["wf-workflow", "wf-github"] and report.loaded == ["wf-workflow", "wf-github"]


def test_a_requirement_cycle_refuses_every_bundle_in_it():
    a = Bundle("a", requires={"b": ">=0"})
    b = Bundle("b", requires={"a": ">=0"})
    report = load([("a", a), ("b", b)], enabled=["a", "b"])
    assert report.loaded == [] and "cycle" in report.rejected["a"] and "cycle" in report.rejected["b"]


def test_a_bundle_whose_name_differs_from_its_entry_point_is_refused():
    report = load([("alias", Bundle("real-name"))], enabled=["alias"])
    assert "says 'real-name'" in report.rejected["alias"]


def test_something_that_is_not_a_plugin_is_refused():
    report = load([("junk", object())], enabled=["junk"])
    assert "not a plugin" in report.rejected["junk"]


def test_a_broken_entry_point_is_reported_when_enabled():
    report = load([], enabled=["wf-jira"], broken={"wf-jira": "could not load: ImportError"})
    assert report.rejected == {"wf-jira": "could not load: ImportError"}


def test_a_bundle_that_fails_to_register_does_not_stop_the_others():
    def explode(host):
        raise RuntimeError("boom")

    report = load([("bad", Bundle("bad", on_register=explode)), ("good", Bundle("good"))],
                  enabled=["bad", "good"])
    assert report.loaded == ["good"] and "failed to register: boom" in report.rejected["bad"]


# --- what a bundle registers -------------------------------------------------------------------

def test_registrations_are_recorded_under_their_bundle():
    def register(host):
        host.provide("ItemSource", "jira", lambda: "jira-source")
        host.command("jira", lambda p: None, lambda a: 0)
        host.subscribe("item.transitioned", lambda e: None, priority=5)
        host.migrations("wf-jira", [(1, "table", lambda c: None)])

    report = load([("wf-jira", Bundle("wf-jira", on_register=register))], enabled=["wf-jira"])
    reg = report.registry
    assert reg.provider("ItemSource")() == "jira-source"
    assert "jira" in reg.commands and reg.commands["jira"][0] == "wf-jira"
    assert reg.subscribers("item.transitioned")[0].bundle == "wf-jira"
    assert reg.migrations[0].namespace == "wf-jira"


def test_two_bundles_cannot_provide_the_same_name_for_a_port():
    def first(h):
        h.provide("SourceControl", "github", lambda: 1)

    def second(h):
        h.provide("SourceControl", "github", lambda: 2)

    report = load([("a", Bundle("a", on_register=first)), ("b", Bundle("b", on_register=second))], enabled=["a", "b"])
    assert report.loaded == ["a"] and "already does" in report.rejected["b"]


def test_a_port_with_several_providers_needs_a_choice():
    def offer(h):
        h.provide("SourceControl", "github", lambda: "gh")
        h.provide("SourceControl", "gitlab", lambda: "gl")

    report = load([("forges", Bundle("forges", on_register=offer))], enabled=["forges"])
    with pytest.raises(RegistrationError, match="choose one"):
        report.registry.provider("SourceControl")
    assert report.registry.provider("SourceControl", "gitlab")() == "gl"


def test_subscribers_run_by_priority_then_bundle_name():
    def a(h): h.subscribe("e", lambda _: None, priority=10)
    def b(h): h.subscribe("e", lambda _: None, priority=0)
    report = load([("zeta", Bundle("zeta", on_register=a)), ("alpha", Bundle("alpha", on_register=b))],
                  enabled=["zeta", "alpha"])
    assert [s.bundle for s in report.registry.subscribers("e")] == ["alpha", "zeta"]


def test_a_command_name_cannot_be_taken_twice():
    def one(h): h.command("sync", lambda p: None, lambda a: 0)
    report = load([("a", Bundle("a", on_register=one)), ("b", Bundle("b", on_register=one))], enabled=["a", "b"])
    assert "already has it" in report.rejected["b"]


def test_migration_steps_must_be_numbered_from_one():
    def bad(h): h.migrations("x", [(2, "skips", lambda c: None)])
    report = load([("x", Bundle("x", on_register=bad))], enabled=["x"])
    assert "numbered" in report.rejected["x"]
