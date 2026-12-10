"""Plan, work, QA plan and review: what each role must record, and the two agents that read it."""

import pytest

from pokepod.domain.delivery import worklog
from tests.application.test_intake import next_role, run, stage, tools, world

PLAN = [{"category": "investigation", "what": "read how search works"}, {"category": "logic", "what": "match on title"}]
WORK = [{"step": 1, "outcome": "not_needed", "what": "the function was obvious", "why": "it is one line"},
        {"step": 2, "outcome": "done", "what": "matched on title", "files": ["search.py"]},
        {"step": 0, "outcome": "added", "category": "tests", "what": "a test for it", "why": "the plan had none"}]
OVERALL = "better_way"


def test_a_work_log_answers_every_planned_step():
    planned = worklog.plan(PLAN)
    with pytest.raises(ValueError, match="plan step 1"):
        worklog.work(WORK[1:], planned, overall=OVERALL)
    with pytest.raises(ValueError, match="step 0"):
        worklog.work([{"step": 1, "outcome": "added", "what": "x"}], planned, overall=OVERALL)
    log = worklog.work(WORK, planned, overall=OVERALL)
    assert [s["category"] for s in log["steps"]] == ["investigation", "logic", "tests"]
    with pytest.raises(ValueError, match="category"):
        worklog.plan([{"category": "vibes", "what": "x"}])


def test_the_numbers_show_what_was_planned_and_not_needed():
    planned = worklog.plan(PLAN)
    judged = worklog.review("too_big", "step 1 changed nothing", [{"step": 1, "judgement": "not_needed"}], planned=planned)
    numbers = worklog.summarize([{worklog.PLAN: planned, worklog.WORK: worklog.work(WORK, planned, overall=OVERALL), worklog.REVIEW: judged}])
    by_kind = {c["id"]: c for c in numbers["categories"]}
    assert by_kind["investigation"]["not_needed"] == 1 and by_kind["investigation"]["judged_not_needed"] == 1
    assert by_kind["tests"]["added"] == 1 and numbers["verdicts"]["too_big"] == 1


def test_dev_records_its_work_before_the_ticket_goes_to_review(tmp_path):
    container, _ = world(tmp_path, (False, True, "staff only", True))
    with container.session() as s:
        s.tickets.move_stage("ABC-1", "in_refinement", "user", "go")
        s.tickets.move_stage("ABC-1", "ready_for_dev", "user", "go")
        s.tickets.move_stage("ABC-1", "in_dev", "dev", "start")
    with pytest.raises(ValueError, match="record your work first"):
        tools(container, "dev", "ABC-1", lambda t: t.move_ticket("pr_open", "done"))
    with pytest.raises(PermissionError):
        tools(container, "qa", "ABC-1", lambda t: t.record_work([{"step": 0, "outcome": "added", "category": "ui", "what": "x", "why": "y"}], overall="better_way"))


def test_qa_gets_a_plan_first_and_answers_every_check(tmp_path):
    container, agents = world(tmp_path)
    with container.session() as s:
        for to in ("in_refinement", "ready_for_dev", "in_dev", "pr_open", "ready_for_perf_review", "ready_for_qa"):
            s.tickets.move_stage("ABC-1", to, "user", "go")
    assert next_role(container) == "qa_planner"
    tools(container, "qa_planner", "ABC-1", lambda t: t.record_qa_plan([{"category": "ui", "what": "it shows", "how": "open /"}]))
    assert next_role(container) == "qa"
    with pytest.raises(ValueError, match="record the results first"):
        tools(container, "qa", "ABC-1", lambda t: t.move_ticket("in_dev", "broken"))
    tools(container, "qa", "ABC-1", lambda t: t.record_qa_results([{"check": 1, "outcome": "failed", "what": "blank"}]))
    tools(container, "qa", "ABC-1", lambda t: t.move_ticket("in_dev", "broken"))
    assert stage(container) == "in_dev"


def test_a_qa_planner_that_records_nothing_steps_aside(tmp_path):
    container, _ = world(tmp_path)
    with container.session() as s:
        for to in ("in_refinement", "ready_for_dev", "in_dev", "pr_open", "ready_for_perf_review", "ready_for_qa"):
            s.tickets.move_stage("ABC-1", to, "user", "go")
    for _ in range(2):
        run(container, "qa_planner")
    assert next_role(container) == "qa"


