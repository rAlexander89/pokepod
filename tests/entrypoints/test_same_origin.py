import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.guard import from_elsewhere, trusted_host
from tests.builders import migrated


@pytest.fixture
def site(tmp_path):
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    return TestClient(create_app(config_path=cfg, db_path=migrated(tmp_path), webhook_token="t")), cfg


def turn_on(client, **headers):
    return client.post("/settings/automation", data={"preset": "autopilot"}, headers=headers, follow_redirects=False)


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Origin": "null"},
    {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:3000", "Sec-Fetch-Site": "same-site"},
    {"Host": "rebound.evil.example:8000", "Origin": "http://rebound.evil.example:8000", "Sec-Fetch-Site": "same-origin"},
])
def test_another_website_cannot_change_anything(site, headers):
    client, cfg = site
    assert turn_on(client, **headers).status_code == 403
    assert cfgmod.load(cfg).agents.auto_run is False


@pytest.mark.parametrize("headers", [
    {},                                                                                    # curl and friends
    {"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000", "Sec-Fetch-Site": "same-origin"},
    {"Host": "localhost:8000", "Origin": "http://localhost:8000"},
])
def test_the_apps_own_pages_still_work(site, headers):
    client, cfg = site
    assert turn_on(client, **headers).status_code == 303
    assert cfgmod.load(cfg).agents.auto_run is True


def test_a_rebound_domain_cannot_read_pages_either(site):
    client, _ = site
    assert client.get("/settings", headers={"Host": "rebound.evil.example"}).status_code == 403


def test_a_name_of_your_own_can_be_allowed(site, monkeypatch):
    client, _ = site
    monkeypatch.setenv("POKEPOD_ALLOWED_HOSTS", "pod.example.com")
    assert client.get("/settings", headers={"Host": "pod.example.com"}).status_code == 200


def test_webhooks_keep_their_own_check(site, monkeypatch):
    client, _ = site
    monkeypatch.setenv("POKEPOD_JIRA_WEBHOOK_TOKEN", "right")
    r = client.post("/webhooks/jira/wrong", json={}, headers={"Host": "x.ngrok-free.app", "Origin": "https://atlassian.example"})
    assert r.status_code == 403 and "bad token" in r.text


@pytest.mark.parametrize("host, ok", [("127.0.0.1:8000", True), ("[::1]:8000", True), ("192.168.1.20", True), ("my-mac", True),
                                      ("my-mac.local:8000", True), ("pod.localhost", True), ("evil.example", False), ("", False)])
def test_which_hosts_are_this_machine(host, ok):
    assert trusted_host(host) is ok


def test_reading_is_never_called_cross_site():
    assert from_elsewhere("GET", "localhost", "https://evil.example", "cross-site") is False
