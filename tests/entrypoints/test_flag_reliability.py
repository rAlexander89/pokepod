"""A flag reaches the person, and their answer reaches the agent: nothing is dropped, cleared unread or silently ignored."""
from urllib.parse import unquote

from pokepod.application.execution.gateway import RunTools
from pokepod.domain.execution import agent_run
from pokepod.domain.execution.run_history import AgentRunRecord

import pytest

from tests.entrypoints.test_flag_cards import build, panel


def tools(container, role, fn):
    with container.session() as s:
        return fn(RunTools(role=role, key="ABC-1", commands=s.tickets, queries=s.queries, toolbox=None, app=None))


def ask(container, summary, kind="question", flag="needs-human", role="dev"):
    return tools(container, role, lambda t: t.flag_ticket(flag, kind, summary, "Say which." if kind == "question" else ""))


def post(client, path, **data):
    r = client.post(f"/sprints/ticket/ABC-1/{path}", data=data, follow_redirects=False)
    assert r.status_code == 303
    return unquote(r.headers["location"])


def flags(container):
    with container.session() as s:
        return list(s.tickets.get("ABC-1").flags)


def alerts(container):
    return [n["message"] for n in container.notices().open_notices() if n["kind"] in ("error", "warning")]


def test_the_next_run_reads_the_question_with_the_answer(tmp_path):
    container, client = build(tmp_path, "in_dev")
    ask(container, "How old is old?")
    assert "Answer sent" in post(client, "answer", answer="Two years")
    with container.session() as s:
        brief = agent_run.brief(s.queries.ticket_detail("ABC-1"), "dev")
    assert "Answering: How old is old? (Asked: Say which.)" in brief and "Two years" in brief


def test_a_second_question_is_kept_shown_and_alerted_and_the_same_one_is_not_doubled(tmp_path):
    container, client = build(tmp_path, "in_dev")
    ask(container, "First thing?")
    assert ask(container, "Second thing?") == {"flagged": "needs-human"}
    assert "already_open" in ask(container, "Second thing?")
    page = panel(client)
    assert "Second thing?" in page and "Also waiting for you" in page and "First thing?" in page
    assert any("Second thing?" in a for a in alerts(container))
    post(client, "answer", answer="Both fine")
    assert flags(container) == [] and alerts(container) == []


@pytest.mark.parametrize("kind", ["question", "unsafe", "external"])
def test_triage_cannot_clear_what_waits_for_the_person(tmp_path, kind):
    container, _ = build(tmp_path, "in_dev")
    ask(container, "A person must see this.", kind)
    with pytest.raises(ValueError, match="waits for the person"):
        tools(container, "triage", lambda t: t.clear_flag("needs-human", "moving on"))
    assert flags(container) == ["needs-human"] and alerts(container)


def test_triage_still_clears_a_stuck_flag_an_agent_can_get_past(tmp_path):
    container, _ = build(tmp_path, "in_dev")
    ask(container, "The run looked at the wrong page.", "stuck")
    tools(container, "triage", lambda t: t.clear_flag("needs-human", "wrong page"))
    assert flags(container) == [] and alerts(container) == []


def test_sending_back_clears_the_flag_and_a_refusal_says_why(tmp_path):
    container, client = build(tmp_path)
    ask(container, "Which age?")
    assert "say what is wrong" in post(client, "send-back", to="in_dev", reason="  ")
    assert flags(container) == ["needs-human"]
    assert "Sent back" in post(client, "send-back", to="in_dev", reason="Use two years")
    with container.session() as s:
        t = s.tickets.get("ABC-1")
    assert str(t.stage) == "in_dev" and list(t.flags) == [] and alerts(container) == []


def test_a_blocked_flag_alerts(tmp_path):
    container, _ = build(tmp_path)
    ask(container, "The worktree is missing.", "stuck", flag="blocked")
    assert any("The worktree is missing." in a for a in alerts(container))


def test_odd_input_is_answered_in_words(tmp_path):
    container, client = build(tmp_path)
    ask(container, "Which age?")
    assert "empty" in post(client, "answer", answer="   \n ")
    assert flags(container) == ["needs-human"]
    r = client.post("/sprints/ticket/NOPE-9/answer", data={"answer": "hi"}, follow_redirects=False)
    assert r.status_code == 303 and "no ticket" in unquote(r.headers["location"])
    post(client, "flag/clear")
    assert "no longer flagged" in post(client, "answer", answer="late answer")


def test_an_answer_from_an_old_page_does_not_clear_a_question_nobody_read(tmp_path):
    container, client = build(tmp_path)
    ask(container, "First thing?")
    ask(container, "Second thing?")
    assert "new question arrived" in post(client, "answer", answer="yes", seen="First thing?")
    assert flags(container) == ["needs-human"]
    assert "Answer sent" in post(client, "answer", answer="no", seen="Second thing?")


def test_answering_leaves_the_persons_own_flag_and_clearing_takes_all(tmp_path):
    container, client = build(tmp_path)
    with container.session() as s:
        s.tickets.set_flag("ABC-1", "blocked", "user", "waiting for legal")
    ask(container, "Which age?")
    assert "still on" in post(client, "answer", answer="Two")
    assert flags(container) == ["blocked"]
    ask(container, "And the region?")
    post(client, "flag/clear")
    assert flags(container) == []


def fail_three_times(container, at):
    with container.session() as s:
        for i in range(3):
            s.agent_runs.record(AgentRunRecord("ABC-1", "in_dev", "dev", at + i, 1, False, "x"))


def test_three_failed_runs_flag_the_ticket_and_an_answer_gives_fresh_tries(tmp_path):
    container, client = build(tmp_path, "in_dev")
    with container.session() as s:
        s.conn.execute("update sprint set state = 'active'")
        s.conn.commit()
    fail_three_times(container, 1000)

    def plan():
        with container.session() as s:
            return [a for a in s.pipeline(container.settings()).plan_pass() if a.key == "ABC-1"]

    first = plan()
    assert first and first[0].flag_needs_human and "run limit" in first[0].skipped
    ask(container, "stand-in for the harness flag")
    post(client, "answer", answer="The test database is running now.")
    again = plan()
    assert again and not again[0].skipped
