"""Claude Code access: off until a person chooses, switchable from Settings and the CLI through one code path, asked for
once during setup (default no), and named in the refusal and on the board while it is off."""

import json

import pytest
from fastapi.testclient import TestClient

from tests.builders import board_over, migrated, payload, sync, ticket
from pokepod.adapters.config import workspace as cfgmod
from pokepod.domain.execution.model import CLAUDE_CODE_NOT_ENABLED
from pokepod.entrypoints import cli
from pokepod.entrypoints.web.app import create_app


def app(tmp_path, access=False, with_ticket=True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = migrated(tmp_path)
    if with_ticket:
        with board_over(db) as b:
            sync(b.conn, payload(tickets=[ticket("ABC-1", status="Ready for dev")]))
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.set_claude_code_access(access)
    cfgmod.save(c, cfg)
    return TestClient(create_app(config_path=cfg, db_path=db, webhook_token="t")), cfg


def access_in(cfg):
    return cfgmod.load(cfg).model.claude_code_access


# --- off until a person chooses ----------------------------------------------------------------------------------

def test_it_is_off_in_a_new_config_and_only_an_explicit_choice_turns_it_on():
    c = cfgmod.Config()
    assert c.model.claude_code_access is False
    c.set_claude_code_access(True)
    assert c.model.claude_code_access is True
    c.set_claude_code_access(False)
    assert c.model.claude_code_access is False


# --- the Settings switch -----------------------------------------------------------------------------------------

def test_settings_has_a_claude_code_box_that_says_what_it_allows_and_that_it_is_off(tmp_path):
    client, cfg = app(tmp_path)
    page = client.get("/settings").text
    assert "Claude Code access" in page and "Off: agents will not run" in page
    assert "edit and write files" in page and "git worktrees" in page and "sent to Claude" in page
    assert 'name="enabled"' in page and "checked" not in page.split('name="enabled"')[1].split(">")[0]


def test_the_switch_writes_the_config_and_the_next_run_sees_it_without_a_restart(tmp_path):
    client, cfg = app(tmp_path)
    r = client.post("/settings/claude-code", data={"enabled": "yes"}, follow_redirects=False)
    assert r.status_code == 303 and access_in(cfg) is True
    assert "Claude Code access is on" in client.get(r.headers["location"]).text
    assert "On: agents can run." in client.get("/settings").text
    client.post("/settings/claude-code", data={}, follow_redirects=False)     # an unticked box sends nothing
    assert access_in(cfg) is False and "Off: agents will not run" in client.get("/settings").text


def test_the_cli_and_the_settings_switch_make_the_same_change(tmp_path):
    client, web_cfg = app(tmp_path / "web")
    client.post("/settings/claude-code", data={"enabled": "yes"}, follow_redirects=False)
    cli_cfg = tmp_path / "workflow.json"      # the CLI reads the database the test environment points at: tmp_path's
    migrated(tmp_path)
    assert cli.main(["--config", str(cli_cfg), "model", "set", "--enable-claude-code"]) == 0
    assert cfgmod.load(web_cfg).model == cfgmod.load(cli_cfg).model
    assert cli.main(["--config", str(cli_cfg), "model", "set", "--disable-claude-code"]) == 0
    assert access_in(cli_cfg) is False


def test_the_settings_page_says_when_claude_is_missing_or_not_signed_in(tmp_path, monkeypatch):
    from pokepod.adapters.system import preflight
    client, cfg = app(tmp_path)
    monkeypatch.setattr(preflight, "run_checks", lambda **kw: [
        preflight.Check("claude cli", "fail", "not on PATH; install Claude Code first"),
        preflight.Check("claude login", "fail", "not logged in; run `claude auth login`")])
    page = client.get("/settings").text
    assert "claude cli: not on PATH" in page and "claude login: not logged in" in page


def test_the_settings_page_loads_even_when_claude_cannot_be_asked(tmp_path, monkeypatch):
    from pokepod.adapters.system import preflight

    def boom(**kw):
        raise OSError("no claude")
    client, cfg = app(tmp_path)
    monkeypatch.setattr(preflight, "run_checks", boom)
    assert client.get("/settings").status_code == 200


# --- setup asks once, and the default is no ------------------------------------------------------------------------

def container_for(tmp_path, access=False):
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.set_claude_code_access(access)
    cfgmod.save(c, cfg)
    return cli.Container(tmp_path / "pokepod.sqlite", cfg), cfg


@pytest.mark.parametrize("answer, expected", [("", False), ("n", False), ("no", False), ("y", True), ("yes", True)])
def test_setup_asks_and_only_a_yes_turns_it_on(tmp_path, monkeypatch, capsys, answer, expected):
    container, cfg = container_for(tmp_path)
    asked = []
    monkeypatch.setattr(cli, "_ask", lambda prompt, default="": asked.append((prompt, default)) or (answer or default))
    cli._offer_claude_code_access(container, interactive=True)
    out = capsys.readouterr().out
    assert asked == [("Turn it on now? (y/n)", "n")]      # asked once, and the default is no
    assert "edit and write files" in out and "sent to Claude" in out
    assert access_in(cfg) is expected
    assert ("Settings" in out and "pokepod model set --enable-claude-code" in out) is (not expected)


def test_setup_without_a_terminal_never_turns_it_on_and_says_how(tmp_path, monkeypatch, capsys):
    container, cfg = container_for(tmp_path)
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: pytest.fail("must not ask without a terminal"))
    cli._offer_claude_code_access(container, interactive=False)
    assert access_in(cfg) is False and "pokepod model set --enable-claude-code" in capsys.readouterr().out


