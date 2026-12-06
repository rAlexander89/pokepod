"""Notices: kept in the database, shown on every page until acknowledged, and reachable through the API."""

import pytest
from fastapi.testclient import TestClient

from tests.builders import migrated
from pokepod.adapters.config import workspace as cfgio
from pokepod.adapters.persistence.sqlite.notifications import NotificationLog
from pokepod.domain.workspace.config import Config
from pokepod.entrypoints.web.app import create_app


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
    assert "Notifications" in client.get("/runs").text and 'class="count">1<' in client.get("/runs").text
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


def test_an_error_with_an_action_shows_try_again_and_copy_on_the_toast(app):
    application, db = app
    NotificationLog(db).raise_notice("error", "jira", "Jira sync failed", action="jira.sync")
    page = TestClient(application).get("/runs").text
    assert "toast-stack" in page and "Try again" in page and "Copy" in page
    assert "Jira sync failed" in page and "/notices/" in page


def test_an_error_without_an_action_has_no_try_again(app):
    application, db = app
    NotificationLog(db).raise_notice("error", "engine", "something broke")
    page = TestClient(application).get("/runs").text
    assert "something broke" in page and "Try again" not in page


def test_a_successful_retry_clears_its_errors_and_leaves_a_success(app, monkeypatch):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice("error", "jira", "not connected", action="jira.sync")
    client = TestClient(application)
    notice_id = log.open_notices()[0]["id"]
    monkeypatch.setitem(application.state.__dict__, "_none", None)
    from pokepod.bootstrap import Container
    monkeypatch.setattr(Container, "retry_actions", lambda self: {"jira.sync": lambda: None})
    client.post(f"/notices/{notice_id}/retry", follow_redirects=False)
    kinds = [n["kind"] for n in log.open_notices()]
    assert kinds == ["success"]


def test_a_failed_retry_replaces_the_error_with_the_new_one(app, monkeypatch):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice("error", "jira", "not connected", action="jira.sync")
    from pokepod.bootstrap import Container

    def boom():
        raise RuntimeError("still not connected")
    monkeypatch.setattr(Container, "retry_actions", lambda self: {"jira.sync": boom})
    notice_id = log.open_notices()[0]["id"]
    TestClient(application).post(f"/notices/{notice_id}/retry", follow_redirects=False)
    open_now = log.open_notices()
    assert [(n["kind"], n["message"]) for n in open_now] == [("error", "still not connected")]


def test_a_success_is_dismissed_by_the_user(app):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice("success", "jira", "done")
    notice_id = log.open_notices()[0]["id"]
    TestClient(application).post(f"/notices/{notice_id}/dismiss", follow_redirects=False)
    assert log.open_notices() == []
