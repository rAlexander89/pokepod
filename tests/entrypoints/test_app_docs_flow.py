"""Issue 105, end to end on a fake repo shaped like rcc with a fake probe: no AWS, no Docker, no real app. The Apps page shows
what the docs say and what each prerequisite lacks, the stuck flag names the fix, describe_app teaches QA, an install with a
saved `start` gets one review notice and nothing changes until the person confirms, and doctor reports what is missing."""
import json
import shlex
import sys

import pytest
from fastapi.testclient import TestClient

from pokepod import bootstrap
from pokepod.entrypoints import gateway as gateway_server
from pokepod.entrypoints.web.app import create_app
from tests import browser_app
from tests.builders import make_container, payload, set_stage, sync, ticket
from tests.domain.test_app_docs import LINK_README
from tests.entrypoints.test_browser_web import call

START = "npm run start --workspace @loanpal/link -- --port {port} --host 127.0.0.1"
DEV = "npm run dev --workspace @loanpal/link -- --port {port} --host 127.0.0.1"
EXITS = shlex.quote(sys.executable) + " -c " + shlex.quote("raise SystemExit(1)")
STATE = {"aws": "expired", "docker": True, "up": {"postgres"}, "names": set(), "profile": "rcc-dev"}


class FakeProbe:
    def __init__(self, repo="", root=""):
        pass

    def profile(self):
        return STATE["profile"]

    def aws_session(self, profile):
        return STATE["aws"]

    def docker_running(self):
        return STATE["docker"]

    def containers_up(self):
        return STATE["up"]

    def env_names(self):
        return STATE["names"]


@pytest.fixture
def world(tmp_path, monkeypatch):
    STATE.update(aws="expired", docker=True, up={"postgres"}, names=set(), profile="rcc-dev")
    monkeypatch.setattr(bootstrap.env_prereqs, "Probe", FakeProbe)
    repo = browser_app.make(tmp_path / "repo")
    files = {"apps/link/package.json": {"name": "@loanpal/link", "scripts": {
                 "start": "astro dev", "dev": "cross-env TEST_MODE=true LOCAL_DB=true sst bind astro dev --stage dev"}}}
    for rel, data in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(json.dumps(data))
    (repo / "apps/link/README.md").write_text(LINK_README)
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    with container.session() as s:
        sync(s.conn, payload(tickets=[ticket("ABC-1")]))
        set_stage(s.conn, "ABC-1", "ready_for_qa")
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    client = TestClient(create_app(container.config_path, container.db_path, plugins=container.plugins), base_url="http://127.0.0.1")
    return container, client, repo


def saved(container, name="link"):
    return next(a for a in container.config().agents.apps if a["name"] == name)


def save(container, command, **more):
    container.upsert_app({"name": "link", "root": "apps/link", "command": command, **more})


def gateway(container, repo, app_cmd=START):
    s = container.settings()
    state = {"apps": list(s.apps), "unset": [], "candidates": list(s.app_candidates), "answers": {}, "notes": {},
             "run": s.app_run()}
    g = gateway_server.Gateway(gateway_server.Scope({
        "POKEPOD_ROLE": "qa", "POKEPOD_KEY": "ABC-1", "POKEPOD_DB": str(container.db_path), "POKEPOD_WORKTREE": str(repo),
        "POKEPOD_APP_CMD": app_cmd, "POKEPOD_APPS": json.dumps(state)}))
    g._toolbox.changed_files = lambda: ["apps/link/src/pages/calculators.astro"]
    return g


def test_the_apps_page_shows_the_docs_the_quoted_sentence_and_each_prerequisite_with_its_fix(world):
    container, client, _ = world
    page = client.get("/settings/apps").text
    assert "apps/link/README.md" in page and "binds the `dev` stage" in page
    assert "run dev" in page and "run start" not in page.split("Found in")[1].split("Add an app")[0]  # dev is the suggestion
    assert "Your AWS SSO session has expired. Run `aws sso login --profile rcc-dev`." in page
    assert "Set `LINK_DB_URL`" in page and "A postgres container is running" in page
    assert "rcc-dev" in page and "hunter2" not in page


