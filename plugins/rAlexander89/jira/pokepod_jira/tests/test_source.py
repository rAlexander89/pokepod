"""The ItemSource methods, with a fake agent runner and fake board tables. The sync is one agent run; its answer is
applied through the board's sync, and writes go through the board's own calls."""

import json
from types import SimpleNamespace

import pytest

from pokepod import plugin_api as api
from pokepod_jira import Plugin
from pokepod_jira.connector import CONNECTOR_MESSAGE
from pokepod_jira.prompts import READ_TOOLS
from pokepod_jira.source import AGENT, JiraItemSource
from pokepod_jira.tests.test_answer import GOOD


class FakeRunner:
    def __init__(self, output="", status="completed", exit_code=0):
        self.output, self.status, self.exit_code = output, status, exit_code
        self.requests = []

    def run(self, request):
        self.requests.append(request)
        return api.AgentRunResult(status=self.status, output=self.output, exit_code=self.exit_code)


class FakeSync:
    def __init__(self, fail=False):
        self.applied, self.carried, self.fail = [], [], fail

    def carry_workflow_statuses(self, data):
        self.carried.append(data)
        return data

    def apply(self, data, clock):
        if self.fail:
            raise RuntimeError("board is locked")
        self.applied.append(data)
        return None


class FakeTickets:
    def __init__(self, rows=()):
        self.rows = {r.key: r for r in rows}
        self.comments, self.links = [], []

    def get(self, key):
        return self.rows.get(key)

    def add_comment(self, key, origin, author, body, at):
        self.comments.append((key, origin, author, body, at))
        return 42

    def link_blocks(self, prerequisite, dependent):
        self.links.append((prerequisite, dependent))


class FakeOutbox:
    def __init__(self):
        self.sent = []

    def enqueue_transition(self, ticket_key, stage, actor, now):
        self.sent.append((ticket_key, stage, actor, now))
        return 1


def row(key, stage="To do", removed=False):
    return SimpleNamespace(key=key, summary=f"Summary {key}", stage=stage, jira_status="To Do",
                           project_key="PROJ", removed=removed)


def source(tmp_path, runner=None, tickets=None, sync=None, outbox=None):
    return JiraItemSource(agent_runner=runner or FakeRunner(json.dumps(GOOD)), tickets=tickets or FakeTickets(),
                          outbox=outbox or FakeOutbox(), sync=sync or FakeSync(), scratch_dir=str(tmp_path / "jira"),
                          model="m", clock=lambda: 1000.0)


# --- the sync -----------------------------------------------------------------------------------

def test_a_sync_is_one_agent_run_with_the_connector_read_tools_and_no_engine_tools(tmp_path):
    runner = FakeRunner(json.dumps(GOOD))
    source(tmp_path, runner=runner).list_items("default", {})
    assert len(runner.requests) == 1
    req = runner.requests[0]
    assert req.agent == AGENT
    assert req.tools == ()
    assert req.external_tools == tuple(READ_TOOLS)
    assert req.model == "m"
    assert "searchJiraIssuesUsingJql" in req.prompt and "assignee = currentUser()" in req.prompt
    assert req.workdir is None  # a read has no worktree
    assert req.run_dir.startswith(str(tmp_path / "jira"))
    assert req.run_dir.startswith(str(tmp_path / "jira" / "runs"))


def test_the_answer_is_applied_to_the_board_and_its_tickets_are_listed(tmp_path):
    sync = FakeSync()
    tickets = FakeTickets([row("PROJ-1")])
    items = source(tmp_path, tickets=tickets, sync=sync).list_items("default", {})
    assert sync.applied == [GOOD] and sync.carried == [GOOD]
    assert [i.ref for i in items] == [api.ItemRef("default", "PROJ-1")]
    assert items[0].title == "Summary PROJ-1" and items[0].state == "To do"
    assert items[0].fields == {"jira_status": "To Do", "project": "PROJ"}


def test_a_ticket_the_board_does_not_hold_is_left_out_of_the_list(tmp_path):
    assert source(tmp_path, tickets=FakeTickets()).list_items("default", {}) == []


def test_a_sync_on_another_workflow_lists_nothing_and_reads_nothing(tmp_path):
    runner = FakeRunner(json.dumps(GOOD))
    assert source(tmp_path, runner=runner).list_items("other", {}) == []
    assert runner.requests == []


def test_filters_are_refused(tmp_path):
    with pytest.raises(api.ContractError, match="filters"):
        source(tmp_path).list_items("default", {"status": "x"})


