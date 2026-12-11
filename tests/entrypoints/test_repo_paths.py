"""A repo folder typed with `~` works wherever it is typed, and is stored as the folder it names (#158)."""
import json

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.adapters.tracker.integrations import check_repo
from pokepod.domain.workspace.repo_path import remote_parts
from pokepod.entrypoints import cli
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_repo, migrated


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    make_repo(tmp_path / "shop")
    return tmp_path


def stored(path):
    return json.loads(path.read_text())["repos"][0]


@pytest.mark.parametrize("typed", ["~/shop", "$HOME/shop", "${HOME}/shop"])
def test_setup_saves_the_folder_it_names_and_the_step_passes(home, typed):
    config = home / "workflow.json"
    client = TestClient(create_app(config_path=config, db_path=migrated(home)), base_url="http://127.0.0.1")
    client.post("/setup/repos/save", data={"new_name": "shop", "new_path": typed, "new_forge": "local",
                                           "new_remote": "https://github.com/acme/shop"})
    assert stored(config)["path"] == str(home / "shop") and stored(config)["remote"] == "acme/shop"
    assert "does not exist" not in client.post("/setup/repos/test").text
    assert check_repo(cfgmod.load(config).repos[0]).ok


def test_the_settings_page_and_link_command_do_the_same(home):
    config = home / "workflow.json"
    client = TestClient(create_app(config_path=config, db_path=migrated(home)), base_url="http://127.0.0.1")
    client.post("/links/repo", data={"name": "shop", "repo_path": "~/shop"})
    assert stored(config)["path"] == str(home / "shop")
    other = home / "other.json"
    assert cli.main(["--config", str(other), "link", "repo", "shop", "~/shop"]) in (0, None)
    assert stored(other)["path"] == str(home / "shop")


def test_a_repo_already_saved_with_a_tilde_passes_and_is_rewritten(home):
    config = home / "workflow.json"
    cfgmod.save(cfgmod.Config(), config)
    data = json.loads(config.read_text())
    data["repos"] = [{"name": "shop", "path": "~/shop", "remote": "git@github.com:acme/shop.git"}]
    config.write_text(json.dumps(data))
    cfg = cfgmod.load(config)
    assert check_repo(cfg.repos[0]).ok and cfg.repos[0].remote == "acme/shop"
    cfgmod.save(cfg, config)
    assert stored(config)["path"] == str(home / "shop")


@pytest.mark.parametrize("pasted, host, slug", [
    ("https://github.com/acme/shop", "github.com", "acme/shop"),
    ("https://github.com/acme/shop.git", "github.com", "acme/shop"),
    ("https://github.com/acme/shop/pull/4", "github.com", "acme/shop"),
    ("git@github.com:acme/shop.git", "github.com", "acme/shop"),
    ("ssh://git@git.example.com:2222/group/sub/shop.git", "git.example.com", "group/sub/shop"),
    ("https://git.example.com/group/shop/-/tree/main", "git.example.com", "group/shop"),
    ("acme/shop", "", "acme/shop"),
    ("", "", ""),
])
def test_a_pasted_address_becomes_org_and_repo(pasted, host, slug):
    assert remote_parts(pasted) == (host, slug)


def test_a_pasted_gitlab_address_fills_the_host(tmp_path):
    cfg = cfgmod.Config()
    cfg.add_repo("shop", str(tmp_path), "https://git.example.com/group/shop", forge="gitlab")
    assert (cfg.repos[0].host, cfg.repos[0].remote) == ("git.example.com", "group/shop")


def test_the_picker_routes_answer_this_app_and_refuse_everyone_else(home):
    client = TestClient(create_app(config_path=home / "workflow.json", db_path=migrated(home)), base_url="http://127.0.0.1")
    assert client.get("/setup/repos/folders").json()["folders"]
    assert client.get("/setup/repos/check", params={"path": "~/shop"}).json()["ok"]
    assert client.get("/setup/repos/find", params={"q": "shop"}).json()["groups"]
    assert client.get("/setup/repos/folders", params={"path": "/etc"}).status_code == 403
    for route in ("folders", "find", "check"):
        for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "https://evil.example"}, {"Host": "rebound.evil.example"}):
            assert client.get(f"/setup/repos/{route}", headers=headers).status_code == 403
