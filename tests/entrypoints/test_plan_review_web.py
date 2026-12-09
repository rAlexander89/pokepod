"""Plan review on the board, the ticket page and through the gateway a staff run uses."""

import json

import pytest
from fastapi.testclient import TestClient

from tests.builders import board_over, migrated, payload, set_stage, sync, ticket
from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Container
from pokepod.entrypoints import gateway as gateway_server
from pokepod.entrypoints.web.app import create_app

LIMIT = "I could not open the transcript attachment, so it is not checked."


def world(tmp_path, stage="plan_review", plan_approval=True):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
        set_stage(b.conn, "ABC-1", stage)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.agents.plan_approval = plan_approval
    cfgmod.save(c, cfg)
    with Container(db, cfg).session() as s:
        s.tickets.add_comment("ABC-1", "product", "Product: search by title and key.")
        s.tickets.add_comment("ABC-1", "staff", f"Staff: touch search.py only. {LIMIT}")
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), db, cfg


def stage_of(db):
    with board_over(db) as b:
        return b.conn.execute("select stage from ticket where key = 'ABC-1'").fetchone()[0]


def test_the_plan_is_new_config_default_on_and_can_be_switched_off():
    assert cfgmod.Config().agents.plan_approval is True


def test_the_board_has_a_plan_review_column_and_the_card_says_it_waits_for_you(tmp_path):
    client, db, cfg = world(tmp_path)
    page = client.get("/agents").text
    assert "Plan review" in page and "Waiting for you: approve the plan" in page
    assert 'href="/sprints/ticket/ABC-1#plan"' in page and "Review the plan" in page
    assert page.index("In refinement") < page.index("Plan review") < page.index("Ready for dev")


def test_a_plan_review_card_is_counted_as_needing_you_and_is_not_next_for_any_agent(tmp_path):
    client, db, cfg = world(tmp_path)
    page = client.get("/agents").text
    assert "1 ticket needs you" in page and "Next:" not in page.split("Waiting for you: approve the plan")[0].split("ABC-1")[-1]


def test_the_ticket_page_shows_the_plan_what_could_not_be_checked_and_the_three_actions(tmp_path):
    client, db, cfg = world(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Approve the plan" in page and "Product: search by title and key." in page and "touch search.py only" in page
    assert "The plan is incomplete." in page and "could not open the transcript attachment" in page
    assert 'action="/sprints/ticket/ABC-1/plan/approve"' in page and 'action="/sprints/ticket/ABC-1/plan/changes"' in page
    assert 'data-confirm-label="Approve plan"' in page and 'name="note"' in page and "Request changes" in page


def test_no_plan_panel_outside_plan_review(tmp_path):
    client, db, cfg = world(tmp_path, stage="in_dev")
    assert "Approve the plan" not in client.get("/sprints/ticket/ABC-1").text


def test_approving_with_the_confirm_sends_it_to_dev_and_records_who(tmp_path):
    client, db, cfg = world(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/plan/approve", data={"note": "title only", "confirm": "yes"}, follow_redirects=False)
    assert r.status_code == 303 and stage_of(db) == "ready_for_dev"
    page = client.get(r.headers["location"]).text
    assert "Plan approved. Dev starts on the next pass." in page and "approved by user" in page
    with Container(db, cfg).session() as s:
        assert json.loads(s.tickets.last_note("ABC-1", "plan_approved"))["by"] == "user"
        assert any("title only" in c for c in [c["body"] for c in s.queries.ticket_detail("ABC-1")["comments"]])


def test_approving_without_the_confirm_changes_nothing(tmp_path):
    client, db, cfg = world(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/plan/approve", data={"note": ""}, follow_redirects=False)
    assert stage_of(db) == "plan_review" and "explicit%20confirm" in r.headers["location"]


def test_requesting_changes_needs_text_and_returns_it_to_refinement_with_the_text_as_a_comment(tmp_path):
    client, db, cfg = world(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/plan/changes", data={"text": " "}, follow_redirects=False)
    assert stage_of(db) == "plan_review" and "say%20what%20should%20change" in r.headers["location"]
    client.post("/sprints/ticket/ABC-1/plan/changes", data={"text": "cover the mobile layout too"}, follow_redirects=False)
    assert stage_of(db) == "in_refinement"
    with Container(db, cfg).session() as s:
        comments = [c["body"] for c in s.queries.ticket_detail("ABC-1")["comments"]]
    assert "Plan changes requested: cover the mobile layout too" in comments[-1]


def test_no_pass_gives_a_plan_review_ticket_to_any_agent(tmp_path):
    client, db, cfg = world(tmp_path)
    with board_over(db) as b:
        b.conn.execute("update sprint set state = 'active'")
        b.conn.commit()
    container = Container(db, cfg)
    with container.session() as s:
        assert s.passes(container.settings()).plan(dry_run=True) == []


# --- through the gateway a staff run uses ---------------------------------------------------------------------------

def gw(db, cfg, role="staff"):
    import os
    os.environ["POKEPOD_CONFIG"] = str(cfg)
    return gateway_server.Gateway(gateway_server.Scope({"POKEPOD_ROLE": role, "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(db)}))


def call(g, name, args):
    if name == "move_ticket":  # a planner records the plan before handing it on
        g.handle({"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {
            "name": "record_plan", "arguments": {"steps": [{"category": "logic", "what": "add search"}]}}})
    return g.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]


def test_staffs_finish_through_the_gateway_waits_in_plan_review_and_raises_a_notice(tmp_path):
    client, db, cfg = world(tmp_path, stage="in_refinement")
    res = call(gw(db, cfg), "move_ticket", {"stage": "ready_for_dev", "reason": "plan agreed"})
    assert res["isError"] is False and json.loads(res["content"][0]["text"])["moved_to"] == "plan_review"
    assert stage_of(db) == "plan_review"
    notices = Container(db, cfg).notices().open_notices()
    assert [(n["kind"], n["source"], n["ticket"], n["stage"]) for n in notices] == [("info", "plan review", "ABC-1", "plan_review")]
    assert "ready for you to approve" in notices[0]["message"]


def test_with_plan_approval_off_the_gateway_sends_staffs_plan_straight_to_dev(tmp_path):
    client, db, cfg = world(tmp_path, stage="in_refinement", plan_approval=False)
    res = call(gw(db, cfg), "move_ticket", {"stage": "ready_for_dev", "reason": "plan agreed"})
    assert json.loads(res["content"][0]["text"])["moved_to"] == "ready_for_dev" and stage_of(db) == "ready_for_dev"
    assert Container(db, cfg).notices().open_notices() == []


def test_no_agent_can_approve_through_the_gateway(tmp_path):
    client, db, cfg = world(tmp_path)
    for role in ("product", "dev", "triage", "pr_agent"):
        res = call(gw(db, cfg, role), "move_ticket", {"stage": "ready_for_dev", "reason": "approve it myself"})
        assert res["isError"] is True, role
    # staff asking for dev is turned into plan_review, where the ticket already is: nothing moves
    res = call(gw(db, cfg, "staff"), "move_ticket", {"stage": "ready_for_dev", "reason": "approve it myself"})
    assert json.loads(res["content"][0]["text"])["moved_to"] == "plan_review"
    assert stage_of(db) == "plan_review"
