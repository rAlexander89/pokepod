"""Plan approval: staff's finished plan waits in plan_review for a person, who approves it or sends it back."""

import json

import pytest

from tests.fakes import MemoryBoardQueries, MemoryBoardState, MemoryBoardUnitOfWork
from pokepod.application.board.tickets import TicketCommands
from pokepod.application.delivery.plan import PLAN_APPROVED, PlanBlocked, PlanReview, limitations
from pokepod.application.execution.gateway import RunTools
from pokepod.bootstrap import build_event_bus
from pokepod.domain.board import stages
from pokepod.domain.board.moves import may_move
from pokepod.domain.delivery.roles import STAGE_ROLE
from pokepod.domain.shared.stage import WORKFLOW_ORDER, Stage

SPECIFIC = "Staff technical check: I could not open the transcript attachment, so it is not checked against the plan."


class Queries(MemoryBoardQueries):
    def __init__(self, state, comments=(), acceptance="it works"):
        super().__init__(state)
        self.comments, self.acceptance = list(comments), acceptance

    def ticket_detail(self, key):
        return {"ticket": {"key": key, "acceptance": self.acceptance}, "comments": self.comments, "events": []}


def comment(author, body, at):
    return {"author": author, "body": body, "created_at": at}


@pytest.fixture
def world():
    state = MemoryBoardState()
    state.add_ticket("K-1", "plan_review", summary="add search")
    commands = TicketCommands(lambda: MemoryBoardUnitOfWork(state), lambda: 100.0, build_event_bus())
    queries = Queries(state, [comment("product", "Old product plan", 10), comment("staff", "Old staff plan", 11),
                              comment("product", "Product: search by title", 20), comment("staff", SPECIFIC, 21),
                              comment("dev", "not a plan", 22), comment("user", "a person said hi", 23)])
    return state, commands, queries, PlanReview(commands=commands, queries=queries, clock=lambda: 100.0)


# --- the stage -----------------------------------------------------------------------------------------------------

def test_plan_review_is_a_stage_between_refinement_and_dev_and_every_list_knows_it():
    order = [str(s) for s in WORKFLOW_ORDER]
    assert order.index("in_refinement") + 1 == order.index("plan_review") and order.index("plan_review") + 1 == order.index("ready_for_dev")
    assert [str(s) for s in stages.STAGES] == order                      # the validation list, in workflow order
    from pokepod.domain.delivery.routing import STAGE_OWNERS
    from pokepod.entrypoints.web.pipeline import STAGE_INFO, ordered_stages
    from pokepod.entrypoints.web.viewmodels.pipeline import LANES
    assert all(s in STAGE_OWNERS and s in STAGE_INFO for s in order)
    assert [s["name"] for s in ordered_stages()] == order
    assert "plan_review" in [s for lane in LANES for s in lane[3]] and all(any(s in lane[3] for lane in LANES) for s in order)


def test_no_agent_owns_plan_review():
    assert STAGE_ROLE.get("plan_review") is None and Stage.PLAN_REVIEW not in STAGE_ROLE


def test_staff_may_send_a_plan_to_review_and_a_person_may_move_it_either_way():
    assert may_move("staff", "in_refinement", "plan_review")
    assert may_move("user", "plan_review", "ready_for_dev") and may_move("user", "plan_review", "in_refinement")
    for role in ("product", "dev", "pr_agent", "triage", "qa"):
        assert not may_move(role, "plan_review", "ready_for_dev"), role      # an agent cannot approve the plan
        assert not may_move(role, "plan_review", "in_refinement"), role
    assert not may_move("triage", "in_refinement", "ready_for_dev")           # nor skip the checkpoint around it
    assert may_move("triage", "in_dev", "ready_for_dev") and may_move("triage", "ready_for_qa", "in_refinement")


# --- the same Jira status as refinement -------------------------------------------------------------------------------

def test_plan_review_has_no_status_of_its_own_and_is_never_matched_from_a_jira_status():
    rows, problems = stages.map_project(["In refinement", "Ready for dev", "Dev in progress"])
    assert "plan_review" not in [r.stage for r in rows] and problems == []
    assert stages.stages_for("Plan review") == []                          # a Jira status never means plan_review
    assert stages.SHARES_STATUS_WITH[Stage.PLAN_REVIEW] == Stage.IN_REFINEMENT


