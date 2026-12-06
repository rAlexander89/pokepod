"""The UI API, version 1: reads over JSON, writes behind a token, and an OpenAPI document."""

from fastapi.testclient import TestClient

from tests.builders import payload, sync, ticket
from pokepod.adapters.persistence.sqlite.schema import connect
from pokepod.entrypoints.web.app import create_app


def client(tmp_path, api_token=None):
    from tests.builders import migrated
    db = migrated(tmp_path)
    c = connect(db)
    sync(c, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    c.close()
    return TestClient(create_app(config_path=tmp_path / "workflow.json", db_path=db, api_token=api_token))


def test_version_reports_the_api_and_the_contracts(tmp_path):
    body = client(tmp_path).get("/api/v1/version").json()
    assert body["api"] == "1" and body["plugin_api"] == "0.1"


def test_items_are_listed_as_contract_items(tmp_path):
    items = client(tmp_path).get("/api/v1/items").json()
    assert [(i["workflow_id"], i["key"]) for i in items] == [("default", "ABC-1")]
    assert items[0]["state"] == "ready_for_dev" and "fields" in items[0]


def test_one_item_by_key_and_a_404_for_an_unknown_one(tmp_path):
    c = client(tmp_path)
    assert c.get("/api/v1/items/ABC-1").json()["key"] == "ABC-1"
    assert c.get("/api/v1/items/NOPE-9").status_code == 404


def test_writes_are_off_until_a_token_is_configured(tmp_path):
    r = client(tmp_path).post("/api/v1/items/ABC-1/transition", json={"state": "in_dev"})
    assert r.status_code == 403 and "writes are off" in r.json()["detail"]


def test_a_write_without_the_right_token_is_refused(tmp_path):
    c = client(tmp_path, api_token="s3cret")
    assert c.post("/api/v1/items/ABC-1/transition", json={"state": "in_dev"}).status_code == 401
    bad = {"Authorization": "Bearer nope"}
    assert c.post("/api/v1/items/ABC-1/transition", json={"state": "in_dev"}, headers=bad).status_code == 401


def test_a_valid_token_moves_the_item_through_the_guarded_command(tmp_path):
    c = client(tmp_path, api_token="s3cret")
    r = c.post("/api/v1/items/ABC-1/transition", json={"state": "in_dev", "reason": "picked up"},
               headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.json()["state"] == "in_dev"
    assert c.get("/api/v1/items/ABC-1").json()["state"] == "in_dev"


def test_an_invalid_move_is_a_conflict_not_a_crash(tmp_path):
    c = client(tmp_path, api_token="s3cret")
    r = c.post("/api/v1/items/ABC-1/transition", json={"state": "not_a_stage"},
               headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 409


def test_the_openapi_document_describes_the_api(tmp_path):
    spec = client(tmp_path).get("/openapi.json").json()
    assert "/api/v1/items" in spec["paths"] and "/api/v1/items/{key}/transition" in spec["paths"]
