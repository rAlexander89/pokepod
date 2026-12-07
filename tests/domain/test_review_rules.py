"""The PR agent's rules as pure functions: the notes that carry a review round, the moves it may make, and when a pass
gives it a ticket."""

from pokepod.domain.board.moves import may_move
from pokepod.domain.delivery import review
from pokepod.domain.delivery.pipeline import IdleFacts, PassTicket, TicketFacts, idle_reason, is_candidate, plan_pass

A = {"key": "inline:1", "kind": "inline", "author": "sam", "body": "rename this", "path": "a.py", "line": 4}
B = {"key": "comment:2", "kind": "comment", "author": "lee", "body": "what about mobile?"}


def test_pending_is_what_was_read_less_what_was_handled():
    items = review.encode([A, B])
    assert [i["key"] for i in review.pending(items, None)] == ["inline:1", "comment:2"]
    handled = review.with_handled(None, ["inline:1"])
    assert [i["key"] for i in review.pending(items, handled)] == ["comment:2"]
    assert review.handled_keys(review.with_handled(handled, ["comment:2"])) == {"inline:1", "comment:2"}
    assert review.pending(None, None) == [] and review.pending("not json", "[") == []


def test_the_same_value_always_encodes_to_the_same_note():
    assert review.encode({"b": 1, "a": 2}) == review.encode({"a": 2, "b": 1})


def test_a_draft_is_good_only_for_the_commit_it_was_written_for():
    note = review.draft_note("abc", " T ", " body ")
    assert review.draft_for(note, "abc") == ("T", "body")
    assert review.draft_for(note, "def") is None and review.draft_for(None, "abc") is None
    assert review.draft_for(review.draft_note("abc", "", "b"), "abc") is None


def test_an_item_is_quoted_with_who_where_and_the_start_of_what_they_said():
    assert review.quote(A) == "sam on a.py:4: rename this"
    long = review.quote({**B, "body": "x " * 200}, 20)
    assert long.startswith("lee: x x x") and long.endswith("...")


def test_the_status_line_reads_the_state_in_a_few_words():
    assert review.status_line({}) == ""
    assert review.status_line({"state": "OPEN", "decision": "CHANGES_REQUESTED", "approvals": 1}) == "changes requested, 1 approval"
    assert review.status_line({"state": "OPEN", "decision": "APPROVED", "approvals": 2}) == "approved, 2 approvals"
    assert review.status_line({"state": "OPEN", "decision": "", "approvals": 0}) == "open"
    assert review.status_line({"state": "MERGED"}) == "merged"
    assert review.status_line({"state": "CLOSED"}) == "closed without merging"


def test_the_pr_agent_may_send_a_dispatched_ticket_back_to_refinement_and_nothing_else():
    assert may_move("pr_agent", "dispatched", "in_refinement")
    for frm, to in (("dispatched", "done"), ("dispatched", "in_dev"), ("ready_to_dispatch", "dispatched"),
                    ("dispatched", "ready_to_dispatch"), ("in_refinement", "ready_for_dev")):
        assert not may_move("pr_agent", frm, to), (frm, to)


def t(key, stage, flags=(), sprint="closed"):
    return PassTicket(key, stage, tuple(flags), None, sprint)


def test_the_pr_agent_runs_only_where_there_is_work_and_whatever_the_sprint():
    tickets = [t("K-1", "dispatched"), t("K-2", "dispatched"), t("K-3", "ready_to_dispatch"), t("K-4", "dispatched", ["needs-human"])]
    facts = {"K-1": TicketFacts(pr_work=True), "K-2": TicketFacts(pr_work=False), "K-3": TicketFacts(pr_work=True),
             "K-4": TicketFacts(pr_work=True)}
    plan = plan_pass([x for x in tickets if is_candidate(x)], facts)
    assert [(a.key, a.role) for a in plan] == [("K-1", "pr_agent"), ("K-3", "pr_agent")]


def test_a_run_limit_stops_the_pr_agent_for_a_person():
    plan = plan_pass([t("K-1", "dispatched")], {"K-1": TicketFacts(pr_work=True, failed_in_a_row=3)})
    assert plan[0].skipped and "needs a human" in plan[0].skipped


def idle(stage, **kw):
    return idle_reason(IdleFacts(stage=stage, flags=(), sprint_state="closed", paused=False, role="pr_agent", **kw))


def test_a_ticket_with_nothing_for_the_pr_agent_says_what_it_is_waiting_for():
    assert "Waiting for reviewers" in idle("dispatched")["why"]
    assert "dispatch" in idle("ready_to_dispatch")["why"]
    assert idle("dispatched", pr_work=True) is None
    assert "3 runs in a row" in idle("dispatched", pr_work=True, failed_in_a_row=3)["why"]
