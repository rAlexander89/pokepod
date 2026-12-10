from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from tests.builders import board_over, migrated, payload, set_stage, sync, ticket

PREDICTION = dict(key="ABC-1", nature="security_fix", area="middleware", dev_model="claude-haiku-5-5", setup={}, plan_at=1, at=1,
                  prediction={"reasoning": "one check", "tokens": [{"model": "claude-haiku-5-5", "new_input": 1000,
                              "output": 500, "cache_write": 0, "cache_read": 9}]})


def build(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(b.conn, "ABC-1", "plan_review")
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), db, cfg


def add_prediction(db):
    from pokepod.adapters.persistence.sqlite.predictions import SqlitePredictions
    with board_over(db) as b:
        SqlitePredictions(b.conn).add(**PREDICTION)
        return SqlitePredictions(b.conn).open_row("ABC-1")


def test_a_waiting_plan_shows_the_prediction_and_approving_records_the_model_chosen(tmp_path):
    client, db, cfg = build(tmp_path)
    assert "No prediction yet" in client.get("/sprints/ticket/ABC-1").text
    add_prediction(db)
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Security fix" in page and "1,500 tokens" in page and 'name="dev_model"' in page
    assert '<option value="claude-haiku-5-5" selected>' in page
    r = client.post("/sprints/ticket/ABC-1/plan/approve", data={"confirm": "yes", "dev_model": "claude-opus-5-5"}, follow_redirects=False)
    assert r.status_code == 303
    from pokepod.adapters.persistence.sqlite.predictions import SqlitePredictions
    with board_over(db) as b:
        assert SqlitePredictions(b.conn).open_row("ABC-1")["chosen_model"] == "claude-opus-5-5"
    assert "Predicted against used" in client.get("/usage").text


def test_telemetry_is_asked_on_every_page_until_answered_and_shows_the_payload(tmp_path):
    client, db, cfg = build(tmp_path)
    assert "Share token predictions?" in client.get("/settings").text
    page = client.get("/telemetry").text
    assert "security_fix" in page and "middleware" in page and "https://pokepod.ai/v1/telemetry" in page
    payload_shown = page.split("<pre")[1].split("</pre>")[0]
    assert "admin" not in payload_shown and "ACME" not in payload_shown
    client.post("/telemetry", data={"answer": "maybe"})
    assert cfgmod.load(cfg).telemetry.consent == ""
    client.post("/telemetry", data={"answer": "no"})
    assert cfgmod.load(cfg).telemetry.consent == "no" and "See what would be sent and answer" not in client.get("/settings").text


def test_another_website_cannot_say_yes_for_you(tmp_path):
    client, db, cfg = build(tmp_path)
    r = client.post("/telemetry", data={"answer": "yes"}, headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403 and cfgmod.load(cfg).telemetry.consent == ""


def test_prediction_can_be_turned_off_in_settings(tmp_path):
    client, db, cfg = build(tmp_path)
    client.post("/settings/prediction", data={})
    assert cfgmod.load(cfg).agents.usage_prediction is False
    assert "Token prediction</b>" not in client.get("/sprints/ticket/ABC-1").text
