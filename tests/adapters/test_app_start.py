"""A start command that cannot answer says why: what ran, how it ended, what it printed. Real processes, short waits."""
import sys
from pathlib import Path

import pytest

from pokepod.adapters.env import app_start, local_app


def run(tmp_path, script, timeout=3.0):
    cmd = f"{sys.executable} -c {script!r}"
    with pytest.raises(app_start.StartFailure) as caught:
        local_app.up("app", repo=tmp_path, app_cmd=cmd, state_dir=tmp_path / "state", timeout=timeout)
    return caught.value


def test_a_prompt_fails_fast_because_stdin_is_closed_and_the_prompt_text_is_in_the_error(tmp_path):
    script = "import sys; sys.stdout.write('Enter a stage name: '); sys.stdout.flush(); sys.exit(1 if sys.stdin.read() == '' else 0)"
    err = run(tmp_path, script, timeout=20)  # would hang to the timeout if stdin were open
    assert err.state == "asking" and err.exit_code == 1
    assert "Enter a stage name:" in str(err) and "-c" in err.command and "asking for input" in str(err)


def test_a_command_that_exits_says_the_code_and_shows_the_tail(tmp_path):
    err = run(tmp_path, "print('boom: no such script'); raise SystemExit(3)")
    assert err.state == "exited" and err.exit_code == 3
    assert "exited with code 3" in str(err) and "boom: no such script" in str(err)


def test_a_command_that_never_prints_or_listens_is_still_running_with_no_output(tmp_path):
    err = run(tmp_path, "import time; time.sleep(30)", timeout=1.5)
    assert err.state == "silent" and err.exit_code is None
    assert "still running but printed nothing" in str(err) and "(it printed nothing)" in str(err)


def test_only_the_last_twenty_lines_are_shown(tmp_path):
    err = run(tmp_path, "[print(f'line {i}') for i in range(100)]; raise SystemExit(1)")
    assert "line 99" in str(err) and "line 80" in str(err) and "line 79" not in str(err)


def test_the_command_runs_without_a_terminal_and_gets_the_port(tmp_path):
    out = tmp_path / "env.txt"
    script = tmp_path / "probe.py"
    script.write_text("import os, sys\n"
                      f"open({str(out)!r}, 'w').write(' '.join([os.environ.get('CI', ''), os.environ.get('PORT', ''), str(sys.stdin.isatty())]))\n"
                      "raise SystemExit(1)\n")
    with pytest.raises(app_start.StartFailure):
        local_app.up("app", repo=tmp_path, app_cmd=f"{sys.executable} {script}", state_dir=tmp_path / "state", timeout=3)
    ci, port, tty = out.read_text().split()
    assert ci == "1" and port.isdigit() and tty == "False"


def test_a_port_template_is_replaced_in_the_command(tmp_path):
    out = tmp_path / "arg.txt"
    cmd = f"{sys.executable} -c \"import sys; open({str(out)!r},'w').write(sys.argv[1]); raise SystemExit(1)\" {{port}}"
    with pytest.raises(app_start.StartFailure):
        local_app.up("app", repo=tmp_path, app_cmd=cmd, state_dir=tmp_path / "state", timeout=3)
    assert out.read_text().isdigit()
