"""The ticket page's status line and Run button, the two worlds (Pokepod and Jira/GitHub) named wherever a status shows,
the organization pull request panel, and the Sprints page's "Now" column."""

import pytest
from fastapi.testclient import TestClient

from tests.builders import board_over, migrated, payload, set_stage, sync, ticket
from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Container
from pokepod.domain.execution.run_history import AgentRunRecord
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web import pipeline as p
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.viewmodels.status import comment_source, event_source, last_result, now_cell, role_of_running, status_line


def line(**kw):
    base = dict(key="ABC-1", stage="ready_for_dev", flags=[], flag_reason="", next_role="dev", idle=None, running=None,
                started_at=None, other_running=None, paused=False, access=True, pr_url="", review="", pr_ended=None)
    return status_line(**{**base, **kw})


# --- one status line -----------------------------------------------------------------------------------------------

def test_a_ticket_waiting_for_its_agent_says_so_and_offers_to_run_it_named_for_the_role():
    s = line()
    assert s["kind"] == "agent" and s["text"] == "Waiting for the Dev agent (next pass)" and s["role"] == "dev"
    assert s["run"] == {"label": "Run Dev agent", "enabled": True, "why_not": "", "href": "", "link": ""}


def test_a_running_agent_is_named_with_its_start_time_and_what_is_next_and_nothing_to_press():
    s = line(running="ABC-1 qa", started_at=1_700_000_000, now=1_700_000_130)
    assert s["kind"] == "running" and s["role"] == "qa" and s["run"] is None and s["result"] is None
    assert s["text"].startswith("Running now: QA agent, started ") and s["text"].endswith("(2m ago)")
    assert s["next"] == "Next: PokeRun, when this finishes"


@pytest.mark.parametrize("role, kw, says", [
    ("product", {}, "Next: Staff, when this finishes"),
    ("staff", {}, "Next: you approve the plan, once product and staff agree"),
    ("staff", {"plan_approval": False}, "Next: Dev, once product and staff agree"),
    ("dev", {}, "Next: PR review, when this finishes"),
    ("pr_review", {}, "Next: Performance review, when this finishes"),
    ("perf_review", {}, "Next: QA, when this finishes"),
    ("pr_agent", {"stage": "ready_to_dispatch"}, "Next: you dispatch the pull request"),
    ("pr_agent", {"stage": "dispatched"}, "Next: the org reviews"),
    ("dev", {"flags": ["needs-human"]}, "Next: you answer the flag"),
    ("dev", {"paused": True}, "Next: nothing new starts until you resume work"),
])
def test_what_is_next_while_an_agent_runs(role, kw, says):
    s = line(running=f"ABC-1 {role}", **kw)
    assert s["next"] == says and s["run"] is None and "_" not in s["text"] + s["next"]


def test_the_running_job_of_another_ticket_is_not_this_tickets_run():
    assert role_of_running("ABC-10 dev", "ABC-1") is None and role_of_running("jira sync", "ABC-1") is None
    s = line(running=None, other_running="ABC-2 pr_review")
    assert s["kind"] == "agent" and s["run"]["enabled"] is False
    assert s["run"]["why_not"] == "the PR review agent on ABC-2 is running. It can start when that finishes."
    assert line(other_running="jira sync")["run"]["why_not"].startswith("jira sync is running.")


@pytest.mark.parametrize("kw, text, why", [
    (dict(paused=True), "work is paused", "work is paused. Press Resume work"),
    (dict(access=False), "agents are off", "Claude Code access is off. Turn it on in Settings."),
    (dict(idle={"why": "Not in an active sprint, so no agent picks it up.", "can_run": False}),
     "Nothing to do: Not in an active sprint", "Move it into the sprint"),
    (dict(idle={"why": "Waiting for ABC-2 to be finished first.", "can_run": False}),
     "Waiting for ABC-2", "ABC-2 is not finished"),
])
def test_a_blocked_run_says_why_and_what_to_do(kw, text, why):
    s = line(**kw)
    assert text in s["text"] and s["run"]["enabled"] is False and why in s["run"]["why_not"]


