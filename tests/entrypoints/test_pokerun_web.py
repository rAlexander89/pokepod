"""The PokeRun card, its buttons, and the places that say a plan waits for you."""

import re

import pytest
from fastapi.testclient import TestClient

from tests.application.test_pokerun_approval import approve, arrive, edit, service, world
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.app import create_app


@pytest.fixture
def started(monkeypatch):
    """Background actions are recorded and run at once, never on a thread."""
    seen = []

    def start(label, work):
        seen.append(label)
        work()
        return True

    monkeypatch.setattr(activity, "start", start)
    return seen


def web(tmp_path, **kw):
    w = world(tmp_path, **kw)
    arrive(w)
    c = w.container
    return TestClient(create_app(config_path=c.config_path, db_path=c.db_path, webhook_token="t", plugins=c.plugins)), w


def card(client):
    page = client.get("/sprints/ticket/ABC-1").text
    return page, page[page.find('id="pokerun"'):].split("</section>")[0]


def test_the_card_shows_the_plan_and_the_three_actions_while_it_waits(tmp_path):
    client, w = web(tmp_path)
    page, shown = card(client)
    for words in ("Approve the PokeRun plan", "A test run in the Pokepod sandbox", "<code>true</code>", "Passes when",
                  "No app is started", "Approve and run", "Edit plan", "Send back to QA"):
        assert words in shown, words
    assert "Waiting for you: approve the PokeRun plan." in page and "pp-dev" not in page


def test_with_approval_off_the_plan_is_shown_with_no_buttons(tmp_path):
    client, w = web(tmp_path, approval=False)
    page, shown = card(client)
    assert "<code>true</code>" in shown and "Runs without asking" in shown
    assert "Approve and run" not in shown and "Edit plan" not in shown and "pp-dev" not in page


def test_edit_then_approve_runs_the_edited_plan_and_shows_each_result_beside_it(tmp_path, started):
    client, w = web(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/pokerun/edit", data={"commands": "true\ntest -f ABC-1.txt", "timeout": "60"})
    assert "PokeRun plan saved" in r.text and "edited by you" in r.text and started == []
    seen = re.search(r'name="seen" value="(\w+)"', r.text)[1]
    r = client.post("/sprints/ticket/ABC-1/pokerun/approve", data={"seen": seen, "confirm": "yes"})
    assert started == ["PokeRun for ABC-1"] and w.stage() == "ready_to_dispatch"
    _, shown = card(client)
    assert "last run passed" in shown and shown.count('"chip-txt">passed ·') == 2 and "test -f ABC-1.txt" in shown


def test_approving_without_the_confirm_runs_nothing(tmp_path, started):
    client, w = web(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/pokerun/approve", data={"seen": "x"})
    assert "explicit confirm" in r.text and started == [] and w.stage() == "qa_approved"
    r = client.post("/agents/pokerun/ABC-1")
    assert "approve the PokeRun plan first" in r.text and started == []


def test_a_stale_approval_says_what_changed(tmp_path):
    client, w = web(tmp_path)
    approve(w)
    assert "approved" in card(client)[1]
    edit(w, "true\ntest -f ABC-1.txt")
    page, shown = card(client)
    assert "approval out of date" in shown and "Command added: test -f ABC-1.txt" in shown
    assert "changed since you approved it" in page


def test_send_back_from_the_card(tmp_path):
    client, w = web(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/pokerun/send-back", data={"reason": "try the empty list"})
    assert "Sent back to QA" in r.text and w.stage() == "ready_for_qa" and 'id="pokerun"' not in r.text


def test_a_failure_names_the_command(tmp_path, started):
    client, w = web(tmp_path, test_cmd="echo boom && false")
    approve(w)
    client.post("/agents/pokerun/ABC-1")
    _, shown = card(client)
    assert "last run failed" in shown and "failed, exit 1" in shown and "boom" in shown


def test_the_board_says_the_plan_waits_for_you(tmp_path):
    client, w = web(tmp_path)
    page = client.get("/agents").text
    assert "Waiting for you: approve the PokeRun" in page and "/sprints/ticket/ABC-1#pokerun" in page


def test_settings_has_the_switch_and_shows_the_locked_step_only_when_on(tmp_path):
    client, w = web(tmp_path, approval=False)
    page = client.get("/settings").text
    assert "Approve each PokeRun plan before it runs" in page and "PokeRun plan approval" not in page
    client.post("/settings/pokerun", data={"approval": "yes"})
    assert w.container.settings().pokerun_approval and "PokeRun plan approval" in client.get("/settings").text
    client.post("/settings/pokerun", data={})
    assert w.container.settings().pokerun_approval is False