def test_a_saved_start_shows_the_docs_sentence_that_it_does_not_work_on_its_own(world):
    container, client, _ = world
    save(container, START)
    page = client.get("/settings/apps").text
    assert "does not work on its own" in page and "most of the app will not function" in page


def test_one_review_notice_with_both_commands_and_nothing_changes_until_the_person_confirms(world):
    container, client, _ = world
    save(container, START)
    assert container.announce_app_review() is True and container.announce_app_review() is False  # once
    [review] = container.app_review()
    assert review["old"] == START and review["new"] == DEV
    page = client.get("/settings/apps").text
    assert 'id="review"' in page and START in page and DEV in page and "Try and switch" in page
    assert saved(container)["command"] == START  # still the saved one
    held = client.post("/settings/apps/switch", data={"name": "link", "root": "apps/link", "command": DEV}, follow_redirects=False)
    assert held.status_code == 200 and "Not started yet" in held.text  # the login is expired: nothing started, nothing saved
    assert saved(container)["command"] == START


def test_an_install_whose_saved_command_matches_the_docs_gets_no_notice(world):
    container, _, _ = world
    save(container, DEV)
    assert container.app_review() == [] and container.announce_app_review() is False


def test_a_production_looking_profile_is_not_started_without_the_confirm(world):
    container, client, _ = world
    STATE.update(profile="rcc-prd", aws="live")
    result = container.prove_app(DEV)
    assert not result["ok"] and result["state"] == "prerequisite" and result["confirm_profile"] == "rcc-prd"
    assert "will not start the app with `rcc-prd` unless you confirm" in result["message"]
    page = client.post("/settings/apps/try", data={"name": "link", "root": "apps/link", "command": DEV}).text
    assert "Use <code>rcc-prd</code> anyway" in page


def test_describe_app_gives_qa_the_run_instructions_their_source_and_the_state_of_each_prerequisite(world):
    container, _, repo = world
    save(container, DEV)
    out = json.loads(call(gateway(container, repo, DEV), "describe_app")[1])
    run = out["run_instructions"]
    assert run["from"] == "apps/link/README.md" and "binds the `dev` stage" in run["sentence"]
    assert any("will not function" in b["sentence"] for b in run["does_not_work_alone"])
    states = {p["label"]: p["state"] for p in out["prerequisites"]}
    assert states["Your AWS login for rcc-dev has expired"] == "missing"
    assert "aws sso login --profile rcc-dev" in out["prerequisites_note"] or "aws sso login" in out["prerequisites_note"]
    assert "hunter2" not in json.dumps(out)


def test_the_stuck_flag_for_an_app_that_will_not_start_asks_for_the_login_not_a_new_command(world):
    container, client, repo = world
    save(container, EXITS)
    error, text = call(gateway(container, repo, EXITS), "start_app")
    assert error and "needs-human" in text
    with container.session() as s:
        [flag] = s.tickets.open_questions("ABC-1")
    assert "aws sso login --profile rcc-dev" in flag["card"]["ask"] and flag["card"]["who_fixes"] == "person"
    page = client.get("/sprints/ticket/ABC-1").text
    assert "aws sso login --profile rcc-dev" in page and "Commands found in your repo" in page
    assert "Set `LINK_DB_URL`" in page and "run dev" in page.split("Commands found in your repo")[1][:1500]


def test_doctor_reports_expired_login_docker_down_and_a_missing_variable_for_a_saved_app(world):
    container, _, _ = world
    save(container, DEV)
    STATE.update(docker=False)
    report = container.app_prereq_report()
    mine = next(r for r in report if r["app"] == "link")
    said = " ".join(r["fix"] for r in mine["rows"])
    assert "aws sso login --profile rcc-dev" in said and "Start Docker" in said and "`LINK_DB_URL`" in said
    STATE.update(aws="live", docker=True, names={"LINK_DB_URL", "LINK_SESSION_KEY"})
    container._checks_seen.clear()
    assert all(r["state"] == "met" for e in container.app_prereq_report() for r in e["rows"])