def test_nothing_to_run_is_not_called_cannot_run():
    for kw in (dict(stage="ready_to_dispatch", next_role=None), dict(stage="backlog", next_role=None),
               dict(stage="dispatched", next_role=None, pr_url="https://h/p/1")):
        assert line(**kw)["run"] is None


def _run(role="qa", code=0, ended=1_700_000_040, timed_out=False, started=1_700_000_000):
    return AgentRunRecord("ABC-1", "ready_for_qa", role, ended, code, timed_out, f"/r/runs/ABC-1/{role}-{started}/output.jsonl")


def test_a_finished_run_shows_its_result_and_where_the_output_is():
    ok = last_result([_run(), _run(code=1)])
    assert ok == {"ok": True, "text": "Done: QA agent, ok (took 40 s)", "href": "#live-output"}
    assert last_result([_run("pr_review", code=1)]) == {"ok": False, "text": "Failed: PR review agent (exit 1)", "href": "#live-output"}
    assert last_result([_run(code=None, timed_out=True)])["text"] == "Failed: QA agent (timed out)"
    assert last_result([_run(ended=1_700_000_125)])["text"] == "Done: QA agent, ok (took 2 min 5 s)"
    assert last_result([AgentRunRecord("ABC-1", "x", "qa", 5, 0, False, "/o")])["text"] == "Done: QA agent, ok"
    assert last_result([]) is None
    assert line(result=ok)["result"] == ok and line(result=ok)["run"]["enabled"] is True
    assert line(result=ok, running="ABC-1 dev")["result"] is None
    assert line(result=ok, stage="done", next_role=None)["result"] is None


def test_a_finished_run_with_nothing_changed_says_so_and_can_be_run_by_hand():
    s = line(next_role="dev", idle={"why": "The dev agent finished its last run here and nothing has changed since.", "can_run": True})
    assert s["kind"] == "idle" and s["text"].startswith("Nothing to do:") and s["run"]["enabled"] is True


def test_plan_review_and_done_and_a_closed_pull_request_have_no_run_button():
    assert "approve the plan" in line(stage="plan_review", next_role=None)["text"] and line(stage="plan_review", next_role=None)["run"] is None
    assert line(stage="done", next_role=None)["text"].startswith("Done") and line(stage="done", next_role=None)["run"] is None
    closed = line(stage="in_dev", pr_url="https://h/p/1", pr_ended="closed")
    assert "closed without merging" in closed["text"] and closed["run"] is None


def test_a_dispatched_ticket_waits_for_the_org_and_gives_its_review_state():
    s = line(stage="dispatched", next_role=None, pr_url="https://h/p/1", review="changes requested, 1 approval")
    assert s["kind"] == "org" and s["text"] == "Waiting for the org (pull request open). changes requested, 1 approval."
    again = line(stage="dispatched", next_role="pr_agent", pr_url="https://h/p/1")
    assert again["kind"] == "agent" and "Waiting for the PR agent to answer the reviewers" == again["text"]


def test_a_stage_no_agent_works_says_nothing_to_do():
    s = line(stage="backlog", next_role=None)
    assert s["kind"] == "idle" and "no agent works on this stage" in s["text"] and s["run"] is None


# --- the Sprints page's Now column -------------------------------------------------------------------------------------

@pytest.mark.parametrize("kw, cell", [
    (dict(stage="in_dev", flags=[], running_role="dev"), ("Running · Dev", "active")),
    (dict(stage="pr_open", flags=[], running_role="pr_review"), ("Running · PR review", "active")),
    (dict(stage="pr_open", flags=[], running_role=None, next_role="pr_review"), ("Next · PR review", "neutral")),
    (dict(stage="ready_for_dev", flags=[], running_role=None, next_role="dev", access=False), ("Next · Dev", "warn")),
    (dict(stage="in_dev", flags=["needs-human"], running_role=None, next_role="dev"), ("You · clear flag", "warn")),
    (dict(stage="plan_review", flags=[], running_role=None), ("You · approve plan", "warn")),
    (dict(stage="ready_to_dispatch", flags=[], running_role=None), ("You · dispatch PR", "warn")),
    (dict(stage="dispatched", flags=[], running_role=None), ("Org · review", "neutral")),
    (dict(stage="done", flags=[], running_role=None), None),
])
def test_the_now_column(kw, cell):
    got = now_cell(**kw)
    assert got is None if cell is None else (got["text"], got["state"]) == cell


