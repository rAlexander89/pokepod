"""View models: what each screen shows and can do, tested without HTTP."""
import pytest

from tests.builders import migrated, backlog_ticket, board_over, make_container, payload, sprint, sync, ticket
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.rendering import render_to_string
from pokepod.entrypoints.web.viewmodels.base import ViewModel
from pokepod.entrypoints.web.viewmodels.board import (
    BacklogViewModel, BoardViewModel, ItemViewModel, OutboxViewModel, group_by_stage,
)
from pokepod.entrypoints.web.viewmodels.links import CheckViewModel, LinksPanelViewModel, LinksViewModel
from pokepod.entrypoints.web.viewmodels.pipeline import CardViewModel, ColumnViewModel, PipelineViewModel
from pokepod.entrypoints.web.viewmodels.now import NowViewModel
from pokepod.entrypoints.web.viewmodels.runs import RunStatusViewModel
from pokepod.entrypoints.web.viewmodels.ticket import TicketViewModel


@pytest.fixture
def seeded(tmp_path, repo):
    """A container over a board with two sprint tickets (one flagged) and one backlog ticket."""
    container = make_container(tmp_path, repo=repo)
    with board_over(migrated(tmp_path)) as b:
        b.apply(payload(tickets=[ticket("ABC-1"), ticket("ABC-2", status="Dev in progress")],
                        comments=[{"ticket_key": "ABC-1", "jira_comment_id": "c1", "author": "Ana",
                                   "body": "Keep the old endpoint.", "created": 1}]))
        b.apply(payload(kind="backlog", tickets=[backlog_ticket("ABC-9", assignee_name="Pat Tester")]))
        b.tickets.set_flag("ABC-1", "needs-human", "dev", "scope unclear")
    return container


def test_a_view_model_binds_its_fields_and_itself_to_its_template():
    card = CardViewModel(key="ABC-1", stage="in_dev", summary="s", state={"running": None})
    bound = card.bindings()
    assert bound["t"] is card and bound["vm"] is card and bound["stage"] == "in_dev"
    column = ColumnViewModel(stage="in_dev", label="In development", owner="Dev")
    assert column.bindings()["col"] is column

    class Plain(ViewModel):
        template = "x.html"
        active = "tab"

        def __init__(self):
            self.visible, self._hidden = 1, 2  # a name with a leading underscore is not bound

    plain = Plain()
    assert plain.bindings() == {"visible": 1, "vm": plain, "active": "tab"}


def test_the_board_groups_tickets_in_workflow_order_and_reports_the_sync(seeded):
    vm = BoardViewModel.load(seeded)
    assert [stage for stage, _ in vm.groups] == ["ready_for_dev", "in_dev"] and vm.total == 2
    assert vm.sync["run"]["kind"] == "active" and vm.sync["stale"] is True  # synced at the fixed test time, long ago


def test_group_by_stage_puts_unmapped_tickets_last():
    rows = [{"key": "A", "stage": None}, {"key": "B", "stage": "in_dev"}, {"key": "C", "stage": "backlog"}]
    assert [(s, [r["key"] for r in rs]) for s, rs in group_by_stage(rows)] == [
        ("backlog", ["C"]), ("in_dev", ["B"]), ("(unmapped)", ["A"])]


def test_the_backlog_shows_initials_and_a_stage_label(seeded):
    vm = BacklogViewModel.load(seeded, sent=True)
    assert vm.sent is True and [t["key"] for t in vm.tickets] == ["ABC-9"]
    assert vm.tickets[0]["initials"] == "PT" and vm.tickets[0]["stage_label"] == "To do" and vm.tickets[0]["stage_title"] == "Pokepod: To do" and vm.tickets[0]["world"] == "pokepod"
    assert vm.active_sprint["id"] == "101"


def test_an_unknown_ticket_has_no_view_model(seeded):
    assert ItemViewModel.load(seeded, "NOPE-1") is None and TicketViewModel.load(seeded, "NOPE-1") is None
    item = ItemViewModel.load(seeded, "ABC-1")
    assert item.in_active_sprint and item.sprint_name == "Sprint 101" and item.comments[0]["author"] == "Ana"


def test_the_ticket_page_knows_its_flag_and_who_would_run_next(seeded):
    vm = TicketViewModel.load(seeded, "ABC-1", notice="hello")
    assert vm.flag_reason == "scope unclear" and vm.next_role is None and vm.notice == "hello"
    assert TicketViewModel.load(seeded, "ABC-2").next_role == "dev"


