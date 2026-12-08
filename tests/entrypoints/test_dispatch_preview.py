"""Before dispatching, the person reads the pull request on the ticket and on a page of its own (issue 63)."""
from fastapi.testclient import TestClient

from pokepod.domain.delivery import review
from pokepod.entrypoints.web.app import create_app
from tests.builders import git, make_container, make_repo, payload, set_stage, sync, ticket


def ready(tmp_path):
    repo = make_repo(tmp_path / "repo")
    git(["checkout", "-q", "-b", "pp-ABC-1"], repo)
    (repo / "app.txt").write_text("v2\n")
    git(["commit", "-qam", "ABC-1: change"], repo)
    git(["checkout", "-q", "main"], repo)
    container = make_container(tmp_path, repo=repo)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1", summary="Add search"), ticket("ABC-2")]))
        set_stage(s.conn, "ABC-1", "ready_to_dispatch")
        s.tickets.add_comment("ABC-1", "qa", "Looks right. Build not run: CI has to confirm it.")
        head = git(["rev-parse", "pp-ABC-1"], repo)  # the PR agent has written the text, so Dispatch is offered
        s.tickets.record_note("ABC-1", "pr_agent", review.DRAFT, review.draft_note(head, "ABC-1: Add search", "Passed internal review and QA."))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client


def test_the_ticket_shows_what_dispatch_will_send_above_everything_else(tmp_path):
    _, client = ready(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    preview = page.split('id="dispatch-preview"')[1].split("</section>")[0]
    assert page.index('id="dispatch-preview"') < page.index('class="thero"')
    for text in ("acme/app", "pp-ABC-1", "ABC-1: Add search", "Passed internal review and QA.", "Generated with",
                 "app.txt", "View the diff", "View the proposed PR", "CI has to confirm"):
        assert text in preview, text
    banner = page.split('id="ticket-live"')[1].split('id="dispatch-preview"')[0]
    assert "/sprints/ticket/ABC-1/proposed-pr" in banner and "/sprints/ticket/ABC-1/diff" in banner
    assert "into main, under your name, titled: ABC-1: Add search. Pocket Pod does not merge it." in banner
    assert 'id="dispatch-preview"' not in client.get("/sprints/ticket/ABC-2").text


def test_the_proposed_pr_has_its_own_page_and_the_text_can_be_edited(tmp_path):
    _, client = ready(tmp_path)
    page = client.get("/sprints/ticket/ABC-1/proposed-pr").text
    assert "ABC-1: Add search" in page and "Changes for ABC-1" in page and "v2" in page
    assert "ABC-1: Add search" in client.get("/board/ticket/ABC-1/proposed-pr").text  # the address in the issue
    client.post("/sprints/ticket/ABC-1/proposed-pr/edit", data={"title": "Search for orders", "words": "Adds search."})
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Search for orders" in page and "Adds search." in page
