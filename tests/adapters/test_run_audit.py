"""What stops an app from running or being checked, found in an audit of the run path, each with the case that shows it."""
import os
import socket
import subprocess
import sys
import time

import pytest

from pokepod.adapters.env import env_files, local_app
from pokepod.adapters.env.prereqs import Probe
from pokepod.adapters.runner import deps, toolbox
from pokepod.domain.execution import find_tests
from pokepod.domain.execution.app_failure import AppStartFailure
from tests.builders import git, make_repo


# --- installing ---------------------------------------------------------------------------------------------------

def test_the_install_never_waits_on_a_terminal_and_never_lets_corepack_ask_or_edit_package_json(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "pnpm-lock.yaml").write_text("lock")
    (tmp_path / "node_modules").mkdir()
    seen = {}

    def fake_run(argv, **kw):
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 0 if argv[1] == "check-ignore" else 1, "", "")
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(deps.subprocess, "run", fake_run)
    deps.ensure(tmp_path, "pnpm install --frozen-lockfile")
    assert seen["stdin"] == subprocess.DEVNULL
    assert seen["env"]["COREPACK_ENABLE_DOWNLOAD_PROMPT"] == "0" and seen["env"]["COREPACK_ENABLE_AUTO_PIN"] == "0"


def test_a_failed_install_names_its_cause_and_the_fix(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "pnpm-lock.yaml").write_text("lock")

    def fake_run(argv, **kw):
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, 0 if argv[1] == "check-ignore" else 1, "", "")
        return subprocess.CompletedProcess(argv, 1, "", " ERR_PNPM_UNSUPPORTED_ENGINE  Unsupported environment\n")

    monkeypatch.setattr(deps.subprocess, "run", fake_run)
    with pytest.raises(deps.InstallFailed) as e:
        deps.ensure(tmp_path, "pnpm install --frozen-lockfile")
    assert e.value.why.kind == "node_engine" and "Why: ERR_PNPM_UNSUPPORTED_ENGINE" in str(e.value)
    assert "nvm use" in str(e.value) and e.value.command == "pnpm install --frozen-lockfile"


