from pokepod.application.delivery import workflow
from pokepod.domain.board.moves import may_move
from pokepod.domain.delivery import pipeline as rules
from pokepod.domain.execution import agent_run
from pokepod.domain.shared.stage import Stage, WORKFLOW_ORDER


def ticket(key="ABC-1", stage="ready_for_qa", flags=("needs-human",), sprint="active"):
    return rules.PassTicket(key, stage, tuple(flags), None, sprint)


def test_triage_picks_up_a_flag_an_agent_raised():
    out = rules.plan_triage([ticket()], {"ABC-1": rules.TriageFacts(flag_reason="could not open the modal")})
    assert [(a.key, a.role, a.stage) for a in out] == [("ABC-1", "triage", "ready_for_qa")]


def test_triage_leaves_a_flag_the_user_set_alone():
    assert rules.plan_triage([ticket()], {"ABC-1": rules.TriageFacts(flagged_by_a_person=True)}) == []


def test_triage_looks_at_a_flag_once():
    assert rules.plan_triage([ticket()], {"ABC-1": rules.TriageFacts(triaged_since_flag=True)}) == []


def test_triage_ignores_tickets_that_are_not_stuck_on_work():
    for stage in ("backlog", "qa_approved", "ready_to_dispatch", "dispatched", "done"):
        assert rules.plan_triage([ticket(stage=stage)], {"ABC-1": rules.TriageFacts()}) == []
    assert rules.plan_triage([ticket(flags=())], {"ABC-1": rules.TriageFacts()}) == []
    assert rules.plan_triage([ticket(sprint="closed")], {"ABC-1": rules.TriageFacts()}) == []


def test_triage_may_send_a_ticket_back_but_never_forward():
    assert may_move("triage", Stage.READY_FOR_QA, Stage.IN_DEV)
    assert may_move("triage", Stage.READY_FOR_DEV, Stage.IN_REFINEMENT)
    assert not may_move("triage", Stage.READY_FOR_QA, Stage.DISPATCHED)
    assert not may_move("triage", Stage.IN_DEV, Stage.DONE)
    assert not may_move("triage", Stage.IN_DEV, Stage.IN_DEV)


def test_the_workflow_is_described_from_the_code_for_every_stage():
    described = [d["stage"] for d in workflow.describe()]
    assert described == [str(s) for s in WORKFLOW_ORDER]
    qa = workflow.stage_context("ready_for_qa")
    assert qa["runs"] == ["qa"] and "in_dev" in qa["next"] and "qa_approved" in qa["next"]
    assert workflow.runners("in_refinement") == ("product", "staff")
    assert workflow.stage_context(None)["stage"] is None


def test_the_triage_report_places_the_failure_and_counts_sends_back():
    detail = {"ticket": {"key": "ABC-1", "stage": "ready_for_qa", "flags": '["needs-human"]'},
              "events": [{"kind": "flag", "actor": "qa", "detail": "modal would not open"},
                         {"kind": "stage", "actor": "triage"}]}
    text = agent_run.triage_report(detail, [], 0, ("qa",))
    assert "stage ready_for_qa" in text and "set by qa: modal would not open" in text
    assert "1 time(s) of 3" in text and "Roles that run at this stage: qa" in text


def test_triage_picks_up_a_ticket_idle_after_a_run_that_gave_no_verdict():
    idle = rules.TriageFacts(idle_after_run=True)
    out = rules.plan_triage([ticket(stage="pr_open", flags=())], {"ABC-1": idle})
    assert [(a.key, a.role) for a in out] == [("ABC-1", "triage")]
    assert rules.plan_triage([ticket(stage="pr_open", flags=())], {"ABC-1": rules.TriageFacts()}) == []
    done = rules.TriageFacts(idle_after_run=True, triaged_since_flag=True)
    assert rules.plan_triage([ticket(stage="pr_open", flags=())], {"ABC-1": done}) == []


def test_a_triage_run_is_not_the_stages_last_run():
    from pokepod.domain.execution import run_history as rh
    runs = [rh.AgentRunRecord("A-1", "ready_for_qa", "triage", 300, 0, False, ""),
            rh.AgentRunRecord("A-1", "ready_for_qa", "qa", 100, 0, False, "")]
    work = rh.without_triage(runs)
    assert [r.role for r in work] == ["qa"]
    assert rh.last_run(work, "ready_for_qa").started_at == 100
