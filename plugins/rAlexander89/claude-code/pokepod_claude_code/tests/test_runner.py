"""The agent runner: one `claude -p` run in a worktree, limited tools, connected to the gateway only."""

import json
import stat
import subprocess
import json

INIT_CONNECTED = json.dumps({"type": "system", "subtype": "init", "mcp_servers": [{"name": "atlassian", "status": "connected"}]})
from pathlib import Path

import pytest

from pokepod import plugin_api as api
from pokepod_claude_code import ClaudeCodeRunner, Plugin
from pokepod_claude_code.model import ClaudeCodeModel

GATEWAY = ["python", "-m", "gateway"]
BIN = "/usr/local/bin/claude"


def _proc(stdout=INIT_CONNECTED, returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _worktree(tmp_path):
    wt = tmp_path / "PROJ-1-widget"
    wt.mkdir(exist_ok=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")  # a worktree has a .git file
    return wt


def _request(tmp_path, **kw):
    args = dict(agent="dev", prompt="Ticket PROJ-1", system_prompt="dev rules", model="claude-sonnet-5-5",
                workdir=str(_worktree(tmp_path)), run_dir=str(tmp_path / "runs" / "r1"), timeout_seconds=3600.0)
    args.update(kw)
    return api.AgentRunRequest(**args)


def _runner(runner, claude_bin=BIN):
    return ClaudeCodeRunner(gateway_command=GATEWAY, claude_bin=claude_bin, runner=runner)


def test_the_plugin_provides_both_ports_under_one_name():
    seen = {}

    class Host:
        def provide(self, port, name, factory):
            seen[(port, name)] = factory

    Plugin().register(Host())
    assert set(seen) == {("ModelRunner", "claude-code"), ("AgentRunner", "claude-code")}
    agent = seen[("AgentRunner", "claude-code")](gateway_command=GATEWAY, claude_bin=BIN)
    assert isinstance(agent, ClaudeCodeRunner)
    assert isinstance(seen[("ModelRunner", "claude-code")](claude_bin=BIN), ClaudeCodeModel)


def test_run_needs_a_known_profile(tmp_path):
    with pytest.raises(api.ContractError, match="unknown profile"):
        _runner(lambda *a: _proc()).run(_request(tmp_path, agent="nobody"))


def test_run_requires_a_real_worktree(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(api.ContractError, match="not a git worktree"):
        _runner(lambda *a: _proc()).run(_request(tmp_path, workdir=str(plain)))


def test_run_without_a_binary_never_starts(tmp_path):
    called = []
    with pytest.raises(api.ContractError, match="not on PATH"):
        _runner(lambda *a: called.append(a), claude_bin=None).run(_request(tmp_path))
    assert called == []


def test_run_command_limits_tools_and_connects_only_the_gateway(tmp_path):
    seen = {}

    def fake(argv, cwd, timeout):
        seen.update(argv=argv, cwd=cwd, timeout=timeout)
        return _proc("")

    req = _request(tmp_path)
    wt = Path(req.workdir)
    result = _runner(fake).run(req)
    argv = seen["argv"]

    assert argv[:3] == [BIN, "-p", "Ticket PROJ-1"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--add-dir") + 1] == str(wt)
    assert seen["cwd"] == wt and seen["timeout"] == 3600.0
    builtin = argv[argv.index("--tools") + 1: argv.index("--allowedTools")]
    assert builtin == ["Read", "Edit", "Write", "Glob", "Grep"]  # no Bash
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--add-dir")]
    assert all(t.startswith("mcp__gateway__") or t in {"Read", "Edit", "Write", "Glob", "Grep"} for t in allowed)
    assert "Bash" not in allowed

    mcp = Path(result.output_path).parent / "gateway.json"
    assert json.loads(mcp.read_text()) == {
        "mcpServers": {"gateway": {"command": "python", "args": ["-m", "gateway"]}}}
    assert stat.S_IMODE(mcp.stat().st_mode) == 0o600


def test_external_tools_are_added_to_the_allowed_tools(tmp_path):
    seen = {}

    def fake(argv, cwd, timeout):
        seen["argv"] = argv
        return _proc(INIT_CONNECTED)

    external = ("mcp__atlassian__searchJiraIssuesUsingJql", "mcp__atlassian__getJiraIssue")
    _runner(fake).run(_request(tmp_path, external_tools=external))
    argv = seen["argv"]

    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--add-dir")]
    assert all(t in allowed for t in external)
    assert "--tools" in argv and "Bash" not in allowed  # the external tools change nothing else


def test_a_run_without_external_tools_is_unchanged(tmp_path):
    seen = {}

    def fake(argv, cwd, timeout):
        seen["argv"] = argv
        return _proc("")

    _runner(fake).run(_request(tmp_path))
    argv = seen["argv"]
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--add-dir")]
    assert not any(t.startswith("mcp__atlassian__") for t in allowed)


def test_an_empty_model_leaves_the_cli_default(tmp_path):
    seen = {}

    def fake(argv, cwd, timeout):
        seen["argv"] = argv
        return _proc("")

    _runner(fake).run(_request(tmp_path, model=""))
    assert "--model" not in seen["argv"]


def test_run_saves_output_and_reads_the_final_result(tmp_path):
    lines = "\n".join([
        json.dumps({"type": "system", "subtype": "init"}),
        json.dumps({"type": "assistant", "message": "working"}),
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "PR opened",
                    "usage": {"input_tokens": 7, "output_tokens": 2}}),
    ])
    result = _runner(lambda argv, cwd, t: _proc(lines)).run(_request(tmp_path))
    assert result.status == "completed"
    assert result.exit_code == 0
    assert result.output == "PR opened"
    assert result.usage == api.Usage(provider="claude-code", model="claude-sonnet-5-5",
                                     input_tokens=7, output_tokens=2)
    assert Path(result.output_path).read_text() == lines


def test_a_nonzero_exit_is_a_failed_run(tmp_path):
    result = _runner(lambda argv, cwd, t: _proc("", returncode=3, stderr="boom")).run(_request(tmp_path))
    assert result.status == "failed" and result.exit_code == 3
    assert (Path(result.output_path).parent / "stderr.log").read_text() == "boom"


def test_run_time_limit_stops_the_run_and_keeps_partial_output(tmp_path):
    def slow(argv, cwd, timeout):
        raise subprocess.TimeoutExpired(argv, timeout, output=b'{"type": "assistant"}\n')

    result = _runner(slow).run(_request(tmp_path, timeout_seconds=5))
    assert result.status == "timed_out" and result.exit_code is None
    assert "assistant" in Path(result.output_path).read_text()
    assert result.output == ""


def test_granted_gateway_tools_are_the_only_gateway_tools_allowed(tmp_path):
    seen = {}

    def fake(argv, cwd, timeout):
        seen["argv"] = argv
        return _proc("")

    _runner(fake).run(_request(tmp_path, agent="qa", tools=("get_ticket", "approve_ticket")))
    argv = seen["argv"]
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--add-dir")]
    assert allowed == ["Read", "Glob", "Grep", "mcp__gateway__get_ticket", "mcp__gateway__approve_ticket"]
    assert argv[argv.index("--tools") + 1: argv.index("--allowedTools")] == ["Read", "Glob", "Grep"]


def test_no_granted_tools_keeps_the_profile(tmp_path):
    seen = {}

    def fake(argv, cwd, timeout):
        seen["argv"] = argv
        return _proc("")

    _runner(fake).run(_request(tmp_path, agent="qa"))
    argv = seen["argv"]
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--add-dir")]
    assert "mcp__gateway__start_app" in allowed and "mcp__gateway__bot_login" in allowed