# --- whose is it: Pokepod, Jira, GitHub -------------------------------------------------------------------------------------

def test_events_and_comments_carry_their_source():
    assert event_source({"actor": "sync", "kind": "stage"}) == "Jira"
    assert event_source({"actor": "outbox", "kind": "stage"}) == "Jira"
    assert event_source({"actor": "harness", "kind": "pr"}) == "GitHub"
    assert event_source({"actor": "harness", "kind": "pushed"}) == "GitHub"
    assert event_source({"actor": "staff", "kind": "stage"}) == "Pokepod" and event_source({"actor": "user", "kind": "comment"}) == "Pokepod"
    assert comment_source({"origin": "jira", "author": "Ana"}) == "Jira"
    assert comment_source({"origin": "agent", "author": "pr_agent"}) == "GitHub"
    assert comment_source({"origin": "agent", "author": "dev"}) == "Pokepod"


def test_every_stage_has_a_label_a_world_and_a_chip_that_names_its_owner():
    from pokepod.domain.shared.stage import WORKFLOW_ORDER
    for stage in WORKFLOW_ORDER:
        label, _owner = p.STAGE_INFO[str(stage)]
        chip = p.stage_chip(str(stage))
        assert chip.startswith(("Pokepod: ", "GitHub: ")) and chip.endswith(label) and not chip.startswith("Stage")
        assert p.world_of(str(stage)) == ("external" if str(stage) in ("dispatched", "done") else "pokepod")
        assert p.world_tone(str(stage)) == ("sand" if p.world_of(str(stage)) == "external" else "lav")


def test_the_two_ambiguous_stages_display_as_internal_review_and_as_with_the_org():
    assert p.STAGE_INFO["pr_open"][0].startswith("Internal review") and p.STAGE_INFO["pr_in_review"][0] == "Internal review"
    assert p.STAGE_INFO["dispatched"][0] == "With the org (GitHub review)"
    assert all("PR in review" not in v[0] and v[0] != "PR dispatched" for v in p.STAGE_INFO.values())


def test_the_flow_strip_marks_the_next_step_whatever_the_stage():
    def states(stage):
        return {f["key"]: f["state"] for f in p.flow_states(stage, last_run_failed=False)}
    assert states("ready_for_dev")["dev_work"] == "next"                                  # waiting for dev: Dev is next
    assert states("in_dev")["pr_review"] == "next" and states("in_dev")["dev_work"] == "current"
    assert states("pr_in_review")["perf_code"] == "next"
    assert states("ready_to_dispatch")["org"] == "next"
    assert "next" not in states("done").values() and "next" not in states("dispatched").values()
    for stage in ("in_refinement", "plan_review", "ready_for_dev", "in_dev", "pr_open", "ready_for_qa", "ready_to_dispatch"):
        assert list(states(stage).values()).count("next") <= 1


# --- the pages ---------------------------------------------------------------------------------------------------------------

def build(tmp_path, stage="ready_for_dev", access=True, jira_status="Ready for dev", plan_first=False):
    db = migrated(tmp_path)
    with board_over(db) as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1", status=jira_status)]))
        set_stage(b.conn, "ABC-1", stage)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.set_claude_code_access(access)
    c.agents.plan_for_ready_tickets = plan_first   # most of these pages are about what a ticket that is ready for dev shows
    c.agents.intake = False  # and likewise past step 0: see test_intake.py
    cfgmod.save(c, cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), db, cfg


@pytest.fixture(autouse=True)
def nothing_running(monkeypatch):
    monkeypatch.setitem(activity._state, "running", None)
    monkeypatch.setitem(activity._state, "started_at", 0)


