"""Issue 107: `pokepod scout run|list`, and the scout line in `pokepod doctor`. A fake app; nothing real starts."""
import json

import pytest

from pokepod.adapters.env import scout_env
from pokepod.adapters.env.scout_env import MachineEnvironment
from pokepod.entrypoints.cli import main
from tests import browser_app
from tests.builders import make_container


@pytest.fixture
def box(tmp_path, monkeypatch):
    repo = browser_app.make(tmp_path / "repo")
    (repo / "package.json").write_text(json.dumps({"name": "site", "scripts": {"dev": "astro dev"}}))
    (repo / "README.md").write_text("## Running\n`npm run dev` starts it.\n")
    container = make_container(tmp_path, repo=repo, forge="", usage_prediction=False)
    monkeypatch.setenv("POKEPOD_CONFIG", str(container.config_path))
    monkeypatch.setattr(scout_env.deps, "ensure", lambda *a, **k: None)
    return container, ["--config", str(container.config_path)]


def test_run_looks_at_the_app_prints_what_it_found_and_writes_the_note(box, capsys, monkeypatch):
    container, cfg = box
    monkeypatch.setattr(MachineEnvironment, "start", lambda self, command, tree: {"ok": True, "message": "answered", "tail": ""})
    app = container.scout_apps()[0]["name"]
    assert main([*cfg, "scout", "run", app]) == 0
    out = capsys.readouterr().out
    assert f"scout: looking at {app}" in out and "runs with `npm run dev -- --port {port}" in out
    assert container._scout().note(app)["outcome"] == "runs"
    assert main([*cfg, "scout", "list"]) == 0
    assert "runs with" in capsys.readouterr().out


def test_a_failing_app_exits_nonzero_and_says_what_the_person_must_do(box, capsys, monkeypatch):
    container, cfg = box
    monkeypatch.setattr(MachineEnvironment, "start", lambda self, command, tree: {
        "ok": False, "message": "did not start", "tail": "Token is expired. To refresh this SSO session run 'aws sso login'"})
    assert main([*cfg, "scout", "run"]) == 1
    out = capsys.readouterr().out
    assert "needs you: Sign in again" in out


def test_an_unknown_app_is_refused(box, capsys):
    _, cfg = box
    assert main([*cfg, "scout", "run", "nope"]) == 2
    assert "no app named nope" in capsys.readouterr().out
