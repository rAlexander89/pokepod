"""The claude-code plugin as the core sees it. The plugin's own behaviour is tested in plugins/rAlexander89/claude-code.

The core owns three things here: the config's access flag, the registry lookup (a missing plugin is a clear refusal,
never a crash), and the translation between the domain's records and the plugin contract's.
"""

import json

import pytest

from tests.builders import make_container, migrated
from pokepod import plugin_api as api
from pokepod.adapters.config import workspace as cfgio
from pokepod.adapters.config.workspace import Config, ModelConfig
from pokepod.adapters.contracts.agents import NoAgentRunner, PluginAgentRunner
from pokepod.adapters.contracts.models import PluginModel
from pokepod.adapters.plugins import discovery
from pokepod.application.plugins.loader import load
from pokepod.domain.execution.agent_run import AgentRunRequest
from pokepod.domain.execution.model import ModelError, ProviderNotAllowed
from pokepod.entrypoints import cli
from pokepod_claude_code import Plugin

PLUGIN = "rAlexander89/claude-code"


class FakeEntryPoint:
    def __init__(self, name, target):
        self.name = name
        self._target = target

    def load(self):
        return self._target


@pytest.fixture
def installed(monkeypatch):
    """The claude-code plugin, as an install would make it visible to discovery."""
    eps = [FakeEntryPoint("rAlexander89.claude-code", Plugin())]
    monkeypatch.setattr(discovery, "entry_points", lambda group: eps)


def _loaded():
    return load([(PLUGIN, Plugin())], enabled=[PLUGIN])


def _run_request(tmp_path, *, access=True, gateway_env=None):
    return AgentRunRequest(worktree=tmp_path, prompt="Ticket PROJ-1", system_prompt="dev rules",
                           model="claude-sonnet-5-5", run_dir=tmp_path / "run", role="dev", access=access,
                           gateway_env=gateway_env or {}, timeout=60.0)


