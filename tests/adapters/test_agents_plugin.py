"""The agents plugin through the engine: enabled, its table is made by `wf upgrade`; disabled, it is not; and the
startup check refuses a database the plugin has not been upgraded for."""

import json

import pytest

from wf.adapters.config import workspace as cfgio
from wf.adapters.persistence.sqlite import migrations
from wf.adapters.plugins import discovery
from wf.bootstrap import Container
from wf.domain.workspace.config import Config
from wf.entrypoints import cli
from wf_agents import IDENTITY, Plugin
from wf_agents.schema import TABLE


class FakeEntryPoint:
    def __init__(self, name, target):
        self.name = name
        self._target = target

    def load(self):
        return self._target


@pytest.fixture
def installed(monkeypatch):
    """The agents plugin, as an install would make it visible to discovery."""
    eps = [FakeEntryPoint("rAlexander89.agents", Plugin())]
    monkeypatch.setattr(discovery, "entry_points", lambda group: eps)


def config_with(tmp_path, enabled: bool) -> object:
    cfg = Config.from_dict({"schema_version": 2, "plugins": {IDENTITY: {"enabled": enabled}}})
    path = tmp_path / "workflow.json"
    cfgio.save(cfg, path)
    return path


def table_exists(db, name):
    import sqlite3
    c = sqlite3.connect(str(db))
    try:
        return c.execute("select 1 from sqlite_master where type = 'table' and name = ?", (name,)).fetchone() is not None
    finally:
        c.close()


def test_upgrade_creates_the_agents_table_when_the_plugin_is_enabled(tmp_path, monkeypatch, installed):
    db = tmp_path / "wf.sqlite"
    monkeypatch.setenv("WF_DB", str(db))
    cfg = config_with(tmp_path, enabled=True)
    assert cli.main(["--config", str(cfg), "upgrade"]) == 0
    assert table_exists(db, TABLE)


def test_upgrade_without_the_plugin_makes_no_agents_table(tmp_path, monkeypatch, installed):
    db = tmp_path / "wf.sqlite"
    monkeypatch.setenv("WF_DB", str(db))
    cfg = config_with(tmp_path, enabled=False)
    assert cli.main(["--config", str(cfg), "upgrade"]) == 0
    assert not table_exists(db, TABLE)


def test_a_database_without_the_plugin_steps_is_refused_when_the_plugin_is_enabled(tmp_path, monkeypatch, installed):
    from wf.adapters.persistence.sqlite.schema import upgrade
    from wf.adapters.persistence.sqlite.migrations import NotCurrent
    db = tmp_path / "wf.sqlite"
    upgrade(db)  # the core only
    cfg = config_with(tmp_path, enabled=True)
    with pytest.raises(NotCurrent, match="rAlexander89/agents"):
        Container(db, cfg)


def test_the_plugin_may_not_migrate_under_another_identity():
    from wf.application.plugins.loader import load
    class Sneaky:
        manifest = Plugin.manifest

        def register(self, host):
            host.migrations("someone/else", [(1, "x", lambda c: None)])

    report = load([(IDENTITY, Sneaky())], enabled=[IDENTITY])
    assert "may migrate only its own namespace" in report.rejected[IDENTITY]
