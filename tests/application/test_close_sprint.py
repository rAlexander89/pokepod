"""Closing a sprint: not-Done tickets move to the next upcoming sprint, then Jira closes it, and wf records it."""
import json

import pytest

from tests.builders import clock, payload, sprint, sync, ticket, ticket_row
from wf.adapters.persistence.sqlite.board_sync import SqliteBoardSync
from wf.adapters.tracker.integrations import JiraClient, JiraError
from wf.application.harness.jira import JiraService
from wf.application.harness.release import ReleaseRefused, ReleaseService
from wf.domain.board.errors import BoardError


# --- the plan ----------------------------------------------------------------------------------------------------

class Queries:
    def __init__(self, sprints): self.sprints = sprints
    def sprint_rows(self): return self.sprints


def row(id, state, tickets=(), start=None, name=None):
    return {"id": id, "name": name or f"Sprint {id}", "state": state, "start_date": start, "end_date": None,
            "complete_date": None, "tickets": [{"key": k, "stage": st} for k, st in tickets]}


def svc(sprints, configured=True):
    return ReleaseService(queries=Queries(sprints), workspace=None, observer=None, forge=None, jira_configured=configured)


def test_the_plan_moves_not_done_tickets_to_the_upcoming_sprint_that_starts_first():
    rows = [row("3", "active", [("A-1", "deployed"), ("A-2", "in_dev")]), row("5", "future", start=200),
            row("4", "future", start=100, name="Sprint 4")]
    sprint_, keys, target = svc(rows).close_plan("3")
    assert sprint_ == {"id": "3", "name": "Sprint 3"} and keys == ["A-2"] and target == {"id": "4", "name": "Sprint 4"}


def test_a_sprint_with_everything_done_closes_without_needing_a_next_sprint():
    _, keys, target = svc([row("3", "active", [("A-1", "deployed")])]).close_plan("3")
    assert keys == [] and target is None


def test_not_done_tickets_and_no_upcoming_sprint_refuses_to_close():
    with pytest.raises(ReleaseRefused, match="no upcoming sprint"):
        svc([row("3", "active", [("A-2", "in_dev")])]).close_plan("3")


def test_without_jira_credentials_it_refuses_and_says_what_to_set():
    with pytest.raises(ReleaseRefused, match="JIRA_API_TOKEN"):
        svc([row("3", "active", [("A-1", "deployed")])], configured=False).close_plan("3")


def test_only_an_active_sprint_can_be_closed():
    with pytest.raises(ReleaseRefused):
        svc([row("3", "closed")]).close_plan("3")
    with pytest.raises(ReleaseRefused):
        svc([row("3", "active")]).close_plan("9")


# --- doing it ----------------------------------------------------------------------------------------------------

class Sprints:
    def __init__(self, configured=True, states=None):
        self._configured, self.calls, self.states = configured, [], states or {}
    def configured(self): return self._configured
    def complete_sprint(self, id): self.calls.append(("complete", id))
    def get_sprint(self, id): return self.states[id]


class Tracker:
    def __init__(self, calls, moved=None): self.calls, self.moved = calls, moved
    def move_tickets_to_sprint(self, keys, sprint_id):
        self.calls.append(("move", list(keys), sprint_id)); return keys if self.moved is None else self.moved


class Log:
    def __init__(self): self.lines = []
    def log(self, m): self.lines.append(m)


def service(sprints, calls, moved=None, queries=None, board_sync=None):
    sprints.calls = calls
    return JiraService(tracker=Tracker(calls, moved), items=None, queries=queries, commands=None, outbox=None,
                       log=Log(), clock=clock, sprints=sprints, board_sync=board_sync), sprints


def test_the_tickets_move_first_then_the_sprint_closes_then_jira_is_read_back():
    calls = []
    jira, _ = service(Sprints(), calls)
    jira.sync = lambda: calls.append(("sync",))
    jira.close_sprint({"id": "3", "name": "Sprint 3"}, ["A-2"], {"id": "4", "name": "Sprint 4"})
    assert calls == [("move", ["A-2"], "4"), ("complete", "3"), ("sync",)]


def test_a_ticket_that_did_not_move_leaves_the_sprint_open():
    calls = []
    jira, _ = service(Sprints(), calls, moved=["A-2"])
    jira.sync = lambda: calls.append(("sync",))
    with pytest.raises(BoardError, match="A-3"):
        jira.close_sprint({"id": "3", "name": "Sprint 3"}, ["A-2", "A-3"], {"id": "4", "name": "Sprint 4"})
    assert ("complete", "3") not in calls


