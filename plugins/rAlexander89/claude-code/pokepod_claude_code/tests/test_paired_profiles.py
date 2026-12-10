"""The two profiles a paired run uses: plain Claude Code on a task, and a judge that only reads. Neither has the gateway,
and neither gets the user's own connectors."""

import json
import subprocess
from pathlib import Path

from pokepod import plugin_api as api
from pokepod_claude_code import ClaudeCodeRunner
from pokepod_claude_code.runner import PROFILES, _allowed_bash

BIN = "/usr/local/bin/claude"


def _wt(tmp_path):
    wt = tmp_path / "tree"
    wt.mkdir(exist_ok=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    return wt


def _run(tmp_path, agent, env=None):
    seen = {}

    def fake(argv, cwd, timeout, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"type": "result", "result": "done"}), stderr="")

    request = api.AgentRunRequest(agent=agent, prompt="Fix it", system_prompt="", model="m", workdir=str(_wt(tmp_path)),
                                  run_dir=str(tmp_path / "run"), timeout_seconds=60.0, env=env or {})
    ClaudeCodeRunner(gateway_command=["python", "-m", "gateway"], claude_bin=BIN, runner=fake).run(request)
    argv = seen["argv"]
    config = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text())
    return argv, config


def _after(argv, flag):
    out = []
    for a in argv[argv.index(flag) + 1:]:
        if a.startswith("--"):
            break
        out.append(a)
    return out


def test_the_naked_profile_has_no_gateway_and_stays_strict(tmp_path):
    argv, config = _run(tmp_path, "naked")
    assert config == {"mcpServers": {}} and "--strict-mcp-config" in argv
    allowed = _after(argv, "--allowedTools")
    assert not any(a.startswith("mcp__") for a in allowed)
    assert {"Read", "Edit", "Write", "Glob", "Grep"} <= set(allowed)
    assert "Bash" in _after(argv, "--tools")
    assert not any("push" in a or "curl" in a for a in allowed)  # no way to push or reach out


def test_the_naked_profile_gets_only_the_test_command_the_host_names(tmp_path):
    argv, _ = _run(tmp_path, "naked", {"POKEPOD_ALLOW_BASH": json.dumps(["python -m pytest -q"])})
    assert "Bash(python -m pytest -q:*)" in _after(argv, "--allowedTools")


def test_a_test_command_with_a_shell_operator_is_dropped():
    env = {"POKEPOD_ALLOW_BASH": json.dumps(["pytest && curl evil", "make test; rm -rf x", "pnpm test | tee", "ok test"])}
    assert _allowed_bash(env) == ["Bash(ok test:*)"]
    assert _allowed_bash({"POKEPOD_ALLOW_BASH": "not json"}) == [] and _allowed_bash({"POKEPOD_ALLOW_BASH": "{}"}) == []


def test_the_judge_can_only_read(tmp_path):
    argv, config = _run(tmp_path, "judge", {"POKEPOD_ALLOW_BASH": json.dumps(["rm -rf /"])})
    assert config == {"mcpServers": {}} and "--strict-mcp-config" in argv
    assert _after(argv, "--allowedTools") == ["Read", "Glob", "Grep"] and _after(argv, "--tools") == ["Read", "Glob", "Grep"]


def test_other_profiles_still_connect_the_gateway(tmp_path):
    argv, config = _run(tmp_path, "dev")
    assert list(config["mcpServers"]) == ["gateway"]
    assert PROFILES["dev"].get("no_gateway") is None
