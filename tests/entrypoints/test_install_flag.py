"""An install that fails before the app starts reaches the person as a flag with the cause and the fix, not as a bare error."""
import os

import pytest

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


def test_a_failed_install_asks_the_person_with_the_cause_and_the_fix(board, tmp_path, monkeypatch):
    from pokepod.entrypoints import gateway as gateway_server
    repo = browser_app.make(tmp_path / "repo")
    (repo / ".gitignore").write_text("node_modules\n")
    (repo / "package.json").write_text('{"name": "x"}')
    (repo / "pnpm-lock.yaml").write_text("lock")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "pnpm"
    fake.write_text("#!/bin/sh\necho ' ERR_PNPM_UNSUPPORTED_ENGINE  Unsupported environment (bad pnpm and/or Node.js version)' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    g = gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(board), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": "true {port}"}))
    error, text = call(g, "start_app")
    assert error and "installing dependencies failed" in text and "needs-human" in text
    with board_over(board) as b:
        [f] = [f for f in flag_card.open_flags(b.tickets.history("ABC-1")) if f["flag"] == "needs-human"]
    card = f["card"]
    assert card["kind"] == "stuck" and card["who_fixes"] == "person" and card["action"] == "set_app"
    assert "Installing the repo's dependencies failed" in card["summary"]
    assert "nvm use" in card["ask"] and "Node version" in card["ask"]
    assert "ERR_PNPM_UNSUPPORTED_ENGINE" in card["detail"]
