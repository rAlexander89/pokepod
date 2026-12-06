"""Closing a sprint: create the next one if there is none, move the not-Done tickets into it, close this one, and
record it, so the board keeps the closed sprint's tickets."""
import pytest

from tests.builders import clock, payload, sprint, sync, ticket, ticket_row
from pokepod.adapters.persistence.sqlite.board_sync import SqliteBoardSync
from pokepod.application.harness.jira import JiraService
from pokepod.application.harness.release import ClosePlan, ReleaseRefused, ReleaseService, next_sprint_name
from pokepod.domain.board.errors import BoardError


# --- the plan ----------------------------------------------------------------------------------------------------

class Queries:
    def __init__(self, sprints): self.sprints = sprints
    def sprint_rows(self): return self.sprints


class Observer:
    def __init__(self, done=()): self.done = set(done)
    def prod_state(self, key): return None
    def latest(self, key, prefix): return "jira:done" if prefix == "jira:done" and key in self.done else None


class Manager:
    """A SprintManager that records what it was asked to do, in order."""
    def __init__(self, calls=None, configured=True, states=None):
        self.calls, self._configured, self.states = calls if calls is not None else [], configured, states or {}
    def configured(self): return self._configured
    def create_sprint(self, name, board_id, goal=""):
        self.calls.append(("create", name, board_id)); return {"id": "99", "name": name, "state": "future"}
    def complete_sprint(self, id): self.calls.append(("complete", id))
    def get_sprint(self, id): return self.states[id]
    def observe(self, listener): self.listener = listener


def row(id, state, tickets=(), start=None, name=None, board="7"):
    return {"id": id, "board_id": board, "name": name or f"Sprint {id}", "state": state, "start_date": start,
            "end_date": None, "complete_date": None, "tickets": [{"key": k, "stage": st} for k, st in tickets]}


def svc(sprints, manager=None, done=()):
    return ReleaseService(queries=Queries(sprints), workspace=None, observer=Observer(done), forge=None,
                          sprints=manager if manager is not None else Manager())


def test_the_next_sprints_name_is_the_trailing_number_plus_one():
    assert next_sprint_name("test-KAN Sprint 2") == "test-KAN Sprint 3"
    assert next_sprint_name("Sprint 9") == "Sprint 10"
    assert next_sprint_name("Sprint") == "Sprint 2"


def test_the_plan_moves_not_done_tickets_to_the_upcoming_sprint_that_starts_first_and_creates_nothing():
    rows = [row("3", "active", [("A-1", "deployed"), ("A-2", "in_dev")]), row("5", "future", start=200),
            row("4", "future", start=100, name="Sprint 4")]
    plan = svc(rows).close_plan("3")
    assert plan == ClosePlan({"id": "3", "name": "Sprint 3"}, ["A-2"], {"id": "4", "name": "Sprint 4"}, "", "7", ["A-1"])


def test_with_no_upcoming_sprint_the_plan_creates_the_next_one_on_the_same_board():
    plan = svc([row("3", "active", [("A-1", "deployed"), ("A-2", "in_dev")], board="12", name="Team Sprint 3")]).close_plan("3")
    assert plan.create_name == "Team Sprint 4" and plan.target is None and plan.keys == ["A-2"] and plan.board_id == "12"
    assert plan.done_keys == ["A-1"]


def test_a_sprint_with_everything_done_still_gets_a_next_sprint_created():
    plan = svc([row("3", "active", [("A-1", "deployed")])]).close_plan("3")
    assert plan.keys == [] and plan.create_name == "Sprint 4"


def test_the_sprint_list_says_what_closing_will_do():
    s, = svc([row("3", "active", [("A-1", "deployed"), ("A-2", "in_dev")])]).sprints(None)
    assert s.can_close and s.close_note == ("walks 1 Done ticket(s) through Jira to Done, then creates Sprint 4, "
                                            "then moves 1 not-Done ticket(s) to Sprint 4, then closes it")


