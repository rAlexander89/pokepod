"""The pipeline's decisions as pure functions: no database, git, or clock."""
from pokepod.domain.delivery.pipeline import (
    AdvanceFacts, IdleFacts, Move, PassTicket, TicketFacts, advance_move, idle_reason, paused_move, plan_pass,
    work_order,
)

HEAD = "abcdef1234567890"


def test_pr_review_decisions():
    for stage in ("pr_open", "pr_in_review"):
        assert advance_move(AdvanceFacts(stage, head=HEAD)) is None
        ok = AdvanceFacts(stage, head=HEAD, approved_at_head=frozenset({"pr_review"}))
        assert advance_move(ok) == Move("ready_for_perf_review", "PR review approved at abcdef12")
    assert advance_move(AdvanceFacts("pr_open", head=None, approved_at_head=frozenset({"pr_review"}))) is None


def test_a_kicked_back_prerequisite_pauses_the_dependent():
    assert paused_move("K-1") == Move("ready_for_dev", "paused: prerequisite K-1 was sent back to dev")


def t(key, stage, order=None, flags=(), sprint="active"):
    return PassTicket(key, stage, tuple(flags), order, sprint)


def test_work_order_is_in_development_first_then_sprint_order_then_key():
    ordered = work_order([t("K-3", "ready_for_dev"), t("K-2", "ready_for_dev", 2), t("K-1", "ready_for_dev", 1),
                          t("K-9", "in_dev")])
    assert [x.key for x in ordered] == ["K-9", "K-1", "K-2", "K-3"]


def facts(**kw):
    return TicketFacts(**kw)


def test_one_dev_at_a_time_and_a_ready_ticket_waits_for_its_prerequisites():
    tickets = [t("K-1", "in_dev"), t("K-2", "ready_for_dev", 1), t("K-3", "pr_open")]
    plan = plan_pass(tickets, {"K-1": facts(), "K-2": facts(), "K-3": facts()})
    assert [(a.key, a.role, a.skipped) for a in plan] == [
        ("K-1", "dev", None), ("K-2", "dev", "dev is busy with K-1"), ("K-3", "pr_review", None)]

    tickets = [t("K-2", "ready_for_dev", 1), t("K-4", "ready_for_dev", 2)]
    plan = plan_pass(tickets, {"K-2": facts(unmet_blockers=("K-7",)), "K-4": facts()})
    assert [(a.key, a.skipped) for a in plan] == [("K-2", "waiting for K-7 to be finished"), ("K-4", None)]

    plan = plan_pass([t("K-2", "ready_for_dev", 1), t("K-4", "ready_for_dev", 2)], {"K-2": facts(), "K-4": facts()})
    assert [(a.key, a.skipped) for a in plan] == [("K-2", None), ("K-4", "dev is busy with K-2")]


def test_flagged_inactive_sprint_and_finished_tickets_are_left_out():
    tickets = [t("K-1", "pr_open", flags=("needs-human",)), t("K-2", "pr_open", sprint="closed"),
               t("K-3", "pr_open"), t("K-4", "done"), t("K-5", "in_dev")]
    plan = plan_pass(tickets, {"K-3": facts(finished_and_unchanged=True), "K-5": facts()})
    assert [a.key for a in plan] == ["K-5"]


def test_refinement_alternates_and_stops_for_a_person_after_seven_rounds():
    tickets = [t("K-1", "in_refinement"), t("K-2", "in_refinement")]
    plan = plan_pass(tickets, {"K-1": facts(refinement_role="staff", product_rounds=3),
                               "K-2": facts(refinement_role="product", product_rounds=7)})
    assert (plan[0].role, plan[0].skipped, plan[0].flag_needs_human) == ("staff", None, False)
    assert plan[1].skipped == "7 refinement rounds without agreement; needs a human" and plan[1].flag_needs_human


def test_a_stage_that_failed_three_times_in_a_row_needs_a_human():
    plan = plan_pass([t("K-1", "pr_open")], {"K-1": facts(failed_in_a_row=3)})
    assert plan[0].skipped == "run limit reached for this stage; needs a human" and not plan[0].flag_needs_human
    assert plan[0].to_dict() == {"key": "K-1", "stage": "pr_open", "role": "pr_review",
                                 "skipped": "run limit reached for this stage; needs a human"}


def idle(**kw):
    base = dict(stage="in_dev", flags=(), sprint_state="active", paused=False, role="dev")
    return idle_reason(IdleFacts(**{**base, **kw}))


def test_idle_reasons_are_reported_in_priority_order():
    assert idle(stage=None) is None
    assert "paused" in idle(paused=True, flags=("blocked",), sprint_state="closed")["why"]
    assert "Flagged: blocked" in idle(flags=("blocked",), sprint_state="closed")["why"]
    assert idle(stage="done", role=None) is None
    assert "active sprint" in idle(sprint_state="closed")["why"]
    assert idle() is None


def test_idle_reasons_say_who_can_run_it():
    assert idle(stage="in_refinement", role="product", product_rounds=7) == {
        "why": "7 refinement rounds without agreement. A person has to decide.", "can_run": True}
    assert idle(failed_in_a_row=3)["can_run"] is True and "3 runs in a row failed" in idle(failed_in_a_row=3)["why"]
    waiting = idle(stage="ready_for_dev", unmet_blockers=("K-7", "K-8"))
    assert waiting == {"why": "Waiting for K-7, K-8 to be finished first.", "can_run": False}
    finished = idle(finished_and_unchanged=True)
    assert finished["can_run"] is True and "The dev agent finished its last run here" in finished["why"]
    assert idle(stage="ready_for_dev", finished_and_unchanged=True) is None


