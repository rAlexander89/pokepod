"""Claude Code access: switchable from Settings and the CLI through one code path, offered once during setup where it can run
(default yes, since the machine is ready and the one thing left is a switch), and named in the refusal and on the board
while it is off. A new install turns it on by itself when Claude Code is installed and signed in: tests/entrypoints/
test_claude_default.py."""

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

def test_it_is_off_in_a_new_config_and_a_persons_choice_is_kept():
    c = cfgmod.Config()
    assert c.model.claude_code_access is False and c.model.claude_code_chosen is False
    c.set_claude_code_access(True)
    assert c.model.claude_code_access is True and c.model.claude_code_chosen is True
    c.set_claude_code_access(False)
    assert c.model.claude_code_access is False and c.model.claude_code_chosen is True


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


# --- setup asks once, where a person may turn it on ---------------------------------------------------------------

@pytest.fixture
def claude_is_here(monkeypatch):
    """Claude Code is installed and signed in on this machine."""
    from pokepod.bootstrap import Container
    monkeypatch.setattr(Container, "claude_probe", lambda self: (True, True))

def container_for(tmp_path, access=False):
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    c = cfgmod.Config()
    c.set_claude_code_access(access)
    cfgmod.save(c, cfg)
    return cli.Container(tmp_path / "pokepod.sqlite", cfg), cfg


@pytest.mark.parametrize("answer, expected", [("", True), ("n", False), ("no", False), ("y", True), ("yes", True)])
def test_setup_asks_once_and_a_no_keeps_it_off(claude_is_here, tmp_path, monkeypatch, capsys, answer, expected):
    container, cfg = container_for(tmp_path)
    asked = []
    monkeypatch.setattr(cli, "_ask", lambda prompt, default="": asked.append((prompt, default)) or (answer or default))
    cli._offer_claude_code_access(container, interactive=True)
    out = capsys.readouterr().out
    assert asked == [("Turn it on now? (y/n)", "y")]      # asked once; the machine is ready, so the default is yes
    assert "edit and write files" in out and "sent to Claude" in out
    assert access_in(cfg) is expected
    assert ("Settings" in out and "pokepod model set --enable-claude-code" in out) is (not expected)


def test_setup_without_a_terminal_never_turns_it_on_and_says_how(claude_is_here, tmp_path, monkeypatch, capsys):
    container, cfg = container_for(tmp_path)
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: pytest.fail("must not ask without a terminal"))
    cli._offer_claude_code_access(container, interactive=False)
    assert access_in(cfg) is False and "pokepod model set --enable-claude-code" in capsys.readouterr().out


def test_setup_says_nothing_when_it_is_already_on(tmp_path, monkeypatch, capsys):
    container, cfg = container_for(tmp_path, access=True)
    monkeypatch.setattr(cli, "_ask", lambda *a, **k: pytest.fail("must not ask"))
    cli._offer_claude_code_access(container, interactive=True)
    assert capsys.readouterr().out == "" and access_in(cfg) is True


def test_doctor_offers_it_when_the_only_failure_is_access_and_a_yes_clears_it(claude_is_here, tmp_path, monkeypatch, capsys):
    from pokepod.adapters.system import preflight
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"

    def checks(**kw):
        on = kw["claude_code_access"]
        return [preflight.Check("git", "ok", "/usr/bin/git"),
                preflight.Check("claude code access", "ok" if on else "fail", "enabled" if on else "not enabled")]

    monkeypatch.setattr(preflight, "run_checks", checks)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "_ask", lambda prompt, default="": "y")
    c = cfgmod.Config()
    c.set_claude_code_access(False)          # a person chose off: doctor asks, and never turns it on by itself
    cfgmod.save(c, cfg)
    assert cli.main(["--config", str(cfg), "doctor"]) == 0 and access_in(cfg) is True
    c = cfgmod.Config()
    c.set_claude_code_access(False)
    cfgmod.save(c, cfg)
    monkeypatch.setattr(cli, "_ask", lambda prompt, default="": "n")           # a no keeps it off, and doctor still fails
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


def test_init_where_claude_is_missing_leaves_it_off_and_says_what_is_missing(tmp_path, capsys):
    migrated(tmp_path)
    cfg = tmp_path / "workflow.json"
    repo = tmp_path / "code" / "app"
    repo.mkdir(parents=True)
    import subprocess
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    assert cli.main(["--config", str(cfg), "init", "--mcp-connected", "--root", str(tmp_path / "code"), "--pick", "1",
                     "--forge", "local"]) == 0
    out = capsys.readouterr().out
    assert access_in(cfg) is False and "not installed" in out and "operator" not in out
