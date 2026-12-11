"""The setup stepper in the web app: new installs start there, installs in use get one notice, nothing changes until a
person saves, and a saved step changes only its own keys."""
import html
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.application.workspace.setup import CheckResult
from pokepod.bootstrap import Container
from pokepod.domain.workspace import setup_steps as steps
from pokepod.domain.workspace.config import Config
from pokepod.entrypoints.web.app import create_app
from tests.builders import make_repo, migrated


@pytest.fixture
def world(tmp_path, monkeypatch):
    """(client, config path, a function to write a config). The checks are fakes that pass until a test changes them."""
    results = {"machine": CheckResult(True, "", (("ok", "git", "git 2.45"), ("fail", "browser", "run playwright install"))),
               "jira": CheckResult(True), "repos": CheckResult(True), "apps": CheckResult(True)}
    monkeypatch.setattr(Container, "_check_machine", lambda self: results["machine"])
    monkeypatch.setattr(Container, "_check_boards", lambda self: results["jira"])
    monkeypatch.setattr(Container, "_check_repos", lambda self: results["repos"])
    monkeypatch.setattr(Container, "_check_apps", lambda self: results["apps"])
    path = tmp_path / "workflow.json"
    app = create_app(config_path=path, db_path=migrated(tmp_path))
    client = TestClient(app, follow_redirects=False, base_url="http://127.0.0.1")

    def write(cfg: Config) -> None:
        for name, on in cfgmod.bundled_plugins().items():  # what any save writes anyway: the plugins that ship on
            cfg.plugins.setdefault(name, on)
        cfgmod.save(cfg, path)
    client.results, client.path, client.write, client.tmp = results, path, write, tmp_path
    return client


def full_config(tmp_path) -> Config:
    repo = make_repo(tmp_path / "api")
    cfg = Config()
    cfg.add_repo("api", str(repo), "acme/api", forge="github")
    cfg.add_board("jira", "12")
    cfg.set_project_commands(test_cmd="pnpm test", app_cmd="none")
    cfg.set_commands("qa", [{"pattern": "pnpm typecheck"}])
    cfg.set_automation("manual")
    cfg.set_telemetry_consent(False, 1)
    cfg.confirm_setup_step("integrations")
    return cfg


def saved(client) -> dict:
    return json.loads(client.path.read_text()) if client.path.exists() else {}


def test_a_new_install_starts_at_setup_and_lists_the_ten_steps_in_order(world):
    assert world.get("/").headers["location"] == "/setup"
    assert world.get("/setup").headers["location"] == "/setup/machine"
    page = world.get("/setup/machine").text
    order = [page.index(f'href="/setup/{i}"') for i in steps.IDS]
    assert order == sorted(order)
    assert "Setup: 0 of 10 done" in html.unescape(page) and "Step 1 of 10" in page


def test_a_complete_install_gets_no_stepper_and_no_notice(world):
    world.write(full_config(world.tmp))
    assert world.get("/").headers["location"] == "/runs"
    for path in ("/settings", "/links", "/runs"):
        page = world.get(path).text
        assert "Finish setting up Pokepod" not in page and "Setup: " not in html.unescape(page).replace("Setup: 10 of 10", "")


def test_setup_resumes_at_the_first_open_step_after_a_restart(world):
    cfg = Config()
    cfg.add_board("jira", "12")
    cfg.confirm_setup_step("machine")
    world.write(cfg)
    assert world.get("/setup").headers["location"] == "/setup/repos"


def test_saving_a_step_changes_only_that_steps_keys(world):
    cfg = full_config(world.tmp)
    cfg.agents.test_cmd = "make test"  # the unset default
    world.write(cfg)
    before = saved(world)
    r = world.post("/setup/commands/save", data={"install_cmd": "pnpm install --frozen-lockfile"})
    assert r.status_code == 303 and r.headers["location"] == "/setup/commands?result=1"  # the answer stays; Next is the person's
    after = saved(world)
    changed = {k for k in after if after[k] != before.get(k)}
    assert changed == {"agents", "setup"}
    assert {k for k in after["agents"] if after["agents"][k] != before["agents"].get(k)} == {"install_cmd"}


