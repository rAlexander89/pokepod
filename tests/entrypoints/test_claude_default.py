"""Claude Code access on a fresh install, and commands that run as written (issue 130), as a person meets them: the setup
wizard's step 1 in each of its states, Settings, the existing install, the CLI, and every page's commands. A fake
`claude` (installed or not, signed in or not); nothing real is asked."""
import re
import sys

import pytest
from fastapi.testclient import TestClient

from pokepod.adapters.config import workspace as cfgmod
from pokepod.adapters.system import preflight
from pokepod.adapters.system.preflight import MacMachineChecks
from pokepod.bootstrap import Container
from pokepod.domain.workspace.commands import Entry
from pokepod.domain.workspace.config import Config
from pokepod.entrypoints import cli
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated

ENTRY = Entry(run="/opt/pk/.venv/bin/pokepod", env=(("POKEPOD_HOME", "/data/pk"),))
BARE = re.compile(r"(?:<code>|`)(?:[A-Z_]+=\S+ )*pokepod(?: |<|`)")


@pytest.fixture
def claude(monkeypatch):
    """A machine whose `claude` can be made missing or signed out by a test. Nothing is asked of the real one."""
    here = {"installed": True, "signed_in": True}
    monkeypatch.setattr(Container, "claude_probe", lambda self: (here["installed"], here["signed_in"]))

    def run(self, *, claude_code_access, access_disallowed=False):
        return preflight.run_checks(
            system="darwin", machine="arm64", python_version=(3, 12), environ={}, browser_problem=lambda: "",
            which=lambda n: None if n == "claude" and not here["installed"] else f"/usr/bin/{n}",
            auth_status=lambda b, e: {"loggedIn": here["signed_in"], "authMethod": "claude.ai"},
            claude_code_access=claude_code_access, access_disallowed=access_disallowed)
    monkeypatch.setattr(MacMachineChecks, "run_checks", run)
    return here