def test_setup_says_nothing_when_it_is_already_on(tmp_path, monkeypatch, capsys):
    container, cfg = container_for(tmp_path, access=True)
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: pytest.fail("must not ask"))
    cli._offer_claude_code_access(container, interactive=True)
    assert capsys.readouterr().out == "" and access_in(cfg) is True


def test_doctor_offers_it_when_the_only_failure_is_access_and_a_yes_clears_it(tmp_path, monkeypatch, capsys):
    from pokepod.adapters.system import preflight
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    cfgmod.save(cfgmod.Config(), cfg)

    def checks(**kw):
        on = kw["claude_code_access"]
        return [preflight.Check("git", "ok", "/usr/bin/git"),
                preflight.Check("claude code access", "ok" if on else "fail", "enabled" if on else "not enabled")]

    monkeypatch.setattr(preflight, "run_checks", checks)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda prompt, default="": "y")
    assert cli.main(["--config", str(cfg), "doctor"]) == 0 and access_in(cfg) is True
    cfgmod.save(cfgmod.Config(), cfg)
    monkeypatch.setattr(cli, "_ask", lambda prompt, default="": default)       # just pressing enter: no
    assert cli.main(["--config", str(cfg), "doctor"]) == 1 and access_in(cfg) is False


def test_init_takes_an_explicit_yes_on_the_command_line(tmp_path):
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    repo = tmp_path / "code" / "app"
    repo.mkdir(parents=True)
    import subprocess
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert cli.main(["--config", str(cfg), "init", "--mcp-connected", "--root", str(tmp_path / "code"), "--pick", "1",
                     "--forge", "local", "--enable-claude-code"]) == 0
    assert access_in(cfg) is True


def test_init_without_the_flag_and_without_a_terminal_leaves_it_off(tmp_path, capsys):
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    repo = tmp_path / "code" / "app"
    repo.mkdir(parents=True)
    import subprocess
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert cli.main(["--config", str(cfg), "init", "--mcp-connected", "--root", str(tmp_path / "code"), "--pick", "1",
                     "--forge", "local"]) == 0
    assert access_in(cfg) is False and "Settings" in capsys.readouterr().out


# --- the refusal ----------------------------------------------------------------------------------------------------

def test_the_refusal_names_both_ways_to_turn_it_on():
    assert "Settings" in CLAUDE_CODE_NOT_ENABLED and "pokepod model set --enable-claude-code" in CLAUDE_CODE_NOT_ENABLED


def test_a_refused_run_leaves_a_notification_that_names_both_fixes(tmp_path):
    from types import SimpleNamespace
    from pokepod.application.harness.passes import PassService
    from pokepod.domain.execution.model import ProviderNotAllowed
    raised = []

    def refuse(*a, **k):
        raise ProviderNotAllowed(CLAUDE_CODE_NOT_ENABLED)

    ticket_ = SimpleNamespace(stage="in_dev")
    passes = PassService(pipeline=None, commands=SimpleNamespace(get=lambda key: ticket_, last_note=lambda *a: None),
                         agents=SimpleNamespace(run=refuse),
                         settings=SimpleNamespace(claude_code_access=False, model="m", test_cmd="", app_cmd="", app_url="",
                                                  bot_domain="", bot_credentials="", commands_for=lambda role: (), command_timeout=600, frontend_globs=(), browser_threshold=0.01, browser_large_change=10.0),
                         log=SimpleNamespace(log=lambda m: None),
                         notices=SimpleNamespace(raise_notice=lambda *a, **k: raised.append(a)))
    with pytest.raises(ProviderNotAllowed):
        passes.run_agent("dev", "K-1")
    assert len(raised) == 1 and "Settings" in raised[0][2] and "pokepod model set --enable-claude-code" in raised[0][2]


# --- the board says so once, and marks the tickets ---------------------------------------------------------------------

def set_active(tmp_path, client):
    return client.get("/agents").text


def test_the_board_shows_one_banner_and_marks_each_waiting_card_while_access_is_off(tmp_path):
    client, cfg = app(tmp_path, access=False)
    page = client.get("/agents").text
    assert page.count("Agents are off.") == 1 and "1 ticket waiting for an agent" in page
    assert 'href="/settings#claude-code-access"' in page and "pokepod model set --enable-claude-code" in page
    assert "Agents are off: Claude Code access is not enabled" in page


def test_there_is_no_banner_once_access_is_on_or_when_nothing_is_waiting(tmp_path):
    on, _ = app(tmp_path / "on", access=True)
    assert "Agents are off" not in on.get("/agents").text
    empty, _ = app(tmp_path / "empty", access=False, with_ticket=False)
    assert "Agents are off" not in empty.get("/agents").text
