"""Connector-only runs: no worktree, no built-in tools, only the connector tools the request asks for."""

import subprocess
import json

INIT_CONNECTED = json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": "atlassian", "status": "connected"}]})

import pytest

from pokepod import plugin_api as api
from pokepod_claude_code.runner import ClaudeCodeRunner


def fake(calls):
    def run(argv, cwd, timeout):
        calls.append((list(argv), cwd))
        return subprocess.CompletedProcess(argv, 0, stdout=INIT_CONNECTED, stderr="")
    return run


def make(tmp_path, calls):
    return ClaudeCodeRunner(gateway_command=["gw"], claude_bin="/bin/claude", runner=fake(calls))


def test_a_connector_run_needs_no_worktree_and_gets_only_its_connector_tools(tmp_path):
    calls = []
    request = api.AgentRunRequest(agent="jira-sync", prompt="read", run_dir=str(tmp_path / "run"),
                                  external_tools=("mcp__atlassian__searchJiraIssuesUsingJql",))
    make(tmp_path, calls).run(request)
    argv, cwd = calls[0]
    allowed = argv[argv.index("--allowedTools") + 1:argv.index("--add-dir")]
    assert allowed == ["mcp__atlassian__searchJiraIssuesUsingJql"]
    assert argv[argv.index("--tools") + 1] == ""
    assert "Edit" not in argv and "Write" not in argv
    assert str(cwd) == str(tmp_path / "run")


def test_an_unknown_profile_with_no_connector_tools_is_still_refused(tmp_path):
    request = api.AgentRunRequest(agent="nobody", prompt="x", run_dir=str(tmp_path / "run"))
    with pytest.raises(api.ContractError, match="unknown profile"):
        make(tmp_path, []).run(request)


def test_a_worktree_given_that_is_not_a_worktree_is_still_refused(tmp_path):
    request = api.AgentRunRequest(agent="dev", prompt="x", run_dir=str(tmp_path / "run"),
                                  workdir=str(tmp_path / "not-a-worktree"))
    with pytest.raises(api.ContractError, match="not a git worktree"):
        make(tmp_path, []).run(request)


def test_a_connector_run_keeps_the_users_connectors_and_not_the_gateway_alone(tmp_path):
    calls = []
    request = api.AgentRunRequest(agent="jira", prompt="read", run_dir=str(tmp_path / "run"),
                                  external_tools=("mcp__atlassian__getJiraIssue",))
    make(tmp_path, calls).run(request)
    argv = calls[0][0]
    assert "--strict-mcp-config" not in argv and "--mcp-config" not in argv


def _init(status, server="atlassian"):
    import json
    return json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": server, "status": status}]})


def test_a_connector_still_connecting_is_retryable(tmp_path):
    runner = ClaudeCodeRunner(gateway_command=["gw"], claude_bin="/bin/claude",
                              runner=lambda argv, cwd, timeout: subprocess.CompletedProcess(argv, 0, stdout=_init("pending"), stderr=""))
    request = api.AgentRunRequest(agent="jira", prompt="read", run_dir=str(tmp_path / "run"),
                                  external_tools=("mcp__atlassian__getJiraIssue",))
    with pytest.raises(api.ContractError) as info:
        runner.run(request)
    assert info.value.retryable and "still connecting" in info.value.message


def test_a_connector_that_needs_sign_in_tells_the_user(tmp_path):
    runner = ClaudeCodeRunner(gateway_command=["gw"], claude_bin="/bin/claude",
                              runner=lambda argv, cwd, timeout: subprocess.CompletedProcess(argv, 0, stdout=_init("needs-auth"), stderr=""))
    request = api.AgentRunRequest(agent="jira", prompt="read", run_dir=str(tmp_path / "run"),
                                  external_tools=("mcp__atlassian__getJiraIssue",))
    with pytest.raises(api.ContractError) as info:
        runner.run(request)
    assert not info.value.retryable and "Connect or sign in" in info.value.message


def test_a_connector_that_is_not_set_up_is_named(tmp_path):
    runner = ClaudeCodeRunner(gateway_command=["gw"], claude_bin="/bin/claude",
                              runner=lambda argv, cwd, timeout: subprocess.CompletedProcess(argv, 0, stdout=_init("connected", server="other"), stderr=""))
    request = api.AgentRunRequest(agent="jira", prompt="read", run_dir=str(tmp_path / "run"),
                                  external_tools=("mcp__atlassian__getJiraIssue",))
    with pytest.raises(api.ContractError, match="atlassian connector is not set up"):
        runner.run(request)
