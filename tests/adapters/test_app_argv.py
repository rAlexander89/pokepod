"""A command typed with `NAME=value`, `cd dir &&` or a pipe runs as the shell reads it, and one that cannot start says so."""
import os
import sys

import pytest

from pokepod.adapters.env import app_start
from pokepod.adapters.runner.toolbox import WorktreeToolbox
from pokepod.domain.execution.app_failure import AppStartFailure
from tests.builders import make_repo


def test_a_plain_command_is_split_as_before_and_a_shell_shaped_one_goes_through_sh():
    assert app_start.argv("pnpm --filter @co/link run dev --port 4412") == ["pnpm", "--filter", "@co/link", "run", "dev", "--port", "4412"]
    assert app_start.argv('sst bind "astro dev --port 4412 --host 127.0.0.1"') == ["sst", "bind", "astro dev --port 4412 --host 127.0.0.1"]
    for shaped in ("PORT=3000 npm run dev", "cd apps/link && pnpm dev", "a | b", "a; b", "FOO=1 BAR=2 make go"):
        assert app_start.argv(shaped)[:2] == ["/bin/sh", "-c"], shaped


def test_a_leading_assignment_reaches_the_program(tmp_path):
    log = tmp_path / "log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT)
    code = "import os; print('GREETING=' + os.environ.get('GREETING', 'missing'))"
    proc = app_start.spawn(f'GREETING=hello {sys.executable} -c "{code}"', cwd=tmp_path, env=app_start.environment(), log_fd=fd)
    os.close(fd)
    proc.wait(timeout=20)
    assert "GREETING=hello" in log.read_text()


def test_cd_and_then_runs_in_that_folder(tmp_path):
    (tmp_path / "apps").mkdir()
    log = tmp_path / "log"
    fd = os.open(log, os.O_WRONLY | os.O_CREAT)
    proc = app_start.spawn(f'cd apps && {sys.executable} -c "import os; print(os.path.basename(os.getcwd()))"', cwd=tmp_path,
                           env=app_start.environment(), log_fd=fd)
    os.close(fd)
    proc.wait(timeout=20)
    assert log.read_text().strip() == "apps"


def test_a_program_that_is_not_there_is_a_start_failure_naming_it(tmp_path):
    fd = os.open(tmp_path / "log", os.O_WRONLY | os.O_CREAT)
    with pytest.raises(AppStartFailure) as e:
        app_start.spawn("pokepod-no-such-program --port 1", cwd=tmp_path, env=app_start.environment(), log_fd=fd)
    os.close(fd)
    assert "pokepod-no-such-program" in str(e.value) and "not installed" in str(e.value) and e.value.state == "exited"


def test_a_command_whose_quote_never_closes_is_a_start_failure_not_a_crash(tmp_path):
    fd = os.open(tmp_path / "log", os.O_WRONLY | os.O_CREAT)
    with pytest.raises(AppStartFailure, match="could not be started"):
        app_start.spawn("sst bind 'astro dev", cwd=tmp_path, env=app_start.environment(), log_fd=fd)
    os.close(fd)


def test_the_test_command_may_start_with_an_assignment_too(tmp_path):
    repo = make_repo(tmp_path / "repo")
    code = "import os, sys; sys.exit(0 if os.environ.get('MODE') == 'test' else 3)"
    toolbox = WorktreeToolbox(worktree=repo, key="ABC-1", test_cmd=f'MODE=test {sys.executable} -c "{code}"')
    assert toolbox.run_tests()["exit_code"] == 0


def test_the_environment_stops_corepack_from_asking_or_editing_package_json():
    env = app_start.environment({})
    assert env["COREPACK_ENABLE_DOWNLOAD_PROMPT"] == "0" and env["COREPACK_ENABLE_AUTO_PIN"] == "0"