def test_nothing_is_written_without_jira_credentials():
    calls = []
    jira, _ = service(Sprints(configured=False), calls)
    with pytest.raises(BoardError, match="JIRA_BASE_URL"):
        jira.close_sprint({"id": "3", "name": "Sprint 3"}, ["A-2"], {"id": "4", "name": "Sprint 4"})
    assert calls == []


# --- the board must keep a closed sprint's tickets ---------------------------------------------------------------

def test_a_closed_sprints_tickets_survive_the_next_sync_once_wf_has_recorded_the_close(conn):
    """The sync only reads open sprints, so a closed sprint's tickets are absent from it. They must not be dropped."""
    sync(conn, payload(tickets=[ticket("ABC-1"), ticket("ABC-2")]))
    closed = {**sprint("101", "closed"), "complete_date": 500}
    SqliteBoardSync(conn).apply({"kind": "past", "sprints": [closed]}, clock)
    sync(conn, payload(sprints=[], tickets=[]))  # the next active sync: Jira no longer returns sprint 101
    assert ticket_row(conn, "ABC-1")["removed_at"] is None and ticket_row(conn, "ABC-2")["removed_at"] is None
    assert conn.execute("select state, complete_date from sprint where id = '101'").fetchone()[:] == ("closed", 500)


def test_without_recording_the_close_the_next_sync_drops_the_tickets(conn):
    """The reason reconcile_sprints exists."""
    sync(conn, payload(tickets=[ticket("ABC-1")]))
    sync(conn, payload(sprints=[], tickets=[]))
    assert ticket_row(conn, "ABC-1")["removed_at"] is not None


def test_reconcile_records_a_sprint_jira_has_closed_and_leaves_the_rest(conn):
    sync(conn, payload(sprints=[sprint("101", "active"), sprint("102", "future")], tickets=[ticket("ABC-1")]))
    sprints = Sprints(states={"101": {**sprint("101", "closed"), "goal": None, "start_date": None, "end_date": None,
                                      "complete_date": 600},
                              "102": {**sprint("102", "future"), "goal": None, "start_date": None, "end_date": None,
                                      "complete_date": None}})
    from wf.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
    jira = JiraService(tracker=None, items=None, queries=SqliteBoardQueries(conn), commands=None, outbox=None,
                       log=Log(), clock=clock, sprints=sprints, board_sync=SqliteBoardSync(conn))
    jira.reconcile_sprints()
    assert dict(conn.execute("select id, state from sprint").fetchall()) == {"101": "closed", "102": "future"}
    sync(conn, payload(sprints=[], tickets=[]))
    assert ticket_row(conn, "ABC-1")["removed_at"] is None


def test_reconcile_does_nothing_without_credentials(conn):
    sync(conn, payload(tickets=[ticket("ABC-1")]))
    from wf.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
    jira = JiraService(tracker=None, items=None, queries=SqliteBoardQueries(conn), commands=None, outbox=None,
                       log=Log(), clock=clock, sprints=Sprints(configured=False), board_sync=SqliteBoardSync(conn))
    jira.reconcile_sprints()
    assert conn.execute("select state from sprint where id = '101'").fetchone()[0] == "active"


# --- the REST calls ----------------------------------------------------------------------------------------------

class Opener:
    def __init__(self, body=b"{}"): self.seen, self.body = [], body
    def __call__(self, req, timeout=0):
        self.seen.append((req.get_method(), req.full_url, req.data))
        opener = self
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return opener.body
        return R()


ENV = {"JIRA_BASE_URL": "https://x.atlassian.net/", "JIRA_EMAIL": "e", "JIRA_API_TOKEN": "t"}


def test_complete_sprint_posts_the_closed_state_to_the_agile_api():
    opener = Opener(b"")
    JiraClient(ENV, opener).complete_sprint("12")
    method, url, data = opener.seen[0]
    assert (method, url) == ("POST", "https://x.atlassian.net/rest/agile/1.0/sprint/12")
    assert json.loads(data) == {"state": "closed"}


def test_a_sprint_id_that_is_not_a_number_is_refused_before_any_request():
    opener = Opener()
    with pytest.raises(JiraError):
        JiraClient(ENV, opener).complete_sprint("12/../x")
    assert opener.seen == []


def test_get_sprint_reads_jiras_state_and_converts_dates_to_unix_seconds():
    body = json.dumps({"id": 12, "state": "closed", "name": "Sprint 12", "originBoardId": 7,
                       "startDate": "2026-11-02T09:00:00.000Z", "completeDate": "2026-11-16T09:00:00.000Z"}).encode()
    got = JiraClient(ENV, Opener(body)).get_sprint("12")
    assert got["state"] == "closed" and got["board_id"] == "7" and got["id"] == "12"
    assert got["complete_date"] - got["start_date"] == 14 * 86400 and got["end_date"] is None
