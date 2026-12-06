"""The model: one plain completion through `claude -p`, with no tools, under the subscription login."""

import json
import subprocess

import pytest

from pokepod import plugin_api as api
from pokepod_claude_code.env import subscription_env
from pokepod_claude_code.model import ClaudeCodeModel

FAKE_BIN = "/usr/local/bin/claude"
REQ = api.ModelRequest(system="be brief", messages=(api.Message("user", "hi"),), model="claude-sonnet-5-5",
                       max_tokens=64)


def _proc(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_the_model_needs_the_cli():
    with pytest.raises(api.ContractError, match="not on PATH"):
        ClaudeCodeModel(claude_bin=None)


def test_a_completion_uses_no_tools_and_reads_the_result():
    seen = {}

    def fake_run(argv, timeout):
        seen["argv"], seen["timeout"] = argv, timeout
        return _proc(json.dumps({
            "type": "result", "is_error": False, "result": "pong",
            "usage": {"input_tokens": 12, "output_tokens": 3,
                      "cache_read_input_tokens": 40, "cache_creation_input_tokens": 5},
        }))

    model = ClaudeCodeModel(claude_bin=FAKE_BIN, runner=fake_run)
    resp = model.complete(REQ)

    argv = seen["argv"]
    assert argv[:3] == [FAKE_BIN, "-p", "hi"]
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--tools") + 1] == ""  # no built-in tools for a plain completion
    assert "--no-session-persistence" in argv
    assert argv[argv.index("--system-prompt") + 1] == "be brief"
    assert resp.text == "pong"
    assert resp.usage == api.Usage(provider="claude-code", model="claude-sonnet-5-5",
                                   input_tokens=12, output_tokens=3, cache_read_tokens=40, cache_write_tokens=5)


def test_a_completion_with_several_messages_is_rendered_as_a_transcript():
    seen = {}

    def fake_run(argv, timeout):
        seen["argv"] = argv
        return _proc(json.dumps({"result": "ok"}))

    req = api.ModelRequest(system="", messages=(api.Message("user", "a"), api.Message("assistant", "b")),
                           model="m")
    ClaudeCodeModel(claude_bin=FAKE_BIN, runner=fake_run).complete(req)
    assert seen["argv"][2] == "user: a\n\nassistant: b"
    assert "--system-prompt" not in seen["argv"]


def test_a_model_name_is_required():
    with pytest.raises(api.ContractError, match="model name"):
        ClaudeCodeModel(claude_bin=FAKE_BIN, runner=lambda a, t: _proc("{}")).complete(
            api.ModelRequest(system="", messages=()))


def test_a_failure_is_an_error_with_short_detail():
    def fake_run(argv, timeout):
        return _proc(json.dumps({"is_error": True, "result": "not logged in"}), returncode=1)

    with pytest.raises(api.ContractError, match="not logged in"):
        ClaudeCodeModel(claude_bin=FAKE_BIN, runner=fake_run).complete(REQ)


def test_non_json_output_and_a_timeout_are_errors():
    with pytest.raises(api.ContractError, match="non-JSON"):
        ClaudeCodeModel(claude_bin=FAKE_BIN, runner=lambda a, t: _proc("not json")).complete(REQ)

    def slow(argv, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    with pytest.raises(api.ContractError, match="timed out") as info:
        ClaudeCodeModel(claude_bin=FAKE_BIN, runner=slow).complete(REQ)
    assert info.value.retryable is True


def test_the_default_runner_gives_the_process_no_key(monkeypatch):
    from pokepod_claude_code import model

    seen = []

    def fake_run(argv, **kw):
        seen.append(kw["env"])
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setattr(model.subprocess, "run", fake_run)
    model.default_runner(["claude"], 5)
    assert seen and all("ANTHROPIC_API_KEY" not in env for env in seen)


def test_subscription_env_removes_key_variables_without_touching_the_original():
    original = {"ANTHROPIC_API_KEY": "sk-x", "ANTHROPIC_AUTH_TOKEN": "t", "HOME": "/home/user"}
    assert subscription_env(original) == {"HOME": "/home/user"}
    assert "ANTHROPIC_API_KEY" in original
