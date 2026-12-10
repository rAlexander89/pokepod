"""What of the person's environment reaches the gateway an agent run starts, and the commands an agent runs."""
import os
import sys
from pathlib import Path

from pokepod import plugin_api as api
from pokepod.adapters.contracts.agents import PluginAgentRunner
from pokepod.adapters.env import env_check
from pokepod.adapters.runner import shell
from pokepod.domain.execution import agent_run, run_env
from pokepod.entrypoints import gateway

SRC = str(Path(__file__).resolve().parents[2] / "src")
COMMAND = [sys.executable, "-m", "pokepod.entrypoints.gateway"]
PERSON = {"PATH": "/opt/homebrew/bin:/usr/bin", "HOME": "/Users/p", "SHELL": "/bin/zsh", "USER": "p", "LOGNAME": "p",
          "TERM": "xterm", "AWS_PROFILE": "dev-nonprod", "VOLTA_HOME": "/Users/p/.volta", "FNM_DIR": "/Users/p/.fnm",
          "HTTPS_PROXY": "http://proxy.corp:3128", "AWS_SECRET_ACCESS_KEY": "SENTINEL-SECRET", "GITHUB_TOKEN": "SENTINEL-GH"}


def test_the_gateway_lists_the_names_it_has_with_a_fingerprint_never_a_value():
    got = gateway.env_names(PERSON)
    assert set(got) == {"PATH", "HOME", "SHELL", "USER", "LOGNAME", "AWS_PROFILE", "VOLTA_HOME", "FNM_DIR", "HTTPS_PROXY"}
    assert all(len(v) == 8 for v in got.values())
    assert "dev-nonprod" not in str(got) and "SENTINEL" not in str(got)


def test_started_the_way_an_agent_run_starts_it_the_gateway_has_every_name_on_the_list(monkeypatch):
    """A real gateway process, given only the protocol's default environment plus what Pokepod puts in the config."""
    host = {**run_env.pick(PERSON), "PYTHONPATH": SRC}
    rows = env_check.check(COMMAND, parent=PERSON, host=host)
    states = {r["name"]: r["state"] for r in rows}
    assert states["AWS_PROFILE"] == states["VOLTA_HOME"] == states["FNM_DIR"] == states["HTTPS_PROXY"] == "arrived"
    assert states["PATH"] in ("arrived", "changed") and states["HOME"] == "arrived"
    assert run_env.dropped(rows) == []
    assert "SENTINEL" not in str(rows)


def test_without_the_list_in_the_config_the_gateway_has_only_the_protocols_default_and_the_check_says_what_is_missing():
    rows = env_check.check(COMMAND, parent=PERSON, host={"PYTHONPATH": SRC})
    missing = set(run_env.dropped(rows))
    assert {"AWS_PROFILE", "VOLTA_HOME", "FNM_DIR", "HTTPS_PROXY"} <= missing
    assert "HOME" not in missing  # the default carries HOME and PATH


def test_a_gateway_that_cannot_start_is_one_row_not_a_crash():
    rows = env_check.check(["/nonexistent/python"], parent=PERSON)
    assert rows == [{"name": "gateway", "state": "dropped"}]


def test_the_runner_puts_the_list_in_the_gateway_env_and_the_runs_own_scope_wins():
    seen = {}

    class Plugin:
        def run(self, request):
            seen.update(request.env)
            return api.AgentRunResult(status="completed", output="", usage=None, exit_code=0, output_path="")
    request = agent_run.AgentRunRequest(
        worktree=Path("/w"), prompt="p", system_prompt="s", model="m", run_dir=Path("/r"), role="dev", access=True, timeout=5,
        gateway_env={"POKEPOD_ROLE": "dev", "AWS_PROFILE": "from-the-run"})
    PluginAgentRunner(Plugin(), not_enabled="off", host_env=lambda: run_env.pick(PERSON)).run(request)
    assert seen["VOLTA_HOME"] == "/Users/p/.volta" and seen["PATH"] == PERSON["PATH"] and seen["POKEPOD_ROLE"] == "dev"
    assert seen["AWS_PROFILE"] == "from-the-run"
    assert "AWS_SECRET_ACCESS_KEY" not in seen and "GITHUB_TOKEN" not in seen


def test_run_command_gets_the_toolchain_and_proxy_but_nothing_secret_and_its_own_home(tmp_path, monkeypatch):
    for k, v in PERSON.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PATH", os.environ["PATH"] if False else "/usr/bin:/bin")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/Users/p/.aws/config")
    env = shell.scrubbed_env(home=tmp_path / "home", path="/usr/bin", passed=run_env.for_command(dict(os.environ)))
    assert env["VOLTA_HOME"] == "/Users/p/.volta" and env["AWS_PROFILE"] == "dev-nonprod" and env["HTTPS_PROXY"]
    assert env["HOME"] == str(tmp_path / "home") and env["PATH"] == "/usr/bin" and env["CI"] == "1"
    assert "AWS_CONFIG_FILE" not in env and "AWS_SECRET_ACCESS_KEY" not in env and "GITHUB_TOKEN" not in env
    assert "SENTINEL" not in " ".join(env.values())


def test_the_hosts_own_values_always_win_over_what_is_passed(tmp_path):
    env = shell.scrubbed_env(home=tmp_path, path="/usr/bin", passed={"HOME": "/Users/p", "CI": "0", "VOLTA_HOME": "v"})
    assert env["HOME"] == str(tmp_path) and env["CI"] == "1" and env["VOLTA_HOME"] == "v"