def make(tmp_path, cfg: Config | None = None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "workflow.json"
    if cfg is not None:
        cfgmod.save(cfg, path)
    client = TestClient(create_app(config_path=path, db_path=migrated(tmp_path)), follow_redirects=False,
                        base_url="http://127.0.0.1")
    return client, path


def used_config() -> Config:
    cfg = Config()
    cfg.add_board("jira", "12")  # an install that is already in use
    return cfg


def model(path):
    return cfgmod.load(path).model


# --- a fresh install: on by itself when the machine can run it --------------------------------------------------------

def test_a_fresh_install_with_claude_ready_has_access_on_with_no_manual_step(tmp_path, claude):
    client, path = make(tmp_path)
    assert client.get("/setup").status_code == 303                   # the first visit is what turns it on
    m = model(path)
    assert m.claude_code_access and m.claude_code_auto and not m.claude_code_chosen
    page = client.get("/setup/machine").text
    assert "Claude Code access is on" in page and "turned on for you" in page and "Turn it off" in page
    assert "Enable Claude Code on this machine" not in page
    result = client.post("/setup/machine/test").text
    assert 'data-tone="bad"' not in result and 'id="step-result"' in result and "claude code" in result and "enabled" in result


def test_after_a_reinstall_it_is_on_again_and_a_persons_off_is_not_overridden(tmp_path, claude):
    client, path = make(tmp_path)
    client.get("/setup")
    path.unlink()                                                    # what a reinstall removes
    client2, path2 = make(tmp_path / "again")
    client2.get("/setup")
    assert model(path2).claude_code_access
    client2.post("/settings/claude-code", data={})                   # a person turns it off
    client2.get("/setup")
    assert model(path2).claude_code_access is False and model(path2).claude_code_chosen is True


def test_the_wizard_says_which_part_is_missing_and_never_calls_it_operator_provisioned(tmp_path, claude):
    claude["installed"] = False
    client, path = make(tmp_path)
    client.get("/setup")
    page = client.get("/setup/machine").text
    assert "Claude Code is not installed on this machine" in page and "operator-provisioned" not in page
    assert "Enable Claude Code on this machine" not in page and model(path).claude_code_access is False
    claude.update(installed=True, signed_in=False)
    page = client.get("/setup/machine").text
    assert "installed, but not signed in" in page and "<code>claude auth login</code>" in page and "`claude" not in page
    assert "Enable Claude Code on this machine" not in page
    failed = client.post("/setup/machine/test").text
    assert "This did not work." in failed and "operator-provisioned" not in failed


def test_where_the_operator_disallows_it_the_page_names_who_can_and_offers_a_request_and_no_button(tmp_path, claude, monkeypatch):
    monkeypatch.setenv("POKEPOD_DISALLOW_CLAUDE_CODE", "1")
    client, path = make(tmp_path)
    client.get("/setup")
    assert model(path).claude_code_access is False                   # the default does not apply either
    page = client.get("/setup/machine").text
    assert "turned off by whoever runs this machine" in page and "Please allow Claude Code" in page
    assert "Copy request" in page and "Enable Claude Code on this machine" not in page
    refused = client.post("/setup/machine/enable-claude-code", follow_redirects=True).text
    assert "turned off by whoever runs this machine" in refused and model(path).claude_code_access is False
    settings = client.get("/settings").text
    assert "Please allow Claude Code" in settings and "Let agents run Claude Code on this machine" not in settings
    said = client.post("/settings/claude-code", data={"enabled": "yes"}, follow_redirects=True).text
    assert "turned off by whoever runs this machine" in said and model(path).claude_code_access is False


def test_the_config_flag_is_the_same_gate_as_the_environment_variable(tmp_path, claude):
    cfg = Config()
    cfg.model = cfg.model.__class__(claude_code_disallowed=True)
    client, path = make(tmp_path, cfg)
    client.get("/setup")
    assert model(path).claude_code_access is False and "Copy request" in client.get("/setup/machine").text


# --- an install in use: nothing flipped, one offer, one button -------------------------------------------------------

def test_an_install_in_use_keeps_it_off_gets_one_notice_and_the_button_turns_it_on(tmp_path, claude):
    client, path = make(tmp_path, used_config())
    assert model(path).claude_code_access is False                   # nothing was turned on for them
    notices = [n for n in Container(tmp_path / "pokepod.sqlite", path).notices().open_notices() if n["source"] == "claude_access"]
    assert len(notices) == 1 and "Nothing was turned on for you" in notices[0]["message"]
    create_app(config_path=path, db_path=tmp_path / "pokepod.sqlite")                 # a second start raises no second one
    again = [n for n in Container(tmp_path / "pokepod.sqlite", path).notices().open_notices() if n["source"] == "claude_access"]
    assert len(again) == 1
    page = client.get("/setup/machine").text
    assert "Enable Claude Code on this machine" in page and "Show me the command" in page
    sent = client.post("/setup/machine/enable-claude-code")
    assert sent.status_code == 303 and sent.headers["location"].startswith("/setup/machine")
    assert model(path).claude_code_access and model(path).claude_code_chosen and not model(path).claude_code_auto
    assert "Enable Claude Code on this machine" not in client.get("/setup/machine").text
    assert 'data-tone="bad"' not in client.post("/setup/machine/test").text


def test_an_install_where_a_person_said_no_gets_no_notice_and_no_default(tmp_path, claude):
    cfg = used_config()
    cfg.set_claude_code_access(False)
    client, path = make(tmp_path, cfg)
    assert [n for n in Container(tmp_path / "pokepod.sqlite", path).notices().open_notices() if n["source"] == "claude_access"] == []
    assert model(path).claude_code_access is False


# --- the model agents run on ------------------------------------------------------------------------------------------

def test_step_six_says_what_agents_run_on_and_the_default_provider_follows_claude_code(tmp_path, claude):
    client, path = make(tmp_path)
    client.get("/setup")
    page = client.get("/setup/agent_commands").text
    assert "What agents run on." in page and "claude-sonnet-5-5" in page and "use claude-code claude-sonnet-5-5" in page
    assert (model(path).provider, model(path).model) == ("claude-code", cfgmod.load(path).agents.model)
    claude.update(installed=False, signed_in=False)
    fresh, fresh_path = make(tmp_path / "other")
    fresh.get("/setup")
    page = fresh.get("/setup/agent_commands").text
    assert "Agents cannot run until then" in page and "ollama" in page and "a model you chose or the local default" in page


# --- every command shown runs as written ------------------------------------------------------------------------------

PAGES = ["/settings", "/setup/machine", "/setup/integrations", "/setup/agent_commands", "/settings/apps", "/settings/reinstall",
         "/evals", "/agents"]


def test_every_page_spells_its_commands_with_the_installs_own_entry(tmp_path, claude, monkeypatch):
    monkeypatch.setattr(Container, "pokepod_entry", lambda self: ENTRY)
    client, path = make(tmp_path, used_config())
    seen = ""
    for page in PAGES:
        r = client.get(page)
        assert r.status_code == 200, page
        assert not BARE.search(r.text), (page, BARE.search(r.text).group(0))
        seen += r.text
    assert "POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod model set --enable-claude-code" in seen


def test_the_result_of_a_check_and_a_live_fragment_are_spelled_too(tmp_path, claude, monkeypatch):
    monkeypatch.setattr(Container, "pokepod_entry", lambda self: ENTRY)
    client, path = make(tmp_path, used_config())
    result = client.post("/setup/machine/test").text
    assert "/opt/pk/.venv/bin/pokepod model set --enable-claude-code" in result and not BARE.search(result)
    from pokepod.entrypoints.web import rendering

    class Template:
        def render(self, **_):
            return "<p>Run `pokepod app find`.</p>"

    class Fragment:
        template = "x.html"

        def bindings(self):
            return {}
    monkeypatch.setattr(rendering.templates.env, "get_template", lambda name: Template(), raising=False)
    monkeypatch.setattr(rendering.templates, "get_template", lambda name: Template())
    assert rendering.render_to_string(Fragment()) == "<p>Run `POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod app find`.</p>"


def test_no_page_is_made_any_other_way_than_through_the_spelling():
    import pathlib
    src = pathlib.Path(sys.modules["pokepod"].__file__).parent / "entrypoints" / "web"
    offenders = []
    for f in src.rglob("*.py"):
        text = f.read_text()
        if f.name != "rendering.py" and "TemplateResponse(" in text and "spelled(" not in text:
            offenders.append(f.name)
    assert not offenders, f"these make a page without spelling its commands: {offenders}"


def test_the_terminal_spells_commands_too(tmp_path, claude, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_spell_entry", lambda: ENTRY)
    cfg = used_config()
    cfg.set_claude_code_access(False)
    path = tmp_path / "workflow.json"
    cfgmod.save(cfg, path)
    migrated(tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    cli.main(["--config", str(path), "doctor"])
    out = capsys.readouterr().out
    assert "POKEPOD_HOME=/data/pk /opt/pk/.venv/bin/pokepod model set --enable-claude-code" in out
    assert not BARE.search(out)


def test_enabling_from_the_terminal_is_refused_where_the_operator_disallows_it(tmp_path, claude, monkeypatch, capsys):
    monkeypatch.setenv("POKEPOD_DISALLOW_CLAUDE_CODE", "1")
    path = tmp_path / "workflow.json"
    cfgmod.save(Config(), path)
    migrated(tmp_path)
    assert cli.main(["--config", str(path), "model", "set", "--enable-claude-code"]) == 1
    assert "turned off by whoever runs this machine" in capsys.readouterr().err and model(path).claude_code_access is False