def test_answering_a_flag_comments_and_clears_it_but_an_empty_answer_does_nothing(seeded):
    TicketViewModel.answer(seeded, "ABC-1", "   ")
    assert TicketViewModel.load(seeded, "ABC-1").ticket["flag_list"] == ["needs-human"]
    TicketViewModel.answer(seeded, "ABC-1", "Use /login.")
    vm = TicketViewModel.load(seeded, "ABC-1")
    assert vm.ticket["flag_list"] == [] and vm.comments[-1]["body"] == "Answering: scope unclear\n\nUse /login."


def test_sending_a_ticket_back_needs_an_allowed_stage_and_a_reason(seeded):
    TicketViewModel.send_back(seeded, "ABC-2", "deployed", "nope")  # not a stage you can send back to
    TicketViewModel.send_back(seeded, "ABC-2", "pr_open", "   ")  # no reason
    assert TicketViewModel.load(seeded, "ABC-2").ticket["stage"] == "in_dev"
    TicketViewModel.send_back(seeded, "ABC-2", "ready_for_qa", "missing a test")  # the user may move anything
    vm = TicketViewModel.load(seeded, "ABC-2")
    assert vm.ticket["stage"] == "ready_for_qa" and vm.comments[-1]["body"] == "Sent back to ready_for_qa: missing a test"


def test_the_pipeline_page_has_a_column_per_stage_with_flagged_cards_explained(seeded):
    vm = PipelineViewModel.load(seeded)
    stages = [c.stage for c in vm.columns]
    assert stages[0] == "backlog" and stages[-1] == "done" and len(stages) == 13
    assert stages[stages.index("in_refinement") + 1] == "plan_review" and stages[stages.index("plan_review") + 1] == "ready_for_dev"
    ready = next(c for c in vm.columns if c.stage == "ready_for_dev")
    card = ready.tickets[0]
    assert (card.key, card.flag_list, card.flag_reason, card.role) == ("ABC-1", ["needs-human"], "scope unclear", None)
    assert "scope unclear" in render_to_string(card) and "Clear flag" in render_to_string(card)
    assert vm.queued == 0 and vm.paused is False and vm.access is True


def test_outbox_retry_ignores_an_item_that_cannot_be_retried(seeded):
    OutboxViewModel.retry(seeded, 999)  # no such item: no error
    assert OutboxViewModel.load(seeded).items == []


def test_the_links_panel_reports_a_bad_repo_and_keeps_what_it_has(tmp_path):
    container = make_container(tmp_path)
    vm = LinksPanelViewModel.add_repo(container, "api", "/srv/api")
    assert vm.error is None and [r.name for r in vm.repos] == ["api"]
    again = LinksPanelViewModel.add_repo(container, "BAD NAME", "/x")
    assert "repo name must be" in again.error and [r.name for r in again.repos] == ["api"]
    assert LinksPanelViewModel.add_board(container, "jira", "12", " mine ").boards[0].label == "mine"
    assert "numeric board id" in LinksPanelViewModel.add_board(container, "jira", "abc", "").error
    assert LinksPanelViewModel.remove_repo(container, "api").repos == []
    assert LinksViewModel.load(container).template == "links.html"


def test_checking_links_reports_each_repo_and_board(tmp_path, repo):
    container = make_container(tmp_path, repo=repo)
    container_cfg = container.config()
    container_cfg.add_board("jira", "12")
    container.save_config(container_cfg)

    class Reader:
        def check_board(self, board):
            return type("R", (), {"ok": False, "detail": "no credentials"})()

    rows = CheckViewModel.run(container, Reader()).rows
    assert [(r.kind, r.name, r.ok) for r in rows] == [("repo", "app", True), ("board (jira)", "12", False)]


def test_a_run_that_does_not_exist_has_no_view_model_and_cannot_be_decided(tmp_path):
    container = make_container(tmp_path)
    assert RunStatusViewModel.load(container, "nope") is None
    assert RunStatusViewModel.decide(container, "nope", True) is None


def test_a_readonly_checkbox_setting_shows_checked_and_cannot_be_changed(tmp_path):
    from pokepod.entrypoints.web.rendering import templates
    html = templates.get_template("settings.html").render(
        message="", failed=False, boxes=[{"key": "k", "plugin": "p", "title": "T", "help": "", "status": "", "fields": [
            {"name": "only_mine", "label": "Only my tickets", "kind": "checkbox", "placeholder": "", "help": "h",
             "readonly": True, "value": "yes"}]}])
    assert "checked" in html and "disabled" in html and 'name="only_mine"' not in html and "fixed" in html


