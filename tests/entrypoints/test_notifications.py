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


# --- dismissing: every kind, one or all, and a success clears what it fixed -------------------------------------------

@pytest.mark.parametrize("kind", ["error", "warning", "info", "success"])
def test_every_kind_of_toast_has_a_dismiss_form_that_posts_to_the_dismiss_route(app, kind):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice(kind, "engine", f"a {kind} notice")
    notice_id = log.open_notices()[0]["id"]
    page = TestClient(application).get("/runs").text
    assert f'action="/notices/{notice_id}/dismiss"' in page and f'aria-label="Dismiss this {kind}"' in page


def test_dismissing_an_error_removes_it_from_the_toasts_and_the_badge_but_keeps_the_record(app):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice("error", "engine", "Claude Code access is not turned on")
    notice_id = log.open_notices()[0]["id"]
    client = TestClient(application)
    assert 'class="count">1<' in client.get("/runs").text
    r = client.post(f"/notices/{notice_id}/dismiss", headers={"referer": "http://testserver/agents"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("/agents")      # back to the page it came from
    page = client.get("/runs").text
    assert "Claude Code access is not turned on" not in page and 'class="count"' not in page
    import sqlite3
    row = sqlite3.connect(db).execute("select message, acknowledged_at from notification").fetchone()
    assert row[0] == "Claude Code access is not turned on" and row[1] is not None     # acknowledged, not deleted


def test_the_notifications_page_can_dismiss_one_notice_or_all_of_them(app):
    application, db = app
    log = NotificationLog(db)
    for n in range(3):
        log.raise_notice("error" if n else "warning", "engine", f"problem {n}")
    client = TestClient(application)
    page = client.get("/notifications").text
    assert page.count('/dismiss"') >= 3 and "Dismiss all (3)" in page
    first = log.open_notices()[0]["id"]
    client.post(f"/notices/{first}/dismiss", follow_redirects=False)
    assert len(log.open_notices()) == 2 and "Dismiss all (2)" in client.get("/notifications").text
    r = client.post("/notices/dismiss-all", headers={"referer": "http://testserver/notifications"}, follow_redirects=False)
    assert r.status_code == 303 and log.open_notices() == []
    assert "Nothing needs your attention." in client.get("/notifications").text and "Dismiss all" not in client.get("/notifications").text


def test_a_single_notice_has_no_dismiss_all(app):
    application, db = app
    NotificationLog(db).raise_notice("error", "engine", "only one")
    assert "Dismiss all" not in TestClient(application).get("/notifications").text


def test_acknowledging_everything_returns_how_many_were_open_and_leaves_closed_ones_alone(app):
    application, db = app
    log = NotificationLog(db)
    for n in range(3):
        log.raise_notice("error", "engine", f"problem {n}")
    log.acknowledge(log.open_notices()[0]["id"])
    assert log.acknowledge_all() == 2 and log.acknowledge_all() == 0


def test_a_later_good_run_clears_that_tickets_earlier_error_for_that_role_only(app):
    application, db = app
    log = NotificationLog(db)
    log.raise_notice("error", "dev run", "ABC-1: the dev run could not start: Claude Code access is not turned on", ticket="ABC-1", stage="in_dev")
    log.raise_notice("error", "dev run", "ABC-2: the dev run failed (exit 1)", ticket="ABC-2", stage="in_dev")
    log.raise_notice("error", "qa run", "ABC-1: the qa run failed (exit 1)", ticket="ABC-1", stage="ready_for_qa")
    log.raise_notice("warning", "dev run", "ABC-1: a warning", ticket="ABC-1")
    assert log.resolve_ticket_run("dev run", "ABC-1") == 1
    left = {(n["source"], n["ticket"], n["kind"]) for n in log.open_notices()}
    assert left == {("dev run", "ABC-2", "error"), ("qa run", "ABC-1", "error"), ("dev run", "ABC-1", "warning")}
    assert log.resolve_ticket_run("", "ABC-1") == 0 and log.resolve_ticket_run("dev run", "") == 0


def test_a_notice_links_its_ticket_in_the_toast_and_on_the_notifications_page(app):
    application, db = app
    NotificationLog(db).raise_notice("error", "agent", "ABC-4 failed: <b>bad</b>", ticket="ABC-4", stage="in_dev")
    client = TestClient(application)
    for page in ("/runs", "/notifications"):
        text = client.get(page).text
        assert text.count('<a href="/sprints/ticket/ABC-4#needs-you">ABC-4</a>') >= 2, page  # the head and the message
        assert "&lt;b&gt;bad&lt;/b&gt;" in text
