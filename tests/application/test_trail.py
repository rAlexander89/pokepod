"""The progress record of an operation: its steps, and the requests and answers each one saw."""
import json

import pytest

from pokepod.application.harness.jira import JiraService
from pokepod.application.harness.release import ClosePlan
from pokepod.application.harness.trail import OperationLog, Trail
from pokepod.domain.board.errors import BoardError

NOW = [100.0]


def clock(): return NOW[0]


def plan(keys=("A-2",), target=None, create="Sprint 4"):
    return ClosePlan({"id": "3", "name": "Sprint 3"}, list(keys), target, create, "7")


class Manager:
    """A SprintManager that reports a request and an answer for each call, as the Jira plugin does."""
    def __init__(self, fail_on=None): self.listener, self.fail_on = None, fail_on
    def configured(self): return True
    def observe(self, listener): self.listener = listener

    def _call(self, name, method, path, request="", summary="ok"):
        if self.fail_on == name:
            if self.listener:
                self.listener({"method": method, "path": path, "request": request, "status": 400, "reason": "Bad Request",
                               "ms": 12, "error": "name: too long"})
            raise RuntimeError("Jira answered HTTP 400: name: too long")
        if self.listener:
            self.listener({"method": method, "path": path, "request": request, "status": 201, "reason": "Created", "ms": 120,
                           "summary": summary})

    def create_sprint(self, name, board_id, goal=""):
        self._call("create", "POST", "/rest/agile/1.0/sprint", json.dumps({"name": name}), 'sprint 99 "Sprint 4"')
        return {"id": "99", "name": name}

    def complete_sprint(self, id): self._call("complete", "POST", f"/rest/agile/1.0/sprint/{id}", '{"state": "closed"}', "no content")


class Tracker:
    def move_tickets_to_sprint(self, keys, sprint_id): return list(keys)


class Log:
    def log(self, m): pass


def service(manager):
    jira = JiraService(tracker=Tracker(), items=None, queries=None, commands=None, outbox=None, log=Log(), clock=clock,
                       sprints=manager)
    jira.sync = lambda: None
    return jira


def test_the_steps_are_named_in_the_order_they_run():
    assert JiraService.close_steps(plan()) == ["Create Sprint 4", "Move 1 ticket(s) to Sprint 4", "Close Sprint 3", "Read Jira back"]
    assert JiraService.close_steps(plan(keys=(), target={"id": "4", "name": "Sprint 4"}, create="")) == ["Close Sprint 3", "Read Jira back"]


def test_a_successful_close_marks_every_step_done_and_records_each_request_and_answer():
    trail = OperationLog(clock).begin("Close Sprint 3", JiraService.close_steps(plan()))
    service(Manager()).close_sprint(plan(), trail)
    snap = trail.snapshot()
    assert snap["state"] == "success" and [s["state"] for s in snap["steps"]] == ["success"] * 4
    create, move, close, _ = snap["steps"]
    assert (create["calls"][0]["method"], create["calls"][0]["path"], create["calls"][0]["status"]) == ("POST", "/rest/agile/1.0/sprint", 201)
    assert create["calls"][0]["summary"] == 'sprint 99 "Sprint 4"' and create["calls"][0]["ms"] == 120
    assert move["calls"] == [] and "Atlassian connector" in move["note"]  # that step goes through the connector, not REST
    assert close["calls"][0]["request"] == '{"state": "closed"}'


def test_a_failure_marks_that_step_red_keeps_the_answer_and_leaves_later_steps_waiting():
    trail = OperationLog(clock).begin("Close Sprint 3", JiraService.close_steps(plan()))
    with pytest.raises(RuntimeError):
        service(Manager(fail_on="create")).close_sprint(plan(), trail)
    snap = trail.snapshot()
    assert snap["state"] == "failed" and "name: too long" in snap["error"]
    assert [s["state"] for s in snap["steps"]] == ["failed", "waiting", "waiting", "waiting"]
    assert snap["steps"][0]["calls"][0]["status"] == 400 and snap["steps"][0]["calls"][0]["error"] == "name: too long"


def test_the_listener_is_removed_when_it_is_done_even_after_a_failure():
    manager = Manager(fail_on="complete")
    trail = OperationLog(clock).begin("x", JiraService.close_steps(plan()))
    with pytest.raises(RuntimeError):
        service(manager).close_sprint(plan(), trail)
    assert manager.listener is None


def test_without_jira_connected_the_trail_fails_before_any_step_runs():
    class Off(Manager):
        def configured(self): return False
    trail = OperationLog(clock).begin("x", JiraService.close_steps(plan()))
    with pytest.raises(BoardError):
        service(Off()).close_sprint(plan(), trail)
    assert trail.state == "failed" and all(s["state"] == "waiting" for s in trail.snapshot()["steps"])


def test_a_request_that_arrives_while_no_step_is_running_is_ignored_not_misfiled():
    t = Trail("x", ["a"], clock)
    t.call({"method": "GET", "path": "/p"})
    assert t.snapshot()["steps"][0]["calls"] == []


def test_a_refused_operation_is_one_failed_step_with_the_reason():
    snap = OperationLog(clock).refused("Close sprint", "that sprint is not active").snapshot() if False else None
    log = OperationLog(clock)
    log.refused("Close sprint", "that sprint is not active")
    snap = log.snapshot()
    assert snap["state"] == "failed" and snap["steps"][0]["name"] == "Check" and snap["steps"][0]["note"] == "that sprint is not active"


def test_the_elapsed_time_runs_while_it_runs_and_stops_when_it_finishes():
    NOW[0] = 100.0
    t = Trail("x", ["a"], clock)
    NOW[0] = 107.0
    assert t.seconds == 7
    t.finish(True)
    NOW[0] = 200.0
    assert t.seconds == 7
