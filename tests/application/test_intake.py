"""Intake is step 0: it decides which planners and reviews a new ticket needs, and the flow follows."""
import pytest

from pokepod.bootstrap import Overrides
from pokepod.domain.board.events import approvals_at, perf_review_needed
from pokepod.domain.delivery import intake
from pokepod.domain.execution.agent_run import RunResult
from tests.builders import make_container, make_repo, payload, set_stage, sync, ticket


class Agents:
    def __init__(self, decision):
        self.decision, self.ran, self.prompts, self.container = decision, [], {}, None

    def run(self, request):
        key, role = request.worktree.name, str(request.role)
        self.ran.append((role, request.model))
        self.prompts[role] = request.prompt
        request.run_dir.mkdir(parents=True, exist_ok=True)
        if role == "intake" and self.decision:
            tools(self.container, role, key, lambda t: t.record_intake(*self.decision))
        return RunResult(0, False, request.run_dir / "output.jsonl", None, None)


def tools(container, role, key, call):
    from pokepod.application.execution.gateway import RunTools
    with container.session() as s:
        return call(RunTools(role=role, key=key, commands=s.tickets, queries=s.queries, toolbox=None, app=None))


def world(tmp_path, decision=None, stage="in_refinement"):
    agents = Agents(decision)
    container = make_container(tmp_path, repo=make_repo(tmp_path / "repo"), overrides=Overrides(agent_runner=agents),
                               intake=True, usage_prediction=False)
    agents.container = container
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", stage)
    return container, agents


def do(container, fn):
    with container.session() as s:
        return fn(s)


def next_role(container):
    return do(container, lambda s: s.pipeline(container.settings()).next_role("ABC-1"))


def run(container, role):
    do(container, lambda s: s.passes(container.settings()).run_agent(role, "ABC-1"))


def stage(container):
    return do(container, lambda s: str(s.tickets.get("ABC-1").stage))


class Tasks:
    def __init__(self):
        self.started = []

    def busy(self):
        return False

    def start(self, label, work):
        self.started.append(label)
        work()
        return True


def test_a_new_ticket_goes_to_intake_before_any_planner_even_in_manual(tmp_path):
    container, agents = world(tmp_path, (True, True, "both are needed", True))
    assert next_role(container) == "intake"
    tasks = Tasks()
    do(container, lambda s: s.cycle(container.settings(), tasks).run_once(jira_changed=False))
    assert tasks.started == ["intake for ABC-1"] and agents.ran[0][0] == "intake"
    assert next_role(container) == "product"
    do(container, lambda s: s.cycle(container.settings(), tasks).run_once(jira_changed=False))
    assert len(tasks.started) == 1  # once per ticket


@pytest.mark.parametrize("decision, first", [((False, True, "backend only", True), "staff"),
                                             ((True, False, "existing endpoint", True), "product")])
def test_a_skipped_planner_gives_its_turn_to_the_other_who_is_told(tmp_path, decision, first):
    container, agents = world(tmp_path, decision)
    run(container, "intake")
    assert next_role(container) == first
    run(container, first)
    assert next_role(container) == first and "Intake decided this ticket needs no" in agents.prompts[first]


def test_with_neither_planner_the_note_is_the_plan_and_a_person_still_approves(tmp_path):
    container, _ = world(tmp_path, (False, False, "Fix billing.py line 40: call total(), not totl().", False),
                         stage="ready_for_dev")
    run(container, "intake")
    assert stage(container) == "plan_review"
    plan = do(container, lambda s: s.plan_review().plan("ABC-1"))
    assert [c["role"] for c in plan["comments"]] == ["intake"] and "line 40" in plan["comments"][0]["body"]
    do(container, lambda s: s.plan_review().approve("ABC-1", confirm=True))
    assert stage(container) == "ready_for_dev" and next_role(container) == "dev"


def test_sending_the_plan_back_brings_both_planners(tmp_path):
    container, _ = world(tmp_path, (False, False, "a plan", True))
    run(container, "intake")
    do(container, lambda s: s.plan_review().request_changes("ABC-1", "think harder"))
    assert next_role(container) == "product"
    planned = do(container, lambda s: intake.route(s.tickets.history("ABC-1")))
    assert planned["product"] and planned["staff"]


def test_product_may_finish_the_plan_only_when_staff_was_skipped(tmp_path):
    container, _ = world(tmp_path, (True, True, "both", True))
    run(container, "intake")
    with pytest.raises(PermissionError, match="Staff reviews this ticket"):
        tools(container, "product", "ABC-1", lambda t: t.move_ticket("plan_review", "done"))
    (tmp_path / "b").mkdir()
    other, _ = world(tmp_path / "b", (True, False, "no staff", True))
    run(other, "intake")
    with pytest.raises(ValueError, match="record the plan first"):
        tools(other, "product", "ABC-1", lambda t: t.move_ticket("plan_review", "criteria and approach written"))
    tools(other, "product", "ABC-1", lambda t: t.record_plan([{"category": "ui", "what": "move the button"}]))
    tools(other, "product", "ABC-1", lambda t: t.move_ticket("plan_review", "criteria and approach written"))
    assert stage(other) == "plan_review"


def test_intake_that_never_decides_steps_aside(tmp_path):
    container, _ = world(tmp_path, decision=None)
    for _ in range(3):
        assert next_role(container) == "intake"
        run(container, "intake")
    assert next_role(container) == "product"


def test_a_skipped_performance_review_is_not_waited_for_and_staff_may_change_it(tmp_path):
    container, _ = world(tmp_path, (False, True, "docs only", False))
    run(container, "intake")
    history = do(container, lambda s: s.tickets.history("ABC-1"))
    assert not perf_review_needed(history) and "perf_review" in approvals_at(history, "abc")
    tools(container, "staff", "ABC-1", lambda t: t.set_performance_review(True, "it adds a query in a loop"))
    history = do(container, lambda s: s.tickets.history("ABC-1"))
    assert perf_review_needed(history) and "perf_review" not in approvals_at(history, "abc")
    with pytest.raises(PermissionError):
        tools(container, "dev", "ABC-1", lambda t: t.set_performance_review(False, "I would rather not"))


def test_after_pr_review_a_ticket_with_no_performance_review_goes_to_qa():
    from pokepod.domain.delivery.pipeline import AdvanceFacts, advance_move
    facts = dict(stage="pr_in_review", head="a" * 40, approved_at_head=frozenset({"pr_review"}))
    assert advance_move(AdvanceFacts(**facts)).to_stage == "ready_for_perf_review"
    assert advance_move(AdvanceFacts(**facts, perf_review=False)).to_stage == "ready_for_qa"