def test_a_change_over_an_existing_value_shows_old_and_new_and_needs_a_yes(world):
    cfg = full_config(world.tmp)
    world.write(cfg)
    r = world.post("/setup/commands/save", data={"test_cmd": "npm test"})
    page = html.unescape(r.text)
    assert r.status_code == 200 and "<code>pnpm test</code> becomes <code>npm test</code>" in page and "Yes, change it" in page
    assert saved(world)["agents"]["test_cmd"] == "pnpm test"  # nothing changed yet
    r = world.post("/setup/commands/save", data={"test_cmd": "npm test", "confirm": "yes"})
    assert r.status_code == 303 and saved(world)["agents"]["test_cmd"] == "npm test"


def test_a_repo_cannot_be_saved_with_no_source_control(world):
    cfg = Config()
    cfg.add_repo("api", "/code/api")  # linked from the Links page: none chosen
    world.write(cfg)
    r = world.post("/setup/repos/save", data={"forge_api": ""})
    assert r.status_code == 200 and "Choose the source control for api" in html.unescape(r.text)
    r = world.post("/setup/repos/save", data={"forge_api": "github", "new_name": "web", "new_path": "/code/web", "new_forge": ""})
    assert "Choose the source control for web" in html.unescape(r.text)
    assert [x["forge"] for x in saved(world)["repos"]] == [""]  # neither save went through
    r = world.post("/setup/repos/save", data={"forge_api": "local"})
    assert r.status_code == 303 and saved(world)["repos"][0]["forge"] == "local"


def test_settings_offers_run_setup_again_and_a_redo_for_each_step(world):
    world.write(full_config(world.tmp))
    page = world.get("/settings").text
    assert "Run setup again" in page and 'action="/setup/run-again"' in page
    assert all(f'href="/setup/{i}">Redo' in page for i in steps.IDS[:-1])


def test_run_setup_again_moves_a_step_whose_saved_value_stopped_working_to_needs_attention(world):
    world.write(full_config(world.tmp))
    world.client_results = None
    world.results["jira"] = CheckResult(False, "the token expired")
    r = world.post("/setup/run-again")
    assert r.status_code == 303 and r.headers["location"].startswith("/setup/machine")
    page = world.get("/setup/jira").text
    assert "Needs attention: the token expired" in html.unescape(page)
    world.results["jira"] = CheckResult(True)
    world.post("/setup/run-again")
    assert "Needs attention" not in world.get("/setup/jira").text  # a pass clears it


def test_test_it_shows_what_each_part_found_and_a_pass_confirms_the_machine_step(world):
    r = world.post("/setup/machine/test")
    page = html.unescape(r.text)
    assert "run playwright install" in page and "git 2.45" in page
    assert "machine" in saved(world)["setup"]["confirmed"]


def test_an_install_in_use_with_something_open_gets_exactly_one_notice_and_its_config_is_untouched(world):
    cfg = Config()
    cfg.add_board("jira", "12")
    world.write(cfg)
    before = world.path.read_text()
    page = world.get("/settings").text
    assert page.count("Finish setting up Pokepod (") == 1
    world.get("/links")
    assert world.path.read_text() == before  # looking changed nothing
    world.post("/setup/dismiss")
    assert "Finish setting up Pokepod" not in world.get("/links").text
    assert "Setup: " in html.unescape(world.get("/settings").text)  # the checklist stays


def test_leaving_agent_commands_off_turns_nothing_on(world):
    world.write(full_config(world.tmp))
    cfg = cfgmod.load(world.path)
    cfg.agents.commands = {}
    world.write(cfg)
    world.post("/setup/agent_commands/confirm")
    assert saved(world)["agents"]["commands"] == {}


def test_sharing_is_off_until_chosen_and_no_is_never_sent(world, monkeypatch):
    sent = []
    monkeypatch.setattr(Container, "send_telemetry_in_background", lambda self, s: sent.append(1))
    r = world.post("/setup/sharing/save", data={})
    assert r.status_code == 200 and "Choose yes or no" in html.unescape(r.text)
    assert saved(world).get("telemetry", {}).get("consent", "") == ""
    world.post("/setup/sharing/save", data={"answer": "no"})
    assert saved(world)["telemetry"]["consent"] == "no" and sent == []


def test_a_skipped_step_is_remembered_with_what_it_will_cost(world):
    world.post("/setup/sharing/skip")
    assert "sharing" in saved(world)["setup"]["skipped"]
    summary = html.unescape(world.get("/setup/summary").text)
    assert "skipped" in summary and "Skip for now" not in summary


def test_the_jira_step_saves_only_the_board_id(world):
    world.post("/setup/jira/save", data={"ref": "12", "label": "Mine", "token": "should-not-be-kept"})
    text = world.path.read_text()
    assert '"ref": "12"' in text and "should-not-be-kept" not in text
