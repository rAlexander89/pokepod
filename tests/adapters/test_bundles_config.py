"""The config's plugins and providers, the config format upgrade, pokepod.lock, and the plugin commands in the CLI."""

import json

import pytest

from pokepod import plugin_api as api
from pokepod.adapters.config import lock as lockfile
from pokepod.adapters.config import workspace as cfgio
from pokepod.adapters.plugins import discovery
from pokepod.domain.workspace.config import CONFIG_FORMAT_VERSION, ConfigError, Config
from pokepod.entrypoints import cli


# --- the config format ------------------------------------------------------------------------

def test_a_file_without_a_version_is_format_one():
    assert Config.from_dict({"repos": []}).schema_version == 1


def test_a_newer_file_is_refused_with_a_message():
    with pytest.raises(ConfigError, match="this pokepod reads up to"):
        Config.from_dict({"schema_version": CONFIG_FORMAT_VERSION + 1})


def test_plugins_and_providers_round_trip():
    cfg = Config.from_dict({"schema_version": 2, "plugins": {"pokepod-jira": {"enabled": True, "settings": {"x": 1}}},
                            "providers": {"item-source": "jira"}})
    again = Config.from_dict(cfg.to_dict())
    assert again.enabled_plugins() == ["pokepod-jira"]
    assert again.plugins["pokepod-jira"].settings == {"x": 1}
    assert again.providers == {"item-source": "jira"}


def test_upgrading_a_legacy_file_backs_it_up_and_writes_the_current_format(tmp_path):
    path = tmp_path / "workflow.json"
    path.write_text(json.dumps({"repos": [{"name": "app", "path": "/tmp/app", "remote": "", "forge": "github",
                                           "host": ""}]}))
    result = cfgio.upgrade_config(path, clock=lambda: 1_700_000_000.0)
    assert (result.from_version, result.to_version) == (1, CONFIG_FORMAT_VERSION)
    assert result.backup is not None and result.backup.exists()
    assert json.loads(path.read_text())["schema_version"] == CONFIG_FORMAT_VERSION
    assert cfgio.load(path).repos[0].name == "app"  # nothing the user had is lost


def test_upgrading_a_current_file_changes_nothing(tmp_path):
    path = tmp_path / "workflow.json"
    cfgio.save(Config(), path)
    before = path.read_text()
    result = cfgio.upgrade_config(path)
    assert result.backup is None and path.read_text() == before


def test_upgrading_a_missing_file_is_a_no_op(tmp_path):
    result = cfgio.upgrade_config(tmp_path / "nope.json")
    assert result.from_version is None and result.backup is None


# --- pokepod.lock ------------------------------------------------------------------------------------

def test_the_lock_records_versions_and_no_settings(tmp_path):
    path = tmp_path / "pokepod.lock"
    url = "https://github.com/rAlexander89/pokepod-plugin-github"
    lockfile.write_lock(path, core="0.1.0", plugin_api=api.API_VERSION,
                        plugins={"rAlexander89/github": ("1.2.0", ">=0.1,<0.2", url)})
    data = lockfile.read_lock(path)
    assert data["core"] == {"version": "0.1.0", "plugin_api": api.API_VERSION}
    assert data["plugins"] == {"rAlexander89/github": {"version": "1.2.0", "api": ">=0.1,<0.2", "source": url}}
    assert set(data) == {"lock_format", "core", "plugins"}


def test_a_lock_in_another_format_is_refused(tmp_path):
    path = tmp_path / "pokepod.lock"
    path.write_text(json.dumps({"lock_format": 99}))
    with pytest.raises(ValueError, match="lock format"):
        lockfile.read_lock(path)


def test_a_missing_lock_reads_as_none(tmp_path):
    assert lockfile.read_lock(tmp_path / "pokepod.lock") is None


# --- loading what the config enables -------------------------------------------------------------

class FakeEntryPoint:
    def __init__(self, name, target):
        self.name = name
        self._target = target

    def load(self):
        return self._target


class Plugin:
    def __init__(self, name, version="1.0.0", on_register=None):
        self.manifest = api.Manifest(name=name, version=version, api=">=0.1,<0.2", source="https://example.test/p")
        self._on_register = on_register

    def register(self, host):
        if self._on_register:
            self._on_register(host)