def test_without_jira_connected_it_refuses_and_says_to_connect_it():
    with pytest.raises(ReleaseRefused, match="connect Jira"):
        svc([row("3", "active", [("A-1", "deployed")])], Manager(configured=False)).close_plan("3")
    no_plugin = ReleaseService(queries=Queries([row("3", "active")]), workspace=None, observer=Observer(), forge=None,
                               sprints=None)
    with pytest.raises(ReleaseRefused, match="connect Jira"):
        no_plugin.close_plan("3")
    assert not svc([row("3", "active")], Manager(configured=False)).jira_connected()


def test_only_an_active_sprint_can_be_closed():
    with pytest.raises(ReleaseRefused):
        svc([row("3", "closed")]).close_plan("3")
    with pytest.raises(ReleaseRefused):
        svc([row("3", "active")]).close_plan("9")


# --- doing it ----------------------------------------------------------------------------------------------------

class Tracker:
    def __init__(self, calls, moved=None): self.calls, self.moved = calls, moved
    def move_tickets_to_sprint(self, keys, sprint_id):
        self.calls.append(("move", list(keys), sprint_id)); return keys if self.moved is None else self.moved


class Log:
    def __init__(self): self.lines = []
    def log(self, m): self.lines.append(m)


def service(manager, calls, moved=None, queries=None, board_sync=None):
    jira = JiraService(tracker=Tracker(calls, moved), items=None, queries=queries, commands=None, outbox=None,
                       log=Log(), clock=clock, sprints=manager, board_sync=board_sync)
    jira.sync = lambda: calls.append(("sync",))
    return jira


def plan(keys=("A-2",), target=None, create="", board="7"):
    return ClosePlan({"id": "3", "name": "Sprint 3"}, list(keys), target, create, board)


def test_it_creates_the_next_sprint_then_moves_the_tickets_into_it_then_closes_then_reads_jira_back():
    calls = []
    service(Manager(calls), calls).close_sprint(plan(create="Sprint 4"))
    assert calls == [("create", "Sprint 4", "7"), ("move", ["A-2"], "99"), ("complete", "3"), ("sync",)]


def test_with_an_upcoming_sprint_nothing_is_created():
    calls = []
    service(Manager(calls), calls).close_sprint(plan(target={"id": "4", "name": "Sprint 4"}))
    assert calls == [("move", ["A-2"], "4"), ("complete", "3"), ("sync",)]


def test_with_nothing_to_move_it_just_creates_and_closes():
    calls = []
    service(Manager(calls), calls).close_sprint(plan(keys=(), create="Sprint 4"))
    assert calls == [("create", "Sprint 4", "7"), ("complete", "3"), ("sync",)]


def test_a_ticket_that_did_not_move_leaves_the_sprint_open():
    calls = []
    jira = service(Manager(calls), calls, moved=["A-2"])
    with pytest.raises(BoardError, match="A-3"):
        jira.close_sprint(plan(keys=("A-2", "A-3"), target={"id": "4", "name": "Sprint 4"}))
    assert ("complete", "3") not in calls


def test_if_the_new_sprint_cannot_be_created_nothing_moves_and_the_sprint_stays_open():
    calls = []
    manager = Manager(calls)
    manager.create_sprint = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("Jira said no"))
    with pytest.raises(RuntimeError):
        service(manager, calls).close_sprint(plan(create="Sprint 4"))
    assert calls == []


def test_nothing_is_written_without_jira_connected():
    calls = []
    with pytest.raises(BoardError, match="Jira connected"):
        service(Manager(calls, configured=False), calls).close_sprint(plan(create="Sprint 4"))
    assert calls == []


# --- the board must keep a closed sprint's tickets ---------------------------------------------------------------

def test_a_closed_sprints_tickets_survive_the_next_sync_once_pokepod_has_recorded_the_close(conn):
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
    sprints = Manager(states={"101": {**sprint("101", "closed"), "goal": None, "start_date": None, "end_date": None,
                                      "complete_date": 600},
                              "102": {**sprint("102", "future"), "goal": None, "start_date": None, "end_date": None,
                                      "complete_date": None}})
    from pokepod.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
    jira = JiraService(tracker=None, items=None, queries=SqliteBoardQueries(conn), commands=None, outbox=None,
                       log=Log(), clock=clock, sprints=sprints, board_sync=SqliteBoardSync(conn))
    jira.reconcile_sprints()
    assert dict(conn.execute("select id, state from sprint").fetchall()) == {"101": "closed", "102": "future"}
    sync(conn, payload(sprints=[], tickets=[]))
    assert ticket_row(conn, "ABC-1")["removed_at"] is None


