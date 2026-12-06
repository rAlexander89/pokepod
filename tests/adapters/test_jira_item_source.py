"""The Jira sync through the core: the plugin's item source is wired from the registry with the Claude Code runner and
the board's own tables, and its answer is applied to the board. Without the plugin, the sync refuses."""

import json

import pytest

from tests.builders import make_container, ticket_row
from pokepod import plugin_api as api
from pokepod.application.plugins.loader import load
from pokepod.domain.board.errors import BoardError
from pokepod_jira import JiraItemSource
from pokepod_jira import Plugin as JiraPlugin
from pokepod_jira.connector import CONNECTOR_MESSAGE
from pokepod_jira.prompts import READ_TOOLS

JIRA = "rAlexander89/jira"
CLAUDE_CODE = "rAlexander89/claude-code"

PAYLOAD = {
    "kind": "active",
    "projects": [{"key": "PROJ", "name": "Project", "statuses": [
        {"name": "To Do", "category": "new", "source": "observed"}]}],
    "sprints": [],
    "tickets": [{"key": "PROJ-1", "project_key": "PROJ", "jira_id": "10001", "summary": "Widget",
                 "status": "To Do", "status_category": "new", "labels": [], "sprint_id": None, "updated": 1700000100}],
    "comments": [],
}


class FakeRunner:
    """Stands in for the Claude Code agent runner: it records each request and returns a canned answer."""

    def __init__(self, output="", status="completed"):
        self.output, self.status, self.requests = output, status, []

    def run(self, request):
        self.requests.append(request)
        return api.AgentRunResult(status=self.status, output=self.output, exit_code=0 if self.status == "completed" else 1)


class FakeClaudeCodePlugin:
    """Provides the AgentRunner port under the name the core asks for, as the claude-code plugin does."""

    manifest = api.Manifest(
        name=CLAUDE_CODE, version="0.1.0", api=">=0.1,<0.2",
        source="https://github.com/rAlexander89/pokepod-plugin-claude-code", provides=("AgentRunner",), settings_version=1)

    def __init__(self, runner):
        self.runner = runner
        self.kwargs = None

    def register(self, host):
        def factory(**kwargs):
            self.kwargs = kwargs
            return self.runner
        host.provide("AgentRunner", "claude-code", factory)


def with_jira(runner):
    fake = FakeClaudeCodePlugin(runner)
    return load([(JIRA, JiraPlugin()), (CLAUDE_CODE, fake)], enabled=[JIRA, CLAUDE_CODE]), fake


def test_the_sync_reads_through_the_runner_and_applies_the_answer_to_the_board(tmp_path):
    runner = FakeRunner(json.dumps(PAYLOAD))
    plugins, fake = with_jira(runner)
    container = make_container(tmp_path, plugins=plugins)
    settings = container.settings()
    with container.session() as s:
        assert isinstance(s.jira_items(settings), JiraItemSource)
        s.jira(settings).sync()
        row = ticket_row(s.conn, "PROJ-1")
    assert row is not None and row["summary"] == "Widget"
    assert set(fake.kwargs) == {"gateway_command", "claude_bin"}
    [request] = runner.requests
    assert request.external_tools == tuple(READ_TOOLS)
    assert request.tools == ()


def test_without_the_jira_plugin_the_sync_refuses_with_the_reason(tmp_path):
    container = make_container(tmp_path, plugins=load([], enabled=[]))
    settings = container.settings()
    with container.session() as s:
        with pytest.raises(BoardError, match="rAlexander89/jira plugin"):
            s.jira(settings).sync()


def test_the_jira_plugin_without_the_claude_code_runner_refuses_with_the_reason(tmp_path):
    plugins = load([(JIRA, JiraPlugin())], enabled=[JIRA])
    container = make_container(tmp_path, plugins=plugins)
    settings = container.settings()
    with container.session() as s:
        with pytest.raises(BoardError, match="claude-code"):
            s.jira(settings).sync()


def test_a_missing_connector_stops_the_sync_with_the_connector_message(tmp_path):
    runner = FakeRunner("The Atlassian tools are not connected in this session.")
    plugins, _ = with_jira(runner)
    container = make_container(tmp_path, plugins=plugins)
    settings = container.settings()
    with container.session() as s:
        with pytest.raises(BoardError) as info:
            s.jira(settings).sync()
        assert ticket_row(s.conn, "PROJ-1") is None  # nothing reached the board
    assert str(info.value) == CONNECTOR_MESSAGE
