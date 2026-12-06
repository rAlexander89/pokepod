"""Discovery reads the pokepod.plugins entry points and keeps a broken one from stopping the rest."""

from pokepod.adapters.plugins import discovery
from pokepod import plugin_api as api


class FakeEntryPoint:
    def __init__(self, name, target=None, error=None):
        self.name = name
        self._target = target
        self._error = error

    def load(self):
        if self._error:
            raise self._error
        return self._target


class Plugin:
    manifest = api.Manifest(name="pokepod-jira", version="0.1.0", api=">=0.1,<0.2", source="https://example.test/p")

    def register(self, host):
        pass


def test_discovery_loads_each_entry_point_and_keeps_the_broken_ones_apart(monkeypatch):
    eps = [FakeEntryPoint("pokepod-jira", Plugin()), FakeEntryPoint("pokepod-broken", error=ImportError("no module"))]
    monkeypatch.setattr(discovery, "entry_points", lambda group: eps if group == "pokepod.plugins" else [])
    candidates, broken = discovery.discover()
    assert [name for name, _ in candidates] == ["pokepod-jira"]
    assert broken == {"pokepod-broken": "could not load: no module"}


def test_load_installed_enables_only_what_is_listed(monkeypatch):
    eps = [FakeEntryPoint("pokepod-jira", Plugin()), FakeEntryPoint("pokepod-other", Plugin())]
    monkeypatch.setattr(discovery, "entry_points", lambda group: eps)
    report = discovery.load_installed(enabled=["pokepod-jira"])
    assert report.loaded == ["pokepod-jira"] and "pokepod-other" not in report.rejected


def test_an_entry_point_that_names_a_class_is_instantiated(monkeypatch):
    """Entry points name a plugin class, as the packages do. Discovery makes the instance the loader registers."""
    eps = [FakeEntryPoint("pokepod-jira", Plugin)]
    monkeypatch.setattr(discovery, "entry_points", lambda group: eps)
    candidates, broken = discovery.discover()
    assert broken == {}
    (name, obj), = candidates
    assert name == "pokepod-jira" and isinstance(obj, Plugin)