def test_reconcile_does_nothing_without_credentials(conn):
    sync(conn, payload(tickets=[ticket("ABC-1")]))
    from pokepod.adapters.persistence.sqlite.board_queries import SqliteBoardQueries
    jira = JiraService(tracker=None, items=None, queries=SqliteBoardQueries(conn), commands=None, outbox=None,
                       log=Log(), clock=clock, sprints=Manager(configured=False), board_sync=SqliteBoardSync(conn))
    jira.reconcile_sprints()
    assert conn.execute("select state from sprint where id = '101'").fetchone()[0] == "active"




# --- walking the Done tickets to Done in Jira --------------------------------------------------------------------

def test_a_done_ticket_pokepod_has_not_yet_finished_in_jira_is_part_of_the_plan_and_one_it_has_is_not():
    plan = svc([row("3", "active", [("A-1", "deployed"), ("A-2", "deployed")])], done=["A-2"]).close_plan("3")
    assert plan.done_keys == ["A-1"]
    plan = svc([row("3", "active", [("A-1", "deployed")])], done=["A-1"]).close_plan("3")
    assert plan.done_keys == [] and JiraService.close_steps(plan) == ["Create Sprint 4", "Close Sprint 3", "Read Jira back"]


def test_the_steps_read_the_sprints_tickets_then_walk_each_done_ticket_before_anything_else():
    p = ClosePlan({"id": "3", "name": "Sprint 3"}, ["A-2"], None, "Sprint 4", "7", ["A-1", "A-3"])
    assert JiraService.close_steps(p) == ["Read Sprint 3's tickets from Jira", "Walk A-1 to Done", "Walk A-3 to Done",
                                          "Create Sprint 4", "Move 1 ticket(s) to Sprint 4", "Close Sprint 3", "Read Jira back"]


class Notes:
    def __init__(self): self.notes = []
    def record_note(self, key, actor, kind, detail, once=False): self.notes.append((key, kind, detail))


class Walker(Manager):
    """A SprintManager that reports the sprint's tickets and walks each one, as the Jira plugin does."""
    def __init__(self, calls, outcomes=None, issues=None):
        super().__init__(calls)
        self.outcomes, self.issues = outcomes or {}, issues or []
    def sprint_issues(self, sprint_id):
        self.calls.append(("read", sprint_id)); return self.issues
    def finish_issue(self, key):
        self.calls.append(("walk", key))
        return self.outcomes.get(key, {"outcome": "moved", "path": ["Open", "Backlog", "Done"]})


def walking(manager, calls):
    notes = Notes()
    jira = JiraService(tracker=Tracker(calls), items=None, queries=None, commands=notes, outbox=None, log=Log(),
                       clock=clock, sprints=manager)
    jira.sync = lambda: calls.append(("sync",))
    return jira, notes


ISSUES = [{"key": "A-1", "summary": "", "status": "Open", "category": "new"},
          {"key": "A-3", "summary": "", "status": "Backlog", "category": "new"},
          {"key": "A-4", "summary": "", "status": "Backlog", "category": "new"}]


def test_closing_reads_the_tickets_walks_the_done_ones_then_closes_and_remembers_each_one():
    calls = []
    jira, notes = walking(Walker(calls, issues=ISSUES), calls)
    p = ClosePlan({"id": "3", "name": "Sprint 3"}, [], {"id": "4", "name": "Sprint 4"}, "", "7", ["A-1", "A-3"])
    t = OperationLog_for_test().begin("Close", JiraService.close_steps(p))
    jira.close_sprint(p, t)
    assert calls == [("read", "3"), ("walk", "A-1"), ("walk", "A-3"), ("complete", "3"), ("sync",)]
    assert notes.notes == [("A-1", "observe", "jira:done"), ("A-3", "observe", "jira:done")]
    steps = t.snapshot()["steps"]
    assert steps[0]["note"] == "3 ticket(s): 1 \u00d7 Open, 2 \u00d7 Backlog; 0 already Done"  # the dispositions
    assert steps[1]["note"] == "Open \u2192 Backlog \u2192 Done" and all(x["state"] == "success" for x in steps)


