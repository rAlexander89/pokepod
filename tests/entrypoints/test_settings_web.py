"""The Settings page: plugins add boxes, the core draws them and hands the values back."""
import pytest
from fastapi.testclient import TestClient

from tests.builders import migrated
from pokepod import plugin_api as api
from pokepod.adapters.config import workspace as cfgmod
from pokepod.application.plugins.loader import load
from pokepod.application.plugins.registry import PluginHost as Host, Registry, RegistrationError
from pokepod.entrypoints.web.app import create_app

SECRET = "tok-should-never-appear-123"


class Demo:
    manifest = api.Manifest(name="acme/demo", version="0.1.0", api=">=0.1,<0.2", source="https://example.com/demo", provides=(), settings_version=1)

    def __init__(self):
        self.saved, self.refuse = [], None

    def register(self, host):
        host.settings_box(
            "main", "Demo connection",
            [api.SettingField("site", "Site", "url", "https://x"), api.SettingField("token", "Token", "password", "token")],
            save=self._save, values=lambda: {"site": "https://saved.example", "token": SECRET}, status=lambda: "Connected.",
            help="What this box is for.")

    def _save(self, values):
        if self.refuse:
            raise api.ContractError(self.refuse, retryable=False)
        self.saved.append(dict(values))
        return "Saved the demo."


@pytest.fixture
def demo():
    return Demo()


@pytest.fixture
def client(tmp_path, demo):
    db = migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    report = load([("acme/demo", demo)], enabled=["acme/demo"])
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t", plugins=report))


def test_a_plugins_box_is_drawn_with_its_title_status_help_and_saved_values(client):
    page = client.get("/settings").text
    assert "Demo connection" in page and "Connected." in page and "What this box is for." in page
    assert 'value="https://saved.example"' in page and 'name="token" type="password"' in page


def test_a_secret_is_never_read_back_to_the_page_even_if_the_plugin_returns_it(client):
    assert SECRET not in client.get("/settings").text


def test_saving_hands_the_plugin_only_the_fields_it_declared(client, demo):
    r = client.post("/settings/save", data={"box": "acme/demo#main", "site": "https://new", "token": SECRET, "evil": "x"},
                    follow_redirects=False)
    assert r.status_code == 303 and demo.saved == [{"site": "https://new", "token": SECRET}]
    assert SECRET not in r.headers["location"] and "Saved+the+demo" in r.headers["location"].replace("%20", "+")
    assert SECRET not in client.get(r.headers["location"]).text and "Saved the demo." in client.get(r.headers["location"]).text


def test_a_plugin_that_refuses_the_values_shows_why_and_keeps_nothing(client, demo):
    demo.refuse = "Jira refused the token."
    r = client.post("/settings/save", data={"box": "acme/demo#main", "site": "https://new", "token": "t"}, follow_redirects=False)
    page = client.get(r.headers["location"]).text
    assert "Jira refused the token." in page and 'class="error"' in page and demo.saved == []


def test_a_box_that_does_not_exist_is_refused(client):
    r = client.post("/settings/save", data={"box": "acme/nope#x"}, follow_redirects=False)
    assert "does+not+exist" in r.headers["location"].replace("%20", "+")


def test_with_no_plugin_boxes_the_page_says_so(tmp_path):
    db = migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    off = cfgmod.Config()
    for name in cfgmod.bundled_plugins():
        off.plugins[name] = cfgmod.PluginConfig(enabled=False)
    cfgmod.save(off, cfg)
    page = TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")).get("/settings").text
    assert "No plugin has added any settings." in page


def test_the_navigation_has_a_settings_tab(client):
    assert 'href="/settings"' in client.get("/settings").text


# --- registering a box ------------------------------------------------------------------------------------------

def host():
    return Host("acme/demo", Registry())


def test_a_box_id_must_be_short_and_unique_per_plugin():
    h = host()
    h.settings_box("a", "A", [], save=lambda v: None)
    with pytest.raises(RegistrationError):
        h.settings_box("a", "A again", [], save=lambda v: None)
    with pytest.raises(RegistrationError):
        h.settings_box("a#b", "Bad", [], save=lambda v: None)
    with pytest.raises(RegistrationError):
        h.settings_box("", "Bad", [], save=lambda v: None)


def test_field_names_must_be_distinct_identifiers_of_a_known_kind():
    h = host()
    f = api.SettingField
    with pytest.raises(RegistrationError):
        h.settings_box("x", "X", [f("a", "A"), f("a", "A2")], save=lambda v: None)
    with pytest.raises(RegistrationError):
        h.settings_box("x", "X", [f("not valid", "A")], save=lambda v: None)
    with pytest.raises(RegistrationError):
        h.settings_box("x", "X", [f("a", "A", kind="textarea")], save=lambda v: None)