def test_a_plan_review_ticket_asks_jira_for_refinements_status_and_a_sync_does_not_move_it(tmp_path):
    from tests.builders import PROJECT, board_over, migrated, payload, sync, ticket
    db = migrated(tmp_path)
    refinement = {**PROJECT, "statuses": PROJECT["statuses"] + [{"name": "In refinement", "category": "indeterminate"}]}
    with board_over(db) as b:
        sync(b.conn, payload(projects=[refinement], tickets=[ticket("ABC-1", status="In refinement")]))
        assert b.conn.execute("select stage from ticket").fetchone()[0] == "in_refinement"
        b.tickets.move_stage("ABC-1", "plan_review", "staff", "plan ready")
        from pokepod.adapters.persistence.sqlite.board import SqliteStageMappings
        mappings = SqliteStageMappings(b.conn)
        assert mappings.status_for("ABC", "plan_review") == mappings.status_for("ABC", "in_refinement") != None   # noqa: E711
        sync(b.conn, payload(projects=[refinement], tickets=[ticket("ABC-1", status="In refinement")]))   # Jira has not changed
        assert b.conn.execute("select stage from ticket").fetchone()[0] == "plan_review"


# --- staff's finish waits for a person --------------------------------------------------------------------------------

class Toolbox:  # RunTools only touches these for other tools
    pass


RECORDS = {"plan_steps": '{"steps": [{"category": "logic", "what": "add search", "files": []}]}',
           "work_log": '{"steps": [{"step": 1, "outcome": "done", "category": "logic", "what": "added", "files": []}]}'}


def tools(state, commands, queries, plan_approval, role="staff", notified=None):
    for kind, detail in RECORDS.items():  # the plan and Dev's account are on the ticket, as a hand-off requires
        commands.record_note("K-1", role, kind, detail)
    return RunTools(role=role, key="K-1", commands=commands, queries=queries, toolbox=Toolbox(), app=None,
                    plan_approval=plan_approval, notify=(lambda m, s: notified.append((m, s))) if notified is not None else None)


def test_with_plan_approval_on_staffs_finish_goes_to_plan_review_not_dev_and_the_person_is_told(world):
    state, commands, queries, plan = world
    state.tickets["K-1"].stage = "in_refinement"
    told = []
    out = tools(state, commands, queries, True, notified=told).move_ticket("ready_for_dev", "plan agreed")
    assert out["moved_to"] == "plan_review" and "plan approval is on" in out["note"]
    assert state.tickets["K-1"].stage == "plan_review" and told == [("K-1: the plan is ready for you to approve", "plan_review")]


def test_asking_for_plan_review_directly_works_the_same(world):
    state, commands, queries, plan = world
    state.tickets["K-1"].stage = "in_refinement"
    assert tools(state, commands, queries, True).move_ticket("plan_review", "plan agreed") == {"moved_to": "plan_review"}


def test_with_plan_approval_off_staff_sends_the_ticket_straight_to_dev_as_before(world):
    state, commands, queries, plan = world
    state.tickets["K-1"].stage = "in_refinement"
    told = []
    out = tools(state, commands, queries, False, notified=told).move_ticket("ready_for_dev", "plan agreed")
    assert out == {"moved_to": "ready_for_dev"} and state.tickets["K-1"].stage == "ready_for_dev" and told == []


def test_only_staffs_move_is_redirected(world):
    state, commands, queries, plan = world
    state.tickets["K-1"].stage = "in_dev"
    assert tools(state, commands, queries, True, role="dev").move_ticket("pr_open", "done")["moved_to"] == "pr_open"


# --- what the person sees --------------------------------------------------------------------------------------------

def test_the_plan_is_the_newest_product_and_staff_comments_and_says_what_could_not_be_checked(world):
    state, commands, queries, plan = world
    p = plan.plan("K-1")
    assert [(c["role"], c["body"]) for c in p["comments"]] == [("product", "Product: search by title"), ("staff", SPECIFIC)]
    assert p["plan_at"] == 21 and p["acceptance"] == "it works"
    assert [r for r, _ in p["limitations"]] == ["staff"] and "could not open the transcript" in p["limitations"][0][1]


