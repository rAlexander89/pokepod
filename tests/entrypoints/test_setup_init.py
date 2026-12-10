"""`pokepod init` and the web stepper run the same steps in the same order, from one definition."""
import re
import subprocess

from fastapi.testclient import TestClient

from pokepod.adapters.workspace import onboarding
from pokepod.domain.workspace import setup_steps as steps
from pokepod.entrypoints import cli
from pokepod.entrypoints.web.app import create_app
from tests.builders import migrated


def make_code_folder(tmp_path):
    repo = tmp_path / "code" / "api"
    repo.mkdir(parents=True)
    for args in (["init", "-q"], ["-c", "user.email=me@example.com", "-c", "user.name=T", "commit", "-q", "--allow-empty", "-m", "c"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return tmp_path / "code"


def test_the_terminal_and_the_web_list_the_same_steps_in_the_same_order(tmp_path):
    client = TestClient(create_app(config_path=tmp_path / "w.json", db_path=migrated(tmp_path)), follow_redirects=True)
    page = client.get("/setup/machine").text
    on_the_web = re.findall(r'href="/setup/([a-z_]+)"', page)
    on_the_web = list(dict.fromkeys(on_the_web))
    assert on_the_web == list(steps.IDS) == list(cli.INIT_STEPS)


def test_init_walks_every_step_in_order_and_ends_with_where_things_stand(tmp_path, capsys, monkeypatch):
    migrated(tmp_path)
    monkeypatch.setattr(onboarding, "user_email", lambda: "me@example.com")
    cfg = tmp_path / "w.json"
    root = make_code_folder(tmp_path)
    code = cli.main(["--config", str(cfg), "init", "--mcp-connected", "--root", str(root), "--pick", "1", "--forge", "local"])
    out = capsys.readouterr().out
    assert code == 0
    headers = re.findall(r"^Step (\d+) of (\d+): (.+)$", out, re.M)
    assert [(int(n), t) for n, _, t in headers] == [(i + 1, s.title) for i, s in enumerate(steps.STEPS)]
    assert "linked api" in out and "Setup: " in out and "of 10 done" in out


def test_running_init_again_on_a_finished_install_changes_nothing(tmp_path, capsys, monkeypatch):
    migrated(tmp_path)
    monkeypatch.setattr(onboarding, "user_email", lambda: "me@example.com")
    cfg = tmp_path / "w.json"
    root = make_code_folder(tmp_path)
    cli.main(["--config", str(cfg), "init", "--mcp-connected", "--root", str(root), "--pick", "1", "--forge", "local"])
    capsys.readouterr()
    before = cfg.read_text()
    cli.main(["--config", str(cfg), "init", "--mcp-connected"])  # not at a terminal: it says what is open and asks nothing
    assert cfg.read_text() == before
    assert "Setup: " in capsys.readouterr().out
