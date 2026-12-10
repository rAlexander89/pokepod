"""Settings shows every poller and takes changes without a restart; Jira is only written to when asked (issue 68)."""
from fastapi.testclient import TestClient

from pokepod.application.plugins.loader import load
from pokepod.entrypoints.web.app import create_app
from pokepod_github import Plugin as GitHubPlugin
from pokepod_pr_review import IDENTITY, Plugin
from tests.builders import make_container, make_repo, payload, sync, ticket


def build(tmp_path):
    plugins = load([("rAlexander89/github", GitHubPlugin()), (IDENTITY, Plugin())], enabled=["rAlexander89/github", IDENTITY])
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), plugins=plugins)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
    app = create_app(container.config_path, container.db_path, plugins=container.plugins)
    return container, TestClient(app, base_url="http://127.0.0.1")


def test_every_poller_is_listed_with_the_plugin_s_own(tmp_path):
    container, client = build(tmp_path)
    page = client.get("/settings").text.split('id="polling"')[1]
    for label in ("Dispatched pull requests", "Other tickets", "Send queued moves to Jira", "Refresh from Jira", "Pull requests to review"):
        assert label in page, label
    assert "needs a Jira API token" in page
    assert "Polling:" in client.get("/runs").text


def test_changes_are_saved_and_count_from_now_and_jira_writing_starts_off(tmp_path):
    container, client = build(tmp_path)
    rows = {r["name"]: r for r in container.scheduler().rows()}
    assert rows["jira-outbox"]["on"] is False and rows["pr-dispatched"]["on"] is True
    assert (rows["pr-dispatched"]["minutes"], rows["pr-others"]["minutes"]) == (2, 5)
    app_page = client.post("/settings/polling", data={"name": "pr-others", "minutes": "11", "on": "yes"})
    assert "Saved" in app_page.text and 'value="11"' in app_page.text
    assert container.config().agents.polling["pr-others"] == {"minutes": 11, "on": True}
    client.post("/settings/polling", data={"name": "rAlexander89/pr-review#watch", "minutes": "9"})
    watch = next(r for r in container.scheduler().rows() if r["name"] == "rAlexander89/pr-review#watch")
    assert (watch["minutes"], watch["on"]) == (9, False)  # saved in the plugin's own settings
    assert "whole number" in client.post("/settings/polling", data={"name": "pr-others", "minutes": "0"}).text
    client.post("/settings/stale-after", data={"hours": "2"})
    assert container.config().agents.stale_after_hours == 2