# --- how many runs at once ------------------------------------------------------------------------

from pokepod.domain.shared.concurrency import Limits, vet  # noqa: E402


def planned(plan):
    return [(a.key, a.role, a.skipped) for a in plan]


def test_the_defaults_plan_exactly_as_before_one_dev_and_the_same_message():
    tickets = [t("K-1", "in_dev"), t("K-2", "ready_for_dev", 1), t("K-3", "pr_open")]
    f = {"K-1": facts(), "K-2": facts(), "K-3": facts()}
    assert plan_pass(tickets, f, Limits(), ()) == plan_pass(tickets, f)
    assert planned(plan_pass(tickets, f))[1] == ("K-2", "dev", "dev is busy with K-1")


def test_two_ready_tickets_both_start_with_a_dev_limit_of_two_and_a_third_waits_naming_the_limit():
    limits = Limits(total=3, per_role={"dev": 2}, tests_safe=True)
    tickets = [t("K-1", "ready_for_dev", 1), t("K-2", "ready_for_dev", 2), t("K-3", "ready_for_dev", 3)]
    plan = plan_pass(tickets, {k: facts() for k in ("K-1", "K-2", "K-3")}, limits)
    assert [(a.key, a.skipped is None) for a in plan] == [("K-1", True), ("K-2", True), ("K-3", False)]
    assert "2 of 2 dev runs" in plan[2].skipped and "agents.max_concurrent.dev" in plan[2].skipped


def test_a_ticket_in_development_holds_a_dev_slot():
    limits = Limits(total=3, per_role={"dev": 2}, tests_safe=True)
    tickets = [t("K-1", "in_dev"), t("K-2", "ready_for_dev", 1), t("K-3", "ready_for_dev", 2)]
    plan = plan_pass(tickets, {k: facts() for k in ("K-1", "K-2", "K-3")}, limits)
    assert [a.skipped is None for a in plan] == [True, True, False]


def test_runs_already_in_flight_count_against_the_total_and_the_role():
    limits = Limits(total=2, per_role={"pr_review": 2}, tests_safe=True)
    tickets = [t("K-1", "pr_open"), t("K-2", "pr_open")]
    plan = plan_pass(tickets, {"K-1": facts(), "K-2": facts()}, limits, running=[("qa", "K-9")])
    assert [a.skipped is None for a in plan] == [True, False]
    assert plan[1].skipped.startswith("2 of 2 runs in flight") and "agents.max_concurrent_runs" in plan[1].skipped


def test_a_ticket_already_running_is_not_planned_twice():
    plan = plan_pass([t("K-1", "pr_open")], {"K-1": facts()}, Limits(total=3), running=[("pr_review", "K-1")])
    assert plan[0].skipped == "K-1 already has a run in flight"


def test_a_role_limit_counts_that_role_only():
    limits = Limits(total=4, per_role={"pr_review": 2}, tests_safe=True)
    tickets = [t(f"K-{i}", "pr_open", i) for i in (1, 2, 3)] + [t("K-4", "ready_for_qa", 4)]
    plan = plan_pass(tickets, {x.key: facts() for x in tickets}, limits)
    assert [a.skipped is None for a in plan] == [True, True, False, True]
    assert "pr_review" in plan[2].skipped


def test_related_tickets_never_run_together_whatever_the_limits_say():
    limits = Limits(total=5, per_role={"pr_review": 5}, tests_safe=True)
    tickets = [t("K-1", "pr_open", 1), t("K-2", "pr_open", 2), t("K-3", "pr_open", 3)]
    plan = plan_pass(tickets, {"K-1": facts(), "K-2": facts(related=("K-1",)), "K-3": facts()}, limits)
    assert [a.skipped is None for a in plan] == [True, False, True]
    assert "K-1" in plan[1].skipped and "same stack" in plan[1].skipped
    plan = plan_pass(tickets, {"K-1": facts(), "K-2": facts(related=("K-9",)), "K-3": facts()}, limits,
                     running=[("dev", "K-9")])
    assert plan[1].skipped is not None  # a related ticket's run in flight holds it back too


def test_while_tests_are_not_safe_in_parallel_one_run_at_a_time_uses_them():
    tickets = [t("K-1", "ready_for_qa", 1), t("K-2", "ready_for_perf_review", 2), t("K-3", "pr_open", 3)]
    f = {x.key: facts() for x in tickets}
    plan = plan_pass(tickets, f, Limits(total=3, per_role={"qa": 2}))
    assert [a.skipped is None for a in plan] == [True, False, True]  # the PR review does not run tests
    assert "not marked safe to run in parallel" in plan[1].skipped
    plan = plan_pass(tickets, f, Limits(total=3, tests_safe=True))
    assert [a.skipped is None for a in plan] == [True, True, True]


def test_a_per_role_limit_above_the_total_is_lowered_and_the_person_is_told():
    total, per_role, messages = vet(2, {"dev": 5, "qa": 1, "staff": 0, "triage": "x"})
    assert (total, per_role) == (2, {"dev": 2, "qa": 1})
    assert any("dev limit 5 is above the total 2" in m for m in messages) and len(messages) == 3
    assert Limits(total=2, per_role={"dev": 9}).limit_for("dev") == 2  # a hand-edited file cannot get past it either
    assert vet(0)[0] == 1 and vet("many")[0] == 1


def test_defaults_per_role():
    limits = Limits(total=3)
    assert [limits.limit_for(r) for r in ("dev", "perf_review", "performance", "qa", "pr_review")] == [1, 1, 1, 3, 3]
