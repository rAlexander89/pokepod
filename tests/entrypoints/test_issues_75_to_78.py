"""Dispatch from where you read it (75, 76), re-run QA with your instruction (77), points and priority (78)."""
import re

import pytest
from fastapi.testclient import TestClient

from pokepod.application.execution.gateway import RunTools
from pokepod.bootstrap import Overrides
from pokepod.domain.delivery import rerun
from pokepod.domain.delivery.review import DRAFT, draft_note
from pokepod.domain.execution.agent_run import RunResult
from pokepod.domain.execution import command_policy
from pokepod.entrypoints.web import activity, headsup
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.rendering import templates
from pokepod.entrypoints.web.text import markdown_blocks
from pokepod.entrypoints.web.viewmodels.rerun import start
from tests.builders import git, make_container, make_repo, payload, set_stage, sync, ticket

# the eight lines of the report in issue 76
EITQ = [("QA", ".NET build: NOT verified"), ("QA", "Not checked: the .NET build (CI must confirm)"),
        ("PR review", "I didn't run the build or tests"), ("PR review", "The dev agent didn't run them either, so tests are unverified"),
        ("Dev", "comms System.Text.Json 6.0.0 transitive version: NOT verified"),
        ("QA", "run_tests failed with `No rule to make target test`, and the build was not run"),
        ("PR agent", "Build not run: CI has to confirm"), ("Performance review", "The dependency graph was not checked")]


class Agents:
    def __init__(self):
        self.requests = []

    def run(self, request):
        self.requests.append(request)
        request.run_dir.mkdir(parents=True, exist_ok=True)
        return RunResult(0, False, request.run_dir / "output.jsonl", None, None)


@pytest.fixture(autouse=True)
def nothing_running(monkeypatch):
    monkeypatch.setitem(activity._state, "running", None)


def build(tmp_path, stage="ready_to_dispatch", **config):
    repo = make_repo(tmp_path / "repo")
    git(["remote", "add", "origin", str(tmp_path / "origin.git")], repo)
    git(["checkout", "-q", "-b", "pp-ABC-1"], repo)
    (repo / "app.txt").write_text("v2\n")
    git(["commit", "-qam", "ABC-1: change"], repo)
    head = git(["rev-parse", "HEAD"], repo)
    git(["checkout", "-q", "main"], repo)
    agents = Agents()
    container = make_container(tmp_path, repo=repo, overrides=Overrides(agent_runner=agents), usage_prediction=False, **config)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1", summary="Add search", priority="High", points=5),
                                      ticket("ABC-2", priority="Highest", points=None), ticket("ABC-3", points=3)]))
        set_stage(s.conn, "ABC-1", stage)
        set_stage(s.conn, "ABC-3", "done")
        s.tickets.record_note("ABC-1", "pr_agent", DRAFT, draft_note(head, "ABC-1: Add search", "## What\n- adds **search**"))
        s.tickets.record_note("ABC-1", "harness", "ppdev", f"ok:{head}")
        s.tickets.record_note("ABC-1", "qa", "approve", "0" * 40)  # an older commit
        s.tickets.add_comment("ABC-1", "qa", ".NET build: NOT verified.")
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins),
                        base_url="http://127.0.0.1")
    return container, client, agents, head


