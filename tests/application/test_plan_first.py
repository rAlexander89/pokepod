"""A ticket Jira marks Ready for Dev is planned here first: product, then staff, then a person approves, then dev."""

import json

import pytest

from tests.fakes import MemoryAgentRuns, MemoryBoardQueries, MemoryBoardState, MemoryBoardUnitOfWork, MemoryPauseState
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.pipeline import PipelineService
from pokepod.bootstrap import build_event_bus
from pokepod.domain.delivery import plan_gate
from pokepod.domain.execution.run_history import AgentRunRecord


# --- the rule ----------------------------------------------------------------------------------------------------------

def route(**kw):
    base = dict(enabled=True, stage="ready_for_dev", has_dev_run=False, approved=False, plan_approval=True, planners_seen=set())
    return plan_gate.route(**{**base, **kw})


def test_a_ready_ticket_nobody_planned_goes_to_refinement():
    assert route() == "in_refinement"


def test_one_planner_having_looked_still_means_refinement_so_the_other_takes_its_turn():
    assert route(planners_seen={"product"}) == "in_refinement" and route(planners_seen={"staff"}) == "in_refinement"


def test_both_planners_having_looked_goes_straight_to_plan_review_without_running_them_again():
    assert route(planners_seen={"product", "staff"}) == "plan_review"


def test_with_plan_approval_off_a_plan_both_made_goes_on_to_dev():
    assert route(planners_seen={"product", "staff"}, plan_approval=False) is None
    assert route(planners_seen={"product"}, plan_approval=False) == "in_refinement"


@pytest.mark.parametrize("kw", [dict(approved=True), dict(enabled=False), dict(has_dev_run=True), dict(stage="in_dev"),
                                dict(stage="pr_in_review"), dict(stage="dispatched"), dict(stage="in_refinement")])
def test_dev_may_start_or_the_ticket_is_not_this_rules_business(kw):
    assert route(**kw) is None


# --- the pipeline ---------------------------------------------------------------------------------------------------------

class Workspace:
    def branch_head(self, key):
        return None


@pytest.fixture
def world():
    state = MemoryBoardState()
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 100.0, build_event_bus())
    runs = MemoryAgentRuns()
    state.sprint_state["K-1"] = "active"
    state.add_ticket("K-1", "ready_for_dev")

    def service(**kw):
        return PipelineService(commands=commands, queries=MemoryBoardQueries(state), pause=MemoryPauseState(), runs=runs,
                               workspace=Workspace(), **kw)
    return state, commands, runs, service


def plan(svc):
    return [(a.key, a.stage, str(a.role), a.skipped) for a in svc.plan_pass()]


def test_a_ticket_synced_as_ready_for_dev_with_no_plan_does_not_start_a_dev_run(world):
    state, commands, runs, service = world
    svc = service()
    [(key, stage, role, skipped)] = plan(svc)
    assert (key, stage) == ("K-1", "ready_for_dev") and skipped.startswith("Waiting for planning: product and staff have not run yet")
    assert "Waiting for planning" in svc.idle_reason("K-1")["why"] and svc.idle_reason("K-1")["can_run"] is False


def test_advancing_sends_it_to_refinement_and_product_then_staff_get_their_turns(world):
    state, commands, runs, service = world
    svc = service()
    assert svc.advance() == ["K-1"] and state.tickets["K-1"].stage == "in_refinement"
    assert plan(svc) == [("K-1", "in_refinement", "product", None)]
    runs.record(AgentRunRecord("K-1", "in_refinement", "product", 1, 0, False, "o"))
    assert plan(svc) == [("K-1", "in_refinement", "staff", None)]


def test_product_and_staff_having_already_commented_means_plan_review_with_no_new_planning_runs(world):
    state, commands, runs, service = world
    commands.add_comment("K-1", "product", "Product plan")
    commands.add_comment("K-1", "staff", "Staff plan")
    svc = service()
    assert svc.advance() == ["K-1"] and state.tickets["K-1"].stage == "plan_review"
    assert plan(svc) == []                                     # no agent owns plan review


def test_planning_runs_without_comments_count_as_having_looked(world):
    state, commands, runs, service = world
    for role in ("product", "staff"):
        runs.record(AgentRunRecord("K-1", "in_refinement", role, 1, 0, False, "o"))
    assert service().advance() == ["K-1"] and state.tickets["K-1"].stage == "plan_review"


def test_when_only_one_planner_ran_the_other_runs(world):
    state, commands, runs, service = world
    commands.add_comment("K-1", "product", "Product plan")
    runs.record(AgentRunRecord("K-1", "in_refinement", "product", 1, 0, False, "o"))
    svc = service()
    svc.advance()
    assert state.tickets["K-1"].stage == "in_refinement" and plan(svc) == [("K-1", "in_refinement", "staff", None)]


def test_after_the_plan_is_approved_the_dev_agent_runs_and_not_before(world):
    state, commands, runs, service = world
    commands.add_comment("K-1", "staff", "Staff plan")
    commands.add_comment("K-1", "product", "Product plan")
    svc = service()
    assert plan(svc)[0][3] is not None                         # held back
    commands.record_note("K-1", "user", "plan_approved", json.dumps({"by": "user", "at": 100, "plan_at": 100}))
    assert plan(svc) == [("K-1", "ready_for_dev", "dev", None)] and svc.advance() == []


def test_a_plan_changed_after_it_was_approved_needs_a_new_approval(world):
    state, commands, runs, service = world
    commands.add_comment("K-1", "staff", "Staff plan")
    commands.add_comment("K-1", "product", "Product plan")
    commands.record_note("K-1", "user", "plan_approved", json.dumps({"by": "user", "at": 1, "plan_at": 50}))
    assert plan(service())[0][3] is not None                   # the plan was written at 100, the approval was for 50


def test_a_ticket_that_already_had_a_dev_run_is_not_pulled_back(world):
    state, commands, runs, service = world
    runs.record(AgentRunRecord("K-1", "in_dev", "dev", 1, 0, False, "o"))
    svc = service()
    assert svc.advance() == [] and plan(svc) == [("K-1", "ready_for_dev", "dev", None)]


@pytest.mark.parametrize("stage", ["in_dev", "pr_open", "pr_in_review", "ready_for_qa", "qa_approved", "dispatched"])
def test_a_ticket_past_dev_is_unaffected(world, stage):
    state, commands, runs, service = world
    state.tickets["K-1"].stage = stage
    assert service().advance() == []


def test_with_the_setting_off_a_ready_ticket_goes_straight_to_dev_as_before(world):
    state, commands, runs, service = world
    svc = service(plan_for_ready_tickets=False)
    assert svc.advance() == [] and plan(svc) == [("K-1", "ready_for_dev", "dev", None)]


def test_a_flagged_ticket_is_left_for_a_person(world):
    state, commands, runs, service = world
    commands.set_flag("K-1", "needs-human", "dev", "look")
    assert service().advance() == [] and state.tickets["K-1"].stage == "ready_for_dev"


def test_a_pass_while_paused_moves_nothing(world):
    state, commands, runs, service = world
    pause = MemoryPauseState()
    pause.pause("by hand", 1)
    svc = PipelineService(commands=commands, queries=MemoryBoardQueries(state), pause=pause, runs=runs, workspace=Workspace())
    assert svc.advance() == [] and state.tickets["K-1"].stage == "ready_for_dev"