def test_the_ticket_page_has_one_status_line_and_a_run_button_named_for_the_role(tmp_path):
    client, db, cfg = build(tmp_path)
    page = client.get("/sprints/ticket/ABC-1").text
    assert page.count('class="statusline') == 1 and "Waiting for the Dev agent (next pass)" in page
    assert 'action="/agents/run/ABC-1"' in page and ">Run Dev agent</button>" in page
    assert "Run Dev agent</button>" in page and "disabled" not in page.split('action="/agents/run/ABC-1"')[1].split("</form>")[0]


def test_while_a_run_is_going_the_page_has_no_run_button_and_says_what_is_next(tmp_path, monkeypatch):
    client, db, cfg = build(tmp_path)
    monkeypatch.setitem(activity._state, "running", "ABC-1 dev")
    monkeypatch.setitem(activity._state, "started_at", 1_700_000_000)
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Running now: Dev agent, started" in page and "live output" in page and 'href="#live-output"' in page and 'id="live-output"' in page
    assert "Next: PR review, when this finishes" in page and 'class="sl-spin"' in page
    assert 'action="/agents/run/ABC-1"' not in page and "Cannot run" not in page
    monkeypatch.setitem(activity._state, "running", None)
    client.post("/agents/pause", follow_redirects=False)
    page = client.get("/sprints/ticket/ABC-1").text
    form = page.split('action="/agents/run/ABC-1"')[1].split("</form>")[0]
    assert "disabled" in form and "Cannot run: work is paused" in page


def test_the_started_banner_shows_only_while_the_run_does_and_goes_by_itself(tmp_path, monkeypatch):
    client, db, cfg = build(tmp_path)
    url = "/sprints/ticket/ABC-1?notice=Started the dev agent. Watching it here."
    assert "Watching it here" not in client.get(url).text            # nothing is running any more
    monkeypatch.setitem(activity._state, "running", "ABC-1 dev")
    page = client.get(url).text
    assert "Watching it here" in page and "data-transient" in page and "appears below" not in page


def test_the_ticket_page_shows_how_the_last_run_ended(tmp_path):
    client, db, cfg = build(tmp_path)
    with Container(db, cfg).session() as s:
        s.agent_runs.record(AgentRunRecord("ABC-1", "ready_for_dev", "dev", 1_700_000_040, 1, False,
                                           "/r/dev-1700000000/output.jsonl"))
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Failed: Dev agent (exit 1)" in page and '<a href="#live-output">output</a>' in page and 'id="live-output"' in page


