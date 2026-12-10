"""The Apps page and doctor: what a killed run left running, who holds the fixed ports, and what agents get of the environment."""
import os
import signal
import subprocess
import sys
import time

import pytest

from pokepod.adapters.env import leftovers
from pokepod.adapters.runner import app_lock
from pokepod.domain.execution import run_env
from pokepod.domain.execution.leftovers import Started
from tests.entrypoints.test_app_docs_flow import FakeProbe, world  # noqa: F401  (the fixture)


def alive(pid):
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return out not in ("", "Z")


@pytest.fixture
def orphan():
    """An app Pokepod started whose run was killed: a live process, a record, and an owner that is gone."""
    app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    owner_began = leftovers.look(owner.pid)["began"]
    owner.kill()
    owner.wait()
    item = Started(pid=app.pid, began=leftovers.look(app.pid)["began"], command="make go", owner_pid=owner.pid,
                   owner_began=owner_began, key="ABC-12")
    with leftovers._Locked(leftovers.folder()) as reg:
        reg.save([item])
    yield app
    try:
        os.killpg(app.pid, signal.SIGKILL)
    except OSError:
        pass
    app.wait()


def test_the_page_lists_an_app_left_running_and_a_press_stops_it(world, orphan):  # noqa: F811
    container, client, repo = world
    page = client.get("/settings/apps").text
    assert "left running" in page and "make go" in page and "ABC-12" in page and "Stop the leftovers" in page
    done = client.post("/settings/apps/leftovers", follow_redirects=True).text
    assert "Stopped 1 app left running." in done
    end = time.time() + 10
    while alive(orphan.pid) and time.time() < end:
        time.sleep(0.1)
    assert not alive(orphan.pid)
    assert "No app that Pokepod started is left running" in client.get("/settings/apps").text


def test_the_page_says_who_holds_the_fixed_ports_and_who_waits(world):  # noqa: F811
    container, client, repo = world
    assert "fixed ports free" in client.get("/settings/apps").text
    holder = app_lock.AppLock("ABC-7 (qa)")
    holder.acquire(wait=1)
    try:
        page = client.get("/settings/apps").text
    finally:
        holder.release()
    assert "fixed ports in use" in page and "ABC-7 (qa)" in page


def test_the_page_states_the_rule_for_what_agents_get_and_never_shows_a_value(world, monkeypatch):  # noqa: F811
    container, client, repo = world
    monkeypatch.setenv("AWS_PROFILE", "dev-nonprod-SENTINEL")
    monkeypatch.setenv("GITHUB_TOKEN", "SENTINEL-GH")
    page = client.get("/settings/apps").text
    assert "Names that look like a token, a password or a key never go" in page
    assert "SENTINEL" not in page


def test_checking_what_agents_get_lists_names_with_a_state_and_no_values(world, monkeypatch):  # noqa: F811
    container, client, repo = world
    monkeypatch.setenv("AWS_PROFILE", "dev-nonprod-SENTINEL")
    monkeypatch.setenv("GITHUB_TOKEN", "SENTINEL-GH")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))  # so the gateway can import pokepod, as it can on a real install
    from pokepod.adapters.env import env_check
    monkeypatch.setattr(type(container), "env_diagnostic", type(container).real_env_diagnostic)
    real = env_check.check
    monkeypatch.setattr(env_check, "check", lambda command, **kw: real(command, host={**run_env.pick(dict(os.environ)),
                                                                                       "PYTHONPATH": os.environ["PYTHONPATH"]}))
    page = client.post("/settings/apps/env-check").text
    assert "AWS_PROFILE" in page and "PATH" in page and "Everything on the list that your environment has reaches the gateway" in page
    assert "SENTINEL" not in page


def test_a_name_that_does_not_reach_the_gateway_is_named_on_the_page(world, monkeypatch):  # noqa: F811
    container, client, repo = world
    monkeypatch.setattr(type(container), "env_diagnostic", lambda self: [{"name": "PATH", "state": "arrived"},
                                                                         {"name": "AWS_PROFILE", "state": "dropped"}])
    page = client.post("/settings/apps/env-check").text
    assert "Missing at the gateway: AWS_PROFILE" in page


def test_doctor_reports_an_app_left_running_and_a_dropped_name(world, monkeypatch, capsys, orphan):  # noqa: F811
    from pokepod.entrypoints import cli
    container, client, repo = world
    monkeypatch.setattr(type(container), "env_diagnostic", lambda self: [{"name": "VOLTA_HOME", "state": "dropped"}])
    monkeypatch.setattr(cli, "_container", lambda args: container)
    cli.cmd_doctor(type("A", (), {})())
    out = capsys.readouterr().out
    assert "FAILED apps left running" in out and "pokepod app leftovers" in out
    assert "FAILED agent environment: VOLTA_HOME" in out


def test_the_leftovers_command_stops_them(world, monkeypatch, capsys, orphan):  # noqa: F811
    from pokepod.entrypoints import cli
    container, client, repo = world
    monkeypatch.setattr(cli, "_container", lambda args: container)
    assert cli.cmd_app(type("A", (), {"app_cmd": "leftovers"})()) == 0
    out = capsys.readouterr().out
    assert "left running: pid" in out and "stopped 1 of 1" in out
