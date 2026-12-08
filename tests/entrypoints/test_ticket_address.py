"""A ticket opens under Sprints, not the Board."""
from fastapi.testclient import TestClient

from pokepod.entrypoints.web.app import create_app
from tests.builders import make_container, make_repo, payload, sync, ticket


def build(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
    app = create_app(container.config_path, container.db_path, plugins=container.plugins)
    return container, TestClient(app, base_url="http://127.0.0.1")


def nav_on(page: str, label: str) -> bool:
    link = page.split(f"{label}</a>")[0].rsplit("<a ", 1)[1]
    return 'class="on"' in link


def test_a_ticket_opens_under_sprints_with_the_trail_back_to_its_sprint(tmp_path):
    _, client = build(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    assert nav_on(page, "Sprints") and not nav_on(page, "Board")
    assert '<a href="/board/sprints/101">Sprint 101</a>' in page
    assert 'href="/sprints/ticket/ABC-1"' in client.get("/agents").text
    assert "/board/ticket" not in page and "/board/ticket" not in client.get("/agents").text


def test_the_old_address_still_arrives(tmp_path):
    _, client = build(tmp_path)
    r = client.get("/board/ticket/ABC-1?notice=hi", follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (307, "/sprints/ticket/ABC-1?notice=hi")


def test_a_ticket_s_errors_are_in_its_page_and_not_also_in_the_corner(tmp_path):
    container, client = build(tmp_path)
    container.notices().raise_notice("error", "dev run", "could not start the app", ticket="ABC-1", stage="in_dev")
    own = client.get("/sprints/ticket/ABC-1").text
    assert "could not start the app" in own.split('id="needs-you"')[1] and 'class="toast error"' not in own
    assert 'class="toast error"' in client.get("/sprints/ticket/ABC-2").text
    assert 'class="toast error"' in client.get("/agents").text
