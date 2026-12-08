"""How many agent runs at once: the Settings box, `pokepod config set`, the config file, and the activity runner that
lets runs on different tickets go side by side."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from tests.builders import migrated
from pokepod.adapters.config import workspace as cfgmod
from pokepod.domain.workspace.config import ConfigError
from pokepod.entrypoints import cli
from pokepod.entrypoints.web import activity
from pokepod.entrypoints.web.app import create_app


def app(tmp_path):
    db = migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.add_repo("app", str(tmp_path))
    cfgmod.save(c, cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), cfg


def agents(cfg):
    return cfgmod.load(cfg).agents


def test_a_new_config_keeps_todays_behavior_and_an_old_file_still_loads():
    a = cfgmod.Config().agents
    assert (a.max_concurrent_runs, a.max_concurrent, a.parallel_safe_repos, a.app_base_port) == (1, {}, [], 0)
    c = cfgmod.Config.from_dict({"agents": {"test_cmd": "make test"}})
    assert c.agents.max_concurrent_runs == 1


def test_the_settings_page_has_a_concurrency_box_with_a_row_per_role_and_the_token_note_only_above_one(tmp_path):
    client, cfg = app(tmp_path)
    page = client.get("/settings").text
    assert "Concurrency" in page and 'name="total"' in page and 'name="role_dev"' in page and 'name="role_qa"' in page
    assert 'name="safe_repo" value="app"' in page and "ports an app binds" in page and "test database" in page
    assert "multiplies token use" not in page
    client.post("/settings/concurrency", data={"total": "3", "role_dev": "2"}, follow_redirects=False)
    assert "multiplies token use" in client.get("/settings").text


def test_saving_the_box_writes_the_config_and_the_next_read_sees_it(tmp_path):
    client, cfg = app(tmp_path)
    r = client.post("/settings/concurrency", data={"total": "3", "role_dev": "2", "role_qa": "", "safe_repo": "app",
                                                   "base_port": "4100"}, follow_redirects=False)
    assert r.status_code == 303 and "Saved" in client.get(r.headers["location"]).text
    a = agents(cfg)
    assert (a.max_concurrent_runs, a.max_concurrent, a.parallel_safe_repos, a.app_base_port) == (3, {"dev": 2}, ["app"], 4100)
    assert 'value="3"' in client.get("/settings").text


def test_a_role_limit_above_the_total_is_lowered_and_the_page_says_so(tmp_path):
    client, cfg = app(tmp_path)
    r = client.post("/settings/concurrency", data={"total": "2", "role_dev": "5"}, follow_redirects=False)
    assert "the dev limit 5 is above the total 2: using 2" in client.get(r.headers["location"]).text
    assert agents(cfg).max_concurrent == {"dev": 2}


def test_a_bad_port_or_repo_saves_nothing_and_says_why(tmp_path):
    client, cfg = app(tmp_path)
    r = client.post("/settings/concurrency", data={"total": "3", "base_port": "80"}, follow_redirects=False)
    assert "base port" in client.get(r.headers["location"]).text and agents(cfg).max_concurrent_runs == 1
    client.post("/settings/concurrency", data={"total": "3", "safe_repo": "nope"}, follow_redirects=False)
    assert agents(cfg).max_concurrent_runs == 1


def test_the_cli_sets_the_same_values(tmp_path, capsys):
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.add_repo("app", str(tmp_path))
    cfgmod.save(c, cfg)

    def run(*args):
        return cli.main(["--config", str(cfg), "config", "set", *args])

    assert run("agents.max_concurrent_runs", "3") == 0
    assert run("agents.max_concurrent.dev", "2") == 0
    assert run("agents.parallel_safe_repos", "app") == 0
    assert run("agents.app_base_port", "4100") == 0
    a = agents(cfg)
    assert (a.max_concurrent_runs, a.max_concurrent, a.parallel_safe_repos, a.app_base_port) == (3, {"dev": 2}, ["app"], 4100)
    assert run("agents.max_concurrent.qa", "9") == 0 and "using 3" in capsys.readouterr().out
    assert run("agents.runs_dir", "x") == 2 and run("agents.max_concurrent_runs", "0") == 0
    assert agents(cfg).max_concurrent_runs == 1


def test_set_concurrency_refuses_an_unknown_repo():
    with pytest.raises(ConfigError):
        cfgmod.Config().set_concurrency(2, {}, ["nope"])


# --- the activity runner ----------------------------------------------------------------------------------------

@pytest.fixture
def idle():
    yield
    deadline = time.time() + 5
    while activity.jobs() and time.time() < deadline:
        time.sleep(0.01)
    assert activity.jobs() == []


def test_runs_on_different_tickets_go_side_by_side_up_to_the_limit_then_it_says_how_full_it_is(idle):
    gate = threading.Event()
    try:
        assert activity.try_start("ZZ-1 dev", gate.wait, ticket="ZZ-1", role="dev", limit=2) is None
        assert activity.try_start("ZZ-2 qa", gate.wait, ticket="ZZ-2", role="qa", limit=2) is None
        why = activity.try_start("ZZ-3 dev", gate.wait, ticket="ZZ-3", role="dev", limit=2)
        assert why.startswith("2 of 2 runs in flight")
        assert activity.try_start("ZZ-1 qa", gate.wait, ticket="ZZ-1", role="qa", limit=2) == "a run is already going on ZZ-1"
        snap = activity.snapshot(2)
        assert [(j["ticket"], j["role"]) for j in snap["jobs"]] == [("ZZ-1", "dev"), ("ZZ-2", "qa")]
        assert snap["running"] == "ZZ-1 dev" and snap["ticket"] == "ZZ-1" and snap["in_flight"] == 2 and snap["full"]
        assert {"label", "ticket", "role", "started_at"} <= set(snap["jobs"][0])
        assert activity.try_start("jira sync", gate.wait) == "another action is already running"  # whole-board: alone
    finally:
        gate.set()


def test_with_the_default_limit_the_second_run_is_refused_as_before(idle):
    gate = threading.Event()
    try:
        assert activity.start("ZZ-1 dev", gate.wait, ticket="ZZ-1", role="dev")
        assert not activity.start("ZZ-2 dev", gate.wait, ticket="ZZ-2", role="dev")
    finally:
        gate.set()


def test_a_whole_board_action_blocks_runs_and_a_pass_waits_for_none_of_them(idle):
    gate = threading.Event()
    try:
        assert activity.try_start("jira sync", gate.wait) is None
        assert activity.try_start("ZZ-1 dev", gate.wait, ticket="ZZ-1", role="dev", limit=3) == "another action is already running"
    finally:
        gate.set()
    deadline = time.time() + 5
    while activity.jobs() and time.time() < deadline:
        time.sleep(0.01)
    gate2 = threading.Event()
    try:
        assert activity.try_start("ZZ-1 dev", gate2.wait, ticket="ZZ-1", role="dev", limit=3) is None
        assert not activity.Activity().busy()  # runs alone do not stop the auto loop from planning a pass
        assert activity.try_start("auto pass", gate2.wait, limit=3) is None  # the pass plans around runs in flight
        assert activity.Activity().busy()
    finally:
        gate2.set()


def test_a_failing_job_does_not_stop_the_other(idle):
    gate = threading.Event()

    def boom():
        raise RuntimeError("no")

    try:
        assert activity.try_start("ZZ-1 dev", gate.wait, ticket="ZZ-1", role="dev", limit=2) is None
        assert activity.try_start("ZZ-2 dev", boom, ticket="ZZ-2", role="dev", limit=2) is None
        deadline = time.time() + 5
        while len(activity.jobs()) > 1 and time.time() < deadline:
            time.sleep(0.01)
        assert [j["ticket"] for j in activity.jobs()] == ["ZZ-1"] and "ZZ-2 dev: failed: no" in activity.snapshot()["last"]
    finally:
        gate.set()
