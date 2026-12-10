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


# Issue 107: the line that matters, found among warnings, and said at once instead of after the timeout.

NOISY = ("import sys, time; [print('warn: Unsupported file type: assets/img%d.heic' % i) for i in range(50)]; "
         "print('Error: Missing environment variable: ENCOMPASS_INSTANCE'); sys.stdout.flush(); ")


def test_a_start_that_exits_after_fifty_warnings_leads_with_the_missing_variable_line(tmp_path):
    err = run(tmp_path, NOISY + "raise SystemExit(1)")
    assert "The line that says why: Error: Missing environment variable: ENCOMPASS_INSTANCE" in str(err)
    assert err.finding == {"kind": "missing_variable", "line": "Error: Missing environment variable: ENCOMPASS_INSTANCE",
                           "name": "ENCOMPASS_INSTANCE"}
    assert str(err).index("The line that says why") < str(err).index("The last 20 lines")


def test_a_start_that_stays_running_but_has_said_what_is_wrong_fails_at_once_not_after_the_timeout(tmp_path):
    import time
    began = time.time()
    err = run(tmp_path, NOISY + "time.sleep(60)", timeout=40)  # the timeout is far longer than the test may take
    assert time.time() - began < 15
    assert err.state == "reported" and err.exit_code is None
    assert "has already printed the error that stops the app" in str(err) and "ENCOMPASS_INSTANCE" in str(err)
    assert "did not answer in time" not in str(err)


def test_warnings_alone_do_not_cut_a_start_short(tmp_path):
    err = run(tmp_path, "import time; [print('warn: deprecated thing %d' % i, flush=True) for i in range(20)]; time.sleep(30)", timeout=3)
    assert err.state in ("slow", "silent") and err.finding is None


def test_a_known_secret_is_taken_out_of_the_failure(tmp_path):
    log = tmp_path / "log.txt"
    log.write_text("Missing environment variable: TOKEN_URL postgres://u:S3NTINEL-value-123@h/db\n")
    err = app_start.explain("x", exit_code=1, log_path=str(log), waited=1, url="http://x", quiet_for=0, secrets={"S3NTINEL-value-123"})
    assert "S3NTINEL" not in str(err) and "S3NTINEL" not in err.tail and "S3NTINEL" not in json_text(err.finding)


def json_text(value) -> str:
    import json
    return json.dumps(value)