def test_a_board_apply_failure_becomes_a_contract_error(tmp_path):
    with pytest.raises(api.ContractError, match="board is locked") as info:
        source(tmp_path, sync=FakeSync(fail=True)).list_items("default", {})
    assert info.value.retryable is False


def test_a_missing_connector_stops_the_sync_with_the_message(tmp_path):
    runner = FakeRunner("I cannot reach the Atlassian tools; they are not connected.")
    sync = FakeSync()
    with pytest.raises(api.ContractError) as info:
        source(tmp_path, runner=runner, sync=sync).list_items("default", {})
    assert info.value.message == CONNECTOR_MESSAGE
    assert sync.applied == []  # nothing reaches the board


def test_a_malformed_answer_applies_nothing(tmp_path):
    sync = FakeSync()
    with pytest.raises(api.ContractError) as info:
        source(tmp_path, runner=FakeRunner("sorry, no json"), sync=sync).list_items("default", {})
    assert info.value.retryable is True
    assert sync.applied == []


# --- the single-item calls ----------------------------------------------------------------------

def test_get_item_reads_the_board_and_skips_removed_tickets(tmp_path):
    tickets = FakeTickets([row("PROJ-1"), row("PROJ-2", removed=True)])
    s = source(tmp_path, tickets=tickets)
    assert s.get_item(api.ItemRef("default", "PROJ-1")).title == "Summary PROJ-1"
    assert s.get_item(api.ItemRef("default", "PROJ-2")) is None
    assert s.get_item(api.ItemRef("default", "PROJ-9")) is None
    assert s.get_item(api.ItemRef("other", "PROJ-1")) is None


def test_set_state_queues_a_transition_in_the_outbox(tmp_path):
    outbox = FakeOutbox()
    source(tmp_path, tickets=FakeTickets([row("PROJ-1")]), outbox=outbox).set_state(
        api.ItemRef("default", "PROJ-1"), "Doing")
    assert outbox.sent == [("PROJ-1", "Doing", "api", 1000)]


def test_set_state_on_an_unknown_item_is_refused(tmp_path):
    with pytest.raises(api.ContractError, match="no item PROJ-9"):
        source(tmp_path).set_state(api.ItemRef("default", "PROJ-9"), "Doing")


def test_comment_writes_the_board_and_returns_its_id(tmp_path):
    tickets = FakeTickets([row("PROJ-1")])
    cid = source(tmp_path, tickets=tickets).comment(api.ItemRef("default", "PROJ-1"), "hello")
    assert cid == "42"
    assert tickets.comments == [("PROJ-1", "user", "api", "hello", 1000)]


def test_link_records_that_the_dependent_waits_for_the_blocker(tmp_path):
    tickets = FakeTickets([row("PROJ-1"), row("PROJ-2")])
    source(tmp_path, tickets=tickets).link(api.ItemRef("default", "PROJ-1"), api.ItemRef("default", "PROJ-2"))
    assert tickets.links == [("PROJ-1", "PROJ-2")]


# --- the plugin ----------------------------------------------------------------------------------

def test_the_plugin_provides_an_item_source_named_jira(tmp_path):
    seen = {}

    class Host:
        def provide(self, port, name, factory):
            seen[(port, name)] = factory

        def notify(self, kind, message):
            pass

        def settings_box(self, id, title, fields, save, **kwargs):
            boxes.append((id, [f.name for f in fields]))

    boxes = []
    Plugin().register(Host())
    assert boxes == [("connection", ["site", "email", "token", "points_field", "only_mine"])]
    assert set(seen) == {("ItemSource", "jira"), ("SprintManager", "jira"), ("TrackerClient", "jira")}
    made = seen[("ItemSource", "jira")](agent_runner=FakeRunner(), tickets=FakeTickets(), outbox=FakeOutbox(),
                                        sync=FakeSync(), scratch_dir=str(tmp_path))
    assert isinstance(made, JiraItemSource)
    assert isinstance(made, api.ItemSource)


def test_a_failed_sync_raises_an_error_notice_and_the_error_to_the_caller(tmp_path):
    notices = []

    class Failing:
        def run(self, request):
            raise api.ContractError("The atlassian connector is not connected in Claude Code (status: failed).",
                                    retryable=False)

    src = JiraItemSource(agent_runner=Failing(), tickets=FakeTickets(), outbox=FakeOutbox(), sync=FakeSync(),
                         scratch_dir=str(tmp_path / "jira"), model="m", clock=lambda: 1000.0,
                         notify=lambda kind, message, action="": notices.append((kind, message)))
    with pytest.raises(api.ContractError, match="not connected"):
        src.list_items("default", {})
    assert notices and notices[0][0] == "error" and "not connected" in notices[0][1]