def test_the_run_button_posts_to_the_one_run_handler_the_agents_page_uses(tmp_path):
    client, db, cfg = build(tmp_path)
    r = client.post("/agents/run/ABC-1", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sprints/ticket/ABC-1?notice=")


def test_a_flagged_ticket_says_it_waits_for_you_and_offers_the_answer_instead_of_a_disabled_run(tmp_path):
    client, db, cfg = build(tmp_path)
    with Container(db, cfg).session() as s:
        s.tickets.set_flag("ABC-1", "needs-human", "dev", "scope unclear")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Waiting for you: this ticket is flagged." in page and "Cannot run" not in page
    assert page.index('id="needs-you"') < page.index("scope unclear") < page.index("Send answer and clear flag")


def test_the_chips_name_their_owner_and_no_chip_says_only_stage(tmp_path):
    client, db, cfg = build(tmp_path, stage="pr_in_review", jira_status="In review")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Jira: In review" in page and "Pokepod: Internal review" in page
    assert ">Stage" not in page and "Stage: In Progress" not in page and "Stage: Dispatch" not in page
    assert 'class="chip" data-owner="jira"' in page and 'class="chip" data-owner="pokepod"' in page
    assert '<b class="chip-own">Jira</b>' in page and '<b class="chip-own">Pod</b>' in page          # standalone: labelled


def test_the_mapping_between_the_pokepod_stage_and_the_jira_status_is_shown_and_flags_a_disagreement(tmp_path):
    client, db, cfg = build(tmp_path, stage="in_dev", jira_status="Ready for dev")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Pokepod stage: In development" in page and "Jira status when sent: Dev in progress" in page
    assert "Jira says Ready for dev: they differ" in page
    (tmp_path / "b").mkdir()
    ok, db2, cfg2 = build(tmp_path / "b", stage="in_dev", jira_status="Dev in progress")
    assert "they differ" not in ok.get("/sprints/ticket/ABC-1").text


@pytest.mark.parametrize("stage, says", [
    ("in_dev", "No branch yet. The dev run creates it."),
    ("pr_in_review", "No internal branch: this ticket reached this stage without a dev run."),
    ("dispatched", "No internal branch: this ticket reached this stage without a dev run."),
])
def test_an_internal_branch_that_does_not_exist_is_explained_by_where_the_ticket_is(tmp_path, repo, stage, says):
    from tests.builders import make_container
    from pokepod.entrypoints.web.viewmodels.pr_card import PrCardViewModel
    container = make_container(tmp_path, repo=repo)
    with board_over(tmp_path / "pokepod.sqlite") as b:
        sync(b.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(b.conn, "ABC-1", stage)
    assert PrCardViewModel.load(container, "ABC-1").empty == says


def test_the_history_is_never_blank_and_says_how_the_ticket_got_here(tmp_path):
    client, db, cfg = build(tmp_path, stage="pr_in_review", jira_status="In review")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "No history." not in page and ("Set by sync" in page or "Moved " in page)


def test_each_event_and_comment_has_a_source_and_the_history_can_be_filtered(tmp_path):
    client, db, cfg = build(tmp_path)
    with Container(db, cfg).session() as s:
        s.tickets.move_stage("ABC-1", "in_dev", "dev", "dev pickup")
        s.tickets.record_note("ABC-1", "harness", "pr", "https://github.com/acme/app/pull/7")
        s.tickets.add_comment("ABC-1", "dev", "Started the work.")
    page = client.get("/sprints/ticket/ABC-1").text
    assert 'data-owner="pokepod"' in page and 'data-owner="github"' in page
    assert "All</a>" in page and "Pokepod (" in page and "GitHub (1)" in page
    only = client.get("/sprints/ticket/ABC-1?history=github").text
    history = only.split('id="ticket-history"')[1]
    assert "https://github.com/acme/app/pull/7" in history and "dev pickup" not in history
    assert "No jira events." in client.get("/sprints/ticket/ABC-1?history=jira").text.split('id="ticket-history"')[1]
    assert client.get("/sprints/ticket/ABC-1?history=nonsense").status_code == 200       # an unknown filter shows everything


def test_a_comment_that_reports_a_limitation_is_marked(tmp_path):
    client, db, cfg = build(tmp_path)
    with Container(db, cfg).session() as s:
        s.tickets.add_comment("ABC-1", "staff", "Staff check. I could not open the transcript attachment, so it is not checked.")
        s.tickets.add_comment("ABC-1", "product", "Everything was checked.")
    page = client.get("/sprints/ticket/ABC-1").text
    assert page.count("could not check something") == 1 and "could not open the transcript attachment" in page


def test_the_organization_pull_request_has_its_own_panel_apart_from_the_internal_one(tmp_path):
    client, db, cfg = build(tmp_path, stage="dispatched", jira_status="In review")
    assert "Organization pull request" not in client.get("/sprints/ticket/ABC-1").text and client.get("/sprints/ticket/ABC-1/org-pr").status_code == 404
    from pokepod.domain.delivery import review
    with Container(db, cfg).session() as s:
        s.tickets.record_note("ABC-1", "harness", "pr", "https://github.com/acme/app/pull/7")
        s.tickets.record_note("ABC-1", "harness", review.STATE, review.encode({
            "state": "OPEN", "decision": "CHANGES_REQUESTED", "approvals": 1, "ready": False,
            "blockers": ["changes requested by sam"], "policy": {"approvals": 2, "checks": ["build"], "threads": True}}))
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Internal pull request" in page and "Organization pull request" in page and "GitHub PR #7: " in page
    assert 'href="https://github.com/acme/app/pull/7"' in page
    org = client.get("/sprints/ticket/ABC-1/org-pr").text
    assert "GitHub PR #7" in org and "not yet" in org and "changes requested by sam" in org
    assert "2 approvals" in org and "checks: build" in org and "conversations resolved" in org and "never merges" in org


def test_the_sprints_page_splits_the_stage_into_pokepod_and_jira_and_says_what_is_happening_now(tmp_path, monkeypatch):
    client, db, cfg = build(tmp_path)
    page = client.get("/board/sprints/101").text
    assert "<th>Pokepod</th><th>Jira</th><th>Now</th>" in page and "Stage</th>" not in page
    assert 'title="Pokepod: Ready for dev"' in page and 'title="Jira: Ready for dev"' in page and "Next · Dev" in page
    assert 'class="chip-own"' not in page          # the column headers name the owner
    assert '<span class="muted">—</span>' in page and ">none<" not in page
    monkeypatch.setitem(activity._state, "running", "ABC-1 dev")
    assert "Running · Dev" in client.get("/board/sprints/101").text
    monkeypatch.setitem(activity._state, "running", "ABC-2 dev")
    page = client.get("/board/sprints/101").text
    assert "Running · Dev" not in page and "Next · Dev" in page          # another ticket's run says nothing here


def test_the_board_card_and_column_name_the_world(tmp_path):
    client, db, cfg = build(tmp_path, stage="dispatched", jira_status="In review")
    page = client.get("/agents").text
    assert "GitHub: With the org (GitHub review)" in page and "Jira and GitHub (external)" in page and "Pokepod (internal)" in page


# --- planning first (issue 23): what the ticket page says -------------------------------------------------------------------

def test_a_ready_ticket_with_no_plan_says_why_dev_has_not_started_and_offers_to_run_planning(tmp_path):
    client, db, cfg = build(tmp_path, plan_first=True)
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Waiting for planning: product and staff have not run yet" in page and "Nothing to do: Waiting" not in page
    assert "No plan yet. Product and staff have not run on this ticket." in page
    assert 'action="/sprints/ticket/ABC-1/plan/run"' in page and ">Run planning</button>" in page


def test_run_planning_sends_the_ticket_to_refinement_and_starts_the_next_agent(tmp_path):
    client, db, cfg = build(tmp_path, plan_first=True)
    r = client.post("/sprints/ticket/ABC-1/plan/run", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/sprints/ticket/ABC-1?notice=")
    with board_over(db) as b:
        assert b.conn.execute("select stage from ticket").fetchone()[0] == "in_refinement"


def test_the_plan_section_shows_both_findings_in_full_and_what_could_not_be_checked_whatever_the_stage(tmp_path):
    client, db, cfg = build(tmp_path, stage="in_dev")
    long_text = "Staff: " + "touch search.py and the tests. " * 20 + "I could not open the transcript attachment, so it is not checked."
    with Container(db, cfg).session() as s:
        s.tickets.add_comment("ABC-1", "product", "Product: search by title and key.\nSecond line of the plan.")
        s.tickets.add_comment("ABC-1", "staff", long_text)
    page = client.get("/sprints/ticket/ABC-1").text
    section = page.split('id="plan-so-far"')[1].split("</section>")[0]
    assert "Second line of the plan." in section and long_text in section             # in full, not one collapsed line
    assert "The plan is incomplete." in section and "could not open the transcript attachment" in section
    assert "No plan yet" not in page


def test_a_ticket_past_dev_with_no_planning_shows_no_plan_section_at_all(tmp_path):
    client, db, cfg = build(tmp_path, stage="pr_in_review")
    assert "plan-so-far" not in client.get("/sprints/ticket/ABC-1").text


def test_the_agent_runs_panel_lists_planning_runs_too(tmp_path):
    client, db, cfg = build(tmp_path, stage="plan_review")
    with Container(db, cfg).session() as s:
        s.agent_runs.record(AgentRunRecord("ABC-1", "in_refinement", "product", 10, 0, False, "/o"))
        s.agent_runs.record(AgentRunRecord("ABC-1", "in_refinement", "staff", 20, 0, False, "/o"))
    page = client.get("/sprints/ticket/ABC-1").text
    assert "<b>Product</b> <span class=\"muted\">on In refinement</span>" in page and "<b>Staff</b>" in page
