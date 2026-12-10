from tests.builders import board_over, set_stage
from tests.entrypoints.test_ticket_status import build


def test_a_ticket_waiting_to_be_dispatched_has_the_button_on_its_own_page(tmp_path):
    client, db, cfg = build(tmp_path)
    assert "/agents/publish/ABC-1" not in client.get("/sprints/ticket/ABC-1").text
    with board_over(db) as b:
        set_stage(b.conn, "ABC-1", "ready_to_dispatch")
    page = client.get("/sprints/ticket/ABC-1").text
    assert 'action="/agents/publish/ABC-1"' in page and "Dispatch PR</button>" in page
    r = client.post("/agents/publish/ABC-1", data={"back": "ticket"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sprints/ticket/ABC-1")
