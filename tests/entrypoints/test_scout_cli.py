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


def test_link_repo_on_the_command_line_takes_the_same_scout_step_as_init_and_the_links_page(box, tmp_path, monkeypatch, capsys):
    container, cfg = box
    other = browser_app.make(tmp_path / "other")
    seen = []
    monkeypatch.setattr(MachineEnvironment, "start", lambda self, command, tree: (seen.append(command), {"ok": True, "message": "answered", "tail": ""})[1])
    # a script (no terminal) is told how to run the scout, and nothing is started in the background of a short-lived process
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert main([*cfg, "link", "repo", "other", str(other)]) == 0
    assert "pokepod scout run" in capsys.readouterr().out and seen == []
    # at a terminal it looks, as `pokepod init` does
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("pokepod.entrypoints.cli._offer_apps", lambda *a, **k: None)  # its own question is not this test's
    third = browser_app.make(tmp_path / "third")
    assert main([*cfg, "link", "repo", "third", str(third)]) == 0
    assert seen and "environment scout is looking" in capsys.readouterr().out
