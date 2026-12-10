"""A run that cannot get the ports of a fixed-address app is told who has them, and the ticket says it is blocked, not broken."""
import pytest

from pokepod.adapters.runner import app_lock
from pokepod.domain.board import flag_card
from tests import browser_app
from tests.builders import board_over, migrated, payload, sync, ticket
from tests.entrypoints.test_browser_web import call


@pytest.fixture
def board(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    return db


def fixed(db, repo):
    from pokepod.entrypoints import gateway as gateway_server
    return gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": "make go", "POKEPOD_APP_URL": "http://127.0.0.1:3002"}))


def flags(db, name):
    with board_over(db) as b:
        return [f for f in flag_card.open_flags(b.tickets.history("ABC-1")) if f["flag"] == name]


def test_the_wait_ends_with_who_holds_the_ports_and_a_blocked_flag(board, tmp_path, monkeypatch):
    monkeypatch.setattr(app_lock, "POLL", 0.02)
    monkeypatch.setenv("POKEPOD_APP_LOCK_WAIT", "0.1")
    holder = app_lock.AppLock("ABC-7 (qa)")
    holder.acquire(wait=1)
    try:
        error, text = call(fixed(board, browser_app.make(tmp_path / "repo")), "start_app")
    finally:
        holder.release()
    assert error and "ABC-7 (qa)" in text and "Nothing is wrong with the app" in text and "blocked" in text
    [f] = flags(board, "blocked")
    card = f["card"]
    assert card["kind"] == "stuck" and card["who_fixes"] == "agent" and not card["action"]
    assert "waiting for the app's fixed ports" in card["summary"] and "ABC-7 (qa)" in card["detail"]
    assert not flags(board, "needs-human"), "the person is not asked to set an app command for a busy port"


def test_asking_again_does_not_stack_a_second_flag(board, tmp_path, monkeypatch):
    monkeypatch.setattr(app_lock, "POLL", 0.02)
    monkeypatch.setenv("POKEPOD_APP_LOCK_WAIT", "0.1")
    holder = app_lock.AppLock("ABC-7 (qa)")
    holder.acquire(wait=1)
    try:
        g = fixed(board, browser_app.make(tmp_path / "repo"))
        call(g, "start_app")
        call(g, "start_app")
    finally:
        holder.release()
    assert len(flags(board, "blocked")) == 1
