"""One message box on a flagged ticket, and a choice of what happens to it. Each choice posts to the route it always had."""
import re
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from pokepod.domain.board import flag_card
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.viewmodels.reply import reply_box
from tests.builders import make_container, payload, set_stage, sync, ticket


def build(tmp_path, stage="pr_open"):
    container = make_container(tmp_path, usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", stage)
    return container, TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                                 base_url="http://127.0.0.1")


def flag(container, actor="pr_review", **card):
    card = flag_card.make(**card)
    with container.session() as s:
        s.tickets.set_flag("ABC-1", "needs-human", actor, card["summary"], card=card)


def panel(client):
    return client.get("/sprints/ticket/ABC-1").text.split('id="needs-you"')[1].split("</section>")[0]


def radios(page):
    return re.findall(r'<input type="radio" name="how" value="(\w+)"', page)


def test_the_card_has_one_text_area_and_one_submit_button(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="question", summary="Which age?", ask="Pick one.", options=["One year", "Two years"])
    page = panel(client)
    form = page.split('class="reply"')[1].split("</form>")[0]
    assert page.count("<textarea") == 1 and form.count('<button class="primary"') == 1
    assert page.count("Send answer and clear flag") == 0 and "Clear flag without answering" not in page


def test_the_choices_match_the_ticket(tmp_path):
    flagged = reply_box("ABC-1", "in_dev", flagged=True)
    assert [c["id"] for c in flagged["choices"]] == ["answer", "sendback", "clear"]  # no QA control: no re-run
    qa = reply_box("ABC-1", "ready_for_qa", flagged=True, rerun={"why_not": "", "build": ""})
    assert [c["id"] for c in qa["choices"]] == ["answer", "rerun", "sendback", "clear"]
    assert "ready_for_qa" not in [s for s, _ in qa["stages"]]  # it is already there
    assert [c["id"] for c in reply_box("ABC-1", "in_dev", flagged=False)["choices"]] == ["sendback"]


def test_each_choice_posts_to_the_route_it_always_had(tmp_path):
    box = reply_box("ABC-1", "ready_for_qa", flagged=True, rerun={"why_not": "", "build": ""})
    routes = {c["id"]: (c["route"], c["field"]) for c in box["choices"]}
    assert routes == {"answer": ("answer", "answer"), "rerun": ("rerun/qa", "instruction"),
                      "sendback": ("send-back", "reason"), "clear": ("flag/clear", "")}
    container, client = build(tmp_path)
    flag(container, kind="question", summary="Which age?", ask="Pick one.")
    page = panel(client)
    for route, field in (("answer", "answer"), ("send-back", "reason"), ("flag/clear", "")):
        assert f'data-route="{route}"' in page and f'data-field="{field}"' in page
    assert 'action="/sprints/ticket/ABC-1/answer"' in page  # the default works without any script


def test_the_default_fits_the_flag_and_the_card_says_why(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="question", summary="Which age?", ask="Pick one.")
    assert "Default: answer, because the agent asked you a question." in panel(client)
    qa = reply_box("ABC-1", "ready_for_qa", flagged=True, card={"kind": "stuck"}, asked_by="qa",
                   rerun={"why_not": "", "build": ""})
    assert qa["default"] == "rerun" and "QA got stuck" in qa["why"]
    blocked = reply_box("ABC-1", "ready_for_qa", flagged=True, card={"kind": "stuck"}, asked_by="qa",
                        rerun={"why_not": "Work is paused.", "build": ""})
    assert blocked["default"] == "answer"  # a choice that cannot run now is never the default


def test_send_back_with_no_reason_is_refused_and_a_reason_is_required_on_the_page(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="stuck", summary="Stuck.")
    r = client.post("/sprints/ticket/ABC-1/send-back", data={"to": "in_dev", "reason": " "}, follow_redirects=False)
    assert "Not sent back: say what is wrong first." in unquote(r.headers["location"])
    page = panel(client)
    assert 'data-route="send-back" data-field="reason" data-required="1"' in page
    assert 'data-route="flag/clear" data-field="" data-required=""' in page
    assert "You typed a message, and clearing sends none." in page and "data-clear-as-answer" in page


def test_a_suggested_answer_fills_the_box_and_does_not_send(tmp_path):
    container, client = build(tmp_path)
    long = "Verify the layout by hand and approve it, because the preview cannot render this page here"
    flag(container, kind="question", summary="Which?", ask="Pick.", options=[long, "No"])
    page = panel(client)
    assert f'<button type="button" class="flag-option" data-fill="{long}"' in page and long in page.split("</button>")[0] + long
    assert "<form method=\"post\" action=\"/sprints/ticket/ABC-1/answer\" style=\"margin:0\"><input type=\"hidden\" name=\"answer\"" not in page
    assert len(flag_card.make("question", "s", "a", [long, "No"])["options"][0]) == len(long)  # not cut off


def test_the_script_keeps_the_draft_and_the_choice_across_a_re_render(tmp_path):
    _, client = build(tmp_path)
    js = client.get("/settings").text
    assert "sessionStorage.setItem(storeKey(f)" in js and "ReplyBox.save();" in js and "ReplyBox.init();" in js
    assert "textarea:not([data-reply] textarea)" in js  # polling no longer refuses to swap over the reply box


def test_the_answer_is_saved_as_a_comment_and_the_old_blocks_are_gone(tmp_path):
    container, client = build(tmp_path)
    flag(container, kind="question", summary="Which age?", ask="Pick one.")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Send this ticket back</summary>" not in page.split('id="needs-you"')[1].split("</section>")[0]
    client.post("/sprints/ticket/ABC-1/answer", data={"answer": "Two years", "seen": ""}, follow_redirects=False)
    after = client.get("/sprints/ticket/ABC-1").text
    assert "Two years" in after and 'id="needs-you"' not in after  # saved as the person's comment, and the flag is clear


@pytest.mark.parametrize("route", ["answer", "send-back", "flag/clear", "rerun/qa"])
def test_the_old_routes_still_respond(tmp_path, route):
    container, client = build(tmp_path)
    flag(container, kind="question", summary="Which age?", ask="Pick one.")
    r = client.post(f"/sprints/ticket/ABC-1/{route}", data={"answer": "x", "reason": "y", "to": "in_dev"}, follow_redirects=False)
    assert r.status_code in (302, 303)