@pytest.fixture
def installed(monkeypatch):
    """Patch discovery: the plugins 'installed' for this test. Returns a function to set them."""
    def install(*plugins):
        eps = [FakeEntryPoint(b.manifest.name, b) for b in plugins]
        monkeypatch.setattr(discovery, "entry_points", lambda group: eps)
    install()
    return install


def write_config(path, **sections):
    cfg = Config.from_dict({"schema_version": 2, **sections})
    cfgio.save(cfg, path)
    return path


def test_only_enabled_plugins_load(tmp_path, installed):
    installed(Plugin("pokepod-jira"), Plugin("pokepod-github"))
    path = write_config(tmp_path / "workflow.json", plugins={"pokepod-jira": {"enabled": True}})
    report = discovery.load_for_config(cfgio.load(path))
    assert report.loaded == ["pokepod-jira"]


def test_a_plugin_that_is_enabled_but_not_installed_is_refused(tmp_path, installed):
    path = write_config(tmp_path / "workflow.json", plugins={"pokepod-jira": {"enabled": True}})
    report = discovery.load_for_config(cfgio.load(path))
    assert report.loaded == [] and report.rejected == {"pokepod-jira": "enabled in the config but not installed"}


# --- the commands ----------------------------------------------------------------------------------

def test_pokepod_lock_writes_the_loaded_plugins_and_refuses_when_one_is_refused(tmp_path, installed, capsys):
    installed(Plugin("pokepod-jira", version="1.2.0"))
    path = write_config(tmp_path / "workflow.json", plugins={"pokepod-jira": {"enabled": True}})
    assert cli.main(["--config", str(path), "lock"]) == 0
    assert lockfile.read_lock(tmp_path / "pokepod.lock")["plugins"]["pokepod-jira"]["version"] == "1.2.0"


def test_pokepod_lock_writes_nothing_when_a_plugin_is_refused(tmp_path, installed, capsys):
    installed(Plugin("pokepod-jira"))
    path = write_config(tmp_path / "workflow.json", plugins={"pokepod-jira": {"enabled": True},
                                                             "pokepod-github": {"enabled": True}})
    assert cli.main(["--config", str(path), "lock"]) == 1
    assert not (tmp_path / "pokepod.lock").exists()
    assert "pokepod-github" in capsys.readouterr().err


def test_plugins_list_shows_each_plugins_status(tmp_path, installed, capsys):
    installed(Plugin("pokepod-jira"), Plugin("pokepod-slack"))
    path = write_config(tmp_path / "workflow.json", plugins={
        "pokepod-jira": {"enabled": True}, "pokepod-slack": {"enabled": False}, "pokepod-old": {"enabled": True}})
    assert cli.main(["--config", str(path), "plugins", "list"]) == 0
    out = capsys.readouterr().out
    assert "pokepod-jira" in out and "loaded 1.0.0" in out
    assert "disabled in the config" in out
    assert "pokepod-old" in out and "not installed" in out


def test_a_plugin_command_is_available_once_its_plugin_is_enabled(tmp_path, installed, capsys):
    seen = []

    def register(host):
        host.command("hello", lambda p: p.add_argument("who"), lambda args: seen.append(args.who) or 0)

    installed(Plugin("pokepod-hello", on_register=register))
    path = write_config(tmp_path / "workflow.json", plugins={"pokepod-hello": {"enabled": True}})
    assert cli.main(["--config", str(path), "hello", "world"]) == 0
    assert seen == ["world"]


def test_a_plugin_command_cannot_shadow_a_core_command(tmp_path, installed, capsys):
    def register(host):
        host.command("lock", lambda p: None, lambda args: 0)

    installed(Plugin("pokepod-clash", on_register=register))
    path = write_config(tmp_path / "workflow.json", plugins={"pokepod-clash": {"enabled": True}})
    assert cli.main(["--config", str(path), "status"]) == 2
    assert "already has it" in capsys.readouterr().err


def test_pokepod_upgrade_upgrades_the_config_file(tmp_path, monkeypatch, installed, capsys):
    path = tmp_path / "workflow.json"
    path.write_text(json.dumps({"repos": []}))
    monkeypatch.setenv("POKEPOD_DB", str(tmp_path / "pokepod.sqlite"))
    assert cli.main(["--config", str(path), "upgrade"]) == 0
    assert json.loads(path.read_text())["schema_version"] == CONFIG_FORMAT_VERSION
    assert "format 1 -> 2" in capsys.readouterr().out
