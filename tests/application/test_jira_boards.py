"""Linked Jira boards: the sync reads only their sprints, and a board is checked and named when it is linked."""

from types import SimpleNamespace

import pytest

from tests.builders import make_container
from pokepod import plugin_api as api
from pokepod.application.harness.jira import JiraService
from pokepod.application.plugins.loader import load
from pokepod.domain.workspace.config import Config, ConfigError, board_id

JIRA = "rAlexander89/jira"


# --- the board id, from an id or an address --------------------------------------------------------------------

@pytest.mark.parametrize("given", ["12", " 12 ", "https://team.atlassian.net/jira/software/projects/ABC/boards/12",
                                   "https://team.atlassian.net/jira/software/c/projects/ABC/boards/12/backlog",
                                   "https://team.atlassian.net/jira/software/projects/ABC/boards/12?tab=1"])
def test_a_board_is_named_by_its_id_or_its_address(given):
    assert board_id(given) == "12"
    cfg = Config()
    assert cfg.add_board("jira", given) and [b.ref for b in cfg.boards] == ["12"]


@pytest.mark.parametrize("bad", ["", "ABC-board", "https://team.atlassian.net/browse/ABC-1",
                                 "https://team.atlassian.net/boards/abc"])
def test_what_is_not_a_board_is_refused(bad):
    with pytest.raises(ConfigError, match="board"):
        board_id(bad)


# --- the sync passes the linked boards -----------------------------------------------------------------------------

class Items:
    def __init__(self):
        self.queries = []

    def list_items(self, workflow_id, query):
        self.queries.append(dict(query))
        return []


def service(items, boards):
    log = SimpleNamespace(log=lambda message: logged.append(message))
    logged = []
    svc = JiraService(tracker=None, items=items, queries=None, commands=None, outbox=None, log=log,
                      clock=lambda: 0.0, boards=boards)
    return svc, logged


def test_with_boards_linked_the_source_is_asked_for_them():
    items = Items()
    svc, logged = service(items, lambda: ["12", "14"])
    svc.sync()
    assert items.queries == [{"boards": ["12", "14"]}] and "on board 12, 14" in logged[0]


def test_with_none_linked_the_source_is_asked_for_everything():
    items = Items()
    svc, logged = service(items, list)
    svc.sync()
    assert items.queries == [{}] and "on board" not in logged[0]


# --- linking a board checks it and names it ------------------------------------------------------------------------

class Client:
    def __init__(self, boards, configured=True):
        self.boards, self._configured = boards, configured

    def configured(self):
        return self._configured

    def board(self, board_id):
        if board_id not in self.boards:
            raise api.ContractError(f"Jira answered HTTP 404 for GET /rest/agile/1.0/board/{board_id}", retryable=False)
        return {"id": board_id, "name": self.boards[board_id]}


class TrackerPlugin:
    manifest = api.Manifest(name=JIRA, version="0.1.0", api=">=0.1,<0.2", source="https://example.test/jira",
                            provides=("TrackerClient",), settings_version=1)

    def __init__(self, client):
        self.client = client

    def register(self, host):
        host.provide("TrackerClient", "jira", lambda: self.client)


def container(tmp_path, client):
    return make_container(tmp_path, plugins=load([(JIRA, TrackerPlugin(client))], enabled=[JIRA]))


def test_a_board_the_account_can_see_is_linked_with_its_name(tmp_path):
    c = container(tmp_path, Client({"12": "Platform board"}))
    assert c.vet_board("https://team.atlassian.net/jira/software/projects/ABC/boards/12") == ("12", "Platform board")
    assert c.vet_board("12", "Mine") == ("12", "Mine")  # a label the user typed wins


def test_a_board_the_account_cannot_see_is_refused(tmp_path):
    c = container(tmp_path, Client({"12": "Platform board"}))
    with pytest.raises(ConfigError, match="could not be read, so it was not linked"):
        c.vet_board("99")


def test_without_a_connection_the_board_is_linked_as_given(tmp_path):
    assert container(tmp_path, Client({}, configured=False)).vet_board("99") == ("99", "")
    (tmp_path / "x").mkdir()
    assert make_container(tmp_path / "x", plugins=load([], enabled=[])).vet_board("99") == ("99", "")