def test_only_a_merged_ticket_with_records_is_reviewed_and_only_once(tmp_path):
    container, _ = world(tmp_path)

    def due():
        with container.session() as s:
            return s.pipeline(container.settings()).next_review()
    tools(container, "staff", "ABC-1", lambda t: t.record_plan(PLAN))
    assert due() is None
    with container.session() as s:
        s.tickets.record_note("ABC-1", "harness", "pr_ended", "closed")
    assert due() is None
    with container.session() as s:
        s.tickets.record_note("ABC-1", "harness", "pr_ended", "merged")
    assert due() == "ABC-1"
    tools(container, "retro", "ABC-1", lambda t: t.record_review("right_sized", "both steps were needed"))
    assert due() is None


def test_the_records_show_on_the_ticket_and_the_tokens_page(tmp_path):
    from fastapi.testclient import TestClient

    from pokepod.entrypoints.web.app import create_app
    container, _ = world(tmp_path)
    tools(container, "staff", "ABC-1", lambda t: t.record_plan(PLAN))
    tools(container, "dev", "ABC-1", lambda t: t.record_work(WORK, overall=OVERALL))
    tools(container, "qa_planner", "ABC-1", lambda t: t.record_qa_plan([{"category": "ui", "what": "it shows", "how": "open /"}]))
    tools(container, "qa", "ABC-1", lambda t: t.record_qa_results([{"check": 1, "outcome": "passed"}]))
    tools(container, "retro", "ABC-1", lambda t: t.record_review("too_big", "step 1 was not needed",
                                                               [{"step": 1, "judgement": "not_needed"}], ["nothing"], "useful"))
    client = TestClient(create_app(config_path=container.config_path, db_path=container.db_path, webhook_token="t",
                                   plugins=container.plugins))
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Plan and work" in page and "Bigger than needed" in page and "match on title" in page
    assert "plan_steps" not in page and "&#34;steps&#34;" not in page
    numbers = client.get("/usage").text
    assert "Plan against work" in numbers and "QA planner" in numbers and "Investigation" in numbers
    with container.session() as s:
        s.conn.execute("insert into agent_run (key, stage, role, started_at, exit_code, timed_out, output_path) "
                       "values ('ABC-1', 'in_dev', 'dev', 1, 0, 0, 'log')")
        s.conn.commit()
    sprint = container.usage_log().run_usage()[0].sprint
    assert "How each ticket went" in client.get(f"/usage/sprint/{sprint}").text
    one = client.get("/usage/ABC-1").text
    assert "Plan and work" in one and "match on title" in one
    assert client.post("/settings/work-checks", data={"qa_planner": "yes"}, follow_redirects=False).status_code == 303
    assert container.settings().qa_planner and not container.settings().work_review


def test_what_is_shared_has_counts_and_listed_words_only():
    import json

    from pokepod.domain.execution import prediction as rules
    secret = "SECRET-customer-name"
    planned = worklog.plan([{"category": "logic", "what": secret, "files": [secret]}])
    found = {worklog.PLAN: planned,
             worklog.WORK: worklog.work([{"step": 1, "outcome": "done", "what": secret, "files": [secret]}], planned, secret, "followed"),
             worklog.QA_PLAN: worklog.qa_plan([{"category": "ui", "what": secret, "how": secret}], secret),
             worklog.REVIEW: worklog.review("shortcut", secret, [{"step": 1, "judgement": "wrong", "why": secret}],
                                            [secret], "useful", planned)}
    shared = rules.telemetry_payload(rules.SAMPLE_ROW, worklog.public(
        {**found, worklog.PLAN: {**planned, "by": "staff"}}, {"qa": (1, 5), secret: (1, 1)}), True)
    assert secret not in json.dumps(shared) and shared["schema"] == 2 and shared["public"] is True
    assert shared["work"]["plan_by"] == "staff" and shared["work"]["agents"] == [{"agent": "qa", "runs": 1, "tokens": 5}]
    assert shared["work"]["kinds"] == [{"kind": "logic", "planner_planned": 1, "dev_done": 1, "dev_changed": 0,
                                       "dev_not_needed": 0, "dev_added": 0, "review_not_needed": 1}]
    first = rules.telemetry_payload(rules.SAMPLE_ROW)
    assert first["schema"] == 1 and "work" not in first and "public" not in first


def test_a_yes_to_the_first_wording_is_asked_again_before_anything_is_listed(tmp_path):
    container, _ = world(tmp_path)
    config = container.config()
    config.telemetry.consent, config.telemetry.consented_at = "yes", 5
    container.save_config(config)
    assert container.telemetry_unanswered() and container.settings().telemetry_share == ""
    container.set_telemetry_consent(True, public=False)
    s = container.settings()
    assert s.telemetry_share == "private" and s.telemetry_consented_at == 5 and not container.telemetry_unanswered()
    container.set_telemetry_consent(False)
    assert container.settings().telemetry_share == ""
