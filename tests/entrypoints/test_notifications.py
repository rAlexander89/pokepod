"""Notices: kept in the database, shown on every page until acknowledged, and reachable through the API."""

import pytest
from fastapi.testclient import TestClient

from tests.builders import migrated
from wf.adapters.config import workspace as cfgio
from wf.adapters.persistence.sqlite.notifications import NotificationLog
from wf.domain.workspace.config import Config
from wf.entrypoints.web.app import create_app


@pytest.fixture
def app(tmp_path):
    cfg = tmp_path / "workflow.json"
    cfgio.save(Config(), cfg)
    db = migrated(tmp_path)
    return create_app(config_path=cfg, db_path=db, api_token="t0k"), db


def test_an_open_notice_is_shown_on_every_page_until_acknowledged(app):
    application, db = app
    NotificationLog(db).raise_notice("error", "jira", "the Atlassian connector is not connected")
    client = TestClient(application)
    assert "Notifications" in client.get("/runs").text and "<b>(1)</b>" in client.get("/runs").text
    assert "the Atlassian connector is not connected" in client.get("/notifications").text


def test_an_unacknowledged_notice_survives_a_restart(app, tmp_path):
    application, db = app
    NotificationLog(db).raise_notice("warning", "engine", "sync is slow")
    again = NotificationLog(db)
    assert [n["message"] for n in again.open_notices()] == ["sync is slow"]


def test_acknowledging_clears_it_and_is_refused_without_the_token(app):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice("info", "engine", "done")
    (notice,) = log.open_notices()
    client = TestClient(application)
    assert client.post(f"/api/v1/notifications/{notice['id']}/acknowledge").status_code == 401
    assert client.post(f"/api/v1/notifications/{notice['id']}/acknowledge",
                       headers={"Authorization": "Bearer t0k"}).json() == {"acknowledged": notice["id"]}
    assert log.open_notices() == []


def test_an_unknown_kind_is_refused(app):
    _, db = app
    with pytest.raises(ValueError, match="one of"):
        NotificationLog(db).raise_notice("panic", "engine", "x")
