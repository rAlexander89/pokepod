"""Every kind of alert can be opened from the Notifications table and from the corner, and lands on its page (issue 72)."""
import re

import pytest
from fastapi.testclient import TestClient

from pokepod.application.execution.gateway import RunTools
from pokepod.application.plugins.loader import load
from pokepod.application.plugins.registry import PluginHost
from pokepod.entrypoints.web.app import create_app
from pokepod_pr_review import IDENTITY, Plugin
from tests.builders import make_container, make_repo, payload, set_stage, sync, ticket


def build(tmp_path):
    report = load([(IDENTITY, Plugin())], enabled=[IDENTITY])
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), plugins=report)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
        set_stage(s.conn, "ABC-1", "in_refinement")
    client = TestClient(create_app(container.config_path, container.db_path, plugins=report), base_url="http://127.0.0.1")
    with container.session() as s:
        s.conn.execute("insert into ralexander89_pr_review__draft (repo,number,url,title,author,head,reason,status,created_at,"
                       "updated_at) values ('acme/api',7,'u','Batch it','ana','h','requested','pending',1,1)")
        s.conn.commit()
    return container, client


def tools(container, call, role="staff", key="ABC-1"):
    notify = lambda message, stage: container.notices().raise_notice("info", "plan review", message, ticket=key, stage=stage)
    with container.session() as s:
        return call(RunTools(role=role, key=key, commands=s.tickets, queries=s.queries, toolbox=None, app=None, notify=notify))


def needs_input(container):
    tools(container, lambda t: t.flag_ticket("needs-human", "question", "Which database should this use?", "Pick one."))


def plan_ready(container):
    tools(container, lambda t: t.record_plan([{"category": "logic", "what": "add search"}]))
    tools(container, lambda t: t.move_ticket("plan_review", "agreed"))


def pokerun_failed(container):
    with container.session() as s:
        s.integration(container.settings())._tell("ABC-1", "PokeRun failed: `npm test` exited 1")


def run_could_not_start(container):
    with container.session() as s:
        s.passes(container.settings())._error("ABC-1", "dev", "Claude Code access is not enabled")


def review_ready(container):
    PluginHost(IDENTITY, container.plugins.registry).notify("info", "A review of acme/api#7 is ready for you.",
                                                            href="/pr-reviews/1", link_text="Open review")


def jira_failed(container):
    container.notices().raise_notice("error", "rAlexander89/jira", "Jira sync: not signed in", action="jira.sync")


KINDS = [(needs_input, "Open ticket", "Which database should this use?"), (plan_ready, "Open ticket", "ABC-1"),
         (pokerun_failed, "Open ticket", "PokeRun failed"), (run_could_not_start, "Open ticket", "Claude Code access"),
         (review_ready, "Open review", "Batch it"), (jira_failed, "Check the connection", "Check all links")]


def links(page: str, words: str) -> list[str]:
    return re.findall(rf'href="(/notices/\d+/open)">{re.escape(words)}</a>', page)


def corner(client) -> str:
    return client.get("/agents").text.split('id="toast-stack"')[1]


@pytest.mark.parametrize("raise_it, words, there", KINDS, ids=[k[0].__name__ for k in KINDS])
def test_the_table_and_the_corner_both_open_it(tmp_path, raise_it, words, there):
    container, client = build(tmp_path)
    raise_it(container)
    table = client.get("/notifications").text.split("<table")[1].split("</table>")[0]
    in_table, in_corner = links(table, words), links(corner(client), words)
    assert in_table and in_corner and in_table[0] == in_corner[0]
    landed = client.get(in_corner[0])
    assert landed.status_code == 200 and there in landed.text
    assert not links(corner(client), words)  # seen: it stops popping up


def test_answering_a_flag_takes_its_alert_away_and_your_own_flag_raises_none(tmp_path):
    container, client = build(tmp_path)
    needs_input(container)
    client.post("/sprints/ticket/ABC-1/answer", data={"answer": "Postgres"})
    assert container.notices().open_notices() == []
    with container.session() as s:
        s.tickets.set_flag("ABC-2", "needs-human", "user", "I want to look")
    assert container.notices().open_notices() == []


@pytest.mark.parametrize("href, key", [("/pr-reviews/999", ""), ("", "ZZZ-9"), ("/pr-reviews/for?repo=no/where&number=1", "")])
def test_a_link_to_something_gone_says_so(tmp_path, href, key):
    container, client = build(tmp_path)
    container.notices().raise_notice("info", "x", "ready", href=href, ticket=key)
    notice = container.notices().open_notices()[0]
    landed = client.get(f"/notices/{notice['id']}/open")
    assert landed.status_code == 404 and "is not here any more" in landed.text


def test_an_alert_with_nowhere_to_go_says_so(tmp_path):
    container, client = build(tmp_path)
    container.notices().raise_notice("info", "something else", "done")
    assert "Nothing to open" in client.get("/notifications").text


def test_an_old_review_alert_is_given_its_link_by_the_upgrade(tmp_path):
    from pokepod.adapters.persistence.sqlite.schema import _step_15
    container, client = build(tmp_path)
    container.notices().raise_notice("info", "rAlexander89/pr-review", "A review of acme/api#7 is ready for you.")
    with container.session() as s:
        _step_15(s.conn)
        s.conn.commit()
    notice = container.notices().open_notices()[0]
    assert notice["link_text"] == "Open review"
    landed = client.get(f"/notices/{notice['id']}/open")
    assert landed.status_code == 200 and "Batch it" in landed.text
