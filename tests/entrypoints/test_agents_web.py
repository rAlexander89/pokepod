import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated, board_over, payload, sync, ticket


@pytest.fixture
def client(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    app = create_app(config_path=cfg, db_path=db, webhook_token="t")
    return TestClient(app)


def test_agents_page_renders(client):
    r = client.get("/agents")
    assert r.status_code == 200
    assert "Pipeline" in r.text and "ABC-1" in r.text
    assert "No repo linked" in r.text


def test_run_pass_without_repo_logs_and_redirects(client):
    r = client.post("/agents/tick", follow_redirects=False)
    assert r.status_code == 303
    assert "no repo is linked" in client.get("/agents/state").text


def test_publish_needs_confirm(client):
    r = client.post("/agents/publish/ABC-1", data={}, follow_redirects=False)
    assert r.status_code == 303
    assert "confirm box" in client.get("/agents/state").text


def test_state_partial_renders(client):
    r = client.get("/agents/state")
    assert r.status_code == 200 and "agents-state" in r.text


def test_ticket_timeline_shows_stages_and_next_role(client):
    r = client.get("/board/ticket/ABC-1")
    assert r.status_code == 200
    assert "Ready for dev" in r.text and "Run dev" not in r.text  # runs are automatic


def test_pause_button_pauses_and_resume_restores(client):
    assert "Pause work" in client.get("/agents").text
    r = client.post("/agents/pause", follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/agents").text
    assert "Work is paused" in page and "Resume work" in page
    assert "work paused" in client.get("/agents/state").text

    client.post("/agents/resume", follow_redirects=False)
    page = client.get("/agents").text
    assert "Work is running" in page and "Pause work" in page


def test_a_paused_pass_starts_nothing(client):
    client.post("/agents/pause", follow_redirects=False)
    client.post("/agents/tick", follow_redirects=False)
    assert "work is paused" in client.get("/agents/state").text


def test_a_paused_ticket_run_starts_nothing(client):
    client.post("/agents/pause", follow_redirects=False)
    r = client.post("/agents/run/ABC-1", follow_redirects=False)
    assert r.status_code == 303
    assert "ABC-1: Not started: work is paused" in client.get("/agents/state").text


def test_run_again_says_what_happened_on_the_ticket_page(client):
    client.post("/agents/pause", follow_redirects=False)
    r = client.post("/agents/run/ABC-1", follow_redirects=False)
    assert r.status_code == 303 and "notice=" in r.headers["location"]
    page = client.get(r.headers["location"]).text
    assert "Not started: work is paused" in page


def test_pages_have_no_polling_timers(client):
    ticket = client.get("/board/ticket/ABC-1").text
    assert 'data-key="ABC-1"' in ticket and "every " not in ticket
    board = client.get("/agents").text
    assert "every 4s" not in board and 'id="activity"' in board


def test_the_event_stream_opens_and_sends_the_board(client):
    with client.stream("GET", "/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data:"):
                assert "type" in line
                break

def test_a_card_that_changes_column_is_sent_as_a_move():
    from pokepod.entrypoints.web.viewmodels.pipeline import board_events
    prev = {"ABC-1": ("in_dev", "<article>a</article>")}
    now = {"ABC-1": ("pr_open", "<article>a</article>")}
    events = board_events(prev, {}, now, {})
    assert [e["type"] for e in events] == ["card.move"]
    assert events[0]["from"] == "in_dev" and events[0]["to"] == "pr_open"


def test_board_events_send_only_what_changed():
    from pokepod.entrypoints.web.viewmodels.pipeline import board_events
    prev = {"ABC-1": ("in_dev", "<a>1</a>"), "ABC-2": ("in_dev", "<a>2</a>"), "ABC-3": ("qa", "<a>3</a>")}
    now = {"ABC-1": ("in_dev", "<a>1 changed</a>"), "ABC-2": ("in_dev", "<a>2</a>"), "ABC-4": ("qa", "<a>4</a>")}
    kinds = sorted((e["type"], e["key"]) for e in board_events(prev, {}, now, {}))
    assert kinds == [("card.add", "ABC-4"), ("card.remove", "ABC-3"), ("card.update", "ABC-1")]


def test_a_flagged_ticket_shows_its_flag_and_the_reason_on_the_page(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
        b.tickets.set_flag("ABC-1", "needs-human", "qa", "the acceptance criteria are unclear")
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    page = TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")).get("/agents")
    assert page.status_code == 200
    assert "needs-human" in page.text and "the acceptance criteria are unclear" in page.text


def test_the_pr_card_is_a_template_and_escapes_what_it_shows(client):
    from pokepod.entrypoints.web import app as web_app  # noqa: F401
    r = client.get("/board/ticket/ABC-1/pr-card")
    assert r.status_code == 200 and "No repo linked." in r.text
    assert client.get("/board/ticket/NOPE-1/pr-card").status_code == 404


def test_the_pr_card_template_shows_the_verdict_and_escapes_reasons():
    from types import SimpleNamespace
    from pokepod.entrypoints.web.rendering import templates
    ctx = dict(empty="", key="K-1", branch="agent/K-1", head="a" * 40, pr="https://h/p/1", summary="2 files changed",
               approved="qa", last_run="ok", merged=False,
               verdict=SimpleNamespace(ok=False, reasons=["checks <b>failed</b>"]))
    html = templates.get_template("_pr_card.html").render(**ctx)
    assert "Merge bot: not good to merge" in html and "checks &lt;b&gt;failed&lt;/b&gt;" in html
    assert 'href="https://h/p/1"' in html and "agent/K-1" in html
    good = templates.get_template("_pr_card.html").render(**{**ctx, "verdict": SimpleNamespace(ok=True, reasons=[])})
    assert "good to merge" in good and "not good" not in good
    done = templates.get_template("_pr_card.html").render(**{**ctx, "merged": True})
    assert "Merged to GitHub main" in done


def test_the_pipeline_board_has_no_deploy_button(client):
    assert "Deploy to prod" not in client.get("/agents").text


def test_the_sprints_index_lists_sprints_and_offers_no_deploy_for_one_that_is_open(client):
    page = client.get("/board/sprints").text
    assert "Sprints" in page and "Sprint" in page
    assert "Close sprint" in page and "<button class=\"primary\">Deploy to prod" not in page


def test_the_release_needs_the_confirm_box(client):
    r = client.post("/agents/release", data={}, follow_redirects=False)
    assert r.status_code == 303
    assert "needs the confirm box" in client.get("/agents/state").text


def test_a_confirmed_release_that_is_blocked_is_refused_and_says_why(client):
    client.post("/agents/release", data={"confirm": "yes"}, follow_redirects=False)
    log = client.get("/agents/state").text
    assert "deploy to prod refused" in log


def test_carry_over_needs_the_confirm_box(client):
    client.post("/agents/carry-over", data={}, follow_redirects=False)
    assert "needs the confirm box" in client.get("/agents/state").text


def test_closing_a_sprint_needs_the_confirm_box(client):
    client.post("/agents/sprint/close", data={"sprint_id": "101"}, follow_redirects=False)
    assert "needs the confirm box" in client.get("/agents/state").text


def test_the_sprints_page_has_the_promote_button_and_says_why_it_is_disabled(client):
    page = client.get("/board/sprints").text
    assert "Promote main to prod" in page
    assert "main is promoted when no sprint is active." in page  # the fixture's sprint is active
    assert "disabled" in page.split("Promote main to prod</button>")[0].rsplit("<button", 1)[1]


def test_the_promote_bar_is_served_on_its_own_for_the_page_to_refresh(client):
    r = client.get("/board/sprints/promote")
    assert r.status_code == 200 and 'id="promote-bar"' in r.text and "Promote main to prod" in r.text


def test_the_sprints_page_sends_you_to_settings_to_connect_jira(client):
    page = client.get("/board/sprints").text
    assert "Connect Jira in Settings" in page and 'href="/settings"' in page and 'type="password"' not in page
    assert "connect Jira in Settings so pokepod can close sprints" in page  # the close button says why it is disabled

def test_a_refused_close_shows_up_as_a_failed_step_on_the_sprints_page_with_the_reason(client):
    client.post("/agents/sprint/close", data={"sprint_id": "101"}, follow_redirects=False)  # no confirm box
    page = client.get("/board/sprints").text
    assert 'id="trail"' in page and "Tick the confirm box first." in page and "failed" in page


def test_the_progress_panel_is_served_on_its_own_for_the_page_to_follow(client):
    client.post("/agents/sprint/close", data={"sprint_id": "101", "confirm": "yes"}, follow_redirects=False)
    r = client.get("/board/sprints/trail")
    assert r.status_code == 200 and 'id="trail"' in r.text
    assert "location.reload()" in r.text or "trailRunning" in r.text  # it reloads the page once when it finishes


def test_moving_done_tickets_to_done_in_jira_needs_the_confirm_box_and_a_closed_sprint(client):
    client.post("/agents/sprint/finish", data={"sprint_id": "101"}, follow_redirects=False)
    assert "Tick the confirm box first." in client.get("/board/sprints").text
    client.post("/agents/sprint/finish", data={"sprint_id": "101", "confirm": "yes"}, follow_redirects=False)
    assert "not closed" in client.get("/board/sprints").text