def test_a_ticket_already_done_in_jira_is_noted_as_such():
    calls = []
    jira, _ = walking(Walker(calls, {"A-1": {"outcome": "already done", "path": ["Done"]}}), calls)
    p = ClosePlan({"id": "3", "name": "Sprint 3"}, [], {"id": "4", "name": "Sprint 4"}, "", "7", ["A-1"])
    t = OperationLog_for_test().begin("Close", JiraService.close_steps(p))
    jira.close_sprint(p, t)
    assert t.snapshot()["steps"][1]["note"] == "already Done in Jira"


def test_a_ticket_that_cannot_be_walked_stops_everything_before_the_close_and_says_why():
    calls = []
    stuck = {"outcome": "stuck at Backlog: Jira offers no move to a status it has not been in", "path": ["Open", "Backlog"]}
    jira, notes = walking(Walker(calls, {"A-3": stuck}), calls)
    p = ClosePlan({"id": "3", "name": "Sprint 3"}, [], {"id": "4", "name": "Sprint 4"}, "", "7", ["A-1", "A-3", "A-4"])
    t = OperationLog_for_test().begin("Close", JiraService.close_steps(p))
    with pytest.raises(BoardError, match="A-3: stuck at Backlog"):
        jira.close_sprint(p, t)
    assert ("walk", "A-4") not in calls and ("complete", "3") not in calls
    assert notes.notes == [("A-1", "observe", "jira:done")]  # the one that was walked stays remembered
    states = [x["state"] for x in t.snapshot()["steps"]]
    assert states[:3] == ["success", "success", "failed"] and set(states[3:]) == {"waiting"}
    assert "the sprint stays open" in t.snapshot()["steps"][2]["note"]


def OperationLog_for_test():
    from pokepod.application.harness.trail import OperationLog
    return OperationLog(clock)


def test_finishing_a_closed_sprints_tickets_on_its_own_reads_then_walks_and_does_not_say_the_sprint_stays_open():
    calls = []
    stuck = {"outcome": "no way", "path": ["Open"]}
    jira, notes = walking(Walker(calls, {"A-2": stuck}), calls)
    sprint = {"id": "3", "name": "Sprint 3"}
    t = OperationLog_for_test().begin("Move", JiraService.finish_steps("Sprint 3", ["A-1", "A-2"]))
    with pytest.raises(BoardError) as e:
        jira.finish_tickets(sprint, ["A-1", "A-2"], t)
    assert "A-2: no way" in str(e.value) and "stays open" not in str(e.value)
    assert calls == [("read", "3"), ("walk", "A-1"), ("walk", "A-2")] and t.snapshot()["state"] == "failed"


def test_a_closed_sprint_offers_to_finish_only_the_tickets_not_yet_finished():
    s, = svc([row("3", "closed", [("A-1", "deployed"), ("A-2", "deployed")])], done=["A-1"]).sprints(None)
    assert s.finish_keys == ["A-2"] and s.can_finish
    s, = svc([row("3", "closed", [("A-1", "deployed")])], done=["A-1"]).sprints(None)
    assert s.finish_keys == [] and not s.can_finish
    s, = svc([row("3", "closed", [("A-1", "deployed")])], Manager(configured=False)).sprints(None)
    assert s.finish_keys == ["A-1"] and not s.can_finish


def test_finish_plan_returns_the_sprint_and_its_tickets_and_refuses_an_open_one_nothing_to_do_or_no_connection():
    with pytest.raises(ReleaseRefused, match="not closed"):
        svc([row("3", "active", [("A-1", "deployed")])]).finish_plan("3")
    with pytest.raises(ReleaseRefused, match="already been moved"):
        svc([row("3", "closed", [("A-1", "deployed")])], done=["A-1"]).finish_plan("3")
    with pytest.raises(ReleaseRefused, match="connect Jira"):
        svc([row("3", "closed", [("A-1", "deployed")])], Manager(configured=False)).finish_plan("3")
    assert svc([row("3", "closed", [("A-1", "deployed"), ("A-2", "in_dev")])]).finish_plan("3") == (
        {"id": "3", "name": "Sprint 3"}, ["A-1"])
