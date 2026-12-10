"""Issue 143: what dogfooding Pokepod on Pokepod found."""

from __future__ import annotations

import subprocess
from pathlib import Path

from pokepod.adapters.config import workspace as cfgmod
from pokepod.adapters.env import app_start
from pokepod.adapters.runner import deps
from pokepod.domain.execution import find_tests, run_env
from pokepod.domain.workspace import setup_steps
from pokepod.domain.workspace.config import Config

PYPROJECT = """[project]
name = "x"
[project.optional-dependencies]
dev = ["pytest>=8", "httpx"]
[build-system]
requires = ["setuptools"]
[tool.pytest.ini_options]
testpaths = ["tests"]
"""


def reader(files):
    return lambda name: files.get(name, "")


def test_a_pip_project_gets_a_virtualenv_of_its_own_for_install_and_tests():
    files = {"pyproject.toml": PYPROJECT}
    names = ["pyproject.toml", "src", "tests"]
    assert find_tests.install(names, reader(files)) == 'python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"'
    assert find_tests.find(names, reader(files)) == ".venv/bin/python -m pytest"


def test_requirements_and_a_project_without_pytest_get_it_added():
    files = {"requirements.txt": "flask\n"}
    assert find_tests.install(["requirements.txt", "tests"], reader(files)) == \
        "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest"


def test_managed_projects_keep_their_own_tool_and_nothing_from_the_repo_reaches_the_command():
    assert find_tests.install(["pyproject.toml", "pdm.lock"], reader({})) == "pdm install"
    assert find_tests.find(["pyproject.toml", "pdm.lock", "tests"], reader({})) == "pdm run pytest"
    assert find_tests.install(["pyproject.toml", "uv.lock"], reader({"pyproject.toml": PYPROJECT})) == ""
    nasty = {"pyproject.toml": '[project]\n[project.optional-dependencies]\n"x; rm -rf ~" = []\n'}
    assert find_tests.install(["pyproject.toml"], reader(nasty)) == "python3 -m venv .venv && .venv/bin/pip install -e . pytest"


def test_the_virtualenv_ignores_itself_so_a_commit_never_takes_it_in(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    deps.ensure(tmp_path, "mkdir -p .venv && true")
    assert (tmp_path / ".venv" / ".gitignore").read_text() == "*\n"


def test_a_bare_python_command_uses_the_checkouts_virtualenv(tmp_path):
    cmd = "python3 -m uvicorn app:app --port {port}"
    assert app_start.in_venv(cmd, tmp_path) == cmd
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("")
    assert app_start.in_venv(cmd, tmp_path) == ".venv/bin/python -m uvicorn app:app --port {port}"
    assert app_start.in_venv("make run", tmp_path) == "make run"


def test_the_app_and_the_install_are_not_told_where_pokepod_keeps_its_data(tmp_path, monkeypatch):
    for name in ("POKEPOD_HOME", "POKEPOD_DB", "POKEPOD_CONFIG", "POKEPOD_STARTED_DIR"):
        monkeypatch.setenv(name, "/real/install")
    for env in (app_start.environment(), deps.environment()):
        assert not [k for k in env if k.startswith("POKEPOD_")]
    assert run_env.without_pokepod({"POKEPOD_DB": "x", "PATH": "p"}) == {"PATH": "p"}


def test_pokepod_under_test_gets_a_throwaway_home_so_it_cannot_open_the_persons_install(tmp_path):
    assert "POKEPOD_HOME" not in app_start.keep_to_itself({}, tmp_path)
    (tmp_path / "src" / "pokepod" / "entrypoints").mkdir(parents=True)
    home = app_start.keep_to_itself({}, tmp_path)["POKEPOD_HOME"]
    assert "pokepod-under-test" in home


def test_a_new_install_starts_nothing_by_itself_and_a_saved_one_keeps_what_it_says(tmp_path):
    path = tmp_path / "workflow.json"
    cfg = cfgmod.load(path)
    assert cfg.agents.auto_run is False
    cfg.set_automation("autopilot")
    cfgmod.save(cfg, path)
    assert cfgmod.load(path).agents.auto_run is True


def test_the_apps_step_needs_attention_while_a_prerequisite_is_missing():
    cfg = Config()
    facts = setup_steps.Facts(app_candidates=True, app_problem="default: `uvicorn` is installed for python3 is not met")
    state = {s.step.id: (s.state, s.reason) for s in setup_steps.statuses(cfg, facts)}["apps"]
    assert state[0] == setup_steps.ATTENTION and "uvicorn" in state[1]
    assert {s.step.id: s.state for s in setup_steps.statuses(cfg, setup_steps.Facts(app_candidates=True))}["apps"] == setup_steps.DONE


def test_notes_written_before_a_repo_was_linked_become_that_repos_one_note(tmp_path):
    import sqlite3

    from pokepod.adapters.persistence.sqlite.fix_memory import SCHEMA, SqliteAppNotes

    conn = sqlite3.connect(tmp_path / "db.sqlite")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    notes = SqliteAppNotes(conn)
    notes.put("", "web", {"written_at": 1, "app": "web", "command": "old"})
    notes.put("/r", "web", {"written_at": 2, "app": "web", "command": "new"})
    notes.put("", "api", {"written_at": 3, "app": "api"})
    assert notes.adopt("/r") == 2
    assert notes.get("", "web") is None and notes.get("/r", "web")["command"] == "new" and notes.get("/r", "api")


def test_the_scouts_agent_run_carries_its_spending_cap_to_claude():
    from importlib import import_module
    import inspect

    build = import_module("pokepod_claude_code.runner").build_argv
    args = dict(claude_bin="claude", prompt="p", system_prompt="s", model="m", mcp_config=None, builtin_tools=[], allowed_tools=[],
                add_dir=Path("."))
    assert "max_cost_usd" in inspect.signature(build).parameters
    assert "--max-budget-usd" not in build(**args)
    argv = build(**args, max_cost_usd=0.25)
    assert argv[argv.index("--max-budget-usd") + 1] == "0.25"


def test_a_typed_install_step_means_the_found_test_command_does_not_expect_a_venv(tmp_path):
    from types import SimpleNamespace

    from pokepod import bootstrap
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n[project.optional-dependencies]\ndev = ["pytest"]\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text("def test_x(): pass\n")
    config = lambda install: SimpleNamespace(repos=[SimpleNamespace(path=str(tmp_path))], agents=SimpleNamespace(install_cmd=install))
    assert bootstrap._found_test_command(config("")) == ".venv/bin/python -m pytest"
    assert bootstrap._found_test_command(config("none")) == "python3 -m pytest"