def test_a_card_says_the_review_state_and_how_many_comments_wait():
    from pokepod.domain.delivery import review
    from pokepod.entrypoints.web.viewmodels.pipeline import review_text

    class Commands:
        def __init__(self, notes): self.notes = notes
        def last_note(self, key, kind): return self.notes.get(kind)

    assert review_text(Commands({}), "K-1") == ""  # no pull request
    notes = {"pr": "https://h/p/1"}
    assert review_text(Commands(notes), "K-1") == ""  # nothing read yet
    notes[review.STATE] = review.encode({"state": "OPEN", "decision": "CHANGES_REQUESTED", "approvals": 1})
    assert review_text(Commands(notes), "K-1") == "changes requested, 1 approval"
    notes[review.ITEMS] = review.encode([{"key": "a"}, {"key": "b"}])
    assert review_text(Commands(notes), "K-1") == "changes requested, 1 approval; 2 comments waiting for an answer"
    notes[review.HANDLED] = review.encode(["a"])
    assert review_text(Commands(notes), "K-1").endswith("1 comment waiting for an answer")


def test_a_long_comment_expands_in_history_to_its_full_text_even_when_the_event_kept_less(seeded):
    body = "agent: pr_review\n" + "Correction: the ticket is NOT approved. " * 15 + "\nLast line asked for the key."
    with seeded.session() as s:
        s.tickets.add_comment("ABC-2", "pr_review", body)
    import sqlite3
    with sqlite3.connect(seeded.db_path) as conn:  # an old event kept only 200 characters
        conn.execute("update ticket_event set detail = substr(detail, 1, 200) where kind = 'comment'")
    vm = TicketViewModel.load(seeded, "ABC-2")
    event = next(e for e in vm.events if e["kind"] == "comment")
    assert len(event["detail"]) == 200 and event["body"] == body
    html = render_to_string(vm)
    assert html.count('class="more"') >= 2  # History and Comments use the same control
    assert "Show more" in html and "Show less" in html and "Last line asked for the key." in html
    assert "agent: pr_review" in html  # the full text keeps its metadata lines


def test_a_short_comment_has_no_show_more_control(seeded):
    with seeded.session() as s:
        s.tickets.add_comment("ABC-2", "dev", "Short note.")
    html = render_to_string(TicketViewModel.load(seeded, "ABC-2"))
    assert "Short note." in html and 'class="more"' not in html


def test_the_activity_log_links_ticket_keys_and_escapes_everything_else():
    from pokepod.entrypoints.web import activity
    from pokepod.entrypoints.web.viewmodels.pipeline import ActivityViewModel
    activity.log("ABC-1: <script>alert(1)</script> and (ABC-2), but not xABC-3")
    html = render_to_string(ActivityViewModel.load())
    assert '<a href="/sprints/ticket/ABC-1">ABC-1</a>: &lt;script&gt;alert(1)&lt;/script&gt;' in html
    assert '(<a href="/sprints/ticket/ABC-2">ABC-2</a>)' in html
    assert "<script>" not in html and "/sprints/ticket/ABC-3" not in html


def test_the_running_job_carries_its_ticket_and_role_for_the_tile_to_link():
    import threading
    from pokepod.entrypoints.web import activity
    from pokepod.entrypoints.web.viewmodels.pipeline import ActivityViewModel
    gate = threading.Event()
    assert activity.start("ZZZ-7 dev", gate.wait, ticket="ZZZ-7", role="dev")
    try:
        snap = activity.snapshot()
        assert snap["running"] == "ZZZ-7 dev" and snap["ticket"] == "ZZZ-7" and snap["role"] == "dev"
        html = render_to_string(ActivityViewModel.load())
        assert 'data-ticket="ZZZ-7"' in html and 'data-role="dev"' in html
        assert '<a href="/sprints/ticket/ZZZ-7">ZZZ-7</a> dev' in html
    finally:
        gate.set()


# --- the dashboard's Now ------------------------------------------------------------------------------------------

def _job(key, role, started=1_700_000_000):
    return {"label": f"{key} {role}", "ticket": key, "role": role, "started_at": started, "kind": "run"}


