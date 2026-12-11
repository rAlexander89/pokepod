"""A "Needs you" flag says what is asked and what each button does (issue 82)."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pokepod.domain.board import flag_card
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, payload, set_stage, sync, ticket

ROOT = Path(__file__).resolve().parents[2]


def build(tmp_path, stage="pr_open"):
    container = make_container(tmp_path, usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", stage)
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client


def flag(container, **card):
    card = flag_card.make(**card)
    with container.session() as s:
        s.tickets.set_flag("ABC-1", "needs-human", "pr_review", card["summary"], card=card)


def panel(client):
    return client.get("/sprints/ticket/ABC-1").text.split('id="needs-you"')[1].split("</section>")[0]


def test_no_summary_or_a_question_with_no_ask_is_refused_with_what_to_send():
    with pytest.raises(ValueError, match="give a summary"):
        flag_card.make("stuck", "  ")
    with pytest.raises(ValueError, match="a question needs an ask"):
        flag_card.make("question", "Two readings of the ticket.")
    with pytest.raises(ValueError, match="2 to 4 options"):
        flag_card.make("question", "x", "y", ["only one"])


def test_the_card_reads_label_summary_ask_options_box_help_then_detail(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="question", summary="The ticket does not say how old.", ask="One year or two?",
         options=["One year", "Two years"], detail="Long notes the person can open.")
    page = panel(client)
    marks = ["Decision needed", "The ticket does not say how old.", "What we need from you:", "One year</button>",
             'name="answer" rows', "The agent runs again and reads this.", "Moves it to the stage you pick",
             "may stop here again", "Long notes the person can open."]
    found = [page.index(m) for m in marks]
    assert found == sorted(found)
    alerts = client.get("/notifications").text
    assert "ABC-1 · Decision needed: The ticket does not say how old." in alerts and "Long notes" not in alerts


def test_an_option_is_an_answer(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="question", summary="Which age?", ask="Pick one.", options=["One year", "Two years"])
    client.post("/sprints/ticket/ABC-1/answer", data={"answer": "Two years"}, follow_redirects=False)
    with container.session() as s:
        assert s.tickets.get("ABC-1").flags == []


def test_stuck_says_who_can_fix_it_and_offers_to_report_a_pokepod_problem(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="stuck", summary="The approval could not be recorded.", who_fixes="pokepod")
    page = panel(client)
    assert "Who can fix it:" in page and "Report this as a Pokepod issue" in page
    assert 'href="/report?what=An+agent+got+stuck%3A+The+approval' in page and "ABC-1&" not in page
    assert "Tell the agent something anyway" not in page and page.count("<textarea") == 1  # one message box, whatever the flag


def test_a_merge_outside_pokepod_offers_to_move_the_ticket_to_done(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="external", summary="The pull request was merged outside Pokepod.",
         ask="The pull request is already merged. Move this ticket to Done?", action="move_done")
    page = panel(client)
    assert "Changed outside Pokepod" in page and "Move to Done</button>" in page and "Leave it</button>" in page
    client.post("/sprints/ticket/ABC-1/flag/done", follow_redirects=False)
    with container.session() as s:
        t = s.tickets.get("ABC-1")
        assert str(t.stage) == "done" and t.flags == []


def test_move_to_done_does_nothing_for_any_other_flag(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="stuck", summary="Something broke.")
    client.post("/sprints/ticket/ABC-1/flag/done", follow_redirects=False)
    with container.session() as s:
        assert str(s.tickets.get("ABC-1").stage) == "pr_open" and s.tickets.get("ABC-1").flags


def test_pokepod_s_own_flags_have_a_kind_a_summary_and_an_ask():
    long = flag_card.of("stuck", "PokeRun failed: 2 tests failed\nand here is the output", "Re-run it, or send it back.")
    assert long["summary"] == "PokeRun failed: 2 tests failed" and long["ask"] and "output" in long["detail"]
    source = "".join((ROOT / "src/pokepod/application" / f).read_text() for f in (
        "delivery/publish.py", "delivery/integration.py", "execution/agent.py", "harness/passes.py", "tracker/outbox.py"))
    assert source.count("flag_card.of(") == 7


def test_an_old_free_text_flag_still_shows_with_a_note(tmp_path):
    container, client = build(tmp_path)
    with container.session() as s:
        s.tickets.set_flag("ABC-1", "needs-human", "dev", "Commit rules conflict, so I can't get an approval recorded.")
    page = panel(client)
    assert "<b>Needs you</b>" in page and "This flag has no summary" in page and "Commit rules conflict" in page


def test_every_role_that_can_flag_is_told_the_fields():
    from pokepod_claude_code.runner import PROFILES
    roles = [r for r, spec in PROFILES.items() if "mcp__gateway__flag_ticket" in spec["allowed_tools"]]
    assert roles
    for role in roles:
        for path in (ROOT / "prompts" / f"{role}.md",
                     ROOT / "plugins/rAlexander89/agents/pokepod_agents/seeds" / f"{role}.md"):
            if path.exists():
                text = path.read_text()
                assert all(w in text for w in ("`kind`", "`summary`", "`ask`", "`question`", "`stuck`", "`unsafe`", "`external`")), path
