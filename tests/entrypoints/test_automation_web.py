"""The Settings page's Automation box, and what a ticket and the dashboard say while the loop is on."""
import pytest
from fastapi.testclient import TestClient

from tests.builders import board_over, make_repo, migrated, payload, set_stage, ticket
from pokepod.adapters.config import workspace as cfgmod
from pokepod.bootstrap import Container
from pokepod.domain.shared.automation import AUTOPILOT, OUTSIDE
from pokepod.entrypoints.web import auto_loop
from pokepod.entrypoints.web.app import create_app
from pokepod.entrypoints.web.viewmodels.now import NowViewModel
from pokepod.entrypoints.web.viewmodels.settings import SettingsViewModel


@pytest.fixture(autouse=True)
def no_background_loop(monkeypatch):
    """create_app starts the real loop. With automation and access on it would run the real `claude`: never here."""
    monkeypatch.setattr(auto_loop, "start", lambda *a, **kw: None)


def app(tmp_path, preset=None, stage=None):
    db = migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.add_repo("app", str(make_repo(tmp_path / "repo")))
    c.set_claude_code_access(True)
    c.agents.runs_dir = str(tmp_path / "runs")
    if preset:
        c.set_automation(preset)
    cfgmod.save(c, cfg)
    with board_over(db) as b:
        b.apply(payload(tickets=[ticket("ABC-1")]))
        if stage:
            set_stage(b.conn, "ABC-1", stage)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), cfg


def chosen(cfg):
    a = cfgmod.load(cfg).agents
    return a.auto_run, {k for k, v in a.automation.items() if v == "auto"}


def post(client, **data):
    return client.post("/settings/automation", data=data, follow_redirects=False)


def test_the_box_starts_on_manual_with_the_two_decisions_locked(tmp_path):
    client, cfg = app(tmp_path)
    page = client.get("/settings").text
    assert "Manual: nothing starts by itself." in page and "Autopilot between my decisions" in page
    assert "you approve" in page and "you press the button" in page
    assert 'value="dispatch"' not in page and 'value="plan_approval"' not in page
    assert chosen(cfg) == (False, set())


def test_presets_and_single_steps_are_saved(tmp_path):
    client, cfg = app(tmp_path)
    post(client, preset="autopilot", shown="")
    assert chosen(cfg) == (True, set(AUTOPILOT))
    post(client, preset="autopilot", shown=",".join(AUTOPILOT), step=["qa"])  # unticked the others: that is what is meant
    assert chosen(cfg) == (True, {"qa"})
    post(client, preset="manual", shown="qa", step=["qa"])
    assert chosen(cfg) == (False, set())


def test_a_form_cannot_make_dispatch_or_plan_approval_automatic(tmp_path):
    client, cfg = app(tmp_path)
    for step in ("dispatch", "plan_approval"):
        r = post(client, preset="custom", shown="", step=["dev", step])
        assert "failed=1" in r.headers["location"] and chosen(cfg) == (False, set())


def test_the_view_model_shows_an_old_auto_run_config_as_every_step(tmp_path):
    client, cfg = app(tmp_path)
    c = cfgmod.load(cfg)
    c.agents.auto_run = True
    cfgmod.save(c, cfg)
    vm = SettingsViewModel.load(Container(tmp_path / "pokepod.sqlite", cfg))
    rows = {r["id"]: r for r in vm.automation["steps"]}
    assert vm.automation["legacy"] and rows["research"]["auto"] and not rows["dispatch"]["auto"]
    assert "from before steps could be chosen" in client.get("/settings").text


def test_a_ticket_in_refinement_waits_for_you_to_start_research(tmp_path):
    client, _ = app(tmp_path, "autopilot", "in_refinement")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Waiting for you to start research" in page and ">Start research</button>" in page and "Autopilot: on" in page
    board = client.get("/agents").text
    assert "Autopilot paused: needs you on" in board and ">Start research</button>" in board


def test_manual_says_what_it_said_before(tmp_path):
    client, _ = app(tmp_path, stage="in_refinement")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "(next pass)" in page and "Autopilot: on" not in page and "Start research" not in page


def test_a_ticket_started_outside_says_so_and_can_be_adopted(tmp_path):
    client, _ = app(tmp_path, "autopilot", "pr_open")
    page = client.get("/sprints/ticket/ABC-1").text
    assert OUTSIDE in page and ">Adopt</button>" in page
    r = client.post("/sprints/ticket/ABC-1/adopt", follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/sprints/ticket/ABC-1").text
    assert OUTSIDE not in page and "(starts automatically)" in page


def test_a_run_the_loop_started_is_labelled_in_the_history(tmp_path):
    client, _ = app(tmp_path, "autopilot", "pr_open")
    with board_over(tmp_path / "pokepod.sqlite") as b:
        b.tickets.record_note("ABC-1", "harness", "auto_start", "dev-1000")
    page = client.get("/sprints/ticket/ABC-1").text
    assert "Dev agent run started automatically" in page


def test_the_dashboard_says_autopilot_is_on_and_who_it_needs():
    vm = NowViewModel.build(jobs=[], now=1, actions=[], autopilot=True, stuck=["ABC-1", "ABC-2"])
    assert vm.headline == "Autopilot: on" and vm.note == "Autopilot paused: needs you on"
    assert vm.upcoming == [{"key": "ABC-1", "role": ""}] and vm.more == 1