@pytest.mark.parametrize("text, found", [
    ("I could not open the attachment.", True), ("Couldn't read the transcript.", True), ("This part is not checked.", True),
    ("Unable to access the repo.", True), ("Everything was checked and it reads fine.", False), ("", False)])
def test_a_limitation_the_agent_reported_is_found(text, found):
    assert bool(limitations(text)) is found


# --- the person decides -------------------------------------------------------------------------------------------------

def test_approving_needs_a_confirm_and_sends_the_ticket_to_dev_recording_who_and_for_which_plan(world):
    state, commands, queries, plan = world
    with pytest.raises(PlanBlocked, match="explicit confirm"):
        plan.approve("K-1", confirm=False)
    assert state.tickets["K-1"].stage == "plan_review"
    plan.approve("K-1", confirm=True)
    assert state.tickets["K-1"].stage == "ready_for_dev"
    assert json.loads(commands.last_note("K-1", PLAN_APPROVED)) == {"by": "user", "at": 100, "plan_at": 21}
    assert plan.approval("K-1")["plan_at"] == 21


def test_a_note_given_with_the_approval_is_a_comment_the_dev_agent_reads(world):
    state, commands, queries, plan = world
    plan.approve("K-1", confirm=True, note="  keep it to the title field only ")
    bodies = [c["body"] for c in state.comments]
    assert bodies == ["Note on the approved plan: keep it to the title field only"]
    assert state.tickets["K-1"].stage == "ready_for_dev"


def test_requesting_changes_needs_text_returns_the_ticket_to_refinement_and_leaves_a_comment(world):
    state, commands, queries, plan = world
    with pytest.raises(PlanBlocked, match="say what should change"):
        plan.request_changes("K-1", "   ")
    assert state.tickets["K-1"].stage == "plan_review"
    plan.request_changes("K-1", "the plan ignores the mobile layout")
    assert state.tickets["K-1"].stage == "in_refinement"
    assert state.comments[-1]["body"] == "Plan changes requested: the plan ignores the mobile layout"
    assert commands.last_note("K-1", PLAN_APPROVED) is None                       # nothing was approved


def test_only_a_ticket_waiting_for_plan_approval_can_be_approved_or_sent_back(world):
    state, commands, queries, plan = world
    state.tickets["K-1"].stage = "in_dev"
    with pytest.raises(PlanBlocked, match="not waiting for a plan"):
        plan.approve("K-1", confirm=True)
    with pytest.raises(PlanBlocked, match="not waiting for a plan"):
        plan.request_changes("K-1", "x")
    with pytest.raises(PlanBlocked, match="no ticket"):
        plan.approve("K-9", confirm=True)


def test_after_an_approval_a_new_round_of_refinement_needs_a_new_approval(world):
    state, commands, queries, plan = world
    plan.approve("K-1", confirm=True)
    assert state.tickets["K-1"].stage == "ready_for_dev"
    state.tickets["K-1"].stage = "in_refinement"                  # review feedback sent it back to refinement
    queries.comments.append(comment("staff", "New plan after the feedback", 90))
    tools(state, commands, queries, True).move_ticket("ready_for_dev", "new plan agreed")
    assert state.tickets["K-1"].stage == "plan_review"            # not straight to dev on the old approval
    assert plan.plan("K-1")["plan_at"] == 90 and plan.approval("K-1")["plan_at"] == 21   # the approval was for the old plan
    plan.approve("K-1", confirm=True)
    assert plan.approval("K-1")["plan_at"] == 90


def test_moving_into_plan_review_sends_nothing_to_jira_because_the_status_has_not_changed(tmp_path):
    from tests.builders import PROJECT, board_over, migrated, payload, sync, ticket
    db = migrated(tmp_path)
    refinement = {**PROJECT, "statuses": PROJECT["statuses"] + [{"name": "In refinement", "category": "indeterminate"}]}
    with board_over(db) as b:
        sync(b.conn, payload(projects=[refinement], tickets=[ticket("ABC-1", status="In refinement")]))
        b.tickets.move_stage("ABC-1", "plan_review", "staff", "plan ready")
        planned = b.outbox.plan({"ABC-1": {"status": "In refinement", "transitions": []}})
    assert planned["send"] == [] and planned["decided"] == {"skipped": 1}