def test_the_ticket_page_reads_header_checks_unverified_text_then_decision(tmp_path):
    _, client, _, _ = build(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    order = [page.index(f'class="{name}"') for name in ("dp-header", "dp-checks", "dp-unverified", "dp-text", "dp-decision")]
    assert order == sorted(order)
    section = page.split('id="dispatch-preview"')[1].split('class="thero"')[0]
    assert "QA: stale" in section and "<strong>search</strong>" in section and "The build:" in section
    assert section.count('action="/agents/publish/ABC-1"') == 2


def test_dispatch_is_on_the_proposed_pr_and_diff_pages_and_only_when_ready(tmp_path):
    container, client, _, _ = build(tmp_path)
    for path in ("proposed-pr", "diff"):
        page = client.get(f"/sprints/ticket/ABC-1/{path}").text
        assert 'action="/agents/publish/ABC-1"' in page and "data-confirm=" in page and "Pocket Pod does not merge it" in page
    with container.session() as s:
        set_stage(s.conn, "ABC-1", "in_dev")
    for path in ("proposed-pr", "diff"):
        assert "/agents/publish/ABC-1" not in client.get(f"/sprints/ticket/ABC-1/{path}").text


def test_while_something_runs_the_button_is_off_and_says_why(tmp_path, monkeypatch):
    _, client, _, _ = build(tmp_path)
    monkeypatch.setitem(activity._state, "running", "ABC-9 dev")
    page = client.get("/sprints/ticket/ABC-1/proposed-pr").text
    assert re.search(r"<button class=\"primary\" disabled[^>]*>Dispatch PR</button>", page)
    assert "busy with another run" in page and "ABC-9" not in page.split('id="dispatch-preview"')[1].split("</footer")[0][:4000]


def test_the_report_s_eight_lines_are_three_groups_at_most():
    grouped = headsup.groups(EITQ)
    assert len(grouped) <= 3
    assert sum(1 + len(g["more"]) for g in grouped) <= len(EITQ)


def test_markdown_is_rendered_and_nothing_in_it_becomes_markup():
    text = "# Title\n- `a` <script>alert(1)</script>\n[x](javascript:alert(1)) [y](https://a.example)"
    assert [b["kind"] for b in markdown_blocks(text)] == ["heading", "list", "paragraph"]
    out = templates.env.from_string('{% from "_markdown.html" import markdown %}{{ markdown(t) }}').render(t=text)
    assert "<h4>Title</h4>" in out and "<code>a</code>" in out and "<script>" not in out
    assert 'href="javascript' not in out and 'href="https://a.example"' in out


def test_a_re_run_tells_qa_and_allows_the_command_for_that_run_only(tmp_path):
    container, client, agents, _ = build(tmp_path)
    assert "What should QA try?" in client.get("/sprints/ticket/ABC-1").text
    # started from the container that holds the fake agent; the route below makes the same call
    assert start(container, "ABC-1", "Build comms", "dotnet build x.csproj") == "Started the QA agent again."
    for _ in range(200):
        if agents.requests:
            break
        __import__("time").sleep(0.02)
    assert agents.requests, activity.snapshot()["log"][-6:]
    first = agents.requests[0]
    assert str(first.role) == "qa" and first.prompt.startswith("THE PERSON ASKED FOR THIS RE-RUN")
    assert "Build comms" in first.prompt and "dotnet build x.csproj" in first.gateway_env["POKEPOD_COMMANDS"]
    with container.session() as s:
        s.passes(container.settings()).run_agent("qa", "ABC-1")
        assert str(s.tickets.get("ABC-1").stage) == "ready_to_dispatch"  # nothing else was queued or moved
    assert "POKEPOD_COMMANDS" not in agents.requests[1].gateway_env


def test_what_is_never_allowed_stays_refused_and_unconfirmed_does_nothing(tmp_path):
    _, client, agents, _ = build(tmp_path)
    r = client.post("/sprints/ticket/ABC-1/rerun/qa", data={"commands": "git push origin main", "confirm": "yes"},
                    follow_redirects=False)
    assert "may%20not%20run" in r.headers["location"]
    client.post("/sprints/ticket/ABC-1/rerun/qa", data={"commands": "ls"}, follow_redirects=False)
    assert agents.requests == []


def test_a_run_that_dies_before_taking_the_command_does_not_leave_it_behind(tmp_path):
    container, client, _, _ = build(tmp_path)
    client.post("/sprints/ticket/ABC-1/rerun/qa", data={"commands": "dotnet build", "confirm": "yes"}, follow_redirects=False)
    for _ in range(200):  # the web app's own container has no agent plugin, so the run fails at once
        if not activity.snapshot()["jobs"]:
            break
        __import__("time").sleep(0.02)
    with container.session() as s:
        assert rerun.pending(s.tickets.history("ABC-1"), "qa") is None


def test_a_passing_re_run_replaces_the_gap_and_a_failing_one_sends_it_back(tmp_path):
    container, client, _, head = build(tmp_path)
    with container.session() as s:
        s.conn.execute("update ticket_comment set created_at = created_at - 100")
        s.conn.commit()
        s.tickets.record_note("ABC-1", "user", rerun.REQUEST, rerun.encode("qa", "build it", ["dotnet build"]))
        s.tickets.record_note("ABC-1", "qa", "command", "exit 0 in 3.0s | dotnet build")
    page = client.get("/sprints/ticket/ABC-1").text.split('id="dispatch-preview"')[1].split('class="thero"')[0]
    assert "Checked by your re-run" in page and "The build:" not in page
    with container.session() as s:
        RunTools(role="qa", key="ABC-1", commands=s.tickets, queries=s.queries, toolbox=None, app=None).request_changes("build failed")
        assert str(s.tickets.get("ABC-1").stage) == "in_dev"
    assert "What should QA try?" not in client.get("/sprints/ticket/ABC-1").text


def test_points_and_priority_on_the_sprint_ticket_board_and_backlog(tmp_path):
    _, client, _, _ = build(tmp_path)
    sprint = client.get("/board/sprints/101").text
    assert "<b>3 of 8 points</b> merged by the org" in sprint and "1 ticket not pointed" in sprint
    assert 'data-points="5.0"' in sprint and "▲▲ Highest" in sprint and 'data-priority="5"' in sprint
    head = client.get("/sprints/ticket/ABC-1").text.split('class="thero"')[1].split("</section>")[0]
    assert "▲ High" in head and "5 pts" in head
    assert "5 pts" in client.get("/agents").text


def test_the_backlog_shows_both(tmp_path):
    container, client, _, _ = build(tmp_path)
    with container.session() as s:
        s.conn.execute("update ticket set sprint_id = null where key = 'ABC-1'")
        s.conn.commit()
    row = client.get("/board/backlog").text.split('data-key="ABC-1"')[1].split("</tr>")[0]
    assert "▲ High" in row and ">5</td>" in row


def test_a_site_with_no_points_field_says_so_instead_of_dashes(tmp_path):
    container, client, _, _ = build(tmp_path)
    with container.session() as s:
        sync(s.conn, {**payload(tickets=[ticket("ABC-1", points=None)]), "points_field": ""})
    page = client.get("/board/sprints/101").text
    assert "No story points field found" in page and 'data-sort="points"' not in page
