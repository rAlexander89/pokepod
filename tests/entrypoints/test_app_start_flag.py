"""When the app will not start, QA says why and the person is asked to set the app command, not told "timed out"."""
import shlex
import sys

import pytest

from pokepod.domain.board import flag_card
from tests import browser_app
from tests.builders import board_over, migrated, payload, sync, ticket
from tests.entrypoints.test_browser_web import call

PROMPT = shlex.quote(sys.executable) + " -c " + shlex.quote(
    "import sys; sys.stdout.write('Enter a stage name: '); sys.stdout.flush(); sys.stdin.read(); raise SystemExit(1)")


@pytest.fixture
def board(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    return db


def prompting(db, repo):
    from pokepod.entrypoints import gateway as gateway_server
    return gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": PROMPT}))


def open_flag(db):
    with board_over(db) as b:
        flags = flag_card.open_flags(b.tickets.history("ABC-1"))
    return [f for f in flags if f["flag"] == "needs-human"]


def test_start_app_says_why_and_asks_the_person_to_set_the_app_command(board, tmp_path):
    g = prompting(board, browser_app.make(tmp_path / "repo"))
    error, text = call(g, "start_app")
    assert error and "Enter a stage name:" in text and "asking for input" in text and "needs-human" in text
    [f] = open_flag(board)
    card = f["card"]
    assert card["kind"] == "stuck" and card["who_fixes"] == "person" and card["action"] == "set_app"
    assert card["ask"] == "Set the app command and URL for this repo"
    assert "Enter a stage name:" in card["detail"] and "asking a question" in card["summary"]


def test_a_browser_check_whose_app_will_not_start_asks_the_same_thing(board, tmp_path):
    g = prompting(board, browser_app.make(tmp_path / "repo"))
    error, text = call(g, "browser_check", {"targets": ["/"]})
    assert "Enter a stage name:" in text
    assert [f["card"]["action"] for f in open_flag(board)] == ["set_app"]


def test_asking_again_does_not_stack_a_second_flag(board, tmp_path):
    g = prompting(board, browser_app.make(tmp_path / "repo"))
    call(g, "start_app")
    call(g, "start_app")
    assert len(open_flag(board)) == 1


def test_an_app_that_listens_on_another_port_asks_the_person_for_the_quoted_command_not_for_a_new_app_command(board, tmp_path, monkeypatch):
    """Issue 111: the app is up, on a port it picked itself. The flag says so and what to change, with the line quoted."""
    from pokepod.adapters.env import app_start

    def wait_for(proc, url, **kw):
        raise app_start.says_ignored(url, {"kind": "other_port", "port": 4321, "host": "[::1]"}, kw["command"], "astro ready")
    monkeypatch.setattr(app_start, "wait_for", wait_for)
    g = prompting(board, browser_app.make(tmp_path / "repo"))
    error, text = call(g, "start_app")
    assert error and "ignored the port it was given" in text and "needs-human" in text
    [f] = open_flag(board)
    card = f["card"]
    assert card["who_fixes"] == "person" and "ignored its port" in card["summary"]
    assert "quoted command" in card["ask"] and "4321" in card["summary"]