def test_a_missing_package_manager_is_a_missing_tool_not_a_mystery(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    with pytest.raises(deps.InstallFailed) as e:
        deps.ensure(tmp_path, "pokepod-no-such-package-manager install")
    assert e.value.why.kind == "no_tool"


def test_yarn_berry_installs_with_immutable_and_classic_with_frozen_lockfile():
    assert find_tests.install(["package.json", "yarn.lock", ".yarnrc.yml"]) == "yarn install --immutable"
    assert find_tests.install(["package.json", "yarn.lock"]) == "yarn install --frozen-lockfile"


# --- an app that will not start because its install failed ---------------------------------------------------------

def test_start_app_reports_a_failed_install_as_a_start_failure_with_the_fix(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    (repo / ".gitignore").write_text("node_modules\n")
    (repo / "package.json").write_text('{"name": "x"}')
    (repo / "pnpm-lock.yaml").write_text("lock")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "pnpm"
    fake.write_text("#!/bin/sh\necho ' ERR_PNPM_FETCH_401  GET https://registry.example.com/@co%2Fpkg: Unauthorized - 401' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    session = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", worktree=repo, app_cmd="true {port}"))
    with pytest.raises(AppStartFailure) as e:
        session.start_app()
    assert e.value.state == "install" and e.value.finding["kind"] == "install_registry_auth"
    assert "registry" in e.value.ask and "sign in" in e.value.ask
    assert "installing dependencies failed" in str(e.value)


# --- ports ---------------------------------------------------------------------------------------------------------

def test_a_slot_port_held_by_something_else_gives_a_free_port_instead_of_an_error():
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen(1)
        busy = held.getsockname()[1]
        port = toolbox._pick_port(busy)
        assert port != busy and port > 0
    free = toolbox._pick_port(0)
    assert free > 0


def test_a_free_slot_port_is_used_as_given():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        wanted = s.getsockname()[1]
    assert toolbox._pick_port(wanted) == wanted


def test_asking_to_start_an_app_that_is_already_running_on_a_fixed_address_gives_its_address(tmp_path):
    class Alive:
        pid = 1

        def poll(self):
            return None

    session = toolbox.LocalAppSession(toolbox.AppSettings(role="qa", worktree=tmp_path, app_cmd="make go",
                                                          app_url="http://127.0.0.1:3002"))
    session._app, session._external, session._port = Alive(), "http://127.0.0.1:3002", None
    assert session.start_app()["url"] == "http://127.0.0.1:3002"  # it was "http://127.0.0.1:None"


# --- stopping ------------------------------------------------------------------------------------------------------

def test_an_app_that_never_listens_is_stopped_with_everything_it_started(tmp_path):
    child_pid = tmp_path / "child.pid"
    script = tmp_path / "app.py"
    script.write_text(
        "import subprocess, sys, time\n"
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(child_pid)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(120)\n")
    with pytest.raises(AppStartFailure):
        local_app.up("app", repo=tmp_path, app_cmd=f"{sys.executable} {script}", state_dir=tmp_path / "state", timeout=2.0)
    pid = int(child_pid.read_text())
    for _ in range(40):  # the server the command launched is gone too, not left holding the port
        try:
            os.kill(pid, 0)
        except OSError:
            break
        time.sleep(0.1)
    with pytest.raises(OSError):
        os.kill(pid, 0)


# --- the base side of a browser check ------------------------------------------------------------------------------

def test_the_base_checkout_gets_the_env_files_the_branch_has_and_nothing_else(tmp_path):
    main = make_repo(tmp_path / "main")
    (main / ".gitignore").write_text(".env*\n")
    git(["add", ".gitignore"], main)
    git(["commit", "-q", "-m", "ignore env"], main)
    (main / ".env.local").write_text("SECRET_TOKEN=do-not-print-1234\n")
    (main / ".env.production").write_text("PROD_TOKEN=never-carried-5678\n")
    branch = tmp_path / "ticket"
    git(["worktree", "add", "-q", "-b", "t1", str(branch)], main)
    env_files.carry(str(main), str(branch), {".env.local": "link"})  # the person approved this one only
    base = tmp_path / "base"
    git(["worktree", "add", "-q", "--detach", str(base), "HEAD"], main)
    done = env_files.mirror(str(branch), str(base))
    assert done == [{"path": ".env.local", "how": "link"}]
    assert (base / ".env.local").is_symlink() and (base / ".env.local").resolve() == (main / ".env.local").resolve()
    assert not (base / ".env.production").exists()


# --- what a person's machine says about node and packages ----------------------------------------------------------

def test_the_probe_reads_the_node_version_where_the_app_runs_and_whether_packages_are_there(tmp_path):
    (tmp_path / "apps" / "link").mkdir(parents=True)
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw.get("cwd")))
        return subprocess.CompletedProcess(argv, 0, "v20.11.1\n", "")

    probe = Probe(str(tmp_path), "apps/link", run=run)
    assert probe.node_version() == "v20.11.1" and calls[0] == (["node", "--version"], str(tmp_path / "apps" / "link"))
    (tmp_path / "apps" / "link" / "package.json").write_text('{"name": "link", "dependencies": {"astro": "^4"}}')
    assert probe.deps_installed() is False
    (tmp_path / "node_modules").mkdir()
    assert probe.deps_installed() is True  # a workspace installs at the root


def test_the_probe_says_empty_when_there_is_no_node():
    def run(argv, **kw):
        raise FileNotFoundError(argv[0])

    assert Probe(".", run=run).node_version() == ""


def test_yarn_pnp_and_a_package_with_no_dependencies_need_no_node_modules(tmp_path):
    (tmp_path / "package.json").write_text('{"name": "x", "scripts": {"dev": "node server.js"}}')
    assert Probe(str(tmp_path)).deps_installed() is True  # nothing to install
    (tmp_path / "package.json").write_text('{"name": "x", "dependencies": {"vite": "^5"}}')
    assert Probe(str(tmp_path)).deps_installed() is False
    (tmp_path / ".pnp.cjs").write_text("// plug'n'play")
    assert Probe(str(tmp_path)).deps_installed() is True
