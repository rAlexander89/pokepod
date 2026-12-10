"""A flagged ticket: one panel at the top says what happened and takes the answer, and links lead to it (issue 60)."""
from fastapi.testclient import TestClient

from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.text import headline, strip_ansi
from tests.builders import make_container, make_repo, payload, set_stage, sync, ticket

LOG = "\x1b[31m×\x1b[0m every package failed: node_modules is missing\n" * 12
REASON = "PokeRun failed: `pnpm test` exited 1 with ABC-1 on top of main alone: " + LOG


def flagged(tmp_path):
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"))
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
        set_stage(s.conn, "ABC-1", "qa_approved")
        s.tickets.set_flag("ABC-1", "needs-human", "harness", REASON)
    app = create_app(container.config_path, container.db_path, plugins=container.plugins)
    return container, TestClient(app, base_url="http://127.0.0.1")


def test_the_headline_is_what_failed_without_the_log_or_terminal_codes():
    assert headline(REASON) == "PokeRun failed: `pnpm test` exited 1 with ABC-1 on top of main alone."
    assert headline("Which database should this use?\nMore detail.") == "Which database should this use?"
    assert strip_ansi("\x1b[31m×\x1b[0m done") == "× done"


def test_the_answer_box_comes_first_and_the_failure_is_said_once(tmp_path):
    _, client = flagged(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    body = page.split("<h2", 1)[0]  # everything above the columns that keep the history
    assert body.index('id="needs-you"') < body.index("What happens to it")
    assert 'id="live-output"' not in body or body.index('id="needs-you"') < body.index('id="live-output"')
    assert "\x1b" not in page and "[31m" not in page
    live = page.split('id="ticket-live"')[1].split('id="needs-wrap"')[0]
    assert "pnpm test" not in live and 'href="#needs-you"' in live and "<button" not in live
    assert page.count("Clear the flag, no message") == 1 and "Show full output" in page and "Re-run PokeRun" in page
    assert ">Send this ticket back</summary>" not in page  # the flag's own box sends it back


def test_links_to_a_flagged_ticket_land_on_the_panel(tmp_path):
    _, client = flagged(tmp_path)
    board = client.get("/agents").text
    assert 'class="tile" href="/sprints/ticket/ABC-1#needs-you"' in board
    assert 'class="need" href="/sprints/ticket/ABC-1#needs-you"' in board
    assert "location.href='/sprints/ticket/ABC-1#needs-you'" in board
    assert "\x1b" not in board


def test_an_unflagged_ticket_keeps_its_page(tmp_path):
    _, client = flagged(tmp_path)
    page = client.get("/sprints/ticket/ABC-2").text
    assert 'id="needs-you"' not in page and "Send this ticket back" in page


def test_rerunning_the_pokerun_clears_the_flag_first(tmp_path):
    container, client = flagged(tmp_path)
    container_pause = client.post("/agents/pause", follow_redirects=False)
    r = client.post("/sprints/ticket/ABC-1/flag/rerun-pokerun", follow_redirects=False)
    assert container_pause.status_code == 303 and r.status_code == 303
    assert "work%20is%20paused" in r.headers["location"]  # nothing starts while paused
    with container.session() as s:
        assert not s.tickets.get("ABC-1").flags


def test_a_run_that_failed_or_could_not_start_is_on_its_ticket(tmp_path):
    from pokepod.domain.execution.run_history import AgentRunRecord
    container, client = flagged(tmp_path)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "stderr.log").write_text("\x1b[31mclaude: not signed in\x1b[0m\n")
    with container.session() as s:
        s.agent_runs.record(AgentRunRecord("ABC-2", "in_dev", "dev", 1000, 1, False, str(run_dir / "output.jsonl")))
    container.notices().raise_notice("error", "qa run", "ABC-2 at ready_for_qa (runs qa; can move to done): no app command",
                                     ticket="ABC-2", stage="ready_for_qa")
    page = client.get("/sprints/ticket/ABC-2").text
    panel = page.split('id="needs-you"')[1].split("</section>")[0]
    assert "A problem on this ticket" in panel and "no app command" in panel and "can move to" not in panel
    # each problem can be reported: the link goes to the preview page with its words, and never carries the ticket key
    links = [l for l in panel.split('href="') if l.startswith("/report?")]
    assert len(links) == 2 and all("ABC-2" not in l.split('"')[0] for l in links)
    assert any("not+signed+in" in l for l in links)
    assert "The Dev agent run failed (exit 1)." in panel and "claude: not signed in" in panel and "\x1b" not in panel
    assert "no app command" not in client.get("/sprints/ticket/ABC-1").text.split("</section>")[1]  # its own ticket only


def test_the_flag_s_own_notice_is_not_said_twice(tmp_path):
    container, client = flagged(tmp_path)
    container.notices().raise_notice("error", "PokeRun", REASON, ticket="ABC-1", stage="qa_approved")
    panel = client.get("/sprints/ticket/ABC-1").text.split('id="needs-you"')[1].split("</section>")[0]
    assert panel.count("`pnpm test` exited 1 with ABC-1 on top of main alone.") == 1


def test_the_page_reads_title_then_what_is_asked_then_the_record(tmp_path):
    container, client = flagged(tmp_path)
    with container.session() as s:
        s.tickets.add_comment("ABC-1", "dev", "older note")
        s.tickets.add_comment("ABC-1", "qa", "newer note")
    page = client.get("/sprints/ticket/ABC-1").text
    assert page.index('class="thero"') < page.index('id="needs-you"') < page.index('class="cols"') < page.index('id="tokens"')
    comments = page.split('id="comments"')[1]
    assert comments.index("newer note") < comments.index("older note")
    inside = page.split('class="cols"')[0] and page.split("<main", 1)[1].split("</main>")[0]
    assert 'id="tokens"' in inside and inside.count("<div") == inside.count("</div>")  # nothing falls out of the page
