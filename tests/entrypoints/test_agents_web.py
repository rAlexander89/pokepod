import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.entrypoints.web.app import create_app
from tests.builders import board_over, make_container, migrated, payload, set_stage, sync, ticket


@pytest.fixture
def client(tmp_path):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    cfg = tmp_path / "workflow.json"
    config = cfgmod.Config()
    config.agents.intake = False  # these pages are about the steps after step 0: see test_intake.py
    cfgmod.save(config, cfg)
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
    r = client.get("/sprints/ticket/ABC-1")
    assert r.status_code == 200
    assert "Ready for dev" in r.text and "Run Dev agent" in r.text and "Waiting for the Dev agent" in r.text


def test_pause_button_pauses_and_resume_restores(client):
    assert "Pause work" in client.get("/agents").text
    r = client.post("/agents/pause", follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/agents").text
    assert "Paused since" in page and "Resume work" in page
    assert "work paused" in client.get("/agents/state").text

    client.post("/agents/resume", follow_redirects=False)
    page = client.get("/agents").text
    assert "Auto-run is off" in page or "Claude Code access is off" in page
    assert "Paused since" not in page and "Pause work" in page


def test_a_paused_pass_starts_nothing(client):
    client.post("/agents/pause", follow_redirects=False)
    client.post("/agents/tick", follow_redirects=False)
    assert "work is paused" in client.get("/agents/state").text


def test_a_paused_ticket_run_starts_nothing(client):
    client.post("/agents/pause", follow_redirects=False)
    r = client.post("/agents/run/ABC-1", follow_redirects=False)
    assert r.status_code == 303
    assert "</a>: Not started: work is paused" in client.get("/agents/state").text  # the key is a link


def test_run_again_says_what_happened_on_the_ticket_page(client):
    client.post("/agents/pause", follow_redirects=False)
    r = client.post("/agents/run/ABC-1", follow_redirects=False)
    assert r.status_code == 303 and "notice=" in r.headers["location"]
    page = client.get(r.headers["location"]).text
    assert "Not started: work is paused" in page


def test_pages_have_no_polling_timers(client):
    ticket = client.get("/sprints/ticket/ABC-1").text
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
    r = client.get("/sprints/ticket/ABC-1/pr-card")
    assert r.status_code == 200 and "No repo linked." in r.text
    assert client.get("/sprints/ticket/NOPE-1/pr-card").status_code == 404


def test_the_pr_card_template_shows_the_pokerun_result_and_the_org_pull_request():
    from pokepod.entrypoints.web.rendering import templates
    ctx = dict(empty="", key="K-1", branch="pp-K-1", head="a" * 40, pr="https://h/p/1", summary="2 files changed",
               approved="qa", last_run="ok", pokerun="passed <b>x</b>", stage="dispatched")
    html = templates.get_template("_pr_card.html").render(**ctx)
    assert "passed &lt;b&gt;x&lt;/b&gt;" in html and 'href="https://h/p/1"' in html and "pp-K-1" in html
    assert "merged" not in html
    done = templates.get_template("_pr_card.html").render(**{**ctx, "stage": "done"})
    assert "merged" in done


def test_the_pipeline_board_has_no_deploy_button(client):
    assert "Deploy to prod" not in client.get("/agents").text


def test_the_sprints_page_only_lists_what_was_read_from_jira(client):
    page = client.get("/board/sprints").text
    assert "Sprints" in page and "Sync from Jira" in page
    for gone in ("Close sprint", "Promote main to prod", "Deploy to prod", "carry"):
        assert gone not in page
    assert client.post("/agents/release", data={}, follow_redirects=False).status_code in (404, 405)
    assert client.get("/board/sprints/trail").status_code == 404


# --- the PR agent's drafted replies: the place where a person is in the loop --------------------------------------------

def _drafted(tmp_path):
    from pokepod.bootstrap import Container
    from pokepod.domain.delivery import review
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    from tests.builders import set_stage
    with board_over(db) as b:
        set_stage(b.conn, "ABC-1", "dispatched")
    with Container(db, tmp_path / "workflow.json").session() as s:
        s.tickets.record_note("ABC-1", "harness", "pr", "https://github.com/acme/app/pull/7")
        s.tickets.record_note("ABC-1", "pr_agent", review.REPLIES, review.with_draft(None, {
            "item": "comment:21", "to": "lee", "about": "lee: what about mobile?", "body": "@lee Covered by the breakpoint test."}))
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), db


def test_the_pr_card_shows_each_drafted_reply_with_post_and_discard(tmp_path):
    c, db = _drafted(tmp_path)
    page = c.get("/sprints/ticket/ABC-1/pr-card").text
    assert "Replies waiting for you" in page and "Nothing is sent until you post" in page
    assert "Answering lee: what about mobile?" in page and "@lee Covered by the breakpoint test." in page
    assert 'value="post"' in page and 'value="discard"' in page and 'data-confirm-label="Post reply"' in page


def test_discarding_a_draft_removes_it_and_posts_nothing(tmp_path):
    c, db = _drafted(tmp_path)
    r = c.post("/sprints/ticket/ABC-1/pr-reply", data={"item": "comment:21", "action": "discard"}, follow_redirects=False)
    assert r.status_code == 303 and "Reply%20discarded" in r.headers["location"]
    assert "Replies waiting for you" not in c.get("/sprints/ticket/ABC-1/pr-card").text


def test_posting_needs_the_confirm_and_a_forge_that_accepts_it(tmp_path):
    c, db = _drafted(tmp_path)
    r = c.post("/sprints/ticket/ABC-1/pr-reply", data={"item": "comment:21", "action": "post", "body": "x"}, follow_redirects=False)
    assert "needs%20the%20confirm" in r.headers["location"]
    assert "Replies waiting for you" in c.get("/sprints/ticket/ABC-1/pr-card").text  # still there: nothing was sent


def test_the_sprint_counts_the_tickets_the_org_merged(tmp_path):
    from pokepod.entrypoints.web.viewmodels.pipeline import PipelineViewModel
    container = make_container(tmp_path)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
        set_stage(s.conn, "ABC-1", "done")
    sprint = PipelineViewModel.load(container).sprint
    assert (sprint["done"], sprint["total"], sprint["percent"]) == (1, 2, 50)