def test_now_lists_each_running_agent_with_its_ticket_and_start_time():
    vm = NowViewModel.build(jobs=[_job("ABC-1", "dev"), _job("ABC-2", "pr_review")], now=1_700_000_130)
    assert [(l["who"], l["key"]) for l in vm.lines] == [("Dev", "ABC-1"), ("PR review", "ABC-2")]
    assert vm.lines[0]["since"].startswith("started ") and vm.lines[0]["since"].endswith("(2m ago)")
    assert vm.headline == "2 agents working" and vm.crew_status == "2 working" and not vm.note
    assert {a["name"]: a["keys"] for a in vm.crew if a["keys"]} == {"Dev": ["ABC-1"], "PR review": ["ABC-2"]}
    html = render_to_string(vm)
    assert 'href="/sprints/ticket/ABC-1"' in html and "pr_review" not in html
    assert 'href="/sprints/ticket/ABC-2"' in render_to_string(vm, "_crew.html")


def test_now_never_says_idle_while_a_pass_or_the_pr_agent_runs():
    sweep = {"label": "auto pass", "ticket": "", "role": "", "started_at": 1_700_000_000, "kind": "pass"}
    vm = NowViewModel.build(jobs=[sweep, _job("ABC-1", "pr_agent")], now=1_700_000_000)
    assert [l["who"] for l in vm.lines] == ["PR agent"] and vm.crew_status == "1 working" and vm.headline == "1 agent working"
    assert [a["keys"] for a in vm.crew if a["name"] == "PR agent"] == [["ABC-1"]]
    assert NowViewModel.build(jobs=[sweep], now=1).crew_status == "busy"


def test_now_idle_says_what_the_next_pass_picks_up():
    actions = [{"key": "ABC-9", "role": "dev", "skipped": "dev is busy"}, {"key": "ABC-2", "role": "qa", "skipped": None}]
    vm = NowViewModel.build(jobs=[], now=1, actions=actions)
    assert vm.note == "Next pass picks up:" and vm.note_label == "Idle" and vm.upcoming == [{"key": "ABC-2", "role": "QA"}]
    assert vm.headline == "Autopilot: on" and vm.crew_status == "idle" and vm.crew_note == "Nothing is blocked."
    assert "Run a pass would pick up" in NowViewModel.build(jobs=[], now=1, actions=actions, auto_run=False).note


@pytest.mark.parametrize("kw, note", [
    (dict(actions=[]), "Nothing to do: no ticket is waiting for an agent."),
    (dict(actions=[], needs=2), "Nothing to do: 2 tickets wait for you."),
    (dict(actions=[{"key": "ABC-1", "role": "qa", "skipped": "waiting for ABC-2 to be finished"}]),
     "Nothing to do: ABC-1: waiting for ABC-2 to be finished"),
    (dict(access=False), "Nothing will run: Claude Code access is off. Turn it on in Settings."),
    (dict(has_repo=False), "Nothing will run: no repo is linked. Add one under Settings."),
])
def test_now_idle_with_nothing_says_why(kw, note):
    vm = NowViewModel.build(jobs=[], now=1, **kw)
    assert vm.note == note and vm.upcoming == []


def test_now_says_when_work_is_paused_even_while_a_run_finishes():
    vm = NowViewModel.build(jobs=[], now=1, paused_since=1_700_000_000, actions=[])
    assert vm.note.startswith("Since ") and vm.note_label == "Paused" and vm.headline.startswith("Paused since ") and vm.crew_status == "paused"
    assert vm.crew_note == "Work is paused: nothing new starts."
    vm = NowViewModel.build(jobs=[_job("ABC-1", "dev")], now=1_700_000_000, paused_since=1_700_000_000)
    assert vm.headline.endswith("1 agent still working") and vm.note.startswith("Since ") and vm.crew_status == "1 working"


def test_the_dashboard_marks_the_running_card_and_puts_it_first(seeded, monkeypatch):
    monkeypatch.setattr(activity, "jobs", lambda: [_job("ABC-2", "dev")])
    page = PipelineViewModel.load(seeded)
    card = next(c for col in page.columns for c in col.tickets if c.key == "ABC-2")
    assert card.running == "Dev" and card.idle is None and page.now.lines[0]["key"] == "ABC-2"
    html = render_to_string(card)
    assert "card clickable running" in html and "Running: Dev" in html and "Next:" not in html


def test_a_running_card_sorts_to_the_top_of_its_column(seeded, monkeypatch):
    with board_over(seeded.db_path) as b:
        b.apply(payload(tickets=[ticket("ABC-1"), ticket("ABC-2", status="Dev in progress"),
                                 ticket("ABC-3", status="Dev in progress")]))
    monkeypatch.setattr(activity, "jobs", lambda: [_job("ABC-3", "dev")])
    page = PipelineViewModel.load(seeded)
    column = next(col for col in page.columns if any(c.key == "ABC-3" for c in col.tickets))
    assert column.tickets[0].key == "ABC-3" and len(column.tickets) > 1
