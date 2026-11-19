"""Connector-only runs: no worktree, no built-in tools, only the connector tools the request asks for."""

import subprocess

import pytest

from wf import plugin_api as api
from wf_claude_code.runner import ClaudeCodeRunner


def fake(calls):
    def run(argv, cwd, timeout):
        calls.append((list(argv), cwd))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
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
