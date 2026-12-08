"""A fresh checkout can be set up, tested and started with nothing typed in Settings."""
import json
import sys

import pytest

from pokepod.adapters.runner import deps
from pokepod.adapters.runner.toolbox import AppSettings, LocalAppSession, WorktreeToolbox
from pokepod.domain.delivery import pokerun
from pokepod.domain.execution.find_tests import app, install
from tests.builders import git, make_container, make_repo


def package(**scripts):
    return json.dumps({"scripts": scripts})


def start(*names, **scripts):
    return app({"package.json", *names}, lambda _: package(**scripts))


@pytest.mark.parametrize("names, command", [
    (["package.json", "pnpm-lock.yaml"], "pnpm install --frozen-lockfile"),
    (["package.json", "package-lock.json"], "npm ci"),
    (["package.json"], "npm install --no-package-lock"),
    (["poetry.lock"], "poetry install"),
    (["go.mod"], ""), (["uv.lock", "pyproject.toml"], ""),
])
def test_what_installs_a_fresh_checkout(names, command):
    assert install(names) == command


def test_what_starts_the_app():
    assert start(dev="vite") == "npm run dev -- --port {port} --host 127.0.0.1"
    assert start("pnpm-lock.yaml", dev="next dev") == "pnpm run dev --port {port}"
    assert start(start="node server.js") == "npm run start"  # it gets the port as PORT
    assert start(build="tsc") == "" and app({"manage.py"}, lambda _: "") == "python3 manage.py runserver 127.0.0.1:{port}"


def counting(tmp_path):
    """A repo whose install appends to a file outside it, so the test can count installs."""
    repo = make_repo(tmp_path / "repo")
    seen = tmp_path / "installs"
    command = f"{sys.executable} -c \"open('{seen}', 'a').write('x')\""
    return repo, command, lambda: len(seen.read_text()) if seen.exists() else 0


def test_it_installs_once_and_again_only_when_what_is_asked_for_changes(tmp_path):
    repo, command, installs = counting(tmp_path)
    (repo / "Gemfile").write_text("a")
    deps.ensure(repo, command)
    deps.ensure(repo, command)
    assert installs() == 1
    (repo / "Gemfile").write_text("b")
    deps.ensure(repo, command)
    assert installs() == 2
    deps.ensure(repo, "none")
    assert installs() == 2 and git(["status", "--porcelain"], repo) == "?? Gemfile"  # nothing of ours in the checkout


def test_node_modules_that_git_would_commit_are_never_installed(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "package.json").write_text(package(test="node t.js"))
    with pytest.raises(deps.InstallFailed, match="Add node_modules to .gitignore"):
        deps.ensure(repo)


def test_the_test_tool_installs_first_and_says_when_it_cannot(tmp_path):
    repo, command, installs = counting(tmp_path)
    ran = WorktreeToolbox(worktree=repo, key="ABC-1", test_cmd="true", install_cmd=command).run_tests()
    assert ran["exit_code"] == 0 and installs() == 1
    failed = WorktreeToolbox(worktree=repo, key="ABC-1", test_cmd="true", install_cmd="false").run_tests()
    assert failed["exit_code"] == 1 and "installing dependencies failed: `false` exited 1" in failed["output_tail"]


def test_the_app_is_installed_started_and_given_its_port(tmp_path):
    repo, command, installs = counting(tmp_path)
    (repo / "serve.py").write_text("import http.server, os\n"
                                   "http.server.HTTPServer(('127.0.0.1', int(os.environ['PORT'])), "
                                   "http.server.SimpleHTTPRequestHandler).serve_forever()\n")
    session = LocalAppSession(AppSettings(role="qa", worktree=repo, app_cmd=f"{sys.executable} serve.py", install_cmd=command))
    try:
        assert session.start_app()["url"].startswith("http://127.0.0.1:") and installs() == 1
    finally:
        session.stop_app()


def test_a_pokerun_installs_before_it_tests():
    checks = pokerun.default_checks("pnpm test", install_cmd="pnpm install --frozen-lockfile")
    assert [c["command"] for c in checks] == ["pnpm install --frozen-lockfile", "pnpm test"]
    assert all(c["source"] == pokerun.CONFIGURED for c in checks)
    assert pokerun.default_checks("", install_cmd="npm ci") == []


def test_agents_get_the_repo_s_app_command_unless_told_otherwise(tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / "package.json").write_text(package(dev="vite"))
    container = make_container(tmp_path, repo=repo)
    assert container.settings().app_cmd == "npm run dev -- --port {port} --host 127.0.0.1"
    assert container.settings().install_cmd == "npm install --no-package-lock"
    container.set_project_commands(app_cmd="none", install_cmd="none")
    assert container.settings().app_cmd == "" and container.settings().install_cmd == ""
    container.set_project_commands(app_cmd="", app_url="http://127.0.0.1:3000")
    assert container.settings().app_cmd == ""  # they keep it running themselves