def _worktree(tmp_path):
    wt = tmp_path / "PROJ-1-widget"
    wt.mkdir(exist_ok=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    return wt


# --- config and the model port ----------------------------------------------------

def test_the_access_flag_round_trips_and_old_configs_default_to_off():
    cfg = Config(model=ModelConfig(provider="claude-code", model="m", claude_code_access=True))
    restored = Config.from_dict(json.loads(json.dumps(cfg.to_dict())))
    assert restored.model.claude_code_access is True
    assert ModelConfig().claude_code_access is False
    assert Config.from_dict({"repos": [], "boards": []}).model.claude_code_access is False


def test_the_model_is_refused_without_access(tmp_path):
    container = make_container(tmp_path, plugins=_loaded())
    cfg = ModelConfig(provider="claude-code", model="m", claude_code_access=False)
    with pytest.raises(ProviderNotAllowed, match="Settings.*pokepod model set --enable-claude-code"):
        container.model(cfg, env={})


def test_the_model_comes_from_the_plugin_registry(tmp_path):
    container = make_container(tmp_path, plugins=_loaded())
    cfg = ModelConfig(provider="claude-code", model="claude-sonnet-5-5", claude_code_access=True)
    model = container.model(cfg, env={})
    assert isinstance(model, PluginModel)
    assert model.name == "claude-code"


def test_without_the_plugin_the_model_is_refused_with_the_reason(tmp_path):
    container = make_container(tmp_path, plugins=load([], enabled=[]))
    cfg = ModelConfig(provider="claude-code", model="m", claude_code_access=True)
    with pytest.raises(ProviderNotAllowed, match="not installed or not enabled"):
        container.model(cfg, env={})


def test_the_core_providers_still_come_from_the_core(tmp_path):
    container = make_container(tmp_path, plugins=load([], enabled=[]))
    cfg = ModelConfig(provider="anthropic-api", model="m", api_key_env="POKEPOD_KEY")
    with pytest.raises(ModelError, match="POKEPOD_KEY is not set"):
        container.model(cfg, env={})


# --- the agent runner -------------------------------------------------------------

def test_without_the_plugin_a_run_is_refused_with_the_reason(tmp_path):
    container = make_container(tmp_path, plugins=load([], enabled=[]))
    runner = container.agent_runner(["python", "-m", "gateway"], "/bin/echo")
    assert isinstance(runner, NoAgentRunner)
    with pytest.raises(ProviderNotAllowed, match="not installed or not enabled"):
        runner.run(_run_request(tmp_path))


def test_the_agent_runner_refuses_before_the_plugin_when_access_is_off(tmp_path):
    calls = []

    class Spy:
        def run(self, request):
            calls.append(request)

    runner = PluginAgentRunner(Spy(), not_enabled="not enabled here")
    with pytest.raises(ProviderNotAllowed, match="not enabled here"):
        runner.run(_run_request(tmp_path, access=False))
    assert calls == []


def test_the_gateway_scope_reaches_the_plugin_as_its_env(tmp_path):
    calls = []

    class Spy:
        def run(self, request):
            calls.append(request)
            return api.AgentRunResult(status="completed", output="done", exit_code=0)

    runner = PluginAgentRunner(Spy(), not_enabled="no")
    runner.run(_run_request(tmp_path, gateway_env={"POKEPOD_ROLE": "dev", "POKEPOD_KEY": "ABC-1"}))
    assert calls[0].env == {"POKEPOD_ROLE": "dev", "POKEPOD_KEY": "ABC-1"}


def test_the_domain_request_maps_onto_the_plugin_request_and_back(tmp_path):
    seen = {}

    class Fake:
        def run(self, request):
            seen["request"] = request
            return api.AgentRunResult(status="completed", output="PR opened", exit_code=0,
                                      output_path=str(tmp_path / "output.jsonl"))

    wt = _worktree(tmp_path)
    req = AgentRunRequest(worktree=wt, prompt="task", system_prompt="rules", model="m",
                          run_dir=tmp_path / "run", role="qa", access=True, timeout=12.0)
    result = PluginAgentRunner(Fake(), not_enabled="no").run(req)

    sent = seen["request"]
    assert (sent.agent, sent.prompt, sent.system_prompt, sent.model) == ("qa", "task", "rules", "m")
    assert sent.workdir == str(wt) and sent.run_dir == str(tmp_path / "run") and sent.timeout_seconds == 12.0
    assert result.exit_code == 0 and result.timed_out is False
    assert result.output_path == tmp_path / "output.jsonl"
    assert result.final == {"type": "result", "result": "PR opened"}


def test_a_timed_out_plugin_run_is_a_timed_out_domain_run(tmp_path):
    class Fake:
        def run(self, request):
            return api.AgentRunResult(status="timed_out", output_path=str(tmp_path / "o.jsonl"))

    result = PluginAgentRunner(Fake(), not_enabled="no").run(_run_request(tmp_path))
    assert result.timed_out is True and result.exit_code is None and result.final is None


def test_a_plugin_contract_error_is_a_refusal_not_a_crash(tmp_path):
    class Fake:
        def run(self, request):
            raise api.ContractError("unknown profile 'x'")

    with pytest.raises(ProviderNotAllowed, match="unknown profile"):
        PluginAgentRunner(Fake(), not_enabled="no").run(_run_request(tmp_path))


# --- the CLI ----------------------------------------------------------------------

def _config_with_plugin(tmp_path, *, access: bool):
    cfg = Config.from_dict({
        "schema_version": 2,
        "plugins": {PLUGIN: {"enabled": True}},
        "model": {"provider": "claude-code", "model": "claude-sonnet-5-5", "claude_code_access": access},
    })
    path = tmp_path / "workflow.json"
    cfgio.save(cfg, path)
    return path


def _prompt(tmp_path):
    prompt = tmp_path / "p.md"
    prompt.write_text("x")
    return prompt


def test_cli_enable_and_status_need_no_plugin(tmp_path, capsys):
    migrated(tmp_path)
    path = tmp_path / "workflow.json"
    assert cli.main(["--config", str(path), "model", "set", "--provider", "claude-code",
                     "--model", "claude-sonnet-5-5", "--enable-claude-code"]) == 0
    assert cfgio.load(path).model.claude_code_access is True
    capsys.readouterr()
    cli.main(["--config", str(path), "model", "status"])
    out = capsys.readouterr().out
    assert "enabled on this machine" in out
    assert "Claude Code login" in out

    cli.main(["--config", str(path), "model", "set", "--disable-claude-code"])
    assert cfgio.load(path).model.claude_code_access is False


def test_cli_run_claude_refuses_when_access_is_off(tmp_path, capsys, installed):
    migrated(tmp_path)
    path = _config_with_plugin(tmp_path, access=False)
    code = cli.main(["--config", str(path), "run-claude", "--worktree", str(_worktree(tmp_path)),
                     "--prompt-file", str(_prompt(tmp_path)), "--system-prompt-file", str(_prompt(tmp_path)),
                     "--run-dir", str(tmp_path / "r"), "--gateway-cmd", "python -m gateway"])
    assert code == 2
    err = capsys.readouterr().err
    assert "Claude Code access is not turned on" in err and "Settings" in err and "pokepod model set --enable-claude-code" in err


def test_cli_run_claude_refuses_when_the_plugin_is_not_enabled(tmp_path, capsys):
    migrated(tmp_path)
    path = tmp_path / "workflow.json"
    cfgio.save(Config.from_dict({"schema_version": 2,
                                 "model": {"provider": "claude-code", "model": "m", "claude_code_access": True},
                                 "plugins": {"rAlexander89/claude-code": {"enabled": False}}}),
               path)
    code = cli.main(["--config", str(path), "run-claude", "--worktree", str(_worktree(tmp_path)),
                     "--prompt-file", str(_prompt(tmp_path)), "--system-prompt-file", str(_prompt(tmp_path)),
                     "--run-dir", str(tmp_path / "r"), "--gateway-cmd", "python -m gateway"])
    assert code == 2
    assert "not installed or not enabled" in capsys.readouterr().err


def test_cli_run_claude_runs_through_the_plugin_when_enabled(tmp_path, capsys, monkeypatch, installed):
    import shutil
    import subprocess

    from pokepod_claude_code import runner as plugin_runner

    migrated(tmp_path)
    path = _config_with_plugin(tmp_path, access=True)
    monkeypatch.setattr(plugin_runner, "default_runner", lambda argv, cwd, t: subprocess.CompletedProcess(
        argv, 0, stdout=json.dumps({"type": "result", "result": "done"}) + "\n", stderr=""))
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/local/bin/claude")
    code = cli.main(["--config", str(path), "run-claude", "--worktree", str(_worktree(tmp_path)),
                     "--prompt-file", str(_prompt(tmp_path)), "--system-prompt-file", str(_prompt(tmp_path)),
                     "--run-dir", str(tmp_path / "r"), "--gateway-cmd", "python -m gateway"])
    assert code == 0
    assert "result: done" in capsys.readouterr().out


# --- skills cross the core's boundary as names --------------------------------------------------------------------

def test_the_skills_of_a_run_reach_the_plugins_request(tmp_path):
    seen = []

    class Recording:
        def run(self, request):
            seen.append(request)
            return api.AgentRunResult(status="completed", output="ok", exit_code=0, output_path=str(tmp_path / "o.jsonl"))

    request = AgentRunRequest(worktree=tmp_path, prompt="p", system_prompt="s", model="m", run_dir=tmp_path / "run",
                              role="pr_review", access=True, skills=("pr-review",))
    PluginAgentRunner(Recording(), not_enabled="off").run(request)
    PluginAgentRunner(Recording(), not_enabled="off").run(_run_request(tmp_path))
    assert seen[0].skills == ("pr-review",) and seen[1].skills == ()


def test_a_definitions_source_without_skills_gives_none_and_one_with_them_gives_them():
    from pokepod.bootstrap import _DefinitionPrompts

    class Old:
        def system_prompt(self, agent_id): return "p"
        def tool_grants(self, agent_id): return ()

    class New(Old):
        def skills(self, agent_id):
            if agent_id == "nobody":
                raise api.ContractError("no agent called 'nobody'")
            return ("a", "b")

    assert _DefinitionPrompts(Old()).skills("dev") == ()
    assert _DefinitionPrompts(New()).skills("dev") == ("a", "b")
    with pytest.raises(FileNotFoundError, match="nobody"):
        _DefinitionPrompts(New()).skills("nobody")
