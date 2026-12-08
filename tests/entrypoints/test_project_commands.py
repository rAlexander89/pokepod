from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated


def test_the_test_and_app_commands_can_be_set_in_settings(tmp_path):
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    client = TestClient(create_app(config_path=cfg, db_path=migrated(tmp_path), webhook_token="t"))
    page = client.get("/settings").text
    assert "Tests and app" in page and 'placeholder="make test"' in page and "No test command found" in page
    r = client.post("/settings/project", data={"test_cmd": " pytest -q ", "app_cmd": "run {port}", "app_url": ""}, follow_redirects=False)
    assert r.status_code == 303
    agents = cfgmod.load(cfg).agents
    assert (agents.test_cmd, agents.app_cmd, agents.app_url) == ("pytest -q", "run {port}", "")
